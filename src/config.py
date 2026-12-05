"""Runtime configuration.

This file is the ONLY place a parameter value lives — read them as
``config.NAME``, never ``getattr(config, "NAME", fallback)``. A call-site
fallback is a second source of truth, and when the two drift the engine
silently uses the wrong one (tests/test_config_single_source_of_truth.py).

The FPL rulebook is NOT here — it is in src/rules.py (re-exported below).

Every parameter carries a provenance tag saying where its value came from,
so it is obvious which numbers you may change:

  [tuned]        a backtest or sweep script exercises this value; change it
                 by re-running that script, not by editing the number
  [untested]     chosen by hand and never validated — the value is a guess.
                 Changing it is not "breaking" anything, but neither was
                 setting it. Promote to [tuned] by writing a sweep for it.
  [operational]  paths, cache lifetimes, feed URLs. Not a modelling choice
  [flag]         on/off switch for a code path, not a magnitude

A new parameter must carry a tag; the test suite enforces it.
"""
# config.py
# The FPL rulebook lives in src/rules.py — fixed by the game, never tuned.
# Re-exported here so existing config.NAME reads keep working.
from src.rules import (  # noqa: F401
    CHIP_MAX_PER_TEAM,
    CHIP_PLAN_PHASE_SPLIT_GW,
    CHIP_PLAN_SEASON_END_GW,
    FT_MAX,
    OUTPUT_ASSIST_POINTS,
    OUTPUT_CS_POINTS,
    OUTPUT_DC_POINTS,
    OUTPUT_DC_THRESHOLD,
    OUTPUT_GOALS_CONCEDED_PENALTY_PER_2,
    OUTPUT_GOAL_POINTS,
    OUTPUT_SAVE_POINTS_PER_SAVE,
    TRANSFER_HIT_POINTS_STEP,
    TRANSFER_MAX_PER_TEAM,
)

UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
      "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36")  # [operational]

# If set, requests will use it. Else, system trust store.

# Caching / API
BOOTSTRAP_TTL = 300  # [operational] seconds
EVENT_LIVE_TTL = 60  # [operational] live GW scores move during matches, so cache far shorter
# Projections only change when the history is refreshed or bootstrap moves
# (prices, injuries), so they can outlive the fixtures cache by a long way. On a
# shared-cpu Fly machine a cold build is seconds, and this is what keeps a squad
# load off that path.
PROJECTIONS_TTL = 1800  # [operational]
FIXTURES_TTL  = 300  # [operational]

# Top-10k effective ownership sample (src/top10k_eo.py, POST /admin/refresh-top10k)
TOP10K_EO_LEAGUE_ID = 314  # [operational] FPL's overall classic league
TOP10K_EO_PATH = "data/processed/top10k_eo.json"  # [operational] on the Fly volume; one file, rewritten per GW
TOP10K_EO_POOL_RANKS = 10_000  # [untested] sample from the first N overall ranks
TOP10K_EO_SAMPLE_ENTRIES = 1_000  # [untested] entries read per GW (one picks call each)
TOP10K_EO_CONCURRENCY = 8  # [operational] parallel picks calls

# Rank gain if a captain hauls (src/rank_model.py)
RANK_MODEL_TOP10K_CUTOFF = 10_000  # [operational] inside: the sampled top-10k EO is the field; outside: scaled overall ownership
RANK_MODEL_SPAN = 0.5  # [untested] second standings page sits at this fraction of your rank (slope is local)
RANK_MODEL_PAGE_SIZE = 50  # [operational] entries per overall-league standings page
RANK_MODEL_CACHE_BUCKET = 10_000  # [operational] ranks per cache bucket (one standings pair per bucket per GW)
RANK_MODEL_TTL = 3600  # [operational] seconds; overall points move only while matches run
RANK_MODEL_HAUL_POINTS = 10  # [untested] haul size when a player has no p90 band

# Projected field benchmarks (src/field_projection.py): top-10k / overall average projected totals and your percentile
FIELD_OVERALL_SAMPLE_ENTRIES = 1_000  # [untested] entries read uniformly across the whole league (one picks call each)
FIELD_PERCENTILE_FLOOR = 1.0  # [untested] "top N%" never reads 0 when nobody sampled projects above you

# Elements features you care about
ELEMENTS_KEEP = [
    "id","web_name","team","element_type","total_points","form",
    "points_per_game","now_cost","selected_by_percent",
    # Useful for projections / risk
    "ep_next","ep_this","minutes","event_points",
    "status","news",
    "chance_of_playing_this_round","chance_of_playing_next_round",
    # Transfer momentum
    "transfers_in_event","transfers_out_event",
    # Set-piece signals
    "penalties_order","penalties_text",
    "direct_freekicks_order","direct_freekicks_text",
    "corners_and_indirect_freekicks_order","corners_and_indirect_freekicks_text",
    # UI icons
    "photo","code",
    # xG / expected-points stack (retained last-season per-90 aggregates pre-season)
    "expected_goals_per_90","expected_assists_per_90","expected_goals_conceded_per_90",
    "saves_per_90","starts",
]  # [operational]

# Position labels to show

# Metrics exposed in UI → underlying column
METRIC_MAP = {
    "Total points": "total_points",
    "Form": "form",
    "Pts per game": "points_per_game",
}  # [operational]

# Output columns for the squad table
SQUAD_COLUMNS = [
    "player_id","web_name","pos","team_short","team_name",
    "is_captain","is_vice_captain","multiplier",
    "selling_price",  # my-team only (tenths); absent on public picks
]  # [operational]


# -----------------------------
# Projection tuning
# -----------------------------
PROJ_DEFAULT_LATEST_N_MATCHES = 3  # [untested]
# Default projection horizon. Was only ever a getattr fallback in api/main.py;
# hoisted here so config.py is the single source of truth.
PROJ_DEFAULT_HORIZON_GWS = 3  # [untested]
PROJ_DEFAULT_PPG_WEIGHT = 0.55  # [untested]
PROJ_DEFAULT_FORM_WEIGHT = 0.45  # [untested]
PROJ_FORM_SCALE_PER_MATCH = 0.04  # [untested]
PROJ_FORM_SCALE_BASE_MATCHES = 3  # [untested]
PROJ_LATEST_N_MIN = 1  # [untested]
PROJ_LATEST_N_MAX = 8  # [untested]
PROJ_PLAYER_RECENT_GW_WINDOW = 5  # [untested]
# Zero-minute GWs in the recent average (projections._drop_unavailable_zero_gws):
# an injured/suspended blank is not evidence about level; a fit-but-benched blank is.
PROJ_RECENT_DROP_UNAVAILABLE_ZEROS = True  # [untested] False = every zero counts (pre-2026-10 behaviour)
PROJ_RECENT_SANDWICH_MIN_STARTS = 3  # [untested] started GWs needed before a single blank is read as an absence
PROJ_PLAYER_RECENT_MIN_SAMPLES = 2  # [untested]
PROJ_PLAYER_RECENT_BLEND_WEIGHT = 0.65  # [untested]
# FPL's own ep_next in the next-GW number. 0 = our model only (owner's call
# 2026-11-14): ep_next is recent-form driven and double-counts fixture/venue/
# availability the model already applies, so a defender off a big haul jumps
# (GW11: Konsa ep_next 10.2 vs Calafiori 4.8, same club and fixture). The fixed
# harness (PR #80) showed no accuracy gain from 0.5 and a worse captain hit-rate.
# The previous 0.5 runs in shadow; monitor_report decides after 3 GWs.
PROJ_EP_NEXT_BLEND_WEIGHT = 0.0  # [untested] was 0.50; live shadow comparison from GW12
PROJ_DGW_EXTRA_FIXTURE_DISCOUNT = 0.65   # [untested] DGW extra fixture counts as 65% of a normal fixture
PROJ_INJURY_FUTURE_GW_FADE = 0.50        # [untested] Future GW injury discount fades by 50% per GW

