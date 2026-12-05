import os
import time
import logging
from datetime import datetime, timezone

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

from pathlib import Path

import pandas as pd
from fastapi import Body, Depends, FastAPI, Header, HTTPException, Request
from fastapi.encoders import jsonable_encoder
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.exception_handlers import http_exception_handler
from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded
from slowapi.middleware import SlowAPIMiddleware
from slowapi.util import get_remote_address
from starlette.exceptions import HTTPException as StarletteHTTPException

from src import config, data_status, explainer, field_projection, fixture_difficulty, fpl_client, fpl_refresh_next_gw, ft_tracker, injury_prior, league as league_mod, league_h2h as league_h2h_mod, league_strategy, live_history, manual_squad, optimizer, plan_merge, player_knowledge, player_pool as player_pool_mod, projections, rank_model as rank_model_mod, recommender, refresh_status, seed_models, top10k_eo, transfer_planner, transforms
from src.auth import check_api_key, check_admin_key, require_user, authenticated_subject
from src import auth, llm_usage
from src.ratelimit import (
    LLM_LIMIT, MAX_REQUEST_BYTES, _client_ip, _user_key, limiter,
)
from src.insights import (
    build_chip_profile,
    build_scoring_guide,
    build_squad_insights,
    build_strategy_recommendation,
    chip_objective_components,
)
from src.lineup_builder import build_position_panels, pack_lineup_records
from src.media import attach_media
from src.season_history import season_label_from_bootstrap
from src.squad_builder import apply_transfer_moves_to_squad, build_transfer_step, squad_budget_breakdown
from src.utils import (
    df_records,
    elapsed_ms,
    normalize_chip_strategy,
    parse_bool,
    round_float,
    safe_float,
    safe_int,
    safe_player_id,
    to_iso_utc,
    hours_until_utc,
)


# Interactive API docs are disabled by default in production (they enumerate
# every route). Set FPL_ENABLE_DOCS=1 to turn them back on for a given env.
_docs_on = os.environ.get("FPL_ENABLE_DOCS") == "1"
app = FastAPI(
    title="FPL Assistant API",
    version="0.3.0",
    docs_url="/docs" if _docs_on else None,
    redoc_url="/redoc" if _docs_on else None,
    openapi_url="/openapi.json" if _docs_on else None,
)
logger = logging.getLogger(__name__)

# Fly's persistent volume mounts at /app/data, shadowing the image's data/models
# seeds. Copy any seed missing from the volume (never overwriting a runtime-written
# file) before anything below reads data/models/*.json.
_seed_models_result = seed_models.ensure_seed_models()
logger.info("ensure_seed_models: %s", _seed_models_result)

# --- personal GW replay (local-only; never enabled in production) ---
if os.environ.get("REPLAY_MODE") == "1":
    from api.replay_router import router as replay_router
    app.include_router(replay_router, dependencies=[Depends(require_user)])

# --- squad picker (SQUAD_PICKER_MODE=1). Auth is enforced per-route inside the
#     router: login for reads/build, admin key for the knowledge writes. ---
if os.environ.get("SQUAD_PICKER_MODE") == "1":
    from api.squad_router import router as squad_picker_router
    app.include_router(squad_picker_router)

from api.wildcard_router import router as wildcard_router  # noqa: E402
app.include_router(wildcard_router)

# Mount /chat endpoint (orchestrator agent over HTTP) — LLM calls, login required.
try:
    from api.chat import router as chat_router
    app.include_router(chat_router, dependencies=[Depends(require_user)])
except Exception as e:
    logger.warning(f"Chat router not loaded: {e}")

# Mount /chips/plan endpoint (chip timing recommendations) — login required.
try:
    from api.chips import router as chips_router
    app.include_router(chips_router, dependencies=[Depends(require_user)])
except Exception as e:
    logger.warning(f"Chips router not loaded: {e}")


def _csv_env(name):
    raw = (os.environ.get(name) or "").strip()
    if not raw:
        return []
    return [x.strip() for x in raw.split(",") if x.strip()]


cors_origins = _csv_env("FPL_API_CORS_ORIGINS")
if not cors_origins:
    cors_origins = [
        # Vite dev server hops 8080 -> 8081 -> 8082 -> 8083 as ports get taken,
        # so allow the whole range for both hosts.
        "http://localhost:8080",
        "http://127.0.0.1:8080",
        "http://localhost:8081",
        "http://127.0.0.1:8081",
        "http://localhost:8082",
        "http://127.0.0.1:8082",
        "http://localhost:8083",
        "http://127.0.0.1:8083",
        "http://localhost:5173",
        "http://127.0.0.1:5173",
        "http://localhost:3000",
        "http://127.0.0.1:3000",
    ]

# "*" with allow_credentials makes Starlette reflect whichever Origin calls,
# which would let any site issue credentialed cross-origin requests. Refuse to
# boot rather than serve that combination.
if "*" in cors_origins:
    raise RuntimeError(
        "FPL_API_CORS_ORIGINS must list explicit origins; '*' is unsafe with credentials."
    )

app.add_middleware(
    CORSMiddleware,
    allow_origins=cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# --- rate limiting + request-size ceiling (see src/ratelimit.py) -----------
app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)
app.add_middleware(SlowAPIMiddleware)


@app.middleware("http")
async def _cap_request_body(request, call_next):
    """Refuse oversized bodies before Starlette buffers them into 512MB of RAM.

    See docs/prelaunch_audit_2026-09-12.md (C3).
    """
    declared = request.headers.get("content-length")
    if declared:
        try:
            if int(declared) > MAX_REQUEST_BYTES:
                return JSONResponse(status_code=413, content={"detail": "Request body too large."})
        except ValueError:
            return JSONResponse(status_code=400, content={"detail": "Invalid Content-Length."})
    return await call_next(request)


@app.exception_handler(StarletteHTTPException)
async def _scrub_server_errors(request, exc):
    """Keep internal failure text out of 5xx responses.

    Routes raise HTTPException with the underlying exception interpolated into
    `detail`, which hands callers container paths, upstream URLs and errno
    strings. Client errors (4xx) carry deliberate, useful messages, so those
    pass through untouched.
    """
    if exc.status_code >= 500:
        logger.error(
            "%s %s -> %s: %s", request.method, request.url.path, exc.status_code, exc.detail
        )
        return JSONResponse(
            status_code=exc.status_code,
            content={"detail": "Upstream data source unavailable." if exc.status_code == 502
                     else "Internal server error."},
        )
    return await http_exception_handler(request, exc)


_bootstrap_cache = {"ts": 0.0, "data": None}
_fixtures_cache = {"ts": 0.0, "data": None}
# Keyed by event id: live scores move during matches, so each GW caches separately.
_event_live_cache = {}


def _cache_get(cache, ttl_s):
    now = time.time()
    if cache.get("data") is not None and (now - float(cache.get("ts") or 0.0)) < float(ttl_s):
        return cache["data"]
    return None


def _cache_set(cache, data):
    cache["data"] = data
    cache["ts"] = time.time()
    return data


def get_bootstrap_cached():
    ttl = int(config.BOOTSTRAP_TTL or 300)
    hit = _cache_get(_bootstrap_cache, ttl)
    if hit is not None:
        return hit
    return _cache_set(_bootstrap_cache, fpl_client.get_bootstrap())


def get_fixtures_cached():
    ttl = int(config.FIXTURES_TTL or 300)
    hit = _cache_get(_fixtures_cache, ttl)
    if hit is not None:
        return hit
    fx = transforms.fixtures_df(fpl_client.get_fixtures())
    return _cache_set(_fixtures_cache, fx)


def get_event_live_cached(event_id):
    """
    Live per-player stats for a GW, on a short TTL — scores move during matches,
    so this cannot ride the 5-minute bootstrap TTL.

    Never raises: live scores are additive detail, and a squad must still render
    when the upstream call fails.
    """
    if event_id is None:
        return {}
    key = int(event_id)
    ttl = int(config.EVENT_LIVE_TTL or 60)
    cache = _event_live_cache.setdefault(key, {"ts": 0.0, "data": None})
    hit = _cache_get(cache, ttl)
    if hit is not None:
        return hit
    try:
        return _cache_set(cache, fpl_client.get_event_live(key))
    except Exception as e:
        logger.warning("Live stats fetch failed for GW %s: %s", key, e)
        return cache.get("data") or {}


# Keyed by (gw_start, horizon): the squad view and the recommendation view ask
# for different horizons and must not evict each other.
_projections_cache = {}


def get_projections_cached(gw_start, horizon_gws, finished_gw_max=None):
    """
    Projections for one gameweek window, cached on the fixtures TTL.

    The squad view needs xPts so a gameweek that hasn't happened shows a
    projection rather than a dash, but it must not pay the full model cost on
    every squad load.
    """
    key = (int(gw_start), int(horizon_gws))
    ttl = int(config.PROJECTIONS_TTL or 1800)
    cache = _projections_cache.setdefault(key, {"ts": 0.0, "data": None})
    hit = _cache_get(cache, ttl)
    if hit is not None:
        return hit

    bootstrap = get_bootstrap_cached()
    fixtures = get_fixtures_cached()
    elements, teams, _ = transforms.tables_from_bootstrap(bootstrap)
    proj = projections.project_elements_next_gws(
        elements=elements,
        fixtures=fixtures,
        teams_short_map=teams.set_index("id")["short_name"].to_dict(),
        gw_start=int(gw_start),
        horizon_gws=int(horizon_gws),
        latest_n_matches=config.PROJ_DEFAULT_LATEST_N_MATCHES,
        finished_gw_max=finished_gw_max,
    )
    return _cache_set(cache, proj)


_team_ratings_cache = {"ts": 0.0, "data": None}


def get_team_ratings_cached(teams_short_map):
    """
    xG team ratings: current-season xG blended with the prior-season carryover
    seed, plus the manual knowledge discount. Cached on the fixtures TTL.
    """
    ttl = int(config.FIXTURES_TTL or 300)
    hit = _cache_get(_team_ratings_cache, ttl)
    if hit is not None:
        return hit
    match_df = fixture_difficulty.load_match_history()
    team_match_xg = fixture_difficulty.build_team_match_xg(match_df)
    ratings = fixture_difficulty.resolve_team_ratings(team_match_xg, teams_short_map=teams_short_map)
    ratings = fixture_difficulty.apply_knowledge_discount(ratings, teams_short_map=teams_short_map)
    if config.AVAIL_ENABLED:
        # The ticker and the projections must rate a team the same way: apply the
        # long-term absences (injured / suspended; doubts are a next-GW question
        # the projections handle per GW). Fail-soft.
        try:
            from src import availability
            bootstrap = get_bootstrap_cached()
            elements = pd.DataFrame(bootstrap.get("elements") or [])
            nxt = next((e for e in bootstrap.get("events", []) if e.get("is_next")), None)
            if nxt is not None and not elements.empty:
                shares = availability.team_shares(match_df, int(nxt["id"]))
                ratings = availability.apply_to_ratings(
                    ratings, availability.team_missing(shares, elements, first_gw=False))
        except Exception as exc:  # noqa: BLE001
            logger.warning("ticker availability adjustment skipped: %s", exc)
    return _cache_set(_team_ratings_cache, ratings)


def build_fixture_difficulty_payload(gw_start=None, horizon_gws=6):
    """Shared builder for /fixtures/difficulty and the league-strategy injection."""
    bootstrap = get_bootstrap_cached()
    fixtures = get_fixtures_cached()
    _, teams_df, _ = transforms.tables_from_bootstrap(bootstrap)
    teams_short = teams_df.set_index("id")["short_name"].to_dict()

    gw_start = safe_int(gw_start) or _default_optimize_event_id(bootstrap)
    horizon_gws = max(1, min(38, safe_int(horizon_gws) or 6))

    ratings = get_team_ratings_cached(teams_short)
    ticker = fixture_difficulty.build_fixture_ticker(
        ratings, fixtures, teams_short, gw_start, horizon_gws=horizon_gws
    )

    sources = {}
    for team_id, r in ratings.items():
        if team_id == "_league" or not isinstance(r, dict):
            continue
        src = r.get("source", "live")
        sources[src] = sources.get(src, 0) + 1

    knowledge = fixture_difficulty.load_knowledge_discount()
    ticker["meta"] = {
        "model": "xg_carryover_v1",
        "rating_sources": sources,
        "league_avg_xg": round_float(ratings.get("_league"), 3),
        "knowledge_as_of": (knowledge or {}).get("as_of"),
        "generated_at_utc": datetime.utcnow().isoformat() + "Z",
    }
    ticker["team_ratings"] = df_records(fixture_difficulty.team_ratings_table(ratings))
    return ticker


def build_next_event_summary(bootstrap=None, fixtures=None):
    bootstrap = bootstrap or get_bootstrap_cached()
    fixtures = fixtures if fixtures is not None else get_fixtures_cached()

    events = pd.DataFrame(bootstrap.get("events", []))
    if events.empty or "id" not in events.columns:
        return {
            "event_id": None,
            "current_event_id": None,
            "deadline_time_utc": None,
            "first_fixture_time_utc": None,
            "hours_to_deadline": None,
            "hours_to_first_fixture": None,
            "fixture_count": 0,
        }

    if "deadline_time" in events.columns:
        events["deadline_time"] = pd.to_datetime(events["deadline_time"], errors="coerce", utc=True)

    event_id = _event_id(bootstrap, "is_next")
    if not event_id:
        now = datetime.now(timezone.utc)
        unfinished = events[events.get("finished") != True].copy()
        if "deadline_time" in unfinished.columns:
            future = unfinished[unfinished["deadline_time"] >= now].sort_values("deadline_time")
            if not future.empty:
                event_id = safe_int(future.iloc[0]["id"])
        if not event_id and not unfinished.empty:
            event_id = safe_int(unfinished["id"].min())
        if not event_id:
            event_id = safe_int(events["id"].max()) or 1

    deadline_value = None
    ev_row = events[events["id"] == int(event_id)]
    if not ev_row.empty and "deadline_time" in ev_row.columns:
        deadline_value = ev_row.iloc[0]["deadline_time"]

    first_fixture = None
    fixture_count = 0
    if fixtures is not None and not fixtures.empty and "event" in fixtures.columns:
        fx = fixtures[fixtures["event"] == int(event_id)].copy()
        fixture_count = int(len(fx))
        if not fx.empty and "kickoff_time" in fx.columns:
            first_fixture = pd.to_datetime(fx["kickoff_time"], errors="coerce", utc=True).min()

    return {
        "event_id": int(event_id),
        # The GW currently in progress, straight from bootstrap's `is_current`.
        # Clients previously derived this as `event_id - 1`, which misreports a
        # finished GW as live in the window before the next one is flagged
        # `is_next`, and is wrong at season boundaries.
        "current_event_id": _event_id(bootstrap, "is_current"),
        "deadline_time_utc": to_iso_utc(deadline_value),
        "first_fixture_time_utc": to_iso_utc(first_fixture),
        "hours_to_deadline": hours_until_utc(deadline_value),
        "hours_to_first_fixture": hours_until_utc(first_fixture),
        "fixture_count": fixture_count,
    }


