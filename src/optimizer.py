import re

import pandas as pd

from . import chip_bench, config
from .chip_draft import shrink_small_sample_scores  # noqa: F401 (re-exported for tests/callers)


VALID_FORMATIONS = [
    (3, 4, 3),
    (3, 5, 2),
    (4, 3, 3),
    (4, 4, 2),
    (4, 5, 1),
    (5, 3, 2),
    (5, 4, 1),
]


CAPTAIN_POSITION_MULTIPLIER = dict(config.CAPTAIN_POSITION_MULTIPLIER)
CHIP_POS_ORDER = ["GKP", "DEF", "MID", "FWD"]


def to_number(value, default=0.0):
    """Safely parse value to float, returning default on invalid input."""
    try:
        parsed = float(pd.to_numeric(value, errors="coerce"))
        if pd.isna(parsed):
            return float(default)
        return float(parsed)
    except Exception:
        return float(default)


def _chip_shape(shape=None):
    """Return normalized 15-player shape map used for wildcard/free-hit drafts."""
    raw = shape or config.CHIP_SQUAD_SHAPE or {}
    out = {
        "GKP": int(raw.get("GKP", 2)),
        "DEF": int(raw.get("DEF", 5)),
        "MID": int(raw.get("MID", 5)),
        "FWD": int(raw.get("FWD", 3)),
    }
    return out


def _team_counts(df):
    """Count selected players per team id."""
    if df is None or df.empty or "team" not in df.columns:
        return {}
    return df["team"].astype(int).value_counts().to_dict()


def _swap_team_ok(team_counts, team_out, team_in, max_per_team):
    """Check if a same-position swap keeps the per-team cap valid."""
    team_out = int(team_out)
    team_in = int(team_in)
    if team_out == team_in:
        return True
    out_count = int(team_counts.get(team_out, 0))
    in_count = int(team_counts.get(team_in, 0))
    if out_count <= 0:
        return False
    return (in_count + 1) <= int(max_per_team)


def _is_premium_attack_row(row, premium_floor, premium_positions):
    """Return True when a row is a premium attacker/captaincy slot."""
    pos = str(row.get("pos") or "")
    price = float(to_number(row.get("price_m"), 0.0))
    return pos in set(premium_positions or []) and price >= float(to_number(premium_floor, 0.0))


def _count_premium_attackers(df, premium_floor, premium_positions):
    """Count premium attackers in a squad DataFrame."""
    if df is None or df.empty:
        return 0
    positions = set(premium_positions or [])
    price = pd.to_numeric(df.get("price_m"), errors="coerce").fillna(0.0)
    pos = df.get("pos", pd.Series("", index=df.index)).astype(str)
    return int(((pos.isin(list(positions))) & (price >= float(to_number(premium_floor, 0.0)))).sum())


def _premium_count_after_swap(selected, idx, cand, premium_floor, premium_positions):
    """Return premium-attacker count after replacing one row."""
    row = selected.loc[idx]
    count_now = _count_premium_attackers(selected, premium_floor, premium_positions)
    count_now -= int(_is_premium_attack_row(row, premium_floor, premium_positions))
    count_now += int(_is_premium_attack_row(cand, premium_floor, premium_positions))
    return int(count_now)


def _prepare_chip_market(elements_all, score_col, shape):
    """Build clean player market table with chip objective score."""
    if elements_all is None or elements_all.empty:
        return pd.DataFrame()
    if score_col not in elements_all.columns:
        return pd.DataFrame()

    cols = ["id", "web_name", "pos", "team", "team_short", "team_name", "price_m", "now_cost",
            "status", "minutes", "selected_by_percent", score_col,
            # wildcard v2 optional inputs (availability gate, bench roles, caps, upside)
            "start_share", "p_dc", "p_clean_sheet", "injury_flag", "team_def_rank", "team_att_rank",
            "team_rated_matches", "ep_goals", "ep_assists", "ep_dc", "ep_saves"]
    # Per-GW fixture strings ("H-EVE(D3)") and per-GW xPts feed the bench keeper's rotation value.
    cols += [c for c in elements_all.columns if str(c).startswith(("fixtures_gw", "xpts_gw"))]
    keep = [c for c in dict.fromkeys(cols) if c in elements_all.columns]   # a free hit's score_col is itself an xpts_gw column
    market = elements_all[keep].copy()

    # Injured / suspended / unavailable players never belong in a chip draft —
    # not in the XI and not as bench fodder. Column-guarded: engine callers
    # whose markets carry no status column are unaffected.
    if "status" in market.columns:
        excluded = tuple(config.CHIP_MARKET_EXCLUDE_STATUS)
        market = market[~market["status"].astype(str).str.lower().isin(excluded)].copy()

    market["id"] = pd.to_numeric(market.get("id"), errors="coerce")
    market["team"] = pd.to_numeric(market.get("team"), errors="coerce")
    market["price_m"] = pd.to_numeric(market.get("price_m"), errors="coerce")
    if market["price_m"].isna().any() and "now_cost" in market.columns:
        fallback = pd.to_numeric(market.get("now_cost"), errors="coerce") / 10.0
        market.loc[market["price_m"].isna(), "price_m"] = fallback.loc[market["price_m"].isna()]
    market["chip_score"] = pd.to_numeric(market.get(score_col), errors="coerce")

    market = market[
        market["id"].notna()
        & market["team"].notna()
        & market["price_m"].notna()
        & market["chip_score"].notna()
        & market["pos"].isin(list(shape.keys()))
    ].copy()
    if market.empty:
        return market

    market["id"] = market["id"].astype(int)
    market["team"] = market["team"].astype(int)
    market["price_m"] = market["price_m"].astype(float)
    market["chip_score"] = market["chip_score"].astype(float)
    market = market[market["price_m"] > 0].copy()
    market = market.sort_values(["chip_score", "price_m"], ascending=[False, True]).reset_index(drop=True)
    return market