PROJ_NEUTRAL_TEAM_PPG = 1.5  # [untested]
PROJ_HOME_MULT_HOME = 1.06  # [untested]
PROJ_HOME_MULT_AWAY = 0.94  # [untested]
PROJ_FDR_STRENGTH = 1.0  # [untested] scales how far the baseline leg's fixture-difficulty multiplier swings from 1.0; 1.0 = today. Does not touch the xG leg (ratings/venue).
PROJ_OPP_FORM_FACTOR = 0.12  # [untested]
PROJ_OPP_FORM_MIN = 0.86  # [untested]
PROJ_OPP_FORM_MAX = 1.14  # [untested]
PROJ_TEAM_FORM_FACTOR = 0.08  # [untested]
PROJ_TEAM_FORM_MIN = 0.90  # [untested]
PROJ_TEAM_FORM_MAX = 1.12  # [untested]

# -----------------------------
# Captain tuning
# -----------------------------
CAPTAIN_POSITION_MULTIPLIER = {
    "FWD": 1.16,
    "MID": 1.12,
    "DEF": 0.92,
    "GKP": 0.85,
}  # [untested]
CAPTAIN_PREMIUM_PRICE_FLOOR = 9.0  # [untested]
CAPTAIN_PREMIUM_PRICE_BONUS_PER_M = 0.10  # [untested]
CAPTAIN_FORM_CEILING_WEIGHT = 0.04  # [untested]
CAPTAIN_SET_PIECE_PENALTY_WEIGHT = 0.55  # [untested]
# Armband tilt per FDR step from neutral 3: captaincy is a ceiling game — a
# D4/D5 fixture crushes haul probability more than mean xPts, so a near-tie
# resolves toward the easier fixture. ±0.35/step only flips close calls.
CAPTAIN_FIXTURE_DIFFICULTY_WEIGHT = 0.35  # [untested]

# -----------------------------
# Transfer recommender tuning
# -----------------------------
TRANSFER_ATTACK_BONUS = {
    "FWD": 0.70,
    "MID": 0.55,
    "DEF": 0.12,
    "GKP": 0.0,
}  # [untested]

TRANSFER_BASE_PPG_WEIGHT = 0.58  # [untested]
TRANSFER_BASE_FORM_WEIGHT = 0.42  # [untested]
TRANSFER_CONSISTENCY_TOTAL_POINTS_WEIGHT = 0.14  # [untested]
TRANSFER_CONSISTENCY_MINUTES_WEIGHT = 0.34  # [untested]
TRANSFER_CONSISTENCY_TOTAL_POINTS_SCALE = 120.0  # [untested]
TRANSFER_CONSISTENCY_MINUTES_TARGET = 1800.0  # [untested]
TRANSFER_HOT_FORM_WEIGHT = 0.52  # [untested]
TRANSFER_HOT_PPG_WEIGHT = 0.26  # [untested]
TRANSFER_HOT_MOMENTUM_WEIGHT = 0.10  # [untested]
TRANSFER_HOT_SELECTED_WEIGHT = 0.12  # [untested]
TRANSFER_HOT_SELECTED_SCALE = 10.0  # [untested]
TRANSFER_HOT_SCORE_BLEND = 0.30  # [untested]
TRANSFER_KEEP_CAPTAIN_PENALTY = 2.5  # [untested]
TRANSFER_KEEP_VICE_PENALTY = 1.5  # [untested]
TRANSFER_MIN_SCORE_GAIN = 0.60  # [untested]
TRANSFER_MAX_MOVES = 5  # [untested]
TRANSFER_DEFAULT_HOT_TOPN = 5  # [untested]

# Set-piece duty in the transfer score, per GW of the horizon. Penalties are
# deliberately absent: the first-choice taker already carries
# PROJ_PENALTY_TAKER_UPLIFT inside xPts, and the old flat +4.2 (3.1 + 1.1
# primary bonus) on top of a ~5 xPt single-GW base ranked a £4.9m pen taker
# above a £7.8m midfielder with +0.8 xPts (GW8 2026-27, Rudoni over Mbeumo).
TRANSFER_SET_PIECE_PER_GW = {
    "direct_free_kicks": {1: 0.15, 2: 0.05},
    "corners_indirect": {1: 0.10, 2: 0.03},
}  # [untested] replaced TRANSFER_SET_PIECE_WEIGHTS / _PRIMARY_BONUS on 2026-10-22

TRANSFER_SELL_STARTER_BOOST = 1.25  # [untested]
TRANSFER_SELL_BENCH_PENALTY = 1.55  # [untested]
TRANSFER_SELL_GKP_PENALTY = 1.8  # [untested]
TRANSFER_SELL_PREMIUM_PRICE_FLOOR = 8.0  # [untested]
TRANSFER_SELL_PREMIUM_BOOST = 0.32  # [untested]
TRANSFER_SELL_INJURY_BOOST = 3.8  # [untested]

TRANSFER_BUY_PREMIUM_PRICE_FLOOR = 8.5  # [untested]
TRANSFER_BUY_PREMIUM_BONUS = 0.26  # [untested]
TRANSFER_BUY_OWNERSHIP_BONUS = 0.08  # [untested]
TRANSFER_BUY_AVAILABILITY_WEIGHT = 0.9  # [untested]
TRANSFER_MIN_SCORE_GAIN_BENCH = 0.85  # [untested]
TRANSFER_MIN_SCORE_GAIN_GKP = 1.05  # [untested]
TRANSFER_GUARDRAIL_INJURY_OVERRIDE = 2.5  # [untested]
TRANSFER_BEAM_WIDTH = 8  # [untested]
TRANSFER_BEAM_SELLERS = 8  # [untested]
TRANSFER_BEAM_BUYERS = 6  # [untested]

# --- Horizon planner injury gate (src/transfer_planner.py) ---
# A squad player in the likely first-GW XI with one of these statuses is
# force-sold ahead of the normal greedy roll/spend decision, even if the
# best replacement's gain is below TRANSFER's min_gain threshold.
TRANSFER_PLANNER_RED_FLAG_STATUSES = ("i", "s", "u")  # [operational]
# chance_of_playing_next_round at/below this also forces a sell (e.g. 0 == ruled out).
TRANSFER_PLANNER_RED_FLAG_MAX_CHANCE = 0.0  # [untested]

# --- Early-season shrinkage (src/projections.py) ---
# FPL's ppg/form over 1-3 games otherwise get taken at face value: a 4.1m
# defender with two clean sheets (ppg 10.0) projects like a premium and the
# transfer planner chases him instead of rolling. Shrink each player's blended
# baseline toward slope[element_type] × price_m, weighted by finished
# gameweeks; fades as the season accumulates evidence. 0 disables.
PROJ_SHRINKAGE_GAMES = 2.5  # [tuned] was 5.0. Live-season replay 2026-10-26 (docs/calibration/2026-10-26-live-replay.md; GW8 parity 0.026 mean |diff|, corr 0.999): as-of rerun (knowledge file off): 1-GW tune MAE 1.223 -> 1.216, 5-GW MAE 4.94 -> 4.81, 5-GW band bias 1.53 -> 1.37; MID £8m+ bias roughly unchanged (0 would cut more error but worsen it). User chose the half step; previous value runs in shadow (PROJ_SHADOW_OVERRIDES)
PROJ_PRICE_PRIOR_SLOPE = {1: 0.55, 2: 0.50, 3: 0.45, 4: 0.42}  # [untested] element_type -> prior ppg per £1m

# First-choice penalty takers are worth ~a penalty every 3 games on top of
# open play; ppg/form only sees that historically and shrinkage dilutes it
# early season. Applied AFTER shrinkage so the duty survives a quiet sample.
# The xG shadow model prices this properly — this is the baseline's stand-in
# until that model earns its backtest win.
PROJ_PENALTY_TAKER_UPLIFT = 0.45  # [untested] xPts/GW for penalties_order == 1; 0 disables

# --- Positional bar for spending a free transfer (src/transfer_planner.py) ---
# A GKP/DEF swap must clear a higher multiple of min_gain before it beats
# rolling: back-line moves swing fewer real points, and a banked FT is worth
# more than a sideways defender trade. Injury-forced sells bypass this.
TRANSFER_PLAN_POS_GAIN_MULT = {"GKP": 2.0, "DEF": 2.25, "MID": 1.0, "FWD": 1.0}  # [untested]

# XI-aware horizon planning (src/transfer_planner.py): a bench seller's swap
# only credits the points the buyer would add by displacing the weakest
# same-position XI member — upgrading a player who stays on the bench is
# worth nothing, so the planner stops burning transfers (or hits) on subs.
TRANSFER_PLAN_XI_AWARE = True  # [flag]