def build_entry_identity(entry_id):
    """
    Public identity of an FPL entry: who this team belongs to right now.

    FPL reissues entry IDs each season, so a stored id silently resolves to a
    different manager after the August rollover. `joined_time` is the strongest
    tell -- it changes when the id is handed to someone new -- with the manager
    name and `years_active` as corroboration.
    """
    eid = safe_int(entry_id)
    if not eid or eid <= 0:
        raise HTTPException(status_code=400, detail="A positive entry_id is required.")
    try:
        data = fpl_client.get_entry(eid) or {}
    except Exception as e:
        raise HTTPException(status_code=404, detail=f"Entry {eid} not found: {e}")

    first = (data.get("player_first_name") or "").strip()
    last = (data.get("player_last_name") or "").strip()
    return {
        "entry_id": eid,
        "manager_name": (f"{first} {last}").strip() or None,
        "team_name": data.get("name"),
        "joined_time": data.get("joined_time"),
        "started_event": safe_int(data.get("started_event")),
        "years_active": safe_int(data.get("years_active")),
        "region_name": data.get("player_region_name"),
        "overall_rank": safe_int(data.get("summary_overall_rank")),
        "overall_points": safe_int(data.get("summary_overall_points")),
        "current_event": safe_int(data.get("current_event")),
    }


def next_fixture_labels_by_team(fixtures, teams_short, event_id):
    """{team_id: "BOU (H)"} for one GW; DGW teams get comma-joined labels."""
    labels = {}
    if fixtures is None or getattr(fixtures, "empty", True) or "event" not in fixtures.columns:
        return labels
    fx = fixtures[pd.to_numeric(fixtures["event"], errors="coerce") == int(event_id)]
    for _, r in fx.iterrows():
        h, a = safe_int(r.get("team_h")), safe_int(r.get("team_a"))
        if not h or not a:
            continue
        labels.setdefault(h, []).append(f"{teams_short.get(a, '?')} (H)")
        labels.setdefault(a, []).append(f"{teams_short.get(h, '?')} (A)")
    return {t: ", ".join(v) for t, v in labels.items()}


def _team_by_player(elements):
    """{player_id: team_id} from the bootstrap elements (frame or list)."""
    out = {}
    for e in elements.to_dict("records") if hasattr(elements, "to_dict") else (elements or []):
        pid, tid = safe_int(e.get("id")), safe_int(e.get("team"))
        if pid and tid:
            out[pid] = tid
    return out


def annotate_verdict_moves(plan_horizon, proj, event_id, fixture_labels, team_by_player):
    """Give every sell/buy in the transfer verdict what a pitch card needs.

    `verdict_detail` moves -- ZN Pick's, the runner-ups and the roll
    alternative's -- carry only id/name/team/price, so a runner-up buy shown on
    the pitch had no fixture chip and an estimated xPts. Adds `next_fixtures`
    (pitch grammar `H-OPP(Dn)`, the column squad players use), `xpts` (the
    target GW's projection) and `next_fixture` ("OPP (H)", the copy label).
    Cosmetic: a blank GW or an unknown player just gets fewer fields.
    Mutates in place.
    """
    detail = (plan_horizon or {}).get("verdict_detail") if isinstance(plan_horizon, dict) else None
    if not isinstance(detail, dict):
        return
    by_id = {}
    if isinstance(proj, pd.DataFrame) and not proj.empty and "id" in proj.columns:
        fx_col, xp_col = f"fixtures_gw{int(event_id)}", f"xpts_gw{int(event_id)}"
        for r in proj.to_dict("records"):
            pid = safe_int(r.get("id"))
            if pid:
                by_id[pid] = (r.get(fx_col), r.get(xp_col))

    def _side(side):
        if not isinstance(side, dict):
            return
        pid = safe_int(side.get("id"))
        if not pid:
            return
        fx, xp = by_id.get(pid, (None, None))
        if isinstance(fx, str) and fx.strip():
            side["next_fixtures"] = fx.strip()
        if xp is not None and pd.notna(xp):
            side["xpts"] = round(float(xp), 2)
        label = fixture_labels.get(team_by_player.get(pid))
        if label:
            side["next_fixture"] = label

    alt = detail.get("roll_alternative")
    groups = [detail.get("moves"), detail.get("runner_ups"),
              alt.get("moves") if isinstance(alt, dict) else None]
    for moves in groups:
        for m in moves or []:
            if isinstance(m, dict):
                _side(m.get("sell"))
                _side(m.get("buy"))


def annotate_moves_next_fixture(preview, elements, fixtures, teams_short, event_id):
    """Attach next_fixture to each transfer move's sell/buy and to hot targets.

    Cosmetic enrichment: players whose team has no fixture that GW (blank)
    simply get no label. Mutates `preview` in place.
    """
    if not isinstance(preview, dict):
        return
    by_team = next_fixture_labels_by_team(fixtures, teams_short, event_id)
    if not by_team:
        return
    team_by_player = _team_by_player(elements)
    def _label(side):
        pid = safe_int(side.get("id")) if isinstance(side, dict) else None
        fixture = by_team.get(team_by_player.get(pid)) if pid else None
        if fixture:
            side["next_fixture"] = fixture
    for move in preview.get("moves") or []:
        if isinstance(move, dict):
            _label(move.get("sell") or {})
            _label(move.get("buy") or {})
    for players in (preview.get("hot_by_position") or {}).values():
        for p in players or []:
            if isinstance(p, dict):
                _label(p)


def _event_id(bootstrap, flag):
    for ev in bootstrap.get("events", []):
        if ev.get(flag):
            try:
                return int(ev.get("id"))
            except Exception:
                return None
    return None


def _default_picks_event_id(bootstrap):
    return _event_id(bootstrap, "is_current") or _event_id(bootstrap, "is_next") or 1


def _default_optimize_event_id(bootstrap):
    return _event_id(bootstrap, "is_next") or _event_id(bootstrap, "is_current") or 1


def _is_pre_first_deadline(bootstrap):
    """
    True before the very first deadline of the season — no gameweek is current yet
    but a next one exists. In this window FPL grants unlimited free transfers and
    allows no point hits, so the FT/-4 transfer framing doesn't apply.
    """
    return (
        _event_id(bootstrap, "is_current") is None
        and _event_id(bootstrap, "is_next") is not None
    )


def _max_event_id(bootstrap):
    try:
        ev_ids = [int(ev.get("id")) for ev in bootstrap.get("events", []) if ev.get("id") is not None]
        return max(ev_ids) if ev_ids else 38
    except Exception:
        return 38


def load_fpl_context(entry_id, squad_event_id, with_fixtures=True):
    notes = []

    entry_id = safe_int(entry_id or os.environ.get("FPL_ENTRY_ID"))
    if not entry_id:
        raise HTTPException(status_code=400, detail="Missing/invalid entry_id.")

    bootstrap = get_bootstrap_cached()
    max_event_id = _max_event_id(bootstrap)

    explicit_squad_event = squad_event_id is not None and str(squad_event_id).strip() != ""
    requested_squad_event_id = safe_int(squad_event_id) if explicit_squad_event else None
    if explicit_squad_event and not requested_squad_event_id:
        notes.append("Invalid squad_event_id; using defaults.")

    current_event_id = _event_id(bootstrap, "is_current")
    next_event_id = _event_id(bootstrap, "is_next")
    default_squad_event_id = _default_picks_event_id(bootstrap)

    candidates = []
    for cand in [
        requested_squad_event_id,
        default_squad_event_id,
        current_event_id,
        (int(current_event_id) - 1) if current_event_id and int(current_event_id) > 1 else None,
        next_event_id,
    ]:
        if cand is None:
            continue
        cand = safe_int(cand)
        if not cand:
            continue
        if int(cand) < 1:
            cand = 1
        if int(cand) > int(max_event_id):
            cand = int(max_event_id)
        if cand not in candidates:
            candidates.append(int(cand))

    fixtures = get_fixtures_cached() if with_fixtures else None
    elements, teams, _ = transforms.tables_from_bootstrap(bootstrap)
    teams_short = teams.set_index("id")["short_name"].to_dict()
    teams_code = teams.set_index("id")["code"].to_dict() if "code" in teams.columns else {}

    myteam = None
    used_event_id = None
    last_err = None
    my_team_ft = None
    for cand in candidates:
        try:
            myteam = fpl_client.get_entry_picks(entry_id, int(cand))
            used_event_id = int(cand)
            break
        except Exception as e:
            last_err = e
            continue

    # Fallback for pre-first-deadline / pre-season: the public /event/{gw}/picks/
    # endpoint 404s for every GW until picks lock, but the squad is readable via the
    # authenticated /api/my-team/{entry}/ endpoint. If the manager configured browser
    # auth (FPL_COOKIE, optionally FPL_BEARER), fetch the live squad directly.
    cookie_error = None
    if not myteam or not used_event_id:
        cookie = os.environ.get("FPL_COOKIE")
        bearer = os.environ.get("FPL_BEARER")
        if cookie or bearer:
            try:
                raw_my_team = fpl_client.get_entry_my_team(
                    entry_id, cookie_header=cookie, bearer=bearer
                )
                planning_ev = next_event_id or current_event_id or 1
                myteam = fpl_client.normalize_my_team(raw_my_team, int(planning_ev))
                used_event_id = int(planning_ev)
                my_team_ft = myteam.get("_free_transfers")
                notes.append(
                    "Squad loaded from your authenticated FPL account "
                    "(live pre-deadline team)."
                )
            except Exception as e:
                cookie_error = e
                last_err = e
                logger.warning("Authenticated my-team fetch failed: %s", e)

    # Final fallback: a manually-imported squad (no auth). Lets a manager see and
    # work their pre-season XV before any GW locks, without cookies.
    if not myteam or not used_event_id:
        manual = manual_squad.load_manual_squad(entry_id)
        if manual:
            try:
                planning_ev = next_event_id or current_event_id or 1
                myteam = manual_squad.build_manual_myteam(
                    elements,
                    manual.get("player_ids") or [],
                    captain_id=manual.get("captain_id"),
                    vice_id=manual.get("vice_id"),
                    planning_event_id=int(planning_ev),
                )
                used_event_id = int(planning_ev)
                notes.append("Squad loaded from your manual pre-season import.")
            except Exception as e:
                last_err = e

    if not myteam or not used_event_id:
        # A cookie/bearer was configured but the authenticated fetch failed — surface
        # the real reason (401/403/bot-block/non-JSON) instead of the generic
        # "not available yet" message, which would hide the actual problem.
        if cookie_error is not None:
            raise HTTPException(
                status_code=502,
                detail=f"Authenticated FPL fetch failed: {cookie_error}",
            )

        # Pre-season / pre-first-deadline: FPL publishes no public entry picks until
        # a gameweek locks, so /event/{gw}/picks/ 404s for every GW (and prior-season
        # history is wiped at rollover). Surface a clear message instead of a raw
        # upstream 404 wrapped in a 502.
        current_ev = _event_id(bootstrap, "is_current")
        next_ev = next((e for e in bootstrap.get("events", []) if e.get("is_next")), None)
        if not current_ev and next_ev is not None:
            gw = safe_int(next_ev.get("id")) or 1
            deadline = str(next_ev.get("deadline_time") or "")[:10]
            raise HTTPException(
                status_code=409,
                detail=(
                    f"Your team isn't available yet — FPL publishes squads only after a "
                    f"gameweek locks. It loads automatically after the GW{gw} deadline"
                    f"{f' ({deadline})' if deadline else ''}. Until then, use ZN Pick to predict."
                ),
            )
        raise HTTPException(status_code=502, detail=f"Failed to fetch entry picks. Last error: {last_err}")

    # Free hit picks are temporary — the real permanent squad is from the GW before.
    # Step back one GW unless the caller asked for the free hit GW itself: a request
    # for a later GW (the frontend always sends one when planning) fell back here
    # because that GW's picks aren't published yet.
    planning_past_fh = not explicit_squad_event or (
        requested_squad_event_id is not None and int(requested_squad_event_id) > int(used_event_id)
    )
    free_hit_reverted_from = None
    if planning_past_fh and myteam.get("active_chip") == "freehit" and used_event_id > 1:
        try:
            prev_team = fpl_client.get_entry_picks(entry_id, used_event_id - 1)
            notes.append(f"Free hit active in GW{used_event_id}; using permanent squad from GW{used_event_id - 1}.")
            myteam = prev_team
            free_hit_reverted_from = int(used_event_id)
            used_event_id = used_event_id - 1
        except Exception:
            notes.append(f"Free hit active in GW{used_event_id}; could not fetch GW{used_event_id - 1}, using free hit squad.")

    if explicit_squad_event and requested_squad_event_id and int(used_event_id) != int(requested_squad_event_id):
        notes.append(f"squad_event_id {int(requested_squad_event_id)} not available; used {int(used_event_id)}.")

    # Derive ITB and free transfers from real FPL state.
    eh = myteam.get("entry_history") or {}
    bank_tenths = eh.get("bank")
    derived_itb_m = float(bank_tenths) / 10.0 if isinstance(bank_tenths, (int, float)) else None

    # Free transfers for the NEXT planning GW: the season walk over entry
    # history (banking up to FT_MAX, chips maintain the count). History
    # unavailable (pre-season wipe, 403) → ft_tracker's single-GW fallback.
    try:
        history = fpl_client.get_entry_history(entry_id)
    except Exception:
        history = None
    derived_free_transfers = ft_tracker.resolve_free_transfers(
        history,
        next_event_id=_event_id(bootstrap, "is_next") or (int(used_event_id) + 1),
        event_transfers=eh.get("event_transfers"),
        squad_event_id=used_event_id,
        active_chip=myteam.get("active_chip"),
    )

    # Authenticated my-team reports the real count directly; it wins, clamped to [1, FT_MAX].
    clamped = ft_tracker.clamp_ft(my_team_ft)
    if clamped is not None:
        derived_free_transfers = clamped

    squad_df = transforms.picks_to_df(myteam, elements)
    if squad_df is None or squad_df.empty:
        raise HTTPException(status_code=404, detail="No picks returned for that entry/event.")

    return {
        "entry_id": int(entry_id),
        "squad_event_id": int(used_event_id),
        "free_hit_reverted_from": free_hit_reverted_from,
        "max_event_id": int(max_event_id),
        "bootstrap": bootstrap,
        "fixtures": fixtures,
        "elements": elements,
        "teams": teams,
        "teams_short": teams_short,
        "teams_code": teams_code,
        "myteam": myteam,
        "squad_df": squad_df,
        "notes": notes,
        "derived_itb_m": derived_itb_m,
        "derived_free_transfers": derived_free_transfers,
        "entry_history": eh,
    }