def _apply_differential(market):
    """Differential draft mode: dock each candidate's score by
    CHIP_DIFF_OWNERSHIP_WEIGHT × ownership, so near-equal low-owned players
    displace the template. No-op when ownership data is missing."""
    if market is None or market.empty or "selected_by_percent" not in market.columns:
        return market
    w = float(config.CHIP_DIFF_OWNERSHIP_WEIGHT)
    own = (
        pd.to_numeric(market["selected_by_percent"], errors="coerce").fillna(0.0) / 100.0
    ).clip(0.0, 1.0)
    out = market.copy()
    out["chip_score"] = out["chip_score"] * (1.0 - w * own)
    return out.sort_values(
        ["chip_score", "price_m"], ascending=[False, True]
    ).reset_index(drop=True)


def _replace_row(selected, idx, cand):
    """Replace a selected row with a candidate row by index."""
    for col in selected.columns:
        if col in cand.index:
            selected.at[idx, col] = cand[col]
    return selected


def _repair_team_cap(selected, market, max_per_team):
    """Swap out overflow-team picks until team cap is respected."""
    if selected is None or selected.empty:
        return selected
    out = selected.copy().reset_index(drop=True)

    for _ in range(300):
        counts = _team_counts(out)
        overflow = [(int(t), int(c)) for t, c in counts.items() if int(c) > int(max_per_team)]
        if not overflow:
            return out

        overflow_team = sorted(overflow, key=lambda x: x[1], reverse=True)[0][0]
        over_rows = out[out["team"].astype(int) == int(overflow_team)].sort_values(
            ["chip_score", "price_m"], ascending=[True, False]
        )
        swapped = False
        selected_ids = set(out["id"].astype(int).tolist())

        for idx, row in over_rows.iterrows():
            pool = market[
                (market["pos"] == row["pos"])
                & (~market["id"].astype(int).isin(selected_ids))
                & (market["team"].astype(int) != int(overflow_team))
            ].sort_values(["price_m", "chip_score"], ascending=[True, False])
            if pool.empty:
                continue
            for _, cand in pool.iterrows():
                cand_team = int(cand["team"])
                if int(counts.get(cand_team, 0)) >= int(max_per_team):
                    continue
                out = _replace_row(out, idx, cand)
                swapped = True
                break
            if swapped:
                break

        if not swapped:
            return None
    return None


def _reduce_cost_to_budget(
    selected,
    market,
    budget_m,
    max_per_team,
    min_premium_attackers=0,
    premium_floor=0.0,
    premium_positions=None,
):
    """Downgrade picks until total squad cost fits the budget."""
    if selected is None or selected.empty:
        return None
    out = selected.copy().reset_index(drop=True)
    budget_m = float(to_number(budget_m, 100.0))

    for _ in range(500):
        cost = float(pd.to_numeric(out["price_m"], errors="coerce").fillna(0.0).sum())
        if cost <= budget_m + 1e-9:
            return out

        selected_ids = set(out["id"].astype(int).tolist())
        counts = _team_counts(out)
        best = None

        for idx, row in out.iterrows():
            pool = market[
                (market["pos"] == row["pos"])
                & (~market["id"].astype(int).isin(selected_ids))
                & (market["price_m"] < float(to_number(row.get("price_m"), 0.0)) - 1e-9)
            ].sort_values(["price_m", "chip_score"], ascending=[True, False])
            if pool.empty:
                continue

            row_price = float(to_number(row.get("price_m"), 0.0))
            row_score = float(to_number(row.get("chip_score"), 0.0))
            row_team = int(to_number(row.get("team"), 0))

            for _, cand in pool.head(80).iterrows():
                cand_price = float(to_number(cand.get("price_m"), 0.0))
                cand_score = float(to_number(cand.get("chip_score"), 0.0))
                cand_team = int(to_number(cand.get("team"), 0))
                if not _swap_team_ok(counts, row_team, cand_team, max_per_team):
                    continue
                if int(min_premium_attackers or 0) > 0:
                    next_premium_count = _premium_count_after_swap(
                        out,
                        idx,
                        cand,
                        premium_floor=premium_floor,
                        premium_positions=premium_positions,
                    )
                    if next_premium_count < int(min_premium_attackers):
                        continue

                cost_save = row_price - cand_price
                if cost_save <= 0:
                    continue
                score_loss = max(0.0, row_score - cand_score)
                key = (
                    score_loss / cost_save,
                    score_loss,
                    -cost_save,
                )
                if best is None or key < best["key"]:
                    best = {"idx": idx, "cand": cand, "key": key}
                break

        if not best:
            return None
        out = _replace_row(out, best["idx"], best["cand"])

    return None


