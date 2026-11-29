"""Wildcard formula variants, replayed on real points. Read-only experiment.

For each gameweek, drafts the three preset squads as of that gameweek under
each variant of the wildcard objective and scores each frozen fifteen on real
points over the following five gameweeks, exactly as the monitoring dashboard
scores a wildcard (src/monitor_scoring.squad_windows: each week the eleven and
captain that week's stored pre-deadline projection would pick).

Variants (all are config overrides of the shipped engine):
  old        before 2026-11-29: trend 1.0, upside 0.3, ownership 0.02/0.03/0,
             bench keeper by home/away, fixed formation
  plain      trend, upside and ownership off; bench keeper by home/away
  new        shipped: plain + bench keeper by projected points
  new_free   new + free formation (CHIP_WILDCARD_FREE_FORMATION)

Nothing is written to the database: the script only reads player_gw_snapshots.

    PYTHONPATH=. python scripts/wildcard_variant_replay.py --gws 2-12 --entry 107342 \\
        [--snapshots-csv export.csv] [--out results.json]
Env without --snapshots-csv: SUPABASE_URL, SUPABASE_SERVICE_KEY.
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import tempfile
import time

import pandas as pd

from scripts import monitor_backfill as mb
from src import config, monitor_replay, monitor_scoring, optimizer, projections, season_replay
from src.config_overrides import config_overrides

logger = logging.getLogger("wildcard_variant_replay")

WINDOW = 5
OLD_OWNERSHIP = {"aggressive": 0.02, "balanced": 0.03, "gems": 0.0}
OLD_TERMS = {"CHIP_WILDCARD_TREND_WEIGHT": 1.0, "CHIP_WILDCARD_UPSIDE_WEIGHT": 0.3}
VARIANTS = {
    "old": {"overrides": {**OLD_TERMS, "CHIP_BENCH_GK_MODE": "home_away", "CHIP_WILDCARD_FREE_FORMATION": False},
            "old_ownership": True},
    "plain": {"overrides": {"CHIP_BENCH_GK_MODE": "home_away", "CHIP_WILDCARD_FREE_FORMATION": False},
              "old_ownership": False},
    "new": {"overrides": {"CHIP_WILDCARD_FREE_FORMATION": False}, "old_ownership": False},
    "new_free": {"overrides": {"CHIP_WILDCARD_FREE_FORMATION": True}, "old_ownership": False},
}


def build_variant(scoring, gw, horizon, budget_m, preset_name, variant):
    """→ {ids, formation} or None when no legal squad builds."""
    preset = dict(config.CHIP_WILDCARD_PRESETS[preset_name])
    if variant["old_ownership"]:
        preset["ownership_weight"] = OLD_OWNERSHIP.get(preset_name, 0.0)
    with config_overrides(variant["overrides"]):
        scored = projections.add_wildcard_scores(scoring, gw_start=int(gw), horizon_gws=int(horizon), preset=preset)
        build = optimizer.build_chip_squad(
            elements_all=scored, score_col="wildcard_score", budget_m=float(budget_m),
            max_per_team=int(preset.get("max_per_team") or config.CHIP_MAX_PER_TEAM or 3), preset=preset,
        )
    if not build.get("ok") or build.get("squad_df") is None:
        return None
    return {"ids": sorted(int(i) for i in build["squad_df"]["id"]),
            "formation": "-".join(str(n) for n in build.get("formation") or [])}


def summarise(rows):
    """Markdown: per-gameweek points and totals over complete windows."""
    df = pd.DataFrame(rows)
    out = []
    for preset in ["kept"] + list(config.CHIP_WILDCARD_PRESET_ORDER):
        sub = df[df["preset"] == preset]
        if sub.empty:
            continue
        pivot = sub.pivot_table(index="gw", columns="variant", values="points", aggfunc="first")
        played = sub.groupby("gw")["played"].first()
        pivot.insert(0, "played", played)
        out.append(f"### {preset}\n\n{pivot.to_markdown()}\n")
    done = df[df["complete"]]
    if len(done):
        tot = done.pivot_table(index="variant", columns="preset", values="points", aggfunc="sum")
        tot["n_gws"] = done.groupby("variant")["gw"].nunique()
        out.append(f"### totals over complete {WINDOW}-gameweek windows\n\n{tot.to_markdown()}\n")
    forms = df[df["variant"].isin(["new_free"])]
    if len(forms):
        out.append("### formations chosen (free variants)\n\n"
                   + forms.pivot_table(index="gw", columns=["variant", "preset"], values="formation",
                                       aggfunc="first").to_markdown() + "\n")
    return "\n".join(out)


def main(argv=None):
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--gws", default="2-12")
    ap.add_argument("--entry", type=int, default=int(config.MONITOR_ENTRY_IDS[0]))
    ap.add_argument("--snapshots-csv")
    ap.add_argument("--out", default="wildcard_variant_replay.json")
    args = ap.parse_args(argv)

    bootstrap = mb.fpl_get("bootstrap-static/")
    from src.season_history import season_label_from_bootstrap
    season = str(season_label_from_bootstrap(bootstrap))
    events = bootstrap.get("events") or []
    last_finished, current = mb.last_finished_gw(events), mb.current_gw(events)
    gws = mb.parse_gws(args.gws, events)

    if args.snapshots_csv:
        snapshots_df = pd.read_csv(args.snapshots_csv)
    else:
        sb_url, sb_key = os.environ["SUPABASE_URL"], os.environ["SUPABASE_SERVICE_KEY"]
        snapshots_df = pd.DataFrame(mb.sb_select(sb_url, sb_key, "player_gw_snapshots",
                                                 f"select=*&season=eq.{season}&order=gw,player_id"))
    if "season" in snapshots_df.columns:
        snapshots_df = snapshots_df[snapshots_df["season"].astype(str) == season]
    snapshots_by_gw = {int(g): df for g, df in snapshots_df.groupby(pd.to_numeric(snapshots_df["gw"]))}

    points_by_gw, minutes_by_gw = {}, {}
    for g in range(1, last_finished + 1):
        points_by_gw[g], minutes_by_gw[g] = mb.live_points_minutes(mb.fpl_get(f"event/{g}/live/"))

    history = mb.fpl_get(f"entry/{args.entry}/history/")
    picks_by_gw = {}
    for g in range(1, current + 1):
        try:
            picks = mb.fpl_get(f"entry/{args.entry}/event/{g}/picks/")["picks"]
            picks_by_gw[g] = [int(p["element"]) for p in sorted(picks, key=lambda p: int(p["position"]))]
        except Exception as exc:  # noqa: BLE001
            logger.info("GW%s picks: %s", g, exc)

    inputs = mb.engine_inputs(snapshots_df)
    status_dir = tempfile.mkdtemp(prefix="wc-variants-")
    from api import wildcard as wc
    horizon = int(config.CHIP_WILDCARD_DEFAULT_HORIZON_GWS)

    def score(ids, g):
        w = monitor_scoring.squad_windows(ids, g, WINDOW, snapshots_by_gw, points_by_gw, minutes_by_gw, last_finished)
        return {"points": w["points"], "played": w["played"], "complete": w["complete"]}

    rows = []
    for g in gws:
        if g not in snapshots_by_gw:
            logger.info("GW%s: no snapshot rows, skipped", g)
            continue
        state = monitor_replay.entry_state_before(g, picks_by_gw, history)
        if not state:
            logger.info("GW%s: no squad before this gameweek, skipped", g)
            continue
        t0 = time.time()
        rows.append({"gw": g, "variant": "kept", "preset": "kept", "formation": None, "ids": sorted(state["squad_ids"]), **score(state["squad_ids"], g)})
        status_path = os.path.join(status_dir, f"status_before_gw{g}.csv")
        monitor_replay.write_status_history_as_of(snapshots_df, season, g, status_path)
        horizon_gws = [g + i for i in range(horizon)]
        proj = monitor_replay.project(g, horizon, inputs)
        scoring = projections.attach_wildcard_signals(
            wc.european_haircut(proj, horizon_gws, inputs["bootstrap"]), gw_start=g,
            match_df=season_replay.cap_match_history(inputs["match_df"], g), status_path=status_path)
        for vname, variant in VARIANTS.items():
            for preset_name in config.CHIP_WILDCARD_PRESET_ORDER:
                try:
                    built = build_variant(scoring, g, horizon, state["value_m"], preset_name, variant)
                except Exception as exc:  # noqa: BLE001 - one failed build must not stop the run
                    logger.info("GW%s %s %s failed: %s", g, vname, preset_name, exc)
                    built = None
                if built is None:
                    continue
                rows.append({"gw": g, "variant": vname, "preset": preset_name, **built, **score(built["ids"], g)})
        logger.info("GW%s done in %.0fs", g, time.time() - t0)

    with open(args.out, "w") as fh:
        json.dump({"season": season, "entry": args.entry, "last_finished_gw": last_finished,
                   "model_version": str(config.PROJ_MODEL_VERSION), "rows": rows}, fh)
    print("=====RESULTS-BEGIN=====")
    print(summarise(rows))
    print("=====RESULTS-END=====")
    print("=====JSON-BEGIN=====")
    print(json.dumps(rows))
    print("=====JSON-END=====")


if __name__ == "__main__":
    main()