def build_squad(payload):
    ctx = load_fpl_context(payload.get("entry_id"), payload.get("event_id"), with_fixtures=False)

    elements = ctx["elements"]
    teams_code = ctx["teams_code"]
    myteam = ctx["myteam"]

    picks = pd.DataFrame(myteam.get("picks", []))
    if picks.empty:
        raise HTTPException(status_code=404, detail="No picks in response.")

    picks = picks.rename(columns={"element": "player_id"})
    for c in ["player_id", "position", "multiplier"]:
        if c in picks.columns:
            picks[c] = pd.to_numeric(picks[c], errors="coerce")

    el_cols = [c for c in ["id", "web_name", "team", "team_short", "team_name", "pos", "code", "photo"] if c in elements.columns]
    el_small = elements[el_cols].rename(columns={"id": "player_id"})
    picks = picks.merge(el_small, on="player_id", how="left")

    if "position" in picks.columns:
        picks["bench_order"] = picks["position"].apply(lambda p: int(p) - 11 if pd.notna(p) and int(p) > 11 else None)
        picks = picks.sort_values("position")

    records = attach_media(df_records(picks), teams_code)

    # Live/actual scores for the GW being rendered. Sourced from
    # /api/event/{gw}/live/ rather than bootstrap's `event_points`, which always
    # reports the *current* GW and would show GW-N scores on a GW-1 squad.
    # `event_points` is the raw player score: the captain multiplier lives in
    # `multiplier` on the pick, so the client applies it and the number under a
    # player still matches the official app.
    live_stats = get_event_live_cached(ctx["squad_event_id"])
    for r in records:
        st = live_stats.get(safe_int(r.get("player_id"))) or {}
        r["event_points"] = safe_int(st.get("total_points"))
        r["live_minutes"] = safe_int(st.get("minutes"))
        r["live_bonus"] = safe_int(st.get("bonus"))
        r["live_bps"] = safe_int(st.get("bps"))

    # Projected points for the gameweek the manager asked for. Without this the
    # squad view has nothing to show for a gameweek that hasn't happened -- the
    # picks endpoint substitutes the latest squad, its actual points belong to an
    # earlier gameweek, and every shirt renders a dash.
    #
    # Projected for the REQUESTED event, not the substituted one: asking about
    # GW3 and being shown GW2's projection would be the same lie in a new place.
    requested_ev = safe_int(payload.get("event_id")) or ctx["squad_event_id"]
    projection_event_id = int(min(38, max(1, int(requested_ev))))
    try:
        proj = get_projections_cached(projection_event_id, 1, ctx.get("finished_gw_max"))
        xpts_col = f"xpts_gw{projection_event_id}"
        if proj is not None and not proj.empty and xpts_col in proj.columns:
            xpts_by_id = dict(zip(
                pd.to_numeric(proj["id"], errors="coerce"),
                pd.to_numeric(proj[xpts_col], errors="coerce"),
            ))
            for r in records:
                value = xpts_by_id.get(safe_int(r.get("player_id")))
                r["xpts"] = round(float(value), 2) if value is not None and pd.notna(value) else None
            if projection_event_id != ctx["squad_event_id"]:
                # The squad is a substitution; say which GW the numbers describe.
                ctx.setdefault("notes", []).append(
                    f"Projected points shown for GW{projection_event_id}."
                )
    except Exception as e:
        # Projections are additive; a squad must still render without them.
        logger.warning("Squad projections unavailable for GW %s: %s", projection_event_id, e)

    starting = []
    bench = []
    for r in records:
        pos = safe_int(r.get("position"))
        if pos is not None and pos > 11:
            bench.append(r)
        else:
            starting.append(r)
    bench.sort(key=lambda r: safe_int(r.get("bench_order")) or 99)

    captain_id = None
    vice_id = None
    for r in records:
        if r.get("is_captain") is True:
            captain_id = safe_int(r.get("player_id"))
        if r.get("is_vice_captain") is True:
            vice_id = safe_int(r.get("player_id"))

    # Identity of the entry these picks belong to. Without it the client cannot
    # tell that a stored entry_id has rolled over to a different manager -- the
    # fetch succeeds and a stranger's squad renders cleanly.
    try:
        entry_identity = build_entry_identity(ctx["entry_id"])
    except Exception as e:
        logger.warning("Entry identity lookup failed for %s: %s", ctx["entry_id"], e)
        entry_identity = None

    return {
        "entry_id": ctx["entry_id"],
        "event_id": ctx["squad_event_id"],
        # The GW whose Free Hit was undone to give this squad: the squad is the
        # current one as of that GW, though its picks are from the GW before.
        "free_hit_reverted_from": ctx.get("free_hit_reverted_from"),
        "entry": entry_identity,
        "notes": ctx.get("notes") or [],
        "captain_player_id": captain_id,
        "vice_player_id": vice_id,
        "starting_xi": starting,
        "bench": bench,
        "entry_history": myteam.get("entry_history"),
        "active_chip": myteam.get("active_chip"),
    }


def optimize_squad(payload, owner=None):
    """
    "Improve my team" optimizer for the pre-deadline window (unlimited free
    transfers, no hits). Repeatedly applies the best beneficial free swaps until
    no swap clears `min_gain`, then reports the NET in/out diff and the change in
    projected starting-XI points. Optionally persists the result as the squad.

    Anchored to the current squad — it only swaps players that raise projected
    points; it does not rebuild from scratch.
    """
    entry_id = payload.get("entry_id") or os.environ.get("FPL_ENTRY_ID")
    horizon_gws = max(1, int(safe_int(payload.get("horizon_gws")) or 3))
    min_gain = float(payload.get("min_gain") if payload.get("min_gain") is not None else 1.0)
    max_rounds = max(1, int(safe_int(payload.get("max_rounds")) or 10))
    # Cap on total changes ("improve my team" vs full rebuild). None = unlimited.
    max_swaps = safe_int(payload.get("max_swaps"))
    apply_result = parse_bool(payload.get("apply"), default=False)

    ctx = load_fpl_context(entry_id, payload.get("squad_event_id"), with_fixtures=True)
    entry_id = ctx["entry_id"]
    bootstrap = ctx["bootstrap"]
    elements = ctx["elements"]
    teams_short = ctx["teams_short"]
    fixtures = ctx["fixtures"]
    squad_df = ctx["squad_df"]
    itb_m = ctx.get("derived_itb_m") or 0.0

    optimize_event_id = _default_optimize_event_id(bootstrap)
    latest_n = config.PROJ_DEFAULT_LATEST_N_MATCHES
    finished_events = [safe_int(e.get("id")) for e in bootstrap.get("events", []) if e.get("finished")]
    finished_gw_max = max([e for e in finished_events if e], default=None)
    proj_all = projections.project_elements_next_gws(
        elements=elements, fixtures=fixtures, teams_short_map=teams_short,
        gw_start=int(optimize_event_id), horizon_gws=horizon_gws, latest_n_matches=latest_n,
        finished_gw_max=finished_gw_max,
    )
    proj_all, _pk_notes = player_knowledge.apply(
        proj_all,
        list(range(int(optimize_event_id), int(optimize_event_id) + int(horizon_gws))),
        request_pk=payload.get("player_knowledge"),
    )
    proj_by_id = {}
    if proj_all is not None and not proj_all.empty:
        for r in proj_all.itertuples():
            proj_by_id[int(getattr(r, "id"))] = {
                "xpts_horizon": float(getattr(r, "xpts_horizon", 0.0) or 0.0),
            }

    def xi_points(sq):
        # Measure on the SAME horizon basis the swaps optimize for (xpts_horizon),
        # else the before/after metric is non-monotonic vs the number of swaps.
        try:
            res = optimizer.optimize_lineup(sq, proj_all, score_col="xpts_horizon")
            return round(float(res.get("projected_points_with_captain") or 0.0), 1)
        except Exception:
            return None

    orig_ids = [int(x) for x in pd.to_numeric(squad_df["player_id"], errors="coerce").dropna().astype(int).tolist()]
    xpts_before = xi_points(squad_df)

    cur_squad = squad_df.copy()
    cur_itb = float(itb_m)
    rounds = 0
    applied_moves = 0
    engine_cap = int(config.TRANSFER_MAX_MOVES)
    for _ in range(max_rounds):
        # Per round, request at most the remaining allowance (budget-feasible set).
        remaining = engine_cap if max_swaps is None else max(0, int(max_swaps) - applied_moves)
        if remaining <= 0:
            break
        preview = recommender.suggest_transfers(
            squad_df=cur_squad, elements_all=proj_all, itb_m=cur_itb,
            free_transfers=min(engine_cap, remaining), hit_cap=0,
            score_col="xpts_horizon", horizon_gws=horizon_gws,
        )
        moves = [m for m in (preview.get("moves") or []) if float(m.get("score_gain") or 0.0) >= min_gain]
        if not moves:
            break
        new_squad, stats = apply_transfer_moves_to_squad(cur_squad, moves, elements)
        if stats.get("applied", 0) == 0:
            break
        cur_squad = new_squad
        cur_itb = float(preview.get("remaining_itb", cur_itb))
        applied_moves += int(stats.get("applied", 0))
        rounds += 1

    final_ids = [int(x) for x in pd.to_numeric(cur_squad["player_id"], errors="coerce").dropna().astype(int).tolist()]
    xpts_after = xi_points(cur_squad)

    # Net diff, paired by position for a clean out->in list.
    el_idx = elements.set_index("id")
    def _meta(pid):
        if pid in el_idx.index:
            row = el_idx.loc[pid]
            return {
                "id": pid,
                "name": str(row.get("web_name")),
                "pos": str(row.get("pos")),
                "team": str(row.get("team_short")),
                "price": round(float(row.get("now_cost", 0)) / 10.0, 1),
                "xpts_horizon": round(proj_by_id.get(pid, {}).get("xpts_horizon", 0.0), 2),
            }
        return {"id": pid}

    # Net diff, paired within a position by xP rank for a readable out->in list.
    # NOTE: no per-swap "gain" — the moves are a budget-coupled SET (a cheap
    # downgrade can fund a premium elsewhere), so only the squad-level total is
    # meaningful. Attributing gain to individual pairs would misrepresent it.
    removed = [p for p in orig_ids if p not in set(final_ids)]
    added = [p for p in final_ids if p not in set(orig_ids)]
    swaps = []
    for pos in ("GKP", "DEF", "MID", "FWD"):
        outs = sorted((_meta(p) for p in removed if _meta(p).get("pos") == pos),
                      key=lambda m: m.get("xpts_horizon", 0.0), reverse=True)
        ins = sorted((_meta(p) for p in added if _meta(p).get("pos") == pos),
                     key=lambda m: m.get("xpts_horizon", 0.0), reverse=True)
        for o, i in zip(outs, ins):
            swaps.append({"position": pos, "out": o, "in": i})

    applied = False
    cap = vice = None
    if final_ids:
        ranked = sorted(final_ids, key=lambda p: proj_by_id.get(p, {}).get("xpts_horizon", 0.0), reverse=True)
        cap = ranked[0] if ranked else None
        vice = ranked[1] if len(ranked) > 1 else None
    if apply_result and len(set(final_ids)) == 15:
        manual_squad.save_manual_squad(entry_id, final_ids, captain_id=cap, vice_id=vice, owner=owner)
        applied = True

    return {
        "entry_id": int(entry_id),
        "horizon_gws": horizon_gws,
        "min_gain": min_gain,
        "max_swaps": int(max_swaps) if max_swaps is not None else None,
        "rounds": int(rounds),
        "num_swaps": len(swaps),
        "swaps": swaps,
        "xpts_before": xpts_before,
        "xpts_after": xpts_after,
        "total_gain": round((xpts_after - xpts_before), 1) if (xpts_before is not None and xpts_after is not None) else None,
        "remaining_itb": round(cur_itb, 1),
        "optimized_player_ids": final_ids,
        "suggested_captain_id": cap,
        "suggested_vice_id": vice,
        "applied": applied,
    }


def parse_id_list(payload, key):
    """Shared with the wildcard router: list of <= 15 ints or a 422."""
    from api.wildcard_router import parse_id_list as _parse
    return _parse(payload, key)