def _pick_best_upgrade(
    selected,
    market,
    budget_left,
    max_per_team,
    min_premium_attackers=0,
    premium_floor=0.0,
    premium_positions=None,
):
    """Find highest-value affordable upgrade for one selected slot."""
    if selected is None or selected.empty:
        return None
    out = selected
    budget_left = float(to_number(budget_left, 0.0))
    if budget_left <= 1e-9:
        return None

    selected_ids = set(out["id"].astype(int).tolist())
    counts = _team_counts(out)
    best = None

    for idx, row in out.iterrows():
        row_price = float(to_number(row.get("price_m"), 0.0))
        row_score = float(to_number(row.get("chip_score"), 0.0))
        row_team = int(to_number(row.get("team"), 0))
        max_price = row_price + budget_left + 1e-9

        pool = market[
            (market["pos"] == row["pos"])
            & (~market["id"].astype(int).isin(selected_ids))
            & (market["price_m"] <= max_price)
            & (market["chip_score"] > row_score + 1e-9)
        ].sort_values(["chip_score", "price_m"], ascending=[False, True])
        if pool.empty:
            continue

        for _, cand in pool.head(100).iterrows():
            cand_price = float(to_number(cand.get("price_m"), 0.0))
            cand_score = float(to_number(cand.get("chip_score"), 0.0))
            cand_team = int(to_number(cand.get("team"), 0))
            delta_cost = cand_price - row_price
            if delta_cost > budget_left + 1e-9:
                continue
            if not _swap_team_ok(counts, row_team, cand_team, max_per_team):
                continue
            if int(min_premium_attackers or 0) > 0:
                next_premium_count = _premium_count_after_swap(
                    out,
                    idx,
                    cand,
                    premium_floor=premium_floor,
                    premium_positions=premium_positions,
                )
                if next_premium_count < int(min_premium_attackers):
                    continue

            delta_score = cand_score - row_score
            efficiency = delta_score / (delta_cost + 0.05)
            key = (delta_score, efficiency, -delta_cost, cand_score)
            if best is None or key > best["key"]:
                best = {"idx": idx, "cand": cand, "delta_cost": delta_cost, "key": key}
            break

    return best


def _ensure_min_premium_attackers(
    selected,
    market,
    budget_m,
    max_per_team,
    min_premium_attackers=0,
    premium_floor=0.0,
    premium_positions=None,
):
    """Best-effort swap-in of premium attackers for wildcard structure."""
    out = selected.copy().reset_index(drop=True)
    min_premium_attackers = int(min_premium_attackers or 0)
    if min_premium_attackers <= 0 or out.empty:
        return out, True

    premium_positions = list(premium_positions or ["MID", "FWD"])
    for _ in range(max(1, min_premium_attackers * 3)):
        current_count = _count_premium_attackers(out, premium_floor, premium_positions)
        if current_count >= min_premium_attackers:
            return out, True

        selected_ids = set(out["id"].astype(int).tolist())
        best_trial = None
        premium_pool = market[
            market["pos"].isin(premium_positions)
            & (market["price_m"] >= float(to_number(premium_floor, 0.0)))
            & (~market["id"].astype(int).isin(selected_ids))
        ].sort_values(["chip_score", "price_m"], ascending=[False, True])

        if premium_pool.empty:
            break

        for _, cand in premium_pool.head(60).iterrows():
            pos = str(cand.get("pos") or "")
            candidates_out = out[out["pos"].astype(str) == pos].copy()
            if candidates_out.empty:
                continue
            candidates_out = candidates_out.sort_values(["chip_score", "price_m"], ascending=[True, True])

            for idx, _row in candidates_out.iterrows():
                trial = _replace_row(out.copy(), idx, cand)
                trial = _reduce_cost_to_budget(
                    trial,
                    market,
                    budget_m=budget_m,
                    max_per_team=max_per_team,
                    min_premium_attackers=0,
                    premium_floor=premium_floor,
                    premium_positions=premium_positions,
                )
                if trial is None or trial.empty:
                    continue
                premium_count = _count_premium_attackers(trial, premium_floor, premium_positions)
                if premium_count < current_count + 1:
                    continue
                trial_score = float(pd.to_numeric(trial["chip_score"], errors="coerce").fillna(0.0).sum())
                trial_cost = float(pd.to_numeric(trial["price_m"], errors="coerce").fillna(0.0).sum())
                key = (premium_count, trial_score, -trial_cost)
                if best_trial is None or key > best_trial["key"]:
                    best_trial = {"selected": trial, "key": key}

        if not best_trial:
            break
        out = best_trial["selected"].copy().reset_index(drop=True)

    final_ok = _count_premium_attackers(out, premium_floor, premium_positions) >= min_premium_attackers
    return out, final_ok


_H2H_DEFENSIVE_POS = {"GKP", "DEF"}


# Bench ordering lives in chip_bench; alias kept for callers and tests.
_bench_sort = chip_bench.bench_sort


def _h2h_conflict_count(row, picked_rows, opponents):
    """Count GK/DEF↔attacker pairs between `row` and already-picked XI rows
    whose teams face each other this GW — own players cancelling each other."""
    if not opponents:
        return 0
    row_defensive = row["pos"] in _H2H_DEFENSIVE_POS
    row_opps = opponents.get(int(row["team"])) or ()
    n = 0
    for r in picked_rows:
        if (r["pos"] in _H2H_DEFENSIVE_POS) == row_defensive:
            continue
        if int(r["team"]) in row_opps:
            n += 1
    return n