# One clear recommendation (user product rule, 2026-09-04): the headline plan
# names at most one move per GW and never funds moves with hits. The verdict
# explicitly compares moving now vs rolling for an extra transfer next week;
# injury urgency is the only bypass.
TRANSFER_PLAN_ALLOW_HITS = False  # [flag]
# Upper bound per GW; with MOVES_FOLLOW_FT the effective cap is the free
# transfers actually banked that week (2 FT -> up to 2 moves, never hits).
TRANSFER_PLAN_MAX_MOVES_PER_GW = 2  # [untested]
TRANSFER_PLAN_MOVES_FOLLOW_FT = True  # [flag]

# Runner-ups (2026-09-16): how many "next best swap per other squad player"
# candidates verdict_detail.runner_ups keeps, ranked by horizon gain. Purely
# informational (the "Also considered" list) -- never changes which move the
# planner recommends.
TRANSFER_PLAN_RUNNER_UPS = 5  # [untested]

# Head-to-head hedge nudge: buying a player who faces one of your own
# GKP/DEF<->attacker pairs that gameweek cap the pair's joint ceiling (your
# striker scoring kills your defender's clean sheet). Expected points don't
# change, so this is a preference, and the product's stance (2026-09-17, set
# by the user) is that transfers should REDUCE direct confrontations: a buy
# that faces your own keeper/defence must beat the clean alternative by this
# many xPts to still win. Was 0.75 (tie-break only) until 2026-09-17. 0 disables.
TRANSFER_H2H_CONFLICT_PENALTY = 3.0  # [untested] xPts per directly-opposed own player

# The display slider is the planner horizon. "1 GW" ranks moves on this
# week alone (the roll-vs-move comparison needs a next week and is skipped;
# the card then shows only the this-GW gain). The 3-GW default is unchanged.
# Was a hard floor of 3 until 2026-09-17: users read the slider as "best move
# for this week" and a 3-GW ranking contradicted the "+x this GW" number.
TRANSFER_PLAN_MIN_HORIZON_GWS = 1  # [untested]

# The planner's gain bar (min_gain) was tuned as "+2.0 xPts over a 3-GW
# horizon". Gains scale with the number of GWs summed, so the bar must too:
# effective bar = MIN_GAIN × horizon / REF_GWS. 3-GW default unchanged (2.0);
# 1 GW → 0.67; 8 GW → 5.3. Positional multipliers still apply on top.
TRANSFER_PLAN_MIN_GAIN = 2.0  # [untested]
TRANSFER_PLAN_MIN_GAIN_REF_GWS = 3  # [untested]

# Preference (not xPts): when swaps score within noise of each other, sell the
# player with availability risk first. Bonus added to a candidate's SELECTION
# score only — reported gains stay honest. Scaled by risk: an "i/s/u" status
# counts as risk 1.0; a doubtful player counts (100 - chance)/100 × 2, capped
# at 1.0 (75% chance → 0.5). 0 disables; the frontend toggle sends
# prioritize_injured=false to disable per request.
TRANSFER_PLAN_INJURED_SELL_BONUS = 1.0  # [untested]

# -----------------------------
# Strategy recommendation tuning
# -----------------------------
STRATEGY_MIN_GAIN_PER_TRANSFER_GW1 = 1.4  # [untested]
STRATEGY_MIN_GAIN_PER_TRANSFER_MULTI = 1.1  # [untested]
STRATEGY_CHIP_BENCH_BOOST_MIN_XPTS = 15.0  # [untested]
STRATEGY_CHIP_TRIPLE_CAPTAIN_MIN_XPTS = 10.0  # [untested]
STRATEGY_MAX_BENCH_MOVES = 6  # [untested]

# -----------------------------
# Chip plan tuning (src/chip_advisor.py — chip timing planner)
# -----------------------------
CHIP_PLAN_CACHE_TTL_S = 900.0   # [operational] /chips/plan result cache; a build costs minutes of CPU
CHIP_PLAN_HORIZON_GWS = 8       # [tuned] model zone: full EV math over this many GWs
# H2 (2026-10): the Wildcard EV is netted against a no-chip transfer plan. Off
# = the legacy baseline (hits allowed, 3 moves/GW, flat 2.0 bar over the full
# horizon). On = the headline-plan settings the user is actually shown
# (TRANSFER_PLAN_ALLOW_HITS / MAX_MOVES_PER_GW / scaled_min_gain). Behaviour
# change → stays off until 4.0/4.1 can measure it.
CHIP_PLAN_BASELINE_HEADLINE_SETTINGS = True  # [flag] on since 2026-10-26: the wildcard is judged against the plan the user is shown (calibration spec overrides the wait-for-parity note above)
CHIP_PLAN_WC_PRESET = "balanced"  # [operational] the preset draft the chip planner scores for the wildcard verdict
CHIP_PLAN_MIN_EV = {            # below this, "hold" beats playing the chip
    # Live spot-check (2026-09-02, entry 107342, GW3-10, no DGWs announced):
    # captain xPts clustered 9.9-13.5 and bench xPts clustered 5.2-6.4 every
    # single week with no DGW in sight — the old 3.0/5.0 floors cleared on
    # nearly every candidate GW, which isn't "hold absent a DGW." Raised both
    # well above the observed no-DGW ceiling so a flat threshold does the
    # DGW-detection job the scoring functions don't do themselves.
    "triple_captain": 15.0,
    "bench_boost": 10.0,
    # free_hit: unchanged. The real fix for FH firing on every ordinary week
    # was CHIP_PLAN_FH_MIN_BLANKING (structural — suppresses non-blank GWs
    # before this floor is even checked), not this number. No live blank-GW
    # data was available this session to re-validate 8.0 specifically; it's a
    # reasonable secondary floor for a genuine blank week and is flagged for
    # a follow-up backtest rather than guessed at here.
    "free_hit": 8.0,
    # wildcard: re-tuned after making score_wildcard budget-aware (was
    # comparing against an unbudgeted top-15, no team cap — live spot-check
    # showed a squad-value-blind "optimal" of +281.7 xPts/5GW that included
    # e.g. 4 Hull players). The budget-constrained rebuild against the same
    # entry roughly halved that to +109.56 xPts/5GW — real progress, but the
    # corrected number is still visibly contaminated by a residual
    # projections-engine outlier: CHIP_PLAN_XPTS_CLAMP (9.0/GW) caps the
    # worst offenders, but several genuinely strong players are *also*
    # clamped to that same ceiling, so a clearly-wrong cheap cluster (3 Hull
    # City defenders, all pinned at the clamp) reads as equally valuable as
    # Haaland/Saka and gets picked on price alone. That's a data-quality bug
    # (tracked separately, needs an upstream projections fix), not a real
    # 31%-of-squad edge. Raised well above the observed (still-noisy) ceiling
    # so WC reads "hold" rather than nudging "play now" off a contaminated
    # GW3 number, while staying reachable for a genuinely severe gap once
    # the projections bug is fixed and/or a real one shows up later.
    # 2026-10-26 recalibration (calibration spec part 4): the wildcard is now netted
    # against the squad the headline transfer plan would hold each GW, over the same
    # 5-GW window, scored on the Balanced preset draft — the old 120 stopgap (set when
    # the baseline was a hits-allowed 8-GW walk) became unreachable. Live GW9 runs
    # (scripts in the session scratchpad, not committed; drafts-page budget, plan buys
    # clamped): ordinary squad 5645321 peaks at +16.8 (GW9) and ~0-6 later; the same
    # squad with its 5 best players ruled out +77.8; entry 107342 +49.6. 40 = 8 pts a
    # GW over the window: above ordinary weeks, well below a broken squad. The expiry
    # ramp still lowers it towards GW19 (32/24/16/8/0 over GW15-19) — revisit against
    # chip_plan_snapshots after 2-3 GWs.
    # 2026-11-26 recalibration: the 40 above was measured while the chip planner ran
    # without the xG blend (api/chat.py passed the wrong team map, fixed in #91). On the
    # fixed numbers (GW12 live data, 42 sampled squads across overall ranks, 16 with
    # the wildcard left) ordinary squads peak at +6 to +23 over 5 GWs, median ~+10;
    # the same squads with their 5 best players ruled out median ~+24. 25 sits above
    # every ordinary squad. It is now only the early-season trigger: once the expiry
    # week is inside the model horizon the wildcard is timed through expiry instead
    # (CHIP_PLAN_WC_HOLD_MARGIN), so the expiry ramp no longer reaches it.
    "wildcard": 25.0,  # [tuned] was 40.0
}  # [untested]
CHIP_PLAN_EXPIRY_RAMP_GWS = 5   # [untested] threshold decays linearly to 0 over the last N GWs
# Wildcard timing once its expiry week is inside the model horizon: every candidate
# week is scored through expiry, and the plan waits for a later week only if that
# week beats this one by more than this many points (later weeks are projected
# further out). Not the other way round: through-expiry gains shrink each week, so
# making this week clear a margin deferred ordinary squads to GW19 (+0.6 vs +6.3 at
# GW15 when the GW12 curves were rolled forward).
CHIP_PLAN_WC_HOLD_MARGIN = 3.0  # [untested]
CHIP_PLAN_NUDGE_MIN_EV = 4.0    # [untested] floor for the next-GW nudge surface
CHIP_PLAN_FH_MIN_BLANKING = 3   # [untested] FH model-zone rec suppressed below this many squad blanks
CHIP_PLAN_XPTS_CLAMP = 9.0      # [untested] stopgap clip on WC/FH dream-squad market xPts (outlier projections bug)
# Position-aware dream-squad clamp. The flat CHIP_PLAN_XPTS_CLAMP treated a
# promoted-team DEF outlier pinned at 9.0 as equal to a genuinely elite FWD
# also pinned at 9.0, so WC drafts picked the junk on price. Legit single-GW
# ceilings differ sharply by position; flat clamp remains the fallback when a
# market has no `pos` column.
CHIP_PLAN_XPTS_CLAMP_BY_POS = {"GKP": 7.0, "DEF": 8.0, "MID": 12.0, "FWD": 13.0}  # [untested]
CHIP_PLAN_BLANK_TEAM_THRESHOLD = 14  # [untested] structural zone: <= this many teams playing = blank-heavy GW
BREAK_GAP_DAYS = 10.0           # [untested] deadline-to-deadline gap marking a post-international-break GW
CHIP_PLAN_BREAK_CONFIDENCE_MULT = 0.85  # [untested] confidence haircut on recs targeting a post-break GW
CHIP_PLAN_FH_MIN_TOUGH = 6      # [untested] squad players on tough fixtures that open the FH gate
CHIP_PLAN_FH_TOUGH_DIFFICULTY = 4.0  # [untested] ticker difficulty counting as "tough"
# Blended "squad stress" Free Hit opener (roadmap 2.1). The two hard triggers
# above are all-or-nothing: 3 blanks OR 6 players at difficulty >= 4.0. A
# squad with three unavailable starters and a hard away week trips neither.
# Per starting-XI player (pick positions 1-11; all 15 if positions are
# unknown), stress = max(blank, 1 - play_prob, tough_weight), where
# tough_weight ramps from 0 at STRESS_TOUGH_FROM (the ticker's "medium"
# ceiling) to 1 at difficulty 5. The sum (0..11) opens the FH gate at
# MIN_STRESS; the EV bar still applies afterwards. play_prob = FPL
# availability (faded past next GW like projections) x P(start) from recent
# starts (api.chat._build_context_for_entry). 0 = off: the chip plan is
# exactly the pre-2.1 behaviour. Stays off until the 4.1 evidence harness
# shows it beats holding.
CHIP_PLAN_FH_MIN_STRESS = 0.0  # [flag] 0 disables; 4.0 was the branch's hand-picked bar
CHIP_PLAN_FH_STRESS_TOUGH_FROM = 3.3  # [untested] difficulty where a fixture starts adding stress
# Benching signal: P(start) = (n * recent_start_rate + PRIOR_GWS) / (n + PRIOR_GWS)
# — presumed nailed until recent starts say otherwise (benched 3 of 3 -> 0.25).
# Skipped for a player whose FPL news changed inside the recent window: his
# missed injured GWs read as 0 starts. 0 disables the benching signal.
CHIP_PLAN_FH_BENCH_PRIOR_GWS = 1.0  # [untested]
# Difficulty→multiplier for the TC haul-prob lambda (mirrors the projection
# engine's FDR multipliers; keyed on round(difficulty)).
CHIP_PLAN_TC_DIFF_MULT = {1: 1.25, 2: 1.12, 3: 1.0, 4: 0.88, 5: 0.75}  # [untested]