def resolve_wildcard_preset(payload):
    """(name, preset) for a wildcard request; (None, None) when the chip is not
    the wildcard. Unknown names are a 422 — the three presets are the contract."""
    if normalize_chip_strategy((payload or {}).get("chip_strategy")) != "wildcard":
        return None, None
    name = str((payload or {}).get("wildcard_preset") or "balanced").lower()
    preset = (config.CHIP_WILDCARD_PRESETS or {}).get(name)
    if preset is None:
        raise HTTPException(status_code=422, detail=f"Unknown wildcard_preset `{name}`; use one of {list(config.CHIP_WILDCARD_PRESET_ORDER)}.")
    return name, preset


def build_recommendations(payload):
    total_start = time.perf_counter()
    timings = {}

    entry_id = payload.get("entry_id") or os.environ.get("FPL_ENTRY_ID")
    optimize_event_id_raw = payload.get("event_id")
    squad_event_id_raw = payload.get("squad_event_id")
    horizon_gws_raw = payload.get("horizon_gws", 3)
    chip_horizon_gws_raw = payload.get("chip_horizon_gws")
    chip_play_event_id_raw = payload.get("chip_play_event_id")
    chip_strategy_raw = payload.get("chip_strategy")
    chip_strategy = normalize_chip_strategy(chip_strategy_raw)
    chip_differential = parse_bool(payload.get("differential"), default=False)
    wildcard_preset_name, wildcard_preset = resolve_wildcard_preset(payload)
    wildcard_pinned_ids = parse_id_list(payload, "pinned_ids") if wildcard_preset else []
    wildcard_excluded_ids = parse_id_list(payload, "excluded_ids") if wildcard_preset else []
    prioritize_injured = parse_bool(payload.get("prioritize_injured"), default=True)
    latest_n_matches_raw = payload.get("latest_n_matches", config.PROJ_DEFAULT_LATEST_N_MATCHES)
    apply_transfer_count_raw = payload.get("apply_transfer_count")

    include_transfers = parse_bool(payload.get("include_transfers"), default=False)
    itb_m_explicit = payload.get("itb_m") is not None
    free_transfers_explicit = payload.get("free_transfers") is not None
    itb_m = payload.get("itb_m") if itb_m_explicit else 0.5
    free_transfers = payload.get("free_transfers") if free_transfers_explicit else 1
    hit_cap = payload.get("hit_cap", 0)
    panel_limit = safe_int(payload.get("panel_limit"))
    if panel_limit is None:
        panel_limit = 5

    ts = time.perf_counter()
    ctx = load_fpl_context(entry_id, squad_event_id_raw, with_fixtures=True)
    timings["load_context_ms"] = elapsed_ms(ts)
    notes = list(ctx.get("notes") or [])
    if chip_strategy == "none" and chip_strategy_raw not in (None, "", "none", "None"):
        notes.append("Unknown chip_strategy; fallback to none.")

    entry_id = ctx["entry_id"]
    squad_event_id = ctx["squad_event_id"]
    max_event_id = ctx["max_event_id"]
    next_event_id = _event_id(ctx["bootstrap"], "is_next")

    # Use real FPL state if the user didn't override
    if not itb_m_explicit and ctx.get("derived_itb_m") is not None:
        itb_m = ctx["derived_itb_m"]
        notes.append(f"Using bank from FPL: £{itb_m:.1f}m.")
    # Before the first deadline of the season you have unlimited free transfers and
    # cannot take hits — so the FT/-4 framing doesn't apply. Reframe the transfer
    # preview as "best free upgrades to your squad" (capped at the engine's max moves).
    pre_first_deadline = _is_pre_first_deadline(ctx["bootstrap"])
    if pre_first_deadline and not free_transfers_explicit:
        free_transfers = config.TRANSFER_MAX_MOVES
        hit_cap = 0
        notes.append(
            "Pre-season: unlimited free transfers until the GW1 deadline — "
            "showing the best free upgrades to your squad (no point hits)."
        )
    elif not free_transfers_explicit and ctx.get("derived_free_transfers") is not None:
        free_transfers = ctx["derived_free_transfers"]
        notes.append(f"Using free transfers from FPL: {free_transfers}.")

    explicit_optimize_event = optimize_event_id_raw is not None and str(optimize_event_id_raw).strip() != ""
    optimize_event_id = safe_int(optimize_event_id_raw)
    if explicit_optimize_event and not optimize_event_id:
        notes.append("Invalid event_id; using default optimize GW.")
        optimize_event_id = None
    if optimize_event_id is None:
        optimize_event_id = _default_optimize_event_id(ctx["bootstrap"])
        if not optimize_event_id:
            optimize_event_id = int(squad_event_id)

    if int(optimize_event_id) < 1:
        notes.append("event_id < 1; clamped to 1.")
        optimize_event_id = 1
    if int(optimize_event_id) > int(max_event_id):
        notes.append(f"event_id > {int(max_event_id)}; clamped to {int(max_event_id)}.")
        optimize_event_id = int(max_event_id)

    # Guard: if the deadline for the requested GW has passed, bump to next GW
    # so projections aren't computed on a partly-played gameweek.
    requested_event_row = next(
        (ev for ev in ctx["bootstrap"].get("events", []) if int(ev.get("id") or 0) == int(optimize_event_id)),
        None,
    )
    if requested_event_row is not None:
        deadline = pd.to_datetime(requested_event_row.get("deadline_time"), errors="coerce", utc=True)
        if pd.notna(deadline) and deadline < datetime.now(timezone.utc):
            new_event_id = int(optimize_event_id) + 1
            if new_event_id <= int(max_event_id):
                notes.append(
                    f"Deadline for GW{int(optimize_event_id)} has passed; "
                    f"recommending for GW{new_event_id} instead."
                )
                optimize_event_id = new_event_id

    display_horizon_gws = safe_int(horizon_gws_raw)
    if display_horizon_gws is None:
        notes.append("Invalid horizon_gws; using 3.")
        display_horizon_gws = 3
    display_horizon_gws = max(1, min(8, int(display_horizon_gws)))
    display_remaining = max(1, int(max_event_id) - int(optimize_event_id) + 1)
    if int(display_horizon_gws) > int(display_remaining):
        notes.append(f"horizon_gws trimmed to {int(display_remaining)} (season end).")
        display_horizon_gws = int(display_remaining)

    wildcard_play_event_id = None
    if chip_strategy == "wildcard":
        wildcard_play_event_id = safe_int(chip_play_event_id_raw)
        if chip_play_event_id_raw is not None and str(chip_play_event_id_raw).strip() != "" and wildcard_play_event_id is None:
            notes.append("Invalid chip_play_event_id; using next playable GW.")
        if wildcard_play_event_id is None:
            wildcard_play_event_id = int(next_event_id or optimize_event_id)
        wildcard_play_event_id = max(1, min(int(max_event_id), int(wildcard_play_event_id)))
        if next_event_id:
            wildcard_play_event_id = max(int(next_event_id), int(wildcard_play_event_id))
        if int(optimize_event_id) > int(wildcard_play_event_id):
            notes.append(
                f"Wildcard squad is anchored at GW{int(wildcard_play_event_id)} and propagated forward to GW{int(optimize_event_id)}."
            )

    if chip_strategy == "wildcard":
        chip_build_horizon_gws = safe_int(chip_horizon_gws_raw)
        if chip_build_horizon_gws is None:
            chip_build_horizon_gws = int(config.CHIP_WILDCARD_DEFAULT_HORIZON_GWS or 5)
            if chip_horizon_gws_raw is None or str(chip_horizon_gws_raw).strip() == "":
                notes.append(f"wildcard build horizon defaulted to {int(chip_build_horizon_gws)} GWs.")
            else:
                notes.append(f"Invalid chip_horizon_gws; using {int(chip_build_horizon_gws)}.")
    elif chip_strategy == "free_hit":
        chip_build_horizon_gws = 1
    else:
        chip_build_horizon_gws = int(display_horizon_gws)

    chip_build_horizon_gws = max(1, min(8, int(chip_build_horizon_gws)))
    chip_build_start_event_id = int(wildcard_play_event_id or optimize_event_id)
    chip_build_remaining = max(1, int(max_event_id) - int(chip_build_start_event_id) + 1)
    if int(chip_build_horizon_gws) > int(chip_build_remaining):
        notes.append(f"chip_horizon_gws trimmed to {int(chip_build_remaining)} (season end).")
        chip_build_horizon_gws = int(chip_build_remaining)

    wildcard_is_active = chip_strategy == "wildcard" and int(optimize_event_id) >= int(wildcard_play_event_id or optimize_event_id)
    chip_is_active = chip_strategy == "free_hit" or wildcard_is_active

    latest_n_matches = safe_int(latest_n_matches_raw)
    if latest_n_matches is None:
        notes.append(f"Invalid latest_n_matches; using {int(config.PROJ_DEFAULT_LATEST_N_MATCHES)}.")
        latest_n_matches = int(config.PROJ_DEFAULT_LATEST_N_MATCHES)
    latest_n_matches = max(
        int(config.PROJ_LATEST_N_MIN),
        min(int(config.PROJ_LATEST_N_MAX), int(latest_n_matches)),
    )

    fixtures = ctx["fixtures"]
    elements = ctx["elements"]
    teams_short = ctx["teams_short"]
    teams_code = ctx["teams_code"]
    squad_df = ctx["squad_df"]
    history_context = projections.latest_player_gw_history_info()
    if history_context.get("source") == "csv" and history_context.get("max_gw") is not None:
        notes.append(
            f"Player history source: CSV ({history_context.get('season') or 'season'}), latest GW on file {int(history_context.get('max_gw'))}."
        )
    else:
        notes.append("Player history source: fallback live FPL fields (no player_gw_history CSV available).")

    projection_start_event_id = int(optimize_event_id)
    if wildcard_is_active:
        projection_start_event_id = min(int(optimize_event_id), int(wildcard_play_event_id))
    projection_end_event_id = int(optimize_event_id) + int(display_horizon_gws) - 1
    # The transfer planner never runs blind: it needs at least
    # TRANSFER_PLAN_MIN_HORIZON_GWS of projections even when the display
    # horizon is 1, or roll-vs-move has no next week to compare against.
    plan_horizon_gws = max(
        int(display_horizon_gws),
        max(1, int(config.TRANSFER_PLAN_MIN_HORIZON_GWS)),
    )
    projection_end_event_id = max(
        int(projection_end_event_id), int(optimize_event_id) + plan_horizon_gws - 1
    )
    if wildcard_is_active:
        projection_end_event_id = max(
            int(projection_end_event_id),
            int(wildcard_play_event_id) + int(chip_build_horizon_gws) - 1,
        )
    projection_horizon_gws = max(1, int(projection_end_event_id) - int(projection_start_event_id) + 1)

    ts = time.perf_counter()
    try:
        finished_events = [safe_int(e.get("id")) for e in ctx["bootstrap"].get("events", []) if e.get("finished")]
        finished_gw_max = max([e for e in finished_events if e], default=None)
        proj_all = projections.project_elements_next_gws(
            elements=elements,
            fixtures=fixtures,
            teams_short_map=teams_short,
            gw_start=projection_start_event_id,
            horizon_gws=projection_horizon_gws,
            latest_n_matches=latest_n_matches,
            finished_gw_max=finished_gw_max,
        )
        # Injury/minutes knowledge, same rail the squad picker uses. Without it
        # a player flagged "out until GW9" still carried full xPts here.
        proj_all, pk_notes = player_knowledge.apply(
            proj_all,
            list(range(int(projection_start_event_id),
                       int(projection_start_event_id) + int(projection_horizon_gws))),
            request_pk=payload.get("player_knowledge"),
        )
        notes.extend(pk_notes)
        if wildcard_is_active:
            # Score on a copy: the European haircut must not change the xPts
            # the client sees; only the wildcard_* columns come back.
            from api import wildcard as _wildcard
            _wc_gws = list(range(int(wildcard_play_event_id), int(wildcard_play_event_id) + int(chip_build_horizon_gws)))
            _scoring = _wildcard.european_haircut(proj_all, _wc_gws, ctx["bootstrap"])
            _scoring = projections.attach_wildcard_signals(_scoring, gw_start=wildcard_play_event_id)
            _scoring = projections.add_wildcard_scores(
                projections_df=_scoring,
                gw_start=wildcard_play_event_id,
                horizon_gws=chip_build_horizon_gws,
                preset=wildcard_preset,
            )
            _wc_cols = ["id"] + [c for c in _scoring.columns if c.startswith("wildcard_")]
            proj_all = proj_all.drop(columns=[c for c in proj_all.columns if c.startswith("wildcard_")], errors="ignore")
            proj_all = proj_all.merge(_scoring[_wc_cols], on="id", how="left")
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Projection failed: {e}")
    timings["projections_ms"] = elapsed_ms(ts)

    recent_history_max_gw = None
    if proj_all is not None and not proj_all.empty and "recent_history_max_gw" in proj_all.columns:
        hist_vals = pd.to_numeric(proj_all["recent_history_max_gw"], errors="coerce").dropna()
        if not hist_vals.empty:
            recent_history_max_gw = int(hist_vals.max())
    if recent_history_max_gw is not None:
        recent_window = int(config.PROJ_PLAYER_RECENT_GW_WINDOW or 5)
        notes.append(
            f"Player baseline blends the last {int(recent_window)} gameweeks on file (latest player-history GW available: {int(recent_history_max_gw)})."
        )

    score_col = f"xpts_gw{int(optimize_event_id)}"
    lineup_squad_df = squad_df
    chip_info = {
        "selected": chip_strategy,
        "is_active": chip_is_active,
        "objective_score_col": None,
        "objective_horizon_gws": int(chip_build_horizon_gws),
        "play_event_id": int(wildcard_play_event_id) if wildcard_play_event_id is not None else None,
        "propagates_to_future_gws": bool(chip_strategy == "wildcard"),
        "budget_m": None,
        "budget_breakdown": None,
        "squad_cost_m": None,
        "remaining_budget_m": None,
        "objective_score_total": None,
        "objective_components": chip_objective_components(chip_strategy),
        "explanation": None,
        "profile": None,
        "reason": "No chip strategy applied.",
    }

    if chip_is_active:
        chip_objective_col = "wildcard_score" if chip_strategy == "wildcard" else score_col
        chip_objective_horizon = int(chip_build_horizon_gws) if chip_strategy == "wildcard" else 1
        ts = time.perf_counter()
        budget_breakdown = squad_budget_breakdown(
            ctx.get("entry_history"),
            squad_df,
            elements,
            itb_m=safe_float(itb_m, default=None) if itb_m_explicit else None,
        )
        budget_m = float(budget_breakdown["budget_m"])
        premium_floor = float(
            config.CHIP_WILDCARD_PREMIUM_CAPTAIN_PRICE_FLOOR
            or config.CHIP_WILDCARD_PREMIUM_ATTACKER_FLOOR
        )
        premium_positions = list(
            config.CHIP_WILDCARD_PREMIUM_CAPTAIN_POSITIONS or ["MID", "FWD"]
        )
        min_premium_attackers = (
            int(config.CHIP_WILDCARD_MIN_PREMIUM_CAPTAINS or 0)
            if chip_strategy == "wildcard"
            else 0
        )
        if chip_strategy == "free_hit":
            # H2H hedge input: which team faces which this GW, so the draft
            # avoids own GK/DEF vs own attackers. Fail-soft — no map, no penalty.
            fh_opponents = None
            try:
                by_team = transforms.fixtures_by_team_for_gw(
                    get_fixtures_cached(), int(optimize_event_id))
                fh_opponents = {
                    int(t): {int(it["opp"]) for it in lst if it.get("opp") is not None}
                    for t, lst in by_team.items()
                }
            except Exception as e:  # noqa: BLE001
                logger.warning("free-hit opponents map unavailable: %s", e)
            chip_build = optimizer.build_free_hit_squad(
                elements_all=proj_all,
                score_col=chip_objective_col,
                budget_m=budget_m,
                max_per_team=int(config.CHIP_MAX_PER_TEAM or 3),
                opponents=fh_opponents,
                differential=chip_differential,
            )
        else:
            chip_build = optimizer.build_chip_squad(
                elements_all=proj_all,
                score_col=chip_objective_col,
                budget_m=budget_m,
                max_per_team=int((wildcard_preset or {}).get("max_per_team") or config.CHIP_MAX_PER_TEAM or 3),
                min_premium_attackers=min_premium_attackers,
                premium_floor=premium_floor,
                premium_positions=premium_positions,
                differential=chip_differential,
                preset=wildcard_preset,
                pinned_ids=wildcard_pinned_ids or None,
                excluded_ids=wildcard_excluded_ids or None,
            )
        timings["chip_draft_ms"] = elapsed_ms(ts)

        if chip_build.get("ok"):
            lineup_squad_df = chip_build.get("squad_df")
            chip_info = {
                "selected": chip_strategy,
                "is_active": True,
                "objective_score_col": chip_objective_col,
                "objective_horizon_gws": int(chip_objective_horizon),
                "play_event_id": int(wildcard_play_event_id) if wildcard_play_event_id is not None else None,
                "propagates_to_future_gws": bool(chip_strategy == "wildcard"),
                "budget_m": chip_build.get("budget_m"),
                "budget_breakdown": budget_breakdown,
                "preset": wildcard_preset_name,
                "preset_notes": list(chip_build.get("notes") or []),
                "pins_conflict": list(chip_build.get("pins_conflict") or []),
                "squad_cost_m": chip_build.get("squad_cost_m"),
                "remaining_budget_m": chip_build.get("remaining_budget_m"),
                "objective_score_total": chip_build.get("objective_score_total"),
                "objective_components": chip_objective_components(chip_strategy),
                "explanation": None,
                "profile": None,
                "reason": chip_build.get("reason"),
            }
            notes.append(
                f"{chip_strategy} draft built on `{chip_objective_col}` "
                f"(budget {chip_build.get('budget_m')}m, left {chip_build.get('remaining_budget_m')}m)."
            )
        else:
            notes.append(f"{chip_strategy} draft fallback to current squad: {chip_build.get('reason')}")
            chip_info = {
                "selected": chip_strategy,
                "is_active": True,
                "objective_score_col": chip_objective_col,
                "objective_horizon_gws": int(chip_objective_horizon),
                "play_event_id": int(wildcard_play_event_id) if wildcard_play_event_id is not None else None,
                "propagates_to_future_gws": bool(chip_strategy == "wildcard"),
                "budget_m": budget_m,
                "budget_breakdown": budget_breakdown,
                "squad_cost_m": None,
                "remaining_budget_m": None,
                "objective_score_total": None,
                "objective_components": chip_objective_components(chip_strategy),
                "explanation": None,
                "profile": None,
                "reason": chip_build.get("reason"),
            }
    elif chip_strategy == "wildcard" and wildcard_play_event_id is not None:
        chip_info["reason"] = f"Wildcard is planned from GW{int(wildcard_play_event_id)} and is not yet active for GW{int(optimize_event_id)}."

    # Head-to-head hedge for the eleven: which team faces which in the GW being
    # optimised, so the lineup avoids own GK/DEF vs own attackers when a close
    # alternative exists. Fail-soft — no map, no penalty.
    lineup_opponents = None
    try:
        _by_team = transforms.fixtures_by_team_for_gw(get_fixtures_cached(), int(optimize_event_id))
        lineup_opponents = {
            int(t): {int(it["opp"]) for it in lst if it.get("opp") is not None}
            for t, lst in _by_team.items()
        } or None
    except Exception as e:  # noqa: BLE001
        logger.warning("lineup opponents map unavailable: %s", e)

    ts = time.perf_counter()
    try:
        res = optimizer.optimize_lineup(lineup_squad_df, proj_all, score_col=score_col,
                                        opponents=lineup_opponents)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Optimize failed: {e}")
    if not res:
        raise HTTPException(status_code=500, detail="Could not optimize lineup for this squad.")
    timings["optimize_base_ms"] = elapsed_ms(ts)

    # Stack odds: joint return/blank probabilities for same-team attacker
    # stacks in a chip-draft XI — a mean-xPts sum is blind to the correlation
    # (three attackers vs one tight defence can all blank on a single 0-0).
    if chip_info.get("is_active"):
        try:
            from src import stack_odds as stack_odds_mod
            ratings = get_team_ratings_cached(teams_short)
            fdt = fixture_difficulty.fixture_difficulty_table(
                ratings, get_fixtures_cached(), int(optimize_event_id))
            lam_by_team = {int(r["team_id"]): float(r["xg_for"]) for _, r in fdt.iterrows()}
            # Blend in market-implied expected goals where the odds API covers
            # the fixture — the market prices team news our xG can't see.
            # Fail-soft: no key/odds → pure xG lambdas as before.
            try:
                from src import odds_client
                odds_w = float(config.ODDS_LAMBDA_BLEND_WEIGHT)
                if odds_w > 0:
                    fpl_names = {int(t["id"]): t["name"]
                                 for t in get_bootstrap_cached().get("teams", [])}
                    odds_lam = odds_client.odds_lambda_by_team(fpl_names)
                    for tid, lam in odds_lam.items():
                        if tid in lam_by_team:
                            lam_by_team[tid] = odds_w * lam + (1.0 - odds_w) * lam_by_team[tid]
            except Exception as e:  # noqa: BLE001 — odds must never fail the response
                logger.warning("odds lambda unavailable: %s", e)
            xgi_map = {}
            if "expected_goals_per_90" in proj_all.columns:
                xg = pd.to_numeric(proj_all["expected_goals_per_90"], errors="coerce").fillna(0.0)
                if "expected_assists_per_90" in proj_all.columns:
                    xg = xg + pd.to_numeric(proj_all["expected_assists_per_90"], errors="coerce").fillna(0.0)
                xgi_map = dict(zip(proj_all["id"].astype(int), xg.astype(float)))
            rows = stack_odds_mod.stack_odds_for_xi(
                res["starting_xi"].to_dict("records"), lam_by_team, xgi_map)
            for r0 in rows:
                r0["team_short"] = teams_short.get(r0["team"], "?")
            chip_info["stack_odds"] = rows
        except Exception as e:  # noqa: BLE001 — annotation must never fail the response
            logger.warning("stack odds unavailable: %s", e)

    gws = [int(optimize_event_id) + i for i in range(int(display_horizon_gws))]
    chip_profile_gws = gws
    if wildcard_is_active:
        chip_profile_gws = [int(wildcard_play_event_id) + i for i in range(int(chip_build_horizon_gws))]

    ts = time.perf_counter()
    # Top-10k EO sample (one file per GW on the volume; None until the job has
    # run this season). Loaded once per request, shared by every record.
    eo_top10k = top10k_eo.load_eo(season=season_label_from_bootstrap(ctx["bootstrap"]))
    # Rank gain if a captain hauls needs the entry's overall rank (from the
    # picks payload) and the local ranks-per-point slope (two standings pages,
    # cached per GW and rank bucket). None → records carry no rank gain.
    _eh = (ctx.get("myteam") or {}).get("entry_history") or {}
    rank_model = rank_model_mod.build(overall_rank=_eh.get("overall_rank"), event_id=optimize_event_id)
    # Projected field benchmarks: the sample's entries scored against this
    # request's plain xPts for the optimised GW (same axis as
    # projected_points_with_captain, never the chip objective column).
    field_summary = None
    _xcol = f"xpts_gw{int(optimize_event_id)}"
    if eo_top10k and proj_all is not None and not proj_all.empty and _xcol in proj_all.columns and "id" in proj_all.columns:
        _xpts_by_id = dict(zip(
            pd.to_numeric(proj_all["id"], errors="coerce").fillna(-1).astype(int),
            pd.to_numeric(proj_all[_xcol], errors="coerce").fillna(0.0).astype(float),
        ))
        field_summary = field_projection.summarize(eo_top10k, _xpts_by_id)
    starting_records, bench_records = pack_lineup_records(
        starting_df=res["starting_xi"],
        bench_df=res["bench"],
        elements=elements,
        proj_all=proj_all,
        gws=gws,
        teams_code=teams_code,
        chip_strategy=chip_strategy if chip_info.get("is_active") else "none",
        objective_score_col=chip_info.get("objective_score_col"),
        optimize_event_id=optimize_event_id,
        eo_top10k=eo_top10k,
        rank_model=rank_model,
    )
    timings["pack_base_lineup_ms"] = elapsed_ms(ts)

    owned_ids = []
    if "player_id" in lineup_squad_df.columns:
        owned_ids = [int(x) for x in pd.to_numeric(lineup_squad_df["player_id"], errors="coerce").dropna().astype(int).tolist()]

    ts = time.perf_counter()
    position_panels = build_position_panels(
        proj_all=proj_all,
        gws=gws,
        teams_code=teams_code,
        owned_ids=owned_ids,
        limit_per_pos=panel_limit,
        ranking_col=chip_info.get("objective_score_col") if chip_info.get("is_active") else "xpts_horizon",
        chip_strategy=chip_strategy if chip_info.get("is_active") else "none",
        objective_score_col=chip_info.get("objective_score_col"),
        optimize_event_id=optimize_event_id,
    )
    timings["position_panels_ms"] = elapsed_ms(ts)

    if chip_info.get("is_active"):
        chip_profile = build_chip_profile(
            chip_strategy=chip_strategy,
            squad_df=lineup_squad_df,
            proj_all=proj_all,
            gws=chip_profile_gws,
        )
        chip_info["profile"] = chip_profile
        chip_info["explanation"] = chip_profile.get("summary") if isinstance(chip_profile, dict) else None

    out = {
        "entry_id": int(entry_id),
        "squad_event_id": int(squad_event_id),
        "event_id": int(optimize_event_id),
        "rank_model": rank_model,
        "eo_top10k_event_id": safe_int((eo_top10k or {}).get("event_id")) if isinstance(eo_top10k, dict) else None,
        "projected_field": field_projection.public(field_summary),
        **field_projection.fields(field_summary, res["projected_points_with_captain"]),
        "horizon_gws": int(display_horizon_gws),
        "gws": gws,
        "notes": notes,
        "formation": list(res["formation"]),
        "captain_player_id": int(res["captain_player_id"]),
        "vice_player_id": int(res["vice_player_id"]),
        "projected_points_with_captain": float(res["projected_points_with_captain"]),
        "starting_xi": starting_records,
        "bench": bench_records,
        "h2h_conflicts": list(res.get("h2h_conflicts") or []),
        "position_panels": position_panels,
        "active_chip": ctx.get("myteam", {}).get("active_chip"),
        "pre_first_deadline": bool(pre_first_deadline),
        "squad_source": (
            "manual" if (ctx.get("myteam") or {}).get("_source") == "manual"
            else "chip_draft" if chip_info.get("is_active") else "entry_picks"
        ),
        "chip_strategy": chip_info,
        "history_context": history_context,
        "scoring_guide": build_scoring_guide(
            optimize_event_id=optimize_event_id,
            chip_strategy=chip_strategy if chip_info.get("is_active") else "none",
            objective_score_col=chip_info.get("objective_score_col"),
        ),
    }

    free_transfers_value = safe_int(free_transfers)
    if free_transfers_value is None:
        free_transfers_value = 1

    ts = time.perf_counter()
    if chip_info.get("is_active"):
        transfer_preview = {
            "note": f"Transfers planner skipped when chip strategy `{chip_strategy}` is active.",
            "transfer_plan": {
                "free_transfers": int(free_transfers_value),
                "horizon_gws": int(display_horizon_gws),
                "hit_cap": int(safe_int(hit_cap) or 0),
                "transfer_count_target": 0,
                "transfer_count_built": 0,
            },
            "moves_by_position": {},
            "hot_by_position": {"GKP": [], "DEF": [], "MID": [], "FWD": []},
            "moves": [],
            "remaining_itb": chip_info.get("remaining_budget_m"),
        }
    else:
        transfer_preview = recommender.suggest_transfers(
            squad_df=squad_df,
            elements_all=proj_all,
            itb_m=safe_float(itb_m, default=0.0) or 0.0,
            free_transfers=free_transfers_value,
            hit_cap=safe_int(hit_cap) or 0,
            score_col="xpts_horizon",
            horizon_gws=int(display_horizon_gws),
        )
    timings["transfer_preview_ms"] = elapsed_ms(ts)

    # Additive: a multi-GW roll/bank plan across the horizon (the single-GW
    # `transfers` above never sequences GWs or accounts for the -4 hit). Uses
    # the real squad, bank and free-transfer count. Never breaks the response.
    if include_transfers and not chip_info.get("is_active"):
        try:
            _squad_ids = [int(x) for x in squad_df["player_id"].tolist()]
            # The planner's injury gate needs status / chance_of_playing_next_round.
            # proj_all normally already carries them (projections.py keeps both),
            # but merge from the elements frame defensively if a path ever drops them.
            _plan_proj = proj_all
            _elements_df = elements if isinstance(elements, pd.DataFrame) else pd.DataFrame(elements)
            if "status" not in _plan_proj.columns and "status" in _elements_df.columns:
                _status_cols = ["id", "status"]
                if "chance_of_playing_next_round" in _elements_df.columns:
                    _status_cols.append("chance_of_playing_next_round")
                _plan_proj = _plan_proj.merge(_elements_df[_status_cols], on="id", how="left")
            # Opponent map per GW (team_short <-> team_short) for the
            # head-to-head hedge nudge.
            plan_gws = [int(optimize_event_id) + i for i in range(int(plan_horizon_gws))]
            _opps_by_gw = {}
            try:
                for _g in plan_gws:
                    _m = {}
                    for _, _fx in fixtures[fixtures["event"] == _g].iterrows():
                        _th = teams_short.get(int(_fx["team_h"]))
                        _ta = teams_short.get(int(_fx["team_a"]))
                        if _th and _ta:
                            _m.setdefault(_th, set()).add(_ta)
                            _m.setdefault(_ta, set()).add(_th)
                    _opps_by_gw[_g] = _m
            except Exception:  # noqa: BLE001 - the nudge is optional context
                _opps_by_gw = None
            out["transfer_plan_horizon"] = transfer_planner.plan_transfers(
                _plan_proj, _squad_ids, plan_gws,
                itb_m=safe_float(itb_m, default=0.0) or 0.0,
                start_ft=int(free_transfers_value), ft_cap=5,
                allow_hits=bool(config.TRANSFER_PLAN_ALLOW_HITS),
                max_moves_per_gw=int(config.TRANSFER_PLAN_MAX_MOVES_PER_GW),
                min_gain=transfer_planner.scaled_min_gain(len(plan_gws)),
                opponents_by_gw=_opps_by_gw,
                prioritize_injured=prioritize_injured)
        except Exception as e:  # noqa: BLE001 - planning must never fail the recommendation
            logger.warning("horizon transfer plan failed: %s", e)
        try:
            annotate_verdict_moves(
                out.get("transfer_plan_horizon"), proj_all, int(optimize_event_id),
                next_fixture_labels_by_team(fixtures, teams_short, int(optimize_event_id)),
                _team_by_player(elements))
        except Exception as e:  # noqa: BLE001 - labels are cosmetic
            logger.warning("verdict move annotation failed: %s", e)

    if include_transfers:
        # The plan is the recommendation: its first-GW moves lead the
        # applyable list so "Apply" applies what the verdict says.
        try:
            plan_merge.merge_plan_moves_into_preview(
                transfer_preview, out.get("transfer_plan_horizon"))
        except Exception as e:  # noqa: BLE001 - alternatives still render
            logger.warning("plan-move merge failed: %s", e)
        try:
            annotate_moves_next_fixture(
                transfer_preview, elements, fixtures, teams_short, int(optimize_event_id)
            )
        except Exception:
            pass  # fixture labels are cosmetic — never block the response
        out["transfers"] = transfer_preview

    ts = time.perf_counter()
    moves = transfer_preview.get("moves") if isinstance(transfer_preview, dict) else []
    if not isinstance(moves, list):
        moves = []

    apply_transfer_count = safe_int(apply_transfer_count_raw)
    if apply_transfer_count is None:
        effective_apply_count = 0
    else:
        effective_apply_count = max(0, min(int(apply_transfer_count), len(moves)))

    transfer_steps = []
    step_kwargs = dict(
        moves=moves,
        squad_df=lineup_squad_df,
        elements=elements,
        proj_all=proj_all,
        score_col=score_col,
        gws=gws,
        teams_code=teams_code,
        base_res=res,
        base_points=float(res["projected_points_with_captain"]),
        base_starting_records=starting_records,
        base_bench_records=bench_records,
        eo_top10k=eo_top10k,
        rank_model=rank_model,
        opponents=lineup_opponents,
    )
    if moves:
        for idx in range(0, len(moves) + 1):
            transfer_steps.append(build_transfer_step(applied_count=idx, **step_kwargs))
    else:
        transfer_steps.append(build_transfer_step(applied_count=0, **step_kwargs))

    # Every step places its own total in the sampled field (the client reads
    # the active step's figure when it has no quantile grid to place a total on).
    for _step in transfer_steps:
        _step["projected_percentile"] = field_projection.fields(field_summary, _step.get("projected_points_with_captain"))["projected_percentile"]

    selected_step = transfer_steps[effective_apply_count] if effective_apply_count < len(transfer_steps) else transfer_steps[0]

    out["transfer_application"] = selected_step.get("transfer_application")
    out["squad_with_transfers"] = {
        "formation": selected_step.get("formation"),
        "captain_player_id": selected_step.get("captain_player_id"),
        "vice_player_id": selected_step.get("vice_player_id"),
        "projected_points_with_captain": selected_step.get("projected_points_with_captain"),
        "projected_percentile": selected_step.get("projected_percentile"),
        "starting_xi": selected_step.get("starting_xi"),
        "bench": selected_step.get("bench"),
    }
    out["transfer_impact"] = selected_step.get("transfer_impact")
    out["squad_with_transfers_steps"] = transfer_steps
    timings["transfer_apply_and_reoptimize_ms"] = elapsed_ms(ts)

    out["strategy_recommendation"] = build_strategy_recommendation(
        squad_df=lineup_squad_df,
        starting_records=starting_records,
        bench_records=bench_records,
        captain_player_id=res.get("captain_player_id"),
        vice_player_id=res.get("vice_player_id"),
        horizon_gws=display_horizon_gws,
        free_transfers=free_transfers_value,
        transfer_preview=transfer_preview,
        active_chip=ctx.get("myteam", {}).get("active_chip"),
        selected_chip_strategy=chip_strategy if chip_info.get("is_active") else "none",
    )
    out["squad_insights"] = build_squad_insights(
        starting_records=starting_records,
        bench_records=bench_records,
        optimize_event_id=optimize_event_id,
        chip_strategy=chip_strategy if chip_info.get("is_active") else "none",
        chip_profile=chip_info.get("profile"),
    )

    timings["total_ms"] = elapsed_ms(total_start)
    out["timings_ms"] = timings
    logger.info(
        "recommendations entry_id=%s squad_event_id=%s event_id=%s horizon=%s chip=%s timings_ms=%s",
        int(entry_id), int(squad_event_id), int(optimize_event_id), int(display_horizon_gws), chip_strategy, timings,
    )

    return out