def build_free_hit_squad(elements_all, score_col, budget_m, max_per_team=None, opponents=None,
                         differential=False):
    """
    Build a legal free-hit 15-man squad optimised for a single gameweek.

    Strategy:
    - Starting XI: pick the best 11 players by xPts across all valid formations,
      concentrating budget on high-scoring starters (premiums welcome).
    - Bench (4 slots): fill with the cheapest legal players in the required
      positions (1 GKP + remaining outfield to complete the shape), keeping
      budget available for the XI.
    - Head-to-head hedge: with an `opponents` map ({team_id: opponent ids this
      GW}), a candidate is docked CHIP_H2H_CONFLICT_PENALTY per own XI player
      it directly opposes (GK/DEF vs attacker), so the draft avoids picks that
      cancel each other unless one is clearly better. Surviving pairs are
      returned as `h2h_conflicts`.

    This reflects real free-hit usage: the bench only exists to satisfy the
    squad rules, not to score points.
    """
    max_per_team = int(max_per_team or config.CHIP_MAX_PER_TEAM or 3)
    budget_m = float(to_number(budget_m, 100.0))

    market = _prepare_chip_market(
        elements_all,
        score_col=score_col,
        shape={"GKP": 2, "DEF": 5, "MID": 5, "FWD": 3},
    )
    if market.empty:
        return {"ok": False, "reason": f"Market missing columns or score `{score_col}`.", "squad_df": None}
    if differential:
        market = _apply_differential(market)

    # --- Step 1: pick bench fillers first (cheapest per position) ---
    # Bench shape: 1 GKP + enough outfield to complete the 15.
    # We defer deciding the exact outfield bench split until after picking the XI.
    # Cheapest available GKP for bench slot. The XI keeper is NOT price-picked —
    # it competes on chip_score inside the XI loop below like every other XI
    # slot (a price-ranked XI keeper meant a random 4.0m backup started every
    # free hit). Bench ordering prefers fodder that actually plays (minutes
    # floor), then cheapest, then the worst scorer of a price tie — leaving
    # better keepers for the XI.
    gkp_pool = market[market["pos"] == "GKP"]
    if len(gkp_pool) < 2:
        return {"ok": False, "reason": "Not enough GKPs in market.", "squad_df": None}

    bench_gkp = _bench_sort(gkp_pool).iloc[[0]]

    # --- Step 2: pick best XI across all valid formations ---
    best_xi = None
    best_xi_score = -1.0
    best_formation = None

    used_ids = set(bench_gkp["id"].astype(int).tolist())

    for d, m, f in VALID_FORMATIONS:
        # Need d DEF + m MID + f FWD in XI, then bench = (5-d) DEF + (5-m) MID + (3-f) FWD
        bench_d, bench_m, bench_f = 5 - d, 5 - m, 3 - f

        # Pick bench outfielders (cheapest) first to know budget left for XI.
        # Two passes per position: the first prefers teams not already on the
        # bench (so one postponement can't wipe several subs), but only at
        # the cheapest available price (+ configurable margin) — diversity is
        # never allowed to inflate the bench cost. The second pass fills
        # whatever the diversity preference couldn't.
        bench_outfield = []
        team_counts_bench = _team_counts(bench_gkp)
        bench_teams = set(team_counts_bench.keys())
        diversity_extra = float(config.CHIP_BENCH_DIVERSITY_MAX_EXTRA_M)
        ok = True
        for pos, need in [("DEF", bench_d), ("MID", bench_m), ("FWD", bench_f)]:
            pool = _bench_sort(market[
                (market["pos"] == pos)
                & (~market["id"].astype(int).isin(used_ids | {r["id"] for r in bench_outfield}))
            ])
            min_price = float(pool["price_m"].min()) if len(pool) else 0.0
            picked = []
            picked_ids = set()
            for prefer_distinct in (True, False):
                for _, row in pool.iterrows():
                    if len(picked) == need:
                        break
                    t = int(row["team"])
                    rid = int(row["id"])
                    if rid in picked_ids:
                        continue
                    if prefer_distinct and (
                        t in bench_teams
                        or float(row["price_m"]) > min_price + diversity_extra
                    ):
                        continue
                    if team_counts_bench.get(t, 0) < max_per_team:
                        picked.append(row)
                        picked_ids.add(rid)
                        team_counts_bench[t] = team_counts_bench.get(t, 0) + 1
                        bench_teams.add(t)
                if len(picked) == need:
                    break
            if len(picked) < need:
                ok = False
                break
            bench_outfield.extend(picked)

        if not ok:
            continue

        bench_cost = (
            float(bench_gkp["price_m"].sum())
            + sum(float(r["price_m"]) for r in bench_outfield)
        )
        xi_budget = budget_m - bench_cost
        if xi_budget < 0:
            continue

        bench_ids = used_ids | {int(r["id"]) for r in bench_outfield}

        # Pick the XI (best by score within xi_budget). The keeper slot is
        # score-picked here exactly like the outfield slots. Order matters for
        # the H2H hedge: outfield first, keeper last, so the GK choice can see
        # which attackers it would directly oppose. Conflicts only pair
        # defensive picks (GK/DEF) with attackers, so within one position
        # group the penalty is constant and can be computed per pool.
        h2h_penalty = float(config.CHIP_H2H_CONFLICT_PENALTY)
        xi_rows = []
        team_counts_xi = {}
        # Merge bench team counts since they share the same 15-man squad
        for t, c in team_counts_bench.items():
            team_counts_xi[t] = team_counts_xi.get(t, 0) + c

        xi_ok = True
        total_xi_slots = 1 + d + m + f
        for pos, need in [("DEF", d), ("MID", m), ("FWD", f), ("GKP", 1)]:
            pool = market[
                (market["pos"] == pos)
                & (~market["id"].astype(int).isin(bench_ids | {int(r["id"]) for r in xi_rows}))
            ].copy()
            pool["_adj"] = pool["chip_score"]
            if len(pool):
                if opponents:
                    pool["_adj"] = pool["_adj"] - h2h_penalty * pool.apply(
                        lambda r: _h2h_conflict_count(r, xi_rows, opponents), axis=1
                    )
                # Soft attacker-stack limit: from the Nth same-team attacker
                # already in the XI, the next one pays a penalty — stacking
                # survives only when clearly better than the spread option.
                stack_pen = float(config.CHIP_ATTACKER_STACK_PENALTY)
                stack_lim = int(config.CHIP_ATTACKER_STACK_SOFT_LIMIT)
                if pos in ("MID", "FWD") and stack_pen > 0:
                    atk_counts: dict[int, int] = {}
                    for r in xi_rows:
                        if r["pos"] in ("MID", "FWD"):
                            rt = int(r["team"])
                            atk_counts[rt] = atk_counts.get(rt, 0) + 1
                    pool["_adj"] = pool["_adj"] - pool["team"].astype(int).map(
                        lambda t: stack_pen if atk_counts.get(t, 0) >= stack_lim else 0.0
                    )
            pool = pool.sort_values("_adj", ascending=False, kind="mergesort")
            picked = []
            for _, row in pool.iterrows():
                t = int(row["team"])
                cost_so_far = (
                    sum(float(r["price_m"]) for r in xi_rows)
                    + sum(float(r["price_m"]) for r in picked)
                    + float(row["price_m"])
                )
                remaining_slots = total_xi_slots - len(xi_rows) - len(picked) - 1
                # rough budget check: leave min budget for remaining slots
                if cost_so_far + remaining_slots * 4.0 > xi_budget:
                    continue
                if team_counts_xi.get(t, 0) < max_per_team:
                    picked.append(row)
                    team_counts_xi[t] = team_counts_xi.get(t, 0) + 1
                if len(picked) == need:
                    break
            if len(picked) < need:
                xi_ok = False
                break
            xi_rows.extend(picked)

        if not xi_ok:
            continue

        # Compare formations on the hedge-adjusted score so a formation that
        # avoids self-cancelling picks can beat a raw-score-equal one.
        xi_score = sum(float(r["_adj"]) for r in xi_rows)
        if xi_score > best_xi_score:
            best_xi_score = xi_score
            best_formation = (d, m, f)
            best_xi = pd.concat(
                [pd.DataFrame([r]) for r in xi_rows],
                ignore_index=True,
            ).drop(columns=["_adj"])
            best_bench = pd.concat(
                [bench_gkp] + [pd.DataFrame([r]) for r in bench_outfield],
                ignore_index=True,
            )

    if best_xi is None:
        return {"ok": False, "reason": "Could not build a valid free-hit XI under budget.", "squad_df": None}

    selected = pd.concat([best_xi, best_bench], ignore_index=True)
    selected = selected.drop(
        columns=[c for c in ("_bench_pref", "_adj") if c in selected.columns]
    )
    selected = selected.copy().reset_index(drop=True)
    selected["player_id"] = selected["id"].astype(int)
    selected["multiplier"] = 0
    selected["is_captain"] = False
    selected["is_vice_captain"] = False

    cost = float(pd.to_numeric(selected["price_m"], errors="coerce").fillna(0.0).sum())
    xi_score_total = float(pd.to_numeric(best_xi["chip_score"], errors="coerce").fillna(0.0).sum())

    # Surviving head-to-head pairs in the chosen XI (penalty applied but the
    # conflicted pick still won) — surfaced so the UI can badge them.
    h2h_conflicts = []
    if opponents:
        defensive = best_xi[best_xi["pos"].isin(_H2H_DEFENSIVE_POS)]
        attackers = best_xi[~best_xi["pos"].isin(_H2H_DEFENSIVE_POS)]
        for _, drow in defensive.iterrows():
            opps = opponents.get(int(drow["team"])) or ()
            for _, arow in attackers.iterrows():
                if int(arow["team"]) in opps:
                    h2h_conflicts.append({
                        "defender": str(drow.get("web_name", drow.get("id"))),
                        "attacker": str(arow.get("web_name", arow.get("id"))),
                        "defender_team": int(drow["team"]),
                        "attacker_team": int(arow["team"]),
                    })

    reason = (
        f"Free-hit draft built: {best_formation[0]}-{best_formation[1]}-{best_formation[2]} "
        f"formation, XI xPts={round(xi_score_total, 1)}."
    )
    if h2h_conflicts:
        pair_txt = "; ".join(f"{p['defender']} vs {p['attacker']}" for p in h2h_conflicts[:3])
        reason += (
            f" H2H note: {len(h2h_conflicts)} own-player pair(s) face each other this GW"
            f" ({pair_txt}) — kept despite the hedge penalty."
        )

    return {
        "ok": True,
        "reason": reason,
        "h2h_conflicts": h2h_conflicts,
        "objective_score_col": score_col,
        "budget_m": float(round(budget_m, 2)),
        "squad_cost_m": float(round(cost, 2)),
        "remaining_budget_m": float(round(max(0.0, budget_m - cost), 2)),
        "objective_score_total": float(round(xi_score_total, 2)),
        "squad_df": selected,
    }