# Plain-language "why is this chip on hold" guidance (2026-09-17). One line
# per chip, surfaced on every outlook/recommendation row so a fan understands
# WHY without reading the EV math. These are season priors — typical windows
# FPL managers plan around — not model output; firm them up once FPL
# announces the actual doubles/blanks for the season.
CHIP_PLAN_SEASON_PRIORS = {
    "free_hit": "the blank gameweek, usually GW29–33 (FA Cup rounds)",
    "bench_boost": "a double gameweek, usually GW24–26 or GW34–37",
    "triple_captain": "a double gameweek for your captain, usually GW24–26 or GW34–37",
    "wildcard": "a fixture swing or an injury pile-up; re-check after each international break",
}  # [operational]
# First-half chips expire at the GW{CHIP_PLAN_PHASE_SPLIT_GW} deadline — before the
# FA Cup blanks and most doubles the priors above point at. Telling a GW5 manager
# to "save the Free Hit for GW29-33" names a week their chip never reaches.
CHIP_PLAN_SEASON_PRIORS_FIRST_HALF = {
    "free_hit": (
        "a week when several of your starters blank or face tough fixtures, before the "
        f"GW{CHIP_PLAN_PHASE_SPLIT_GW} deadline — first-half blanks are rare and the chip "
        "is lost if unused"
    ),
    "bench_boost": (
        f"a double gameweek if one lands before GW{CHIP_PLAN_PHASE_SPLIT_GW}, otherwise the "
        "week your whole bench starts with good fixtures"
    ),
    "triple_captain": (
        f"your captain's best fixture before GW{CHIP_PLAN_PHASE_SPLIT_GW}, or a double "
        "gameweek if one lands"
    ),
    "wildcard": (
        f"a fixture swing or an injury pile-up before GW{CHIP_PLAN_PHASE_SPLIT_GW}; "
        "re-check after each international break"
    ),
}  # [operational]

# European midweek congestion (src/european.py). The FPL API knows nothing
# about the Champions League / Europa / Conference calendar, so the team list
# and matchday dates are user-maintained in data/models/european_calendar.json
# (same pattern as knowledge_discount.json). A team is "in a European week"
# for a GW when one of its competition's matchdays falls inside the GW's
# window (deadline -> next deadline) or in the EURO_WINDOW_BEFORE_DAYS before
# the deadline (the midweek leading into the GW: fatigue + late rotation).
CHIP_PLAN_EURO_WINDOW_BEFORE_DAYS = 5  # [untested]
CHIP_PLAN_EURO_XPTS_MULT = 0.95          # [untested] rotation/fatigue haircut on every player of a team in a European week (1.0 = off); applied to BOTH the squad and the market side of a chip comparison
CHIP_PLAN_EURO_CONFIDENCE_MULT = 0.90    # [untested] confidence haircut when the TC captain / >=EURO_BB_MIN_BENCH BB bench players are in European weeks
CHIP_PLAN_EURO_BB_MIN_BENCH = 2          # [untested] bench players in European weeks before BB confidence is cut
CHIP_PLAN_CUP_CLASH_BLANK_PROB = 0.70    # [untested] structural zone: likelihood an FA Cup clash weekend becomes a blank GW before FPL announces it

# Per-GW points distributions for chip EV (src/chip_distribution.py). The EV
# stays the mean; these describe its shape (P(return), P(haul), P(blank),
# P(chip beats its bar)). Discrete events come from the same convolution the
# player cards use (points_distribution.player_points_pmf); the goal/assist/CS
# lambdas are scaled so the pmf mean matches the engine's blended xPts minus
# the continuous share (bonus, saves, goals-conceded) that the pmf excludes.
CHIP_PLAN_DIST_CONTINUOUS_SHARE = {"GKP": 0.25, "DEF": 0.12, "MID": 0.10, "FWD": 0.10}  # [untested]
CHIP_PLAN_DIST_RETURN_AT = 6             # [untested] "return" = at least this many points in the GW
CHIP_PLAN_DIST_HAUL_AT = 10              # [untested] "haul" = at least this many points
CHIP_PLAN_DIST_BLANK_AT = 2              # [untested] "blank" = at most this many points
CHIP_PLAN_DIST_PRIOR_WEIGHT = 2.0        # [untested] pseudo-GWs of MINUTES_START_PRIOR mixed into a player's start rate
CHIP_PLAN_DIST_MINUTES_SHARE = 0.85      # [untested] E[minutes]/90 given an appearance, for the per-GW lambda
CHIP_PLAN_CS_PROB_BY_DIFF = {1: 0.50, 2: 0.42, 3: 0.33, 4: 0.25, 5: 0.18}  # [untested] per-fixture clean-sheet prob by round(difficulty)