def build_xpts_evaluation(payload):
    payload = payload or {}
    # history_csv_path / base_dir are deliberately NOT read from the request:
    # a caller-chosen path is an SSRF + arbitrary-file-read oracle because
    # pandas.read_csv follows http(s) URLs and absolute filesystem paths.
    # Always evaluate against the fixed processed-data directory.
    history_csv_path = None
    base_dir = "data/processed/fpl"
    window = safe_int(payload.get("window", 3))
    min_gw = safe_int(payload.get("min_gw", 2))
    topk = safe_int(payload.get("topk", 25))

    if window is None:
        window = 3
    if min_gw is None:
        min_gw = 2
    if topk is None:
        topk = 25

    out = projections.evaluate_xpts_history_file(
        path=history_csv_path,
        base_dir=base_dir,
        window=max(1, int(window)),
        min_gw=max(1, int(min_gw)),
        topk=max(1, int(topk)),
    )
    if not out.get("ok"):
        message = out.get("error") or "xPts evaluation failed."
        status = 404 if "No player_gw_history CSV found" in str(message) else 400
        raise HTTPException(status_code=status, detail=message)
    return out


@app.get("/")
def root():
    return {"ok": True, "docs": "/docs", "health": "/health"}


@app.get("/health")
def health():
    return {"ok": True, "ts": datetime.utcnow().isoformat() + "Z"}