def build_chip_squad(
    elements_all,
    score_col,
    budget_m,
    max_per_team=None,
    shape=None,
    min_premium_attackers=0,
    premium_floor=0.0,
    premium_positions=None,
    differential=False,
    preset=None,
    pinned_ids=None,
    excluded_ids=None,
):
    """
    Build a legal 15-man draft for wildcard/free-hit under budget and team caps.

    With `preset` (a CHIP_WILDCARD_PRESETS entry) the two-stage preset build in
    chip_draft runs instead: XI by greedy under caps, bench by role rules,
    pins/excludes honoured, result carrying xi_ids / bench_roles /
    pins_conflict / notes. Without it, the legacy single-stage build below is
    untouched (chip_advisor, the squad picker and free hit rely on that).

    The draft squad objective is `score_col` (for example `xpts_horizon` for wildcard,
    or `xpts_gwXX` for free hit), while the final XI can still be optimized separately.
    `differential=True` docks scores by ownership (see _apply_differential).
    """
    shape_map = _chip_shape(shape)
    max_per_team = int(max_per_team or config.CHIP_MAX_PER_TEAM or 3)
    budget_m = float(to_number(budget_m, 100.0))
    market = _prepare_chip_market(elements_all, score_col=score_col, shape=shape_map)
    if market.empty:
        return {"ok": False, "reason": f"Market missing columns or score `{score_col}`.", "squad_df": None}
    if differential:
        market = _apply_differential(market)

    if preset is not None:
        from . import chip_draft
        preset_name = next(
            (k for k, v in (config.CHIP_WILDCARD_PRESETS or {}).items() if v is preset), None
        )
        # The preset's own shape first; with free formation every other legal
        # shape is built too and the best objective wins (ties keep the earlier).
        formations = [tuple(int(x) for x in preset["formation"])]
        if config.CHIP_WILDCARD_FREE_FORMATION:
            formations += [f for f in (tuple(int(x) for x in f) for f in config.CHIP_WILDCARD_FORMATIONS)
                           if f not in formations]
        built = None
        for formation in formations:
            cand = chip_draft.build_preset_squad(
                market, dict(preset, name=preset_name, formation=formation), budget_m,
                pinned_ids=pinned_ids, excluded_ids=excluded_ids,
            )
            cand["formation"] = list(formation)
            if built is None or (cand.get("ok") and (
                    not built.get("ok")
                    or float(cand.get("objective_score_total") or 0.0) > float(built.get("objective_score_total") or 0.0))):
                built = cand
        built["objective_score_col"] = score_col
        if built.get("ok") and built.get("squad_df") is not None:
            built["squad_df"] = built["squad_df"].rename(columns={"chip_score": "chip_score"})
        return built

    for pos, need in shape_map.items():
        have = int((market["pos"] == pos).sum())
        if int(have) < int(need):
            return {"ok": False, "reason": f"Not enough {pos} players in market ({have} < {need}).", "squad_df": None}

    selected_rows = []
    for pos in CHIP_POS_ORDER:
        need = int(shape_map.get(pos, 0))
        if need <= 0:
            continue
        pool = market[market["pos"] == pos].sort_values(["price_m", "chip_score"], ascending=[True, False])
        selected_rows.append(pool.head(need))
    selected = pd.concat(selected_rows, ignore_index=True) if selected_rows else pd.DataFrame()
    if selected.empty or int(len(selected)) != int(sum(shape_map.values())):
        return {"ok": False, "reason": "Could not build initial shape.", "squad_df": None}

    selected = _repair_team_cap(selected, market, max_per_team=max_per_team)
    if selected is None or selected.empty:
        return {"ok": False, "reason": "Could not satisfy max-per-team cap.", "squad_df": None}

    selected = _reduce_cost_to_budget(selected, market, budget_m=budget_m, max_per_team=max_per_team)
    if selected is None or selected.empty:
        return {"ok": False, "reason": "Could not fit squad to budget.", "squad_df": None}

    selected, premium_ok = _ensure_min_premium_attackers(
        selected,
        market,
        budget_m=budget_m,
        max_per_team=max_per_team,
        min_premium_attackers=min_premium_attackers,
        premium_floor=premium_floor,
        premium_positions=premium_positions,
    )

    max_iters = int(config.CHIP_UPGRADE_MAX_ITERS or 320)
    for _ in range(max_iters):
        cost_now = float(pd.to_numeric(selected["price_m"], errors="coerce").fillna(0.0).sum())
        budget_left = max(0.0, float(budget_m - cost_now))
        best = _pick_best_upgrade(
            selected,
            market,
            budget_left=budget_left,
            max_per_team=max_per_team,
            min_premium_attackers=min_premium_attackers,
            premium_floor=premium_floor,
            premium_positions=premium_positions,
        )
        if not best:
            break
        selected = _replace_row(selected, best["idx"], best["cand"])

    selected, premium_ok_after_upgrades = _ensure_min_premium_attackers(
        selected,
        market,
        budget_m=budget_m,
        max_per_team=max_per_team,
        min_premium_attackers=min_premium_attackers,
        premium_floor=premium_floor,
        premium_positions=premium_positions,
    )
    premium_ok = bool(premium_ok and premium_ok_after_upgrades)

    selected = selected.copy().reset_index(drop=True)
    selected["player_id"] = selected["id"].astype(int)
    selected["multiplier"] = 0
    selected["is_captain"] = False
    selected["is_vice_captain"] = False

    cost = float(pd.to_numeric(selected["price_m"], errors="coerce").fillna(0.0).sum())
    score = float(pd.to_numeric(selected["chip_score"], errors="coerce").fillna(0.0).sum())
    return {
        "ok": True,
        "reason": (
            "Chip draft built successfully."
            if premium_ok or int(min_premium_attackers or 0) <= 0
            else "Chip draft built, but premium captaincy structure could not be fully satisfied under the budget."
        ),
        "objective_score_col": score_col,
        "budget_m": float(round(budget_m, 2)),
        "squad_cost_m": float(round(cost, 2)),
        "remaining_budget_m": float(round(max(0.0, budget_m - cost), 2)),
        "objective_score_total": float(round(score, 2)),
        "squad_df": selected,
    }