# Fixture swing detection (src/fixture_difficulty.py -> compute_fixture_swings)
SWING_WINDOW_GWS = 3            # [untested] fixture-swing comparison window (before vs after)
SWING_MIN_DELTA = 0.8           # [untested] min avg-difficulty delta to call a swing

# -----------------------------
# Chip strategy tuning
# -----------------------------
CHIP_WILDCARD_DEFAULT_HORIZON_GWS = 5  # [untested]
# Own GK/DEF facing own attackers in the same GW cancel each other out (a
# hedge — same mean, lower ceiling). Chip drafts dock a candidate's score by
# this much per directly-opposed own XI player, mirroring the transfer
# planner's TRANSFER_H2H_CONFLICT_PENALTY. Soft: a clearly better pick still
# survives, and surviving pairs are reported as `h2h_conflicts`.
CHIP_H2H_CONFLICT_PENALTY = 0.75  # [untested]
# Same hedge for picking the starting eleven from your own fifteen
# (optimizer.optimize_lineup; set by the user 2026-12-05 after ZN Pick started
# Ajer against his own Haaland). Each own GK/DEF in the eleven facing an own
# MID/FWD this GW costs this much when choosing between elevens: a close
# alternative is preferred, a clearly better player still starts and the pair
# is reported as `h2h_conflicts`. Never changes the reported points. 0 disables.
LINEUP_H2H_CONFLICT_PENALTY = 0.75  # [untested] xPts per directly-opposed pair
# Chip-draft availability: injured/suspended/unavailable never enter the
# market (XI or bench); bench fodder additionally prefers players with at
# least this many season minutes — cheap is fine, ghosts are not. Soft
# preference, not a hard filter: a thin market still builds.
CHIP_MARKET_EXCLUDE_STATUS = ("i", "s", "u")  # [operational]
CHIP_BENCH_MIN_MINUTES = 90.0  # [untested]
# Bench diversity: prefer a distinct-team bench body over a duplicate when one
# exists at (cheapest + this margin). 0.0 = only free swaps, never pay extra.
CHIP_BENCH_DIVERSITY_MAX_EXTRA_M = 0.0  # [untested]
# Soft attacker-stack limit: from this many same-team attackers already in the
# XI, the next one is docked the penalty — stacking survives only when the
# stacked player is clearly better than the spread alternative.
CHIP_ATTACKER_STACK_SOFT_LIMIT = 2  # [untested]
CHIP_ATTACKER_STACK_PENALTY = 0.6  # [untested]
# Differential draft mode: dock a candidate's score by weight × ownership so
# near-equal low-owned players displace the template. 0.35 → a 50%-owned
# player loses ~17.5% of its score; mini-league differentiation, off by default.
CHIP_DIFF_OWNERSHIP_WEIGHT = 0.35  # [untested]
# Stack odds annotation (src/stack_odds.py): joint return/blank odds for
# same-team attacker stacks in a draft XI. Slots ≈ scorer + assister per goal.
CHIP_STACK_ODDS_MIN = 2  # [untested]
CHIP_STACK_SLOTS_PER_GOAL = 2.0  # [untested]
# Same FPL rule, enforced by the transfer recommender. Was only ever a
# getattr fallback in src/recommender.py.
CHIP_SQUAD_SHAPE = {
    "GKP": 2,
    "DEF": 5,
    "MID": 5,
    "FWD": 3,
}  # [untested]
CHIP_UPGRADE_MAX_ITERS = 320  # [untested]
CHIP_WILDCARD_GW_WEIGHTS = [1.0, 0.95, 0.9, 0.86, 0.82, 0.78, 0.74, 0.7]  # [untested]
CHIP_WILDCARD_DGW_BONUS_PER_EXTRA_FIXTURE = 1.25  # [untested]
CHIP_WILDCARD_DGW_XPTS_WEIGHT = 0.12  # [untested]
CHIP_WILDCARD_LATE_DGW_WEIGHT_STEP = 0.08  # [untested]
CHIP_WILDCARD_SHORT_HORIZON_DGW_MULTIPLIER = 1.4  # [untested]
CHIP_WILDCARD_PREMIUM_ATTACKER_FLOOR = 8.5  # [untested]
CHIP_WILDCARD_PREMIUM_ATTACKER_BASE_BONUS = 0.8  # [untested]
CHIP_WILDCARD_CAPTAINCY_WEIGHT = 0.32  # [untested]
CHIP_WILDCARD_CAPTAIN_PLAUSIBLE_RATIO = 0.85  # [untested] a player is a plausible captain in a GW when his xPts reach this share of the best MID/FWD xPts in the market that GW; the captaincy bonus is scaled by the share of horizon GWs where he is (Palmer 4.07 vs Haaland 6.64 at GW9 earns none)
CHIP_WILDCARD_MIN_PREMIUM_CAPTAINS = 1  # [untested]
CHIP_WILDCARD_PREMIUM_CAPTAIN_PRICE_FLOOR = 10.5  # [untested]
CHIP_WILDCARD_PREMIUM_CAPTAIN_POSITIONS = ["MID", "FWD"]  # [operational]