@app.get("/events/next")
def next_event():
    bootstrap = get_bootstrap_cached()
    fixtures = get_fixtures_cached()
    summary = build_next_event_summary(bootstrap=bootstrap, fixtures=fixtures)
    return JSONResponse(content=jsonable_encoder(summary))


@app.get("/fixtures/difficulty")
def fixtures_difficulty_get(
    gw_start=None, horizon_gws=6,
    api_key=None, x_api_key=Header(None), authorization=Header(None),
):
    err = check_api_key(x_api_key=x_api_key, authorization=authorization, api_key=api_key)
    if err:
        return err
    out = build_fixture_difficulty_payload(gw_start=gw_start, horizon_gws=horizon_gws)
    return JSONResponse(content=jsonable_encoder(out))


@app.get("/players/pool")
def players_pool_get(
    gw_start=None, horizon_gws=6,
    api_key=None, x_api_key=Header(None), authorization=Header(None),
):
    """
    Every player with price, status and per-GW xPts over the window: the list
    the Fixture Planner's "swap" picker searches. Same projection and player
    knowledge as /recommendations, so a swapped-in player's numbers compare
    like for like with the squad's. No optimiser, no LLM.
    """
    err = check_api_key(x_api_key=x_api_key, authorization=authorization, api_key=api_key)
    if err:
        return err
    bootstrap = get_bootstrap_cached()
    start = safe_int(gw_start) or _default_optimize_event_id(bootstrap)
    if start is None:
        raise HTTPException(status_code=409, detail="No upcoming gameweek in bootstrap.")
    horizon = max(1, min(int(safe_int(horizon_gws) or 6), 8))
    last = _max_event_id(bootstrap) or 38
    gws = [g for g in range(int(start), int(start) + horizon) if g <= last]
    finished = [safe_int(e.get("id")) for e in bootstrap.get("events", []) if e.get("finished")]
    try:
        proj = get_projections_cached(int(start), len(gws) or 1, max([e for e in finished if e], default=None))
        proj, _notes = player_knowledge.apply(proj, gws)
    except Exception as e:
        logger.warning("player pool projections unavailable: %s", e)
        proj = None
    out = player_pool_mod.build_player_pool(bootstrap, proj, gws)
    out["xpts_source"] = "model" if proj is not None else None
    return JSONResponse(content=jsonable_encoder(out))


@app.get("/admin/data-status")
def admin_data_status(
    api_key=None,
    x_api_key=Header(None),
    authorization=Header(None),
):
    """
    Age of every data source vs its threshold (phase 3.2). ``ok`` is false when
    the refresh receipt is old/failed or either history file lags a finished
    gameweek; optional sources (odds, knowledge, calendar, news) only warn.
    The daily Action (3.3) fails on ``ok: false``.
    """
    err = check_admin_key(x_api_key=x_api_key, authorization=authorization, api_key=api_key)
    if err:
        return err
    bootstrap = get_bootstrap_cached()
    teams_short_map = {
        int(t["id"]): t.get("short_name") for t in bootstrap.get("teams", []) if "id" in t
    }
    ratings = get_team_ratings_cached(teams_short_map)
    inputs = data_status.collect_inputs(bootstrap=bootstrap, team_ratings=ratings)
    return JSONResponse(content=jsonable_encoder(data_status.build_data_status(**inputs)))