def merge_scores(squad_df, projections_df, score_col):
    """
    Attach `xpts` to a squad DataFrame using a projections table.
    - squad_df: expects `player_id`
    - projections_df: expects `id` and `score_col`
    """
    df = squad_df.copy()
    optional_cols = []
    for c in ["price_m", "form", "penalties_order"]:
        if c in projections_df.columns:
            optional_cols.append(c)
    # Matching per-GW fixture difficulty (diff_avg_gw{N} for xpts_gw{N}) rides
    # along as `fixture_difficulty` so the captain pick can see the fixture.
    rename = {"id": "player_id", score_col: "xpts"}
    m = re.match(r"xpts_gw(\d+)$", str(score_col))
    if m and f"diff_avg_gw{m.group(1)}" in projections_df.columns:
        diff_col = f"diff_avg_gw{m.group(1)}"
        optional_cols.append(diff_col)
        rename[diff_col] = "fixture_difficulty"
    proj = projections_df[["id", score_col] + optional_cols].copy()
    proj = proj.rename(columns=rename)
    df = df.merge(proj, on="player_id", how="left")
    df["xpts"] = pd.to_numeric(df["xpts"], errors="coerce").fillna(0.0)
    if "price_m" in df.columns:
        df["price_m"] = pd.to_numeric(df["price_m"], errors="coerce").fillna(0.0)
    if "form" in df.columns:
        df["form"] = pd.to_numeric(df["form"], errors="coerce").fillna(0.0)
    if "penalties_order" in df.columns:
        df["penalties_order"] = pd.to_numeric(df["penalties_order"], errors="coerce")
    return df