# --- wildcard v2 (docs/superpowers/specs/2026-10-22-wildcard-v2-design.md) ---
# Objective split (spec 4.4): bench score counts at this weight next to the XI.
CHIP_WILDCARD_BENCH_WEIGHT = 0.15  # [untested]
CHIP_WILDCARD_BENCH_BUDGET_MAX_M = 17.5  # [untested] cap on the four bench slots (roles mode)
# Availability gate (spec 4.4): share of team games started this season.
CHIP_BENCH_START_SHARE = 0.85  # [untested]
CHIP_XI_START_SHARE = 0.70  # [untested] default when a preset gives no xi_start_share
# DC-midfielder bench role: P(reaching rules.OUTPUT_DC_THRESHOLD) per game.
CHIP_BENCH_MID_DC_PROB = 0.5  # [untested]
# Bench keeper choice among the cheapest playing keepers: "xpts" = the one who adds
# most over the horizon as a rotation partner (sum over GWs of the better keeper's
# xPts); "home_away" = the legacy count of weeks at home while the starter is away
# (GW13 2026-27: it took Rushworth 14.2 xPts/5GW over Kinsky 19.1 at the same price).
CHIP_BENCH_GK_MODE = "xpts"  # [untested]
CHIP_BENCH_GK_ROTATION_PRICE_SLACK = 0.5  # [untested] £m above the cheapest playing keeper the bench may spend for a home/away rotation partner
CHIP_BENCH_MID_DC_MIN_PROB = 0.25  # [untested] below this a MID is not a DC body; bench falls back to the cheapest
# Same-team defensive correlation (spec 4.5). GK counts as DEF for the cap;
# the cap lifts for teams whose xG defence rating ranks <= ELITE_DEF_RANK.
CHIP_WILDCARD_MAX_DEF_PER_TEAM = 2  # [untested]
CHIP_WILDCARD_ELITE_ATT_RANK = 4  # [untested] top-N attack rating counts as an elite club for the per-club cap
CHIP_WILDCARD_ELITE_DEF_RANK = 4  # [untested]
# Index = defenders/GKs already drafted from that team; last entry repeats.
CHIP_WILDCARD_SAME_TEAM_DEF_PENALTY = [0.0, 0.0, 0.20]  # [untested] score multiplier haircut on the Nth defensive body (GKP+DEF) from one club: a double-up on a strong defence is free, a triple is cut 20%. Was [0, .15, .30]: the 15% on the second body let the keeper block his own defenders (GW8 2026-27, Raya vs Calafiori/Gabriel)
# Small-sample guard: teams with fewer rated matches shrink toward the price prior.
CHIP_WILDCARD_MIN_TEAM_MATCHES = 8  # [untested]
# Trend (spec 4.3): slope of per-90 xGI (attackers) / xGC + DC rate (defence).
CHIP_WILDCARD_TREND_WINDOW = 6  # [untested]
CHIP_WILDCARD_TREND_CLIP = 0.5  # [untested]
CHIP_WILDCARD_TREND_WEIGHT = 0.0  # [untested] was 1.0 until 2026-11-29: an add-on in arbitrary units on top of xPts, never shown to add real points; off until the variant replay (scripts/wildcard_variant_replay.py) says otherwise
CHIP_WILDCARD_TREND_SHRINK_GAMES = 6.0  # [untested]
# Injury prior (spec 4.6) from the status-history CSV the refresh appends.
CHIP_WILDCARD_INJURY_PRIOR_WEIGHT = 1.0  # [untested]
CHIP_WILDCARD_INJURY_PRIOR_SHRINK_GWS = 6.0  # [untested]
CHIP_WILDCARD_STATUS_HISTORY_PATH = "data/processed/fpl/status_history.csv"  # [operational]
# Position-aware upside (spec 4.7): ep_goals + ep_assists + ep_dc + ep_saves.
CHIP_WILDCARD_UPSIDE_WEIGHT = 0.0  # [untested] was 0.3 until 2026-11-29: goals, assists, DC and saves are already inside xPts, so this counted them twice
# "Premium" for the preset counts: price >= CHIP_WILDCARD_PREMIUM_CAPTAIN_PRICE_FLOOR,
# OR among the TOP_N most expensive available attackers when fewer than the
# preset needs clear the absolute floor (a thin premium market must not make
# "exactly 3 premiums" infeasible).
CHIP_WILDCARD_PREMIUM_TOP_N = 8  # [untested]
# Gems preset ownership constraint (spec 4.8).
CHIP_WILDCARD_GEM_OWNERSHIP_MAX = 10.0  # [untested] selected_by_percent
CHIP_WILDCARD_GEM_MIN_XI = 6  # [untested]
# Presets are hard structural constraints, not weights (spec 4.8), plus one
# `max_per_team` applies to elite clubs (top CHIP_WILDCARD_ELITE_DEF_RANK defence
# or top CHIP_WILDCARD_ELITE_ATT_RANK attack); `max_per_team_other` to the rest.
# soft term: `ownership_weight` (score per ownership point, template
# protection — 0.03 x 55% owned = +1.65 over the horizon). 0 everywhere since
# 2026-11-29 (was 0.02 / 0.03 / 0): popularity is not points. `formation`
# is the DEF/MID/FWD shape of the XI pick (plus one GK); the bench completes
# the 15 to 2/5/5/3.
# Free formation: build each preset under every shape below and keep the best
# objective, instead of only the preset's own `formation`. Off: it multiplies the
# build time (a chip plan already takes minutes on the shared vCPU) and leans on
# the defender projections; turn on after the variant replay and a timing check.
CHIP_WILDCARD_FREE_FORMATION = False  # [flag]
CHIP_WILDCARD_FORMATIONS = [(3, 4, 3), (3, 5, 2), (4, 3, 3), (4, 4, 2), (4, 5, 1), (5, 2, 3), (5, 3, 2), (5, 4, 1)]  # [operational]
CHIP_WILDCARD_PRESET_ORDER = ["aggressive", "balanced", "gems"]  # [operational]
CHIP_WILDCARD_PRESETS = {
    "aggressive": {
        "label": "Aggressive",
        "premiums_exact": 3, "premiums_max": None,
        "bench_mode": "enablers", "bench_budget_max_m": 17.0, "gem_min_xi": 0,
        "max_def_per_team": 2, "max_per_team": 3, "max_per_team_other": 2,
        "captaincy_mult": 1.5, "trend_mult": 1.0, "xi_start_share": 0.70,
        "ownership_weight": 0.0, "formation": (3, 5, 2),
    },
    "balanced": {
        "label": "Balanced",
        "premiums_exact": 2, "premiums_max": None,
        "bench_mode": "roles", "bench_budget_max_m": 17.5, "gem_min_xi": 0,
        "max_def_per_team": 2, "max_per_team": 3, "max_per_team_other": 2,
        "captaincy_mult": 1.0, "trend_mult": 1.0, "xi_start_share": 0.80,
        "ownership_weight": 0.0, "formation": (3, 4, 3),
    },
    "gems": {
        "label": "Gems",
        "premiums_exact": None, "premiums_max": 1,
        "bench_mode": "enablers_gem", "bench_budget_max_m": 17.0, "gem_min_xi": 6,
        "max_def_per_team": 2, "max_per_team": 2, "max_per_team_other": 2,
        "captaincy_mult": 0.0, "trend_mult": 2.0, "xi_start_share": 0.85,
        "ownership_weight": 0.0, "formation": (4, 4, 2),
    },
}  # [operational]

# ---------------------------------------------------------------------------
# xG expected-points model (fixture_difficulty / minutes_model / output_model)
# These feed src/expected_points.py, which produces a parallel `xpts_model_*`
# column that project_elements_next_gws blends in via PROJ_MODEL_BLEND_WEIGHT.
# ---------------------------------------------------------------------------

# --- fixture_difficulty.py: xG-based team strength ---
FDR_XG_HALFLIFE_DAYS = 60.0          # [untested] exponential time-decay half-life on team-match xG samples
FDR_XG_SHRINKAGE_MATCHES = 6.0       # [untested] pseudo-matches of league-average prior (shrinks thin samples)
FDR_HOME_XG_MULT = 1.10              # [untested] home attacking boost when projecting a fixture's xG
FDR_AWAY_XG_MULT = 0.92              # [untested] away attacking penalty
FDR_RATING_MIN = 0.50                # [untested] clamp on attack/defense rating multipliers
FDR_RATING_MAX = 1.80  # [untested]

# --- Availability-adjusted team strength (2026-10-26 calibration spec, part 2) ---
# A doubtful or missing key player weakens his team by his share of its recent
# output: attack by (xG + xA) share, defence by keeper/defender minutes share.
# That lowers his team's ratings (opponents' fixtures get easier) and, because a
# player's own team attack is baked into his per-90 rates, a teammate multiplier
# on the other MID/FWD players' final xPts. No history can backtest it; it ships
# with the previous model in shadow (plan 1's rollback rule).
AVAIL_ENABLED = True  # [flag]
AVAIL_SHARE_WINDOW_MATCHES = 6  # [untested] team matches the output shares are measured over
AVAIL_ATTACK_IMPACT = 0.6  # [untested] share of a missing player's attacking output the team loses (replacements cover the rest)
AVAIL_DEF_IMPACT = 0.3  # [untested] defence-rating increase (weaker) per unit of missing defensive minutes share
AVAIL_TEAMMATE_IMPACT = 0.5  # [untested] teammates' xPts drop per unit of missing attacking share
AVAIL_TEAMMATE_FLOOR = 0.85  # [untested] teammate multiplier never goes below this, however many are out
AVAIL_DOUBT_DEFAULT_CHANCE = 0.5  # [untested] play probability for a doubtful player with no published chance
FDR_LEAGUE_AVG_XG_FALLBACK = 1.40    # [untested] per-team per-match league-average xG when data is thin
FDR_KNOWLEDGE_DISCOUNT_PATH = "data/models/knowledge_discount.json"  # [operational]
# Player-level knowledge (news/injury) for the squad picker.
PLAYER_KNOWLEDGE_PATH = "data/models/player_knowledge.json"  # [operational]
# Last /admin/refresh receipt (phase 3.1); read by /admin/data-status. Lives on
# the volume next to the other runtime-written models files, never tracked.
REFRESH_STATUS_PATH = "data/models/refresh_status.json"  # [operational]
# /admin/data-status thresholds (phase 3.2). Refresh runs every 6h, so 9h
# means one missed run turns the status red; the others bound the optional
# sources that only warn.
DATA_STATUS_REFRESH_MAX_AGE_H = 9  # [operational]
DATA_STATUS_KNOWLEDGE_DISCOUNT_STALE_DAYS = 14  # [operational]
DATA_STATUS_NEWS_STALE_DAYS = 7  # [operational]
PLAYER_KNOWLEDGE_STALE_DAYS = 10  # [untested]