@app.post("/admin/refresh")
def admin_refresh(
    payload=Body(None),
    api_key=None,
    x_api_key=Header(None),
    authorization=Header(None),
):
    payload = payload or {}
    err = check_admin_key(x_api_key=x_api_key, authorization=authorization, api_key=api_key or payload.get("api_key"))
    if err:
        return err

    run_snapshot = parse_bool(payload.get("run_snapshot"), default=True)
    out_base = payload.get("out_base") or os.environ.get("FPL_SNAPSHOT_OUT_BASE") or "data/processed"

    _bootstrap_cache["ts"] = 0.0
    _bootstrap_cache["data"] = None
    _fixtures_cache["ts"] = 0.0
    _fixtures_cache["data"] = None
    _team_ratings_cache["ts"] = 0.0
    _team_ratings_cache["data"] = None
    # Live GW scores are cached per event id; a manual refresh should drop them
    # too, otherwise /squad keeps serving scores up to EVENT_LIVE_TTL old.
    _event_live_cache.clear()

    # The receipt below is also persisted (phase 3.1) so /admin/data-status can
    # answer "when did data last refresh, and did it work?" without the Actions
    # log. A failed upstream fetch still leaves a receipt saying so.
    try:
        bootstrap = get_bootstrap_cached()
        fixtures = get_fixtures_cached()
        next_ev = build_next_event_summary(bootstrap=bootstrap, fixtures=fixtures)
    except Exception as exc:
        refresh_status.write_refresh_status({
            "ok": False,
            "error": str(exc),
            "failed_at_utc": datetime.utcnow().isoformat() + "Z",
        })
        raise

    # Warm the bookmaker-odds disk cache so the projection engine (which
    # reads cache-only, never the network) always has fresh market lambdas.
    try:
        from src import odds_client as _odds
        _odds.fetch_epl_odds()
    except Exception as e:  # noqa: BLE001
        logger.warning("odds cache refresh failed: %s", e)

    snapshot_info = None
    snapshot_error = None
    if run_snapshot:
        try:
            snapshot_info = fpl_refresh_next_gw.refresh_next_gw_snapshot(out_base=out_base)
        except Exception as exc:
            snapshot_error = str(exc)

    # Keep the xG model's input current. Without this the file only ever came
    # from a CLI run on a developer's machine, so a deployed server started with
    # an empty volume and the whole xG stack silently disabled.
    match_history_info = None
    match_history_error = None
    if run_snapshot:
        try:
            match_history_info = refresh_match_history(bootstrap, fixtures)
        except Exception as exc:
            match_history_error = str(exc)
            logger.warning("Match-history refresh failed: %s", exc)
        # Status history for the wildcard injury prior (src/injury_prior.py):
        # one upserted row per player per GW, so the prior grows with every
        # refresh. Fail-soft — a bad write never fails the refresh.
        try:
            status_gw = _event_id(bootstrap, "is_next") or _event_id(bootstrap, "is_current")
            if status_gw:
                injury_prior.append_status_snapshot(
                    bootstrap, int(status_gw), config.CHIP_WILDCARD_STATUS_HISTORY_PATH
                )
        except Exception as exc:  # noqa: BLE001
            logger.warning("Status-history snapshot failed: %s", exc)

    # New history invalidates every projection, and rebuilding one costs seconds
    # on a shared-cpu machine. Pay that here, on a scheduled job, rather than
    # making the next person to open the app wait for it.
    _projections_cache.clear()
    warmed = []
    next_gw = safe_int((next_ev or {}).get("event_id"))
    if next_gw:
        finished_max = max(
            [safe_int(e.get("id")) for e in bootstrap.get("events", []) if e.get("finished")] or [0]
        ) or None
        for horizon in (1, int(config.PROJ_DEFAULT_HORIZON_GWS or 3)):
            try:
                get_projections_cached(next_gw, horizon, finished_max)
                warmed.append({"gw": next_gw, "horizon": horizon})
            except Exception as exc:
                logger.warning("Projection warm failed for GW%s h%s: %s", next_gw, horizon, exc)

    receipt = jsonable_encoder({
        "ok": True,
        "next_event": next_ev,
        "cache_refreshed_at_utc": datetime.utcnow().isoformat() + "Z",
        "snapshot_info": snapshot_info,
        "snapshot_error": snapshot_error,
        "match_history": match_history_info,
        "match_history_error": match_history_error,
        "projections_warmed": warmed,
    })
    refresh_status.write_refresh_status(receipt)
    return JSONResponse(content=receipt)