def optimize_lineup(squad_df, projections_df, score_col, formations=None, opponents=None):
    """
    Pick best XI + bench order + captain/vice from an existing 15-man squad.

    Returns a dict:
      - formation: (DEF, MID, FWD)
      - starting_xi: DataFrame (includes xpts + suggested captain/vice flags)
      - bench: DataFrame (includes bench_order + xpts)
      - captain_player_id / vice_player_id
      - projected_points_with_captain
      - h2h_conflicts: own GK/DEF ↔ attacker pairs that still meet (needs `opponents`)

    `opponents` ({team_id: {opponent team ids this GW}}) switches on the
    head-to-head hedge; see LINEUP_H2H_CONFLICT_PENALTY.
    """
    if squad_df is None or squad_df.empty:
        return None

    df = merge_scores(squad_df, projections_df, score_col)
    formations = formations or VALID_FORMATIONS

    gk = df[df["pos"] == "GKP"].sort_values("xpts", ascending=False)
    de = df[df["pos"] == "DEF"].sort_values("xpts", ascending=False)
    mi = df[df["pos"] == "MID"].sort_values("xpts", ascending=False)
    fw = df[df["pos"] == "FWD"].sort_values("xpts", ascending=False)

    if gk.empty:
        return None

    # Head-to-head hedge (2026-12-05): own GK/DEF facing own attackers in the
    # same GW cancel each other out (same mean, lower ceiling). With an
    # `opponents` map, each such pair in the eleven costs
    # LINEUP_H2H_CONFLICT_PENALTY when choosing between elevens; the reported
    # points never include it. Without a map the legacy top-N pick is unchanged.
    h2h_pen = float(config.LINEUP_H2H_CONFLICT_PENALTY or 0.0)
    team_of = _lineup_team_map(df, projections_df) if (opponents and h2h_pen > 0) else {}
    use_h2h = bool(team_of)

    best = None
    best_adj = None

    for d, m, f in formations:
        if len(de) < d or len(mi) < m or len(fw) < f:
            continue

        if use_h2h:
            starting = _best_hedged_eleven(gk, de, mi, fw, int(d), int(m), int(f),
                                           team_of, opponents, h2h_pen)
        else:
            starting = pd.concat(
                [
                    gk.head(1),
                    de.head(int(d)),
                    mi.head(int(m)),
                    fw.head(int(f)),
                ],
                ignore_index=True,
            )
        remaining = df[~df["player_id"].isin(starting["player_id"])].copy()

        start_sorted = starting.sort_values("xpts", ascending=False).reset_index(drop=True)
        captain_eligible = start_sorted[start_sorted["pos"].isin(["MID", "FWD"])].copy()
        if captain_eligible.empty:
            captain_eligible = start_sorted[start_sorted["pos"] != "GKP"].copy()
        if captain_eligible.empty:
            captain_eligible = start_sorted.copy()
        captain_eligible["captain_score"] = captain_eligible.apply(
            lambda r: (
                float(r["xpts"]) * float(CAPTAIN_POSITION_MULTIPLIER.get(r["pos"], 1.0))
                + (
                    max(
                        0.0,
                        to_number(r.get("price_m"), 0.0)
                        - float(config.CAPTAIN_PREMIUM_PRICE_FLOOR),
                    )
                    * float(config.CAPTAIN_PREMIUM_PRICE_BONUS_PER_M)
                    * (1.0 if str(r.get("pos")) in ["MID", "FWD"] else 0.0)
                )
                + (
                    max(0.0, to_number(r.get("form"), 0.0))
                    * float(config.CAPTAIN_FORM_CEILING_WEIGHT)
                    * (1.0 if str(r.get("pos")) in ["MID", "FWD"] else 0.0)
                )
                + (
                    float(config.CAPTAIN_SET_PIECE_PENALTY_WEIGHT)
                    if to_number(r.get("penalties_order"), 99.0) == 1.0
                    and str(r.get("pos")) in ["MID", "FWD"]
                    else 0.0
                )
                + (
                    # Ceiling term: captaincy pays on hauls, and hauls die in
                    # D4/D5 fixtures faster than the mean does. ± per FDR
                    # step from neutral 3 — flips near-ties, never a monster.
                    (3.0 - to_number(r.get("fixture_difficulty"), 3.0))
                    * float(config.CAPTAIN_FIXTURE_DIFFICULTY_WEIGHT)
                    if str(r.get("pos")) in ["MID", "FWD"]
                    else 0.0
                )
            ),
            axis=1,
        )
        captain_rank = captain_eligible.sort_values(["captain_score", "xpts"], ascending=[False, False]).reset_index(drop=True)
        captain_id = int(captain_rank.loc[0, "player_id"])
        vice_pool = captain_rank[captain_rank["player_id"] != captain_id].copy()
        vice_id = int(vice_pool.iloc[0]["player_id"]) if not vice_pool.empty else captain_id

        # Score includes captain doubling (add captain again)
        captain_xpts = float(starting[starting["player_id"] == captain_id]["xpts"].iloc[0])
        score = float(starting["xpts"].sum() + captain_xpts)

        starting_out = starting.copy()
        starting_out["is_captain_suggested"] = starting_out["player_id"] == captain_id
        starting_out["is_vice_suggested"] = starting_out["player_id"] == vice_id
        starting_out = starting_out.sort_values(["pos", "xpts"], ascending=[True, False])

        # Bench: outfield by xpts, GK last
        bench_gk = remaining[remaining["pos"] == "GKP"].sort_values("xpts", ascending=False).head(1).copy()
        bench_outfield = remaining[remaining["pos"] != "GKP"].sort_values("xpts", ascending=False).reset_index(drop=True)
        bench_outfield["bench_order"] = bench_outfield.index + 1

        if not bench_gk.empty:
            last = int(bench_outfield["bench_order"].max()) if not bench_outfield.empty else 0
            bench_gk["bench_order"] = last + 1
            bench = pd.concat([bench_outfield, bench_gk], ignore_index=True)
        else:
            bench = bench_outfield

        bench = bench.sort_values("bench_order")

        res = {
            "formation": (int(d), int(m), int(f)),
            "captain_player_id": captain_id,
            "vice_player_id": vice_id,
            "starting_xi": starting_out,
            "bench": bench,
            "projected_points_with_captain": score,
        }

        conflicts = _lineup_h2h_pairs(starting, team_of, opponents) if use_h2h else []
        adj = score - h2h_pen * len(conflicts)
        res["h2h_conflicts"] = conflicts

        if best is None or adj > best_adj:
            best = res
            best_adj = adj

    return best