# News corpus (Approach B: RSS refresh routine -> news_digest reads this dir).
NEWS_KB_DIR = "kb/auto/news"  # [operational]
NEWS_MAX_AGE_DAYS = 14   # [untested] digest only items this fresh; prune older md
NEWS_FEEDS = [           # RSS sources (verified live 2026-07-26)
    {"source": "sportsmole.co.uk", "url": "https://www.sportsmole.co.uk/football/rss.xml"},
    {"source": "football-talk.co.uk", "url": "https://football-talk.co.uk/feed/"},
    {"source": "betting.betfair.com", "url": "https://betting.betfair.com/football/rss.xml"},
]  # [operational]

# Cross-season carryover (season-start cold start). At a new season's launch there
# is no current-season xG, so ratings start from the prior season's frozen seed
# (regressed toward the mean) and the live signal takes over as matches accrue.
FDR_RATINGS_SEED_PATH = "data/models/team_ratings_seed.json"  # [operational]
MINUTES_INSEASON_SHRINK_PSEUDO = 1.0 # [untested] pseudo-matches of 0.5 starts mixed into in-season p_start (small-sample damping)
FDR_CS_PRIOR_WEIGHT = 0.35           # [untested] blend of clean-sheet-implied defense into the carryover rating (0 = off)
FDR_CS_PRIOR_MIN_MATCHES = 6.0       # [untested] GK starts needed before the CS record counts as signal (guards season-reset stats)
FDR_CARRYOVER_PRIOR_MATCHES = 8.0    # [untested] pseudo-matches of weight given to the prior-season seed
FDR_CARRYOVER_REGRESSION = 0.30      # [untested] regress the prior-season rating this far toward 1.0 (mean)
# Promoted teams have no top-flight xG and no seed: assume a weak default until games arrive.
FDR_PROMOTED_DEFAULT_ATTACK = 0.82  # [untested]
FDR_PROMOTED_DEFAULT_DEFENSE = 1.20  # [untested] >1 => concedes more xG than average (weaker defense)
# Difficulty bands for the fixture ticker: (max_score, label, color). Score is the
# attacking-difficulty a team faces (higher = harder), centered near 3.0 like FPL's FDR.
FDR_TICKER_BANDS = [
    [2.2, "very_easy", "#1a9850"],
    [2.7, "easy", "#66bd63"],
    [3.3, "medium", "#fee08b"],
    [3.8, "hard", "#f46d43"],
    [9.9, "very_hard", "#d73027"],
]  # [untested]

# --- minutes_model.py: P(start) + expected minutes ---
MINUTES_HALFLIFE_GWS = 5.0           # [untested] decay half-life (in GWs) on start/minutes history
MINUTES_START_PRIOR = 0.55           # [untested] prior P(start) for players with no history
MINUTES_PRIOR_WEIGHT = 0.5           # [untested] pseudo-GWs of prior weight (shrinks thin samples); was 2.0, which with the decayed window left 7/7 starters at P(start) 0.86 vs observed 0.96 (GW1-7 2026-27)
MINUTES_E_MIN_GIVEN_START = 82.0     # [untested] assumed E[minutes | started] with no history
MINUTES_CAMEO_MINUTES = 22.0         # [untested] assumed E[minutes | sub appearance]
MINUTES_SUB_APP_PROB = 0.45          # [untested] P(appear | did not start) baseline
MINUTES_P60_GIVEN_START = 0.86       # [untested] P(>=60 min | started) prior; blended with the player's own decayed rate
MINUTES_STATUS_AVAILABILITY = {      # hard availability cap by FPL status code
    "a": 1.0, "d": 0.5, "i": 0.0, "s": 0.0, "u": 0.0, "n": 0.0,
}  # [untested]

# --- output_model.py: xG-based structural points ---
OUTPUT_XG_HALFLIFE_DAYS = 75.0       # [untested] decay half-life on player per-90 xG/xA samples
OUTPUT_MIN_MINUTES_TRUST = 270.0     # [untested] minutes before a player's own rates are trusted over position prior
OUTPUT_SAVES_PER_XGA = 2.0           # [untested] rough expected saves per unit opponent xG (GKP)
# Keeper-specific shot-stopping volume. The flat OUTPUT_SAVES_PER_XGA gives every
# keeper the same save rate; this scales it by the keeper's own saves_per_90
# relative to the league median, shrunk toward 1.0 by minutes played.
OUTPUT_APPLY_KEEPER_SAVE_RATE = True  # [flag]
OUTPUT_SAVE_RATIO_CLAMP = (0.6, 1.6)  # [untested] a keeper cannot be 3x the league at stopping shots
OUTPUT_BONUS_PER_XGI = 0.9           # [untested] rough bonus points per expected goal involvement
# Defensive bonus: BPS from clean sheets, clearances, blocks, recoveries earns
# defenders/keepers bonus that attacking xGI misses. Bonus points per expected
# clean sheet, by position (0 for FWD).
OUTPUT_CS_BONUS_PER_CS = {"GKP": 1.0, "DEF": 1.2, "MID": 0.3, "FWD": 0.0}  # [untested]
OUTPUT_POSITION_BASE_XG90 = {"GKP": 0.01, "DEF": 0.06, "MID": 0.12, "FWD": 0.30}  # [untested]
OUTPUT_POSITION_BASE_XA90 = {"GKP": 0.01, "DEF": 0.06, "MID": 0.14, "FWD": 0.16}  # [untested]
OUTPUT_MAX_GOALS_PER_GAME = 2.5      # [untested] sanity clamp on a single player's expected goals
OUTPUT_MAX_ASSISTS_PER_GAME = 2.0  # [untested]

# Defensive-contribution points (2025-26 rule): a player banks +2 for reaching a
# per-match action threshold (DEF/GKP 10, MID/FWD 12). output_model was blind to
# this scoring category, which is a chunk of why the xG model under-predicts.
# The feature is a shrunk, time-decayed per-player rate of clearing the
# threshold in 60+ minute games — backtest showed that rate is highly stable
# (H1-vs-H2 rank corr 0.88) and predicts next-game clearance better than form.
# Set-piece duty uplift. The xG model reads only per-90 history, which cannot
# know that a player has just been handed penalties. Applied to the position
# PRIOR and tapered away as a player's own minutes sample grows, since their own
# expected_goals already contains the penalties they have taken.
OUTPUT_APPLY_SETPIECE = True          # [flag] off restores exact pre-set-piece behaviour
OUTPUT_SETPIECE_PEN_XG90 = 0.11       # [untested] league-average penalty xG per 90 for a first-choice taker
OUTPUT_SETPIECE_FK_XG90 = 0.03        # [untested] direct free-kick xG per 90 for the designated taker
OUTPUT_SETPIECE_CORNER_XA90 = 0.05    # [untested] xA per 90 uplift for the primary corner taker

OUTPUT_APPLY_DC = True                # [flag] off restores exact pre-DC output_model behaviour
OUTPUT_DC_HALFLIFE_DAYS = 75.0        # [untested] decay half-life on the clearance-rate samples
OUTPUT_DC_MIN_GAMES_TRUST = 6.0       # [untested] 60'+ games before own rate is trusted over the prior
OUTPUT_DC_BASE_RATE = {"GKP": 0.0, "DEF": 0.12, "MID": 0.06, "FWD": 0.0}  # [untested] shrink prior (GKP/FWD ~never clear)

# --- blend of the xG model into the baseline projection ---
# Set from the Task 8 sweep (docs/superpowers/plans/2026-08-25-transfer-planner-v2.md
# ## Results): scripts.backtest_blend_sweep over 2025-26 GW6-29 (24 GWs), DC=True,
# Which fixture-difficulty source drives the BASELINE leg's multiplier (and
# the published diff_avg_gw{n} the captain ceiling term reads):
#   "fpl"        — FPL's official FDR (legacy; opinion-based, lags form)
#   "xg_ratings" — our xG attack/defence ratings via attack_difficulty(),
#                  continuous 1-5 (smooth multiplier, no integer rounding),
#                  knowledge_discount applied — one difficulty truth with the
#                  ticker/chips/stack-odds side.
# A/B (scripts/backtest_difficulty_ab.py, 2025-26 GW6-38, blend 0.5):
# MAE 1.902 vs 1.903 — statistical tie; captain hit 0.121→0.152, regret
# 10.97→10.88 (both within noise). Flipped on no-regression + unification:
# one difficulty truth across engine, ticker, chips, stack odds AND the
# (Dn) badges; knowledge_discount nudges now move everything consistently.
PROJ_DIFFICULTY_SOURCE = "xg_ratings"  # [tuned]