@app.post("/admin/refresh-top10k")
def admin_refresh_top10k(
    payload=Body(None),
    api_key=None,
    x_api_key=Header(None),
    authorization=Header(None),
):
    """Sample the top-10k's picks for the current GW into the EO file.

    Picks are readable only after a GW's deadline, so the current GW
    (``is_current``) is the newest sample possible. Idempotent per GW: a file
    already holding this season + GW is left alone unless ``force`` is set,
    so the 6-hourly refresh workflow can call this every time at no cost.
    """
    payload = payload or {}
    err = check_admin_key(x_api_key=x_api_key, authorization=authorization, api_key=api_key or payload.get("api_key"))
    if err:
        return err
    force = parse_bool(payload.get("force"), default=False)

    bootstrap = get_bootstrap_cached()
    season = season_label_from_bootstrap(bootstrap)
    event_id = _event_id(bootstrap, "is_current")
    if not event_id:
        return JSONResponse(content={"ok": False, "skipped": True, "reason": "no current gameweek (pre-season)"})

    existing = top10k_eo.read_file()
    if not force and top10k_eo.is_current(existing, season=season, event_id=event_id):
        return JSONResponse(content=jsonable_encoder({
            "ok": True, "skipped": True, "season": season, "event_id": int(event_id),
            "sample_n": safe_int((existing or {}).get("sample_n")),
            "sampled_at_utc": (existing or {}).get("sampled_at_utc"),
        }))

    ts = time.perf_counter()
    try:
        sample = top10k_eo.build_sample(event_id=int(event_id), season=season)
    except Exception as exc:  # noqa: BLE001
        logger.warning("top10k sample failed: %s", exc)
        return JSONResponse(status_code=502, content={"ok": False, "skipped": False, "error": str(exc)})
    # Second sample, spread uniformly over the whole league, for the projected
    # field benchmarks (overall average + percentile). Its failure must not cost
    # the top-10k sample: write what we have and say so.
    overall = None
    total_players = safe_int(bootstrap.get("total_players"))
    if total_players:
        try:
            overall = top10k_eo.build_sample(
                event_id=int(event_id), season=season,
                pages=top10k_eo.page_spread(total_players, config.FIELD_OVERALL_SAMPLE_ENTRIES),
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("overall field sample failed: %s", exc)
    sample["overall"] = overall
    path = top10k_eo.save_sample(sample)
    return JSONResponse(content=jsonable_encoder({
        "ok": True, "skipped": False, "season": season, "event_id": int(event_id),
        "sample_n": sample["sample_n"], "errors": sample["errors"], "players": len(sample["players"]),
        "overall_n": (overall or {}).get("sample_n") if overall else None,
        "overall_errors": (overall or {}).get("errors") if overall else None,
        "path": str(path), "elapsed_ms": elapsed_ms(ts),
    }))


def refresh_match_history(bootstrap, fixtures):
    """
    Append any finished gameweek missing from the xG model's history file.

    One upstream call per missing gameweek and none once caught up, so this is
    cheap enough to run on every refresh. Returns a summary for the response so
    an empty model is visible rather than silent.
    """
    season = season_label_from_bootstrap(bootstrap)
    out_dir = Path("data/processed/fpl") / str(season)
    out_path = out_dir / f"player_match_history_{season}.csv"

    existing = None
    if out_path.exists():
        try:
            existing = pd.read_csv(out_path)
        except Exception:
            existing = None

    missing = live_history.missing_event_ids(existing, bootstrap)
    if not missing:
        return {
            "path": str(out_path),
            "appended_events": [],
            "rows": int(len(existing)) if existing is not None else 0,
            "note": "already current",
        }

    updated, added = live_history.append_events(existing, bootstrap, fixtures, missing)
    if updated.empty:
        return {"path": str(out_path), "appended_events": [], "rows": 0,
                "note": "no rows returned for the missing gameweeks"}

    out_dir.mkdir(parents=True, exist_ok=True)
    updated.to_csv(out_path, index=False)
    # The model reads the newest file by mtime; drop the caches that derive from it.
    _team_ratings_cache["ts"] = 0.0
    _team_ratings_cache["data"] = None
    return {
        "path": str(out_path),
        "appended_events": added,
        "rows": int(len(updated)),
        "events_on_file": sorted(
            pd.to_numeric(updated["event"], errors="coerce").dropna().astype(int).unique().tolist()
        ),
    }


def build_model_snapshot():
    bootstrap = get_bootstrap_cached()
    fixtures = get_fixtures_cached()
    teams_short = {int(t["id"]): t.get("short_name") for t in bootstrap.get("teams", [])}
    next_ev = next((e for e in bootstrap.get("events", []) if e.get("is_next")), None)
    if next_ev is None:
        raise HTTPException(status_code=409, detail="No upcoming gameweek in bootstrap.")
    gw = int(next_ev["id"])

    finished = [safe_int(e.get("id")) for e in bootstrap.get("events", []) if e.get("finished")]
    finished_gw_max = max([e for e in finished if e], default=None)

    # Share the cache with the squad view rather than forcing a cold build: this
    # is a diagnostic endpoint and has no business costing seconds of CPU.
    proj = get_projections_cached(gw, 1, finished_gw_max)
    xpts_col = f"xpts_gw{gw}"
    xpts_by_id = {}
    if proj is not None and not proj.empty and xpts_col in proj.columns:
        xpts_by_id = dict(zip(
            pd.to_numeric(proj["id"], errors="coerce").astype("Int64"),
            pd.to_numeric(proj[xpts_col], errors="coerce"),
        ))

    pos_map = {safe_int(t.get("id")): t.get("singular_name_short") for t in bootstrap.get("element_types", [])}
    players = []
    for e in bootstrap.get("elements", []):
        pid = safe_int(e.get("id"))
        if not pid:
            continue
        xpts = xpts_by_id.get(pid)
        players.append({
            "player_id": pid,
            "web_name": e.get("web_name"),
            "pos": pos_map.get(safe_int(e.get("element_type"))),
            "team_short": teams_short.get(safe_int(e.get("team"))),
            "price_m": (safe_int(e.get("now_cost")) or 0) / 10.0,
            "ownership_pct": safe_float(e.get("selected_by_percent"), default=0.0),
            "status": e.get("status"),
            "chance": safe_int(e.get("chance_of_playing_next_round")),
            "fpl_ep_next": safe_float(e.get("ep_next"), default=None),
            "model_xpts": round(float(xpts), 3) if xpts is not None and pd.notna(xpts) else None,
        })

    return {
        "season": season_label_from_bootstrap(bootstrap),
        "next_gw": gw,
        "deadline_utc": next_ev.get("deadline_time"),
        "blend_weight": float(config.PROJ_MODEL_BLEND_WEIGHT),
        "model_version": config.PROJ_MODEL_VERSION,
        "finished_gws": sorted({e for e in finished if e}),
        "players": players,
    }


@app.get("/admin/model-snapshot")
def admin_model_snapshot(
    api_key=None,
    x_api_key=Header(None),
    authorization=Header(None),
):
    err = check_admin_key(x_api_key=x_api_key, authorization=authorization, api_key=api_key)
    if err:
        return err
    return build_model_snapshot()


@app.get("/admin/chip-plan")
def admin_chip_plan(
    entry_id: int,
    api_key=None,
    x_api_key=Header(None),
    authorization=Header(None),
):
    err = check_admin_key(x_api_key=x_api_key, authorization=authorization, api_key=api_key)
    if err:
        return err
    from api.chips import chips_plan, _resolve_current_gw
    from src.season_history import season_label_from_bootstrap
    from src import config as _config

    bootstrap = fpl_client.get_bootstrap()
    next_gw = _resolve_current_gw()
    deadline = next(
        (e.get("deadline_time") for e in bootstrap.get("events", []) if int(e["id"]) == next_gw),
        None,
    )
    body = chips_plan(entry_id=entry_id, horizon=None)
    return {
        "season": season_label_from_bootstrap(bootstrap),
        "next_gw": next_gw,
        "deadline_utc": deadline,
        "entry_id": entry_id,
        "plan": {k: v for k, v in body.items() if k != "entry_id"},
        "model_meta": {
            "horizon": getattr(_config, "CHIP_PLAN_HORIZON_GWS", 8),
            "min_ev": getattr(_config, "CHIP_PLAN_MIN_EV", {}),
            "expiry_ramp_gws": getattr(_config, "CHIP_PLAN_EXPIRY_RAMP_GWS", 5),
        },
    }


@app.get("/squad")
def squad_get(
    entry_id=None, event_id=None,
    api_key=None, x_api_key=Header(None), authorization=Header(None),
):
    err = check_api_key(x_api_key=x_api_key, authorization=authorization, api_key=api_key)
    if err:
        return err
    out = build_squad({"entry_id": entry_id, "event_id": event_id})
    return JSONResponse(content=jsonable_encoder(out))


@app.get("/entry/identity")
def entry_identity_get(
    entry_id=None,
    api_key=None, x_api_key=Header(None), authorization=Header(None),
):
    """
    Confirm who an entry id belongs to before linking it.

    A browser cannot ask FPL directly -- fantasy.premierleague.com sends no CORS
    header for our origin -- so the lookup is proxied here.
    """
    err = check_api_key(x_api_key=x_api_key, authorization=authorization, api_key=api_key)
    if err:
        return err
    return JSONResponse(content=jsonable_encoder(build_entry_identity(entry_id)))


def _owner_of(x_api_key, authorization):
    """Ownership key for per-user writes: the Supabase `sub`, or None.

    None means the caller presented the static service key (scripts, the refresh
    cron) and is trusted server-to-server. Client-supplied entry_id must never be
    treated as proof of ownership — see docs/prelaunch_audit_2026-09-12.md (C4).
    """
    subject = authenticated_subject(x_api_key=x_api_key, authorization=authorization)
    return (subject or {}).get("sub")


@app.post("/squad")
def squad_post(
    payload=Body(None),
    api_key=None, x_api_key=Header(None), authorization=Header(None),
):
    payload = payload or {}
    err = check_api_key(x_api_key=x_api_key, authorization=authorization, api_key=api_key or payload.get("api_key"))
    if err:
        return err
    out = build_squad(payload)
    return JSONResponse(content=jsonable_encoder(out))


@app.post("/squad/manual")
def squad_manual_post(
    payload=Body(None),
    api_key=None, x_api_key=Header(None), authorization=Header(None),
):
    """
    Import a squad manually (no FPL login) for the pre-first-deadline window.
    Body: {entry_id, player_ids: [15 element ids], captain_id?, vice_id?}.
    Validates composition/budget, persists it, and returns the rendered squad.
    """
    payload = payload or {}
    err = check_api_key(x_api_key=x_api_key, authorization=authorization, api_key=api_key or payload.get("api_key"))
    if err:
        return err

    entry_id = safe_int(payload.get("entry_id"))
    if not entry_id:
        raise HTTPException(status_code=400, detail="Missing/invalid entry_id.")

    owner = _owner_of(x_api_key, authorization)
    try:
        manual_squad.assert_can_write(entry_id, owner)
    except manual_squad.OwnershipError as e:
        raise HTTPException(status_code=403, detail=str(e))

    player_ids = payload.get("player_ids") or []
    captain_id = payload.get("captain_id")
    vice_id = payload.get("vice_id")

    bootstrap = get_bootstrap_cached()
    elements, _teams, _ = transforms.tables_from_bootstrap(bootstrap)
    planning_ev = _event_id(bootstrap, "is_next") or _event_id(bootstrap, "is_current") or 1

    # Validate by attempting the build; surface a clean 400 on illegal selections.
    try:
        manual_squad.build_manual_myteam(
            elements, player_ids, captain_id=captain_id,
            vice_id=vice_id, planning_event_id=int(planning_ev),
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    manual_squad.save_manual_squad(entry_id, player_ids, captain_id=captain_id, vice_id=vice_id, owner=owner)
    out = build_squad({"entry_id": entry_id})
    return JSONResponse(content=jsonable_encoder(out))


@app.delete("/squad/manual")
def squad_manual_delete(
    entry_id=None,
    api_key=None, x_api_key=Header(None), authorization=Header(None),
):
    """Remove a saved manual squad (e.g. once the real public fetch takes over)."""
    err = check_api_key(x_api_key=x_api_key, authorization=authorization, api_key=api_key)
    if err:
        return err
    entry_id = safe_int(entry_id)
    if not entry_id:
        raise HTTPException(status_code=400, detail="Missing/invalid entry_id.")
    try:
        removed = manual_squad.clear_manual_squad(
            entry_id, owner=_owner_of(x_api_key, authorization)
        )
    except manual_squad.OwnershipError as e:
        raise HTTPException(status_code=403, detail=str(e))
    return JSONResponse(content={"entry_id": int(entry_id), "removed": bool(removed)})


@app.post("/squad/optimize")
def squad_optimize_post(
    payload=Body(None),
    api_key=None, x_api_key=Header(None), authorization=Header(None),
):
    """
    "Improve my team" — apply all beneficial free swaps at once (pre-deadline).
    Body: {entry_id, horizon_gws?, min_gain?, apply?}. Returns the net in/out diff
    and projected-points change; with apply=true, persists the optimized squad.
    """
    payload = payload or {}
    err = check_api_key(x_api_key=x_api_key, authorization=authorization, api_key=api_key or payload.get("api_key"))
    if err:
        return err
    try:
        out = optimize_squad(payload, owner=_owner_of(x_api_key, authorization))
    except manual_squad.OwnershipError as e:
        raise HTTPException(status_code=403, detail=str(e))
    return JSONResponse(content=jsonable_encoder(out))


@app.get("/recommendations")
def recommendations_get(
    entry_id=None, event_id=None, squad_event_id=None,
    horizon_gws=3, chip_horizon_gws=None, chip_play_event_id=None,
    chip_strategy="none", latest_n_matches=3, include_transfers=False,
    apply_transfer_count=None, itb_m=None, free_transfers=None, hit_cap=0, panel_limit=5,
    prioritize_injured=None, wildcard_preset=None, pinned_ids=None, excluded_ids=None,
    api_key=None, x_api_key=Header(None), authorization=Header(None),
):
    err = check_api_key(x_api_key=x_api_key, authorization=authorization, api_key=api_key)
    if err:
        return err
    payload = {
        "entry_id": entry_id, "event_id": event_id, "squad_event_id": squad_event_id,
        "horizon_gws": horizon_gws, "chip_horizon_gws": chip_horizon_gws,
        "chip_play_event_id": chip_play_event_id, "chip_strategy": chip_strategy,
        "latest_n_matches": latest_n_matches, "include_transfers": include_transfers,
        "apply_transfer_count": apply_transfer_count, "itb_m": itb_m,
        "free_transfers": free_transfers, "hit_cap": hit_cap, "panel_limit": panel_limit,
        "prioritize_injured": prioritize_injured,
        "wildcard_preset": wildcard_preset,
        "pinned_ids": [v for v in str(pinned_ids or "").split(",") if v.strip()],
        "excluded_ids": [v for v in str(excluded_ids or "").split(",") if v.strip()],
    }
    out = build_recommendations(payload)
    return JSONResponse(content=jsonable_encoder(out))


@app.post("/recommendations")
def recommendations_post(
    payload=Body(None),
    api_key=None, x_api_key=Header(None), authorization=Header(None),
):
    payload = payload or {}
    err = check_api_key(x_api_key=x_api_key, authorization=authorization, api_key=api_key or payload.get("api_key"))
    if err:
        return err
    out = build_recommendations(payload)
    return JSONResponse(content=jsonable_encoder(out))


@app.get("/league/list")
def league_list(
    entry_id=None,
    api_key=None, x_api_key=Header(None), authorization=Header(None),
):
    err = check_api_key(x_api_key=x_api_key, authorization=authorization, api_key=api_key)
    if err:
        return err
    if entry_id is None:
        raise HTTPException(status_code=400, detail="entry_id required")
    leagues = league_mod.list_user_leagues(int(entry_id))
    return JSONResponse(content=jsonable_encoder({"entry_id": int(entry_id), "leagues": leagues}))


@app.post("/league/strategy")
def league_strategy_post(
    payload=Body(None),
    api_key=None, x_api_key=Header(None), authorization=Header(None),
):
    payload = payload or {}
    err = check_api_key(x_api_key=x_api_key, authorization=authorization, api_key=api_key or payload.get("api_key"))
    if err:
        return err

    # No per-user rate-limit key on this route, so tag the LLM usage record here.
    subject = auth.authenticated_subject(x_api_key=x_api_key, authorization=authorization) or {}
    llm_usage.bind_user(subject.get("sub"))

    entry_id = payload.get("entry_id")
    league_id = payload.get("league_id")
    mode = payload.get("mode") or "chase"
    if entry_id is None or league_id is None:
        raise HTTPException(status_code=400, detail="entry_id and league_id required")

    bootstrap = get_bootstrap_cached()
    fixtures = get_fixtures_cached()
    event_id = payload.get("event_id") or _default_picks_event_id(bootstrap)
    horizon_gws = int(payload.get("horizon_gws") or 3)
    latest_n_matches = int(payload.get("latest_n_matches") or 3)

    elements_df, teams_df, _ = transforms.tables_from_bootstrap(bootstrap)
    teams_short = teams_df.set_index("id")["short_name"].to_dict()
    proj_df = None
    proj_error = None
    try:
        proj_df = projections.project_elements_next_gws(
            elements=elements_df,
            fixtures=fixtures,
            teams_short_map=teams_short,
            gw_start=int(event_id),
            horizon_gws=horizon_gws,
            latest_n_matches=latest_n_matches,
        )
        proj_df, _pk_notes = player_knowledge.apply(
            proj_df, list(range(int(event_id), int(event_id) + int(horizon_gws))))
    except Exception as e:
        proj_error = str(e)

    fixture_ticker = None
    try:
        fixture_ticker = build_fixture_difficulty_payload(gw_start=event_id, horizon_gws=max(horizon_gws, 6))
    except Exception as e:
        logger.warning(f"fixture ticker unavailable for league strategy: {e}")

    out = league_strategy.build_strategy(
        entry_id=int(entry_id),
        league_id=int(league_id),
        event_id=int(event_id),
        mode=mode,
        bootstrap=bootstrap,
        projections_df=proj_df,
        model=None,  # server default — never a client-chosen (costly) model
        fixture_ticker=fixture_ticker,
    )
    if proj_error:
        out["projection_error"] = proj_error
    out["projection_horizon_gws"] = horizon_gws
    return JSONResponse(content=jsonable_encoder(out))


@app.get("/league/h2h")
def league_h2h(
    entry_id=None, league_id=None, opponent_id=None, event_id=None,
    api_key=None, x_api_key=Header(None), authorization=Header(None),
):
    """
    Your squad against one mini-league rival, for one gameweek: who is in both
    squads, who only one of you owns, captains, and the projected / live edge.

    No LLM call. `opponent_id` defaults to the manager directly above you (the
    leader if you lead). Returns the league's first standings page so the page
    can offer anyone on it as the opponent.
    """
    err = check_api_key(x_api_key=x_api_key, authorization=authorization, api_key=api_key)
    if err:
        return err
    entry = safe_int(entry_id)
    lid = safe_int(league_id)
    if entry is None or lid is None:
        raise HTTPException(status_code=400, detail="entry_id and league_id required")

    bootstrap = get_bootstrap_cached()
    ev = safe_int(event_id) or _default_picks_event_id(bootstrap)
    try:
        standings = league_mod.fetch_league_standings(lid, max_entries=50)
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"League standings unavailable: {e}")
    entries = standings.get("entries") or []
    opp = safe_int(opponent_id) or league_h2h_mod.default_opponent(entries, entry)
    if opp is None or opp == entry:
        raise HTTPException(status_code=400, detail="No opponent to compare with in this league")

    # Next-GW xPts from the cached projection (same source as the squad view);
    # FPL's ep_next only when the model is unavailable.
    xpts_ev = _default_optimize_event_id(bootstrap)
    xpts_by_id = {}
    xpts_source = None
    try:
        # Same cache key and finished_gw_max as the squad view, so this rides its entry.
        finished = [safe_int(e.get("id")) for e in bootstrap.get("events", []) if e.get("finished")]
        proj = get_projections_cached(xpts_ev, 1, max([e for e in finished if e], default=None))
        col = f"xpts_gw{xpts_ev}"
        if proj is not None and not proj.empty and col in proj.columns:
            for pid, x in zip(pd.to_numeric(proj["id"], errors="coerce"), pd.to_numeric(proj[col], errors="coerce")):
                if pd.notna(pid) and pd.notna(x):
                    xpts_by_id[int(pid)] = round(float(x), 2)
            xpts_source = "model"
    except Exception as e:
        logger.warning("h2h projections unavailable: %s", e)
    if not xpts_by_id:
        for el in bootstrap.get("elements", []):
            x = safe_float(el.get("ep_next"), default=None)
            if el.get("id") is not None and x is not None:
                xpts_by_id[int(el["id"])] = x
        xpts_source = "fpl_ep_next" if xpts_by_id else None

    pos_map = {safe_int(t.get("id")): t.get("singular_name_short") for t in bootstrap.get("element_types", [])}
    team_map = {safe_int(t.get("id")): t.get("short_name") for t in bootstrap.get("teams", [])}
    players = {
        int(el["id"]): {
            "name": el.get("web_name"),
            "pos": pos_map.get(safe_int(el.get("element_type"))) or "",
            "team": team_map.get(safe_int(el.get("team"))) or "",
            "xpts": xpts_by_id.get(int(el["id"])),
        }
        for el in bootstrap.get("elements", []) if el.get("id") is not None
    }

    def side(eid):
        row = next((e for e in entries if safe_int(e.get("entry_id")) == eid), None) or {}
        try:
            picks = fpl_client.get_entry_picks(eid, ev)
        except Exception as e:
            logger.warning("h2h picks unavailable for %s GW%s: %s", eid, ev, e)
            picks = None
        hist = (picks or {}).get("entry_history") or {}
        chip = normalize_chip_strategy((picks or {}).get("active_chip"))
        return picks, {
            "entry_id": eid,
            "entry_name": row.get("entry_name"),
            "player_name": row.get("player_name"),
            "rank": row.get("rank"),
            "total": row.get("total") if row.get("total") is not None else hist.get("total_points"),
            "event_points": hist.get("points"),
            "event_transfers_cost": hist.get("event_transfers_cost"),
            # Canonical chip vocabulary (the frontend never maps FPL's names).
            "active_chip": chip if chip != "none" else None,
            "has_picks": picks is not None,
        }

    my_picks, me = side(entry)
    their_picks, them = side(opp)
    live = get_event_live_cached(ev)
    live_points = {pid: safe_int(st.get("total_points")) for pid, st in live.items() if safe_int(st.get("total_points")) is not None}
    comparison = None
    if my_picks is not None and their_picks is not None:
        comparison = league_h2h_mod.compare(my_picks.get("picks"), their_picks.get("picks"), players, live_points)
    gap = None
    if me["total"] is not None and them["total"] is not None:
        gap = int(them["total"]) - int(me["total"])

    return JSONResponse(content=jsonable_encoder({
        "league": {"id": standings.get("league_id"), "name": standings.get("league_name")},
        "event_id": ev,
        "xpts_event_id": xpts_ev if xpts_source else None,
        "xpts_source": xpts_source,
        "standings": entries,
        "me": me,
        "opponent": them,
        "gap": gap,
        "comparison": comparison,
    }))


@app.post("/explain")
@limiter.limit(LLM_LIMIT, key_func=_user_key)
def explain_post(
    request: Request,
    payload=Body(None),
    api_key=None, x_api_key=Header(None), authorization=Header(None),
):
    payload = payload or {}
    err = check_api_key(x_api_key=x_api_key, authorization=authorization, api_key=api_key or payload.get("api_key"))
    if err:
        return err

    recs = payload.get("recommendations")
    if not recs:
        entry_id = payload.get("entry_id")
        if entry_id is None:
            raise HTTPException(status_code=400, detail="provide 'recommendations' or 'entry_id'")
        rec_payload = {k: v for k, v in payload.items() if k != "recommendations"}
        recs = build_recommendations(rec_payload)

    # model is not taken from the request — a client-chosen model lets a caller
    # force the most expensive model on our key. Server default is used.
    out = explainer.explain(recs)
    return JSONResponse(content=jsonable_encoder(out))


@app.get("/evaluation/xpts")
def evaluation_xpts_get(
    history_csv_path=None, base_dir="data/processed/fpl", window=3, min_gw=2, topk=25,
    api_key=None, x_api_key=Header(None), authorization=Header(None),
):
    err = check_api_key(x_api_key=x_api_key, authorization=authorization, api_key=api_key)
    if err:
        return err
    out = build_xpts_evaluation({"history_csv_path": history_csv_path, "base_dir": base_dir, "window": window, "min_gw": min_gw, "topk": topk})
    return JSONResponse(content=jsonable_encoder(out))


@app.post("/evaluation/xpts")
def evaluation_xpts_post(
    payload=Body(None),
    api_key=None, x_api_key=Header(None), authorization=Header(None),
):
    payload = payload or {}
    err = check_api_key(x_api_key=x_api_key, authorization=authorization, api_key=api_key or payload.get("api_key"))
    if err:
        return err
    out = build_xpts_evaluation(payload)
    return JSONResponse(content=jsonable_encoder(out))