def _lineup_team_map(df, projections_df):
    """{player_id: team_id} for the squad, from the squad frame or projections."""
    out = {}
    src = None
    if "team" in df.columns:
        src = df[["player_id", "team"]]
    elif projections_df is not None and "team" in projections_df.columns and "id" in projections_df.columns:
        src = projections_df[["id", "team"]].rename(columns={"id": "player_id"})
    if src is None:
        return out
    for pid, team in zip(pd.to_numeric(src["player_id"], errors="coerce"), pd.to_numeric(src["team"], errors="coerce")):
        if pd.notna(pid) and pd.notna(team):
            out[int(pid)] = int(team)
    return out


def _lineup_h2h_pairs(starting, team_of, opponents):
    """Own GK/DEF ↔ own MID/FWD pairs in `starting` (a frame or a list of
    records) whose teams meet this GW."""
    rows = starting.to_dict("records") if isinstance(starting, pd.DataFrame) else list(starting)
    defensive = [r for r in rows if r.get("pos") in _H2H_DEFENSIVE_POS]
    attackers = [r for r in rows if r.get("pos") not in _H2H_DEFENSIVE_POS]
    pairs = []
    for dr in defensive:
        dt = team_of.get(int(dr["player_id"]))
        opps = opponents.get(dt) or () if dt is not None else ()
        for ar in attackers:
            if team_of.get(int(ar["player_id"])) in opps:
                pairs.append({
                    "defender_id": int(dr["player_id"]),
                    "defender": str(dr.get("web_name") or dr.get("name") or dr["player_id"]),
                    "attacker_id": int(ar["player_id"]),
                    "attacker": str(ar.get("web_name") or ar.get("name") or ar["player_id"]),
                })
    return pairs


def _best_hedged_eleven(gk, de, mi, fw, d, m, f, team_of, opponents, h2h_pen):
    """Exact search over one formation's elevens from a 15-man squad (at most
    2 × C(5,d) × C(5,m) × C(3,f) ≤ 600): max Σxpts − pen × clashes. Ties keep
    the plain top-N eleven (candidates are enumerated best-first)."""
    from itertools import combinations, product

    def opts(frame, n):
        recs = frame.to_dict("records")  # already sorted by xpts desc
        return list(combinations(recs, n))

    best_rows, best_val = None, None
    for g, ds, ms, fs in product(opts(gk, 1), opts(de, d), opts(mi, m), opts(fw, f)):
        rows = list(g) + list(ds) + list(ms) + list(fs)
        total = sum(float(r["xpts"]) for r in rows)
        n = len(_lineup_h2h_pairs(rows, team_of, opponents))
        val = total - h2h_pen * n
        if best_val is None or val > best_val + 1e-9:
            best_rows, best_val = rows, val
    return pd.DataFrame(best_rows).reset_index(drop=True)