# GK fixture-sensitivity damp: fraction of the combined context multiplier's
# deviation from 1.0 that applies to GOALKEEPERS. 1.0 = legacy (full stack on
# the whole GK baseline — overstates fixture elasticity: saves + appearance
# points barely move with the opponent, only the CS share does). Tune only
# via scripts/backtest_gk_damp.py. 2026-09-12 sweep (GW6-38): GK MAE flat at
# every damp (±0.001) — the backtest is INSENSITIVE here (1-GW MAE can't see
# horizon-spread inflation; blend dilutes the leg). 0.5 shipped on scoring-
# rule arithmetic, not a backtest win: CS is ~40-50% of GK expected points,
# appearance+saves are fixture-flat — full elasticity overstated GK transfer
# gains ~2x (live case: a GK swap topped the plan at +11.6/5GW).
PROJ_GK_FIXTURE_DAMP = 0.5  # [tuned]

# -----------------------------
# Bookmaker odds (src/odds_client.py / odds_model.py)
# -----------------------------
# The market prices team news and rotation our decayed xG can't see. Implied
# per-team expected goals (de-vigged 1X2 + totals → Poisson inversion +
# supremacy split) blend into the stack-odds lambda at this weight when odds
# are available for the fixture; 0 disables. Key: ODDS_API_KEY env var
# (free tier ~500 credits/month — cache + archive protect the quota).
ODDS_LAMBDA_BLEND_WEIGHT = 0.7  # [untested]
# Market difficulty into the projections' FIRST horizon GW (and the chip
# planner's current-GW difficulty map). Odds only cover the next fixture,
# so later GWs stay pure xG ratings. 0 disables.
ODDS_DIFFICULTY_BLEND_WEIGHT = 0.5  # [untested]
ODDS_CACHE_TTL_S = 21600.0   # [operational] 6h — aligned with the data-refresh cadence
ODDS_TEAM_ALIASES = {}       # [operational] extra {fpl_name: odds_api_name} fixes if naming drifts

# weight 0.5 beat weight 0.0 on every metric (MAE -0.202/-9.47%, captain hit +0.042,
# top10 +0.029, regret -0.334), with MAE improving monotonically across the whole
# grid and no regression at any weight.
# 2026-09-10 extended sweep (0.5..1.0, GW6-38) resolved the old "top of grid,
# not a confirmed interior optimum" caveat: the bowl bottoms at 0.5-0.6
# (MAE 1.902/1.897 — noise-level apart), degrades from 0.8, and 1.0 drops
# captain hit back to baseline.
# 2026-10-22: raised to 0.7. Re-sweep (GW6-17, 1-GW MAE) 0.5=1.892 / 0.7=1.895 /
# 0.85=1.911 with captain hit equal at 0.5 and 0.7 — a tie on the only metric
# we have. The user-facing failure the 50/50 blend produced (GW8 2026-27: six
# Brighton players projected 5-8 xPts away at Liverpool off a points streak,
# xG model said 2-3.5; Forest at Ipswich the mirror image) is a multi-GW
# wildcard/transfer problem the 1-GW MAE does not measure. Do not raise past
# 0.8 (degrades); revisit with a horizon-aware backtest.
PROJ_MODEL_BLEND_WEIGHT = 0.7  # [untested] (directional sweep only) 2026-10-22 sweep (2025-26 GW6-17, 1-GW MAE): 0.5=1.892, 0.7=1.895, 0.85=1.911 — tie; 0.7 chosen so fixture/underlying outweighs recent points (user call); was 0.5 [tuned]
# Monitoring (2026-10-26 calibration spec, part 6). Bump PROJ_MODEL_VERSION on every
# projection change; when a change ships, PROJ_SHADOW_OVERRIDES holds the previous
# model's values of exactly the keys that changed, and scripts/shadow_snapshot.py
# (GitHub snapshot job) computes that previous model next to the current one so
# scripts/monitor_report.py can judge both on the same weeks.
PROJ_MODEL_VERSION = "2026-11-14.epnext0"  # [operational]
PROJ_SHADOW_MODEL_VERSION = "2026-10-26.shrink25+avail1"  # [operational]
# The previous live model: ep_next blended at 0.5. The earlier shadow (pre-calibration,
# 2026-10-22.blend70) keeps its stored rows; monitor_report groups by shadow version.
PROJ_SHADOW_OVERRIDES = {"PROJ_EP_NEXT_BLEND_WEIGHT": 0.5}  # [operational]

# --- Monitoring dashboard (spec 2026-11-05): app vs The Scout vs the owner vs real points ---
# Not the model-error monitoring above (src/monitoring.py). These drive the per-gameweek
# reports built by scripts/monitor_backfill.py; none of them changes what the app advises.
MONITOR_WINDOWS_GWS = (1, 3, 5)  # [operational] gameweeks over which a transfer or a buy list is scored
MONITOR_TRANSFER_VERDICT_WINDOW_GWS = 3  # [operational] owner's call 2026-11-05: one week is luck, five is slow
MONITOR_WILDCARD_WINDOW_GWS = 5  # [operational] a wildcard is judged over the following five gameweeks
MONITOR_ADVICE_HORIZON_GWS = 3  # [operational] the API's default horizon_gws; capture and replay use it
MONITOR_BUY_LIST_PER_POSITION = 2  # [untested] app buy list = top N of each position below
MONITOR_BUY_LIST_POSITIONS = ("DEF", "MID", "FWD")  # [operational]
MONITOR_WILDCARD_HEADLINE_PRESET = "balanced"  # [operational] must be in CHIP_WILDCARD_PRESET_ORDER
MONITOR_PARITY_MAX_MEAN_ABS_DIFF = 0.10  # [untested] replay vs stored model_xpts, same model version only
MONITOR_PARITY_MIN_CORR = 0.99  # [untested]
MONITOR_ENTRY_IDS = (107342, 5645321)  # [operational] tracked entries, 2026-27 ids (FPL reissues ids each season)
SCOUT_FEED_BASE_URL = "https://api.premierleague.com/content/premierleague/text/en"  # [operational] unofficial public feed
SCOUT_FEED_TAGS = ("franchise:fpl-scout-picks", "franchise:transfer-radar", "content-creator:The-Scout")  # [operational]
SCOUT_FEED_PAGE_SIZE = 30  # [operational] the feed caps a page at 30
SCOUT_FEED_MAX_PAGES = 4  # [operational]
SCOUT_OVERRIDES_PATH = "data/monitoring/scout_overrides.json"  # [operational]

# --- LLM specialist agents (api/chat.py) ---
# Inject the reflection agent's learned strategy rules (src/agent_memory
# strategy_rules table) into /chat/captain|transfer|chip prompts as "apply
# these". Off: the rules on record came from 2-4 GWs of a 2025-26 backtest
# (e.g. "don't captain Haaland in consecutive weeks") and "apply these" lets
# the LLM override the engine's pick — the engine decides, the LLM narrates.
# Turn on only once rules are backed by evidence (roadmap Stage 4).
AGENT_INJECT_LEARNED_RULES = False  # [flag]

# --- minutes/rotation-risk multiplier (surgical, applied in projections.py) ---
# Master flag: when True, project_elements_next_gws replaces the crude
# chance_of_playing discount with a rotation-risk multiplier. Default off so
# committed behavior is unchanged; flip True after scripts/spotcheck_minutes.py.
PROJ_APPLY_MINUTES_MODEL = False  # [tuned]
MINUTES_NAILED_START_REF = 0.85   # [tuned] prob_start at/above which a player is "nailed" (mult caps at 1.0)
MINUTES_CAMEO_POINT_VALUE = 0.30  # [tuned] value of a likely cameo relative to a start

# --- mini-league ownership-adjusted EV (src/ownership_ev.py + league_strategy.py) ---
LEAGUE_EV_RANKING = True                      # [tuned] rank candidates by differential EV (False = legacy raw-xPts sort)
LEAGUE_EV_CAPTAIN_PREMIUM_FLOOR = 85          # [untested] now_cost (tenths) floor for a "premium" captain (£8.5m)
LEAGUE_EV_CAPTAIN_DIFF_MAX_OWNERSHIP = 0.10   # [untested] alternative must be under this league ownership to flag
