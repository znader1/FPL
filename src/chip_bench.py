"""
Bench construction for chip drafts (spec 4.4, docs/superpowers/specs/2026-10-22-wildcard-v2-design.md).

Two modes:
- ``enablers``: cheapest bodies that actually play, per needed position
  (the free-hit behaviour, with an availability gate in front).
- ``roles``: GK2 / DEF cover / DC midfielder / free slot, each the cheapest
  qualifying player, so the bench earns minutes and the budget flows to the XI.
``enablers_gem`` is ``enablers`` with the last slot filled like the roles
``free`` slot through a gem filter.

Pure pandas; the optimizer supplies the market and the chosen XI.
"""
from __future__ import annotations

import pandas as pd

from . import config

FULL_SHAPE = {"GKP": 2, "DEF": 5, "MID": 5, "FWD": 3}
POS_ORDER = ["GKP", "DEF", "MID", "FWD"]


def bench_sort(pool):
    """Bench-fodder ordering: players with at least CHIP_BENCH_MIN_MINUTES
    season minutes come first (cheap is fine, ghosts are not), then price
    ascending, then WORST scorer so a price tie never eats an XI candidate.
    Preference, not a filter — a thin market falls through to the ghosts."""
    pool = pool.copy()
    floor = float(config.CHIP_BENCH_MIN_MINUTES)
    if "minutes" in pool.columns:
        pool["_bench_pref"] = (
            pd.to_numeric(pool["minutes"], errors="coerce").fillna(0.0) >= floor
        )
    else:
        pool["_bench_pref"] = True
    return pool.sort_values(
        ["_bench_pref", "price_m", "chip_score"],
        ascending=[False, True, True],
        kind="mergesort",
    )


def availability_mask(market, start_share_min):
    """True where a player is a usable body: started at least `start_share_min`
    of team games, status 'a' (when the column exists) and no injury flag
    (when the column exists). A market without `start_share` is a caller
    error: a preset that gates on availability must not silently pass ghosts."""
    if "start_share" not in market.columns:
        raise KeyError("start_share")
    share = pd.to_numeric(market["start_share"], errors="coerce").fillna(0.0)
    mask = share >= float(start_share_min)
    if "status" in market.columns:
        mask &= market["status"].astype(str).str.lower().eq("a")
    if "injury_flag" in market.columns:
        mask &= ~market["injury_flag"].fillna(False).astype(bool)
    return mask


def _needed_positions(xi_df):
    xi_pos = xi_df["pos"].astype(str).value_counts().to_dict()
    return {pos: int(FULL_SHAPE[pos] - xi_pos.get(pos, 0)) for pos in POS_ORDER}


def _home_away(row, fx_cols):
    """['H' | 'A' | None] per horizon GW from the "H-EVE(D3)" fixture strings;
    a double GW counts as home if any leg is home."""
    out = []
    for c in fx_cols:
        s = str(row.get(c) or "")
        legs = [x.strip() for x in s.replace("|", ",").split(",") if x.strip()]
        if not legs:
            out.append(None)
        elif any(leg.upper().startswith("H") for leg in legs):
            out.append("H")
        else:
            out.append("A")
    return out


def _cap(max_per_team, team):
    """`max_per_team` is an int or a callable(team) -> int (per-club caps)."""
    return int(max_per_team(team)) if callable(max_per_team) else int(max_per_team)


def _pick(pool, team_counts, max_per_team, budget_left):
    """First row of `pool` that respects the team cap and the budget, or None."""
    for _, row in pool.iterrows():
        team = int(row["team"])
        if team_counts.get(team, 0) >= _cap(max_per_team, team):
            continue
        if float(row["price_m"]) > budget_left + 1e-9:
            continue
        return row
    return None


def fill_bench(market, xi_df, mode, budget_left_m, max_per_team, team_counts, gem_filter=None):
    """
    Return (bench_df, notes). `bench_df` holds the market rows plus a `role`
    column; positions complete the XI to 2/5/5/3.

    - market: optimizer market (id, pos, team, price_m, chip_score, start_share,
      optional p_dc / p_clean_sheet / status / injury_flag).
    - xi_df: the 11 chosen rows (id, pos, team).
    - mode: "enablers" | "roles" | "enablers_gem".
    - gem_filter: boolean Series aligned to `market`; the free slot prefers
      rows where it is True.
    """
    notes: list[str] = []
    need = _needed_positions(xi_df)
    xi_ids = set(pd.to_numeric(xi_df["id"], errors="coerce").dropna().astype(int))
    counts = dict(team_counts or {})
    for t in pd.to_numeric(xi_df["team"], errors="coerce").dropna().astype(int):
        counts[int(t)] = counts.get(int(t), 0) + 1

    pool_all = market[~market["id"].astype(int).isin(xi_ids)].copy()
    avail = availability_mask(pool_all, config.CHIP_BENCH_START_SHARE)
    pool = pool_all[avail].copy()
    if pool.empty:
        pool = pool_all.copy()
        notes.append("bench: no player passes the availability gate; using the full market")

    budget = float(budget_left_m)
    picked: list[pd.Series] = []

    def take(row, role):
        nonlocal budget
        r = row.copy()
        r["role"] = role
        picked.append(r)
        budget -= float(row["price_m"])
        counts[int(row["team"])] = counts.get(int(row["team"]), 0) + 1
        need[str(row["pos"])] -= 1

    def remaining(pos=None):
        ids = {int(r["id"]) for r in picked}
        out = pool[~pool["id"].astype(int).isin(ids)]
        if pos is not None:
            out = out[out["pos"] == pos]
        return out

    def headroom(pos_taking):
        """Budget this pick may use: what is left minus the cheapest legal
        fill of every slot still needed after it, so one role never starves
        the rest of the bench."""
        rest = dict(need)
        rest[pos_taking] -= 1
        floor = 0.0
        for pos, n in rest.items():
            if n <= 0:
                continue
            prices = remaining(pos)["price_m"].nsmallest(n)
            floor += float(prices.sum()) if len(prices) == n else 0.0
        return budget - floor

    def cheapest(pos):
        return _pick(remaining(pos).sort_values(["price_m", "chip_score"], ascending=[True, False], kind="mergesort"),
                     counts, max_per_team, headroom(pos))

    def rotation_gk():
        """Bench keeper: among the cheapest playing keepers (within
        CHIP_BENCH_GK_ROTATION_PRICE_SLACK of the floor), the best rotation
        partner for the starting keeper. CHIP_BENCH_GK_MODE "xpts": the pair
        with the highest sum over the horizon of the better keeper's xPts each
        week. "home_away" (or no per-GW xPts in the market): the one who is at
        home most often when the starter is away. Falls back to cheapest when
        the market carries neither."""
        gks = remaining("GKP")
        if gks.empty:
            return None
        fx_cols = [c for c in market.columns if str(c).startswith("fixtures_gw")]
        xi_gk = market[market["id"].astype(int).isin(xi_ids) & (market["pos"] == "GKP")]
        has_x = any(str(c).startswith("xpts_gw") for c in market.columns)
        if xi_gk.empty or not (fx_cols or has_x):
            return cheapest("GKP")
        floor = float(gks["price_m"].min())
        slack = float(config.CHIP_BENCH_GK_ROTATION_PRICE_SLACK)
        cand = gks[gks["price_m"] <= floor + slack + 1e-9].copy()
        x_cols = [c for c in market.columns if str(c).startswith("xpts_gw")]
        if str(config.CHIP_BENCH_GK_MODE) == "xpts" and x_cols:
            # What the pair is worth: each week the better keeper plays. Among
            # equally useful partners the cheaper one, then the better scorer.
            xi_x = pd.to_numeric(xi_gk.iloc[0][x_cols], errors="coerce").fillna(0.0).astype(float).values
            cand_x = cand[x_cols].apply(pd.to_numeric, errors="coerce").fillna(0.0).astype(float).values
            cand["_pair"] = [round(float(sum(max(a, b) for a, b in zip(row, xi_x))), 4) for row in cand_x]
            cand = cand.sort_values(["_pair", "price_m", "chip_score"], ascending=[False, True, False], kind="mergesort")
            row = _pick(cand.drop(columns=["_pair"]), counts, max_per_team, headroom("GKP"))
            return row if row is not None else cheapest("GKP")
        xi_ha = _home_away(xi_gk.iloc[0], fx_cols)
        cand["_rot"] = [sum(1 for a, b in zip(_home_away(r, fx_cols), xi_ha) if a == "H" and b == "A") for _, r in cand.iterrows()]
        cand = cand.sort_values(["_rot", "price_m", "chip_score"], ascending=[False, True, False], kind="mergesort")
        row = _pick(cand.drop(columns=["_rot"]), counts, max_per_team, headroom("GKP"))
        return row if row is not None else cheapest("GKP")

    def best(pos_list, prefer=None):
        out = remaining()
        out = out[out["pos"].isin(pos_list)]
        for pos in pos_list:
            out = out[(out["pos"] != pos) | (out["price_m"] <= headroom(pos) + 1e-9)]
        if prefer is not None:
            pref = out[prefer.reindex(out.index).fillna(False).astype(bool)]
            cand = _pick(pref.sort_values(["chip_score", "price_m"], ascending=[False, True], kind="mergesort"),
                         counts, max_per_team, budget)
            if cand is not None:
                return cand
        return _pick(out.sort_values(["chip_score", "price_m"], ascending=[False, True], kind="mergesort"),
                     counts, max_per_team, budget)

    if mode == "roles":
        # GK2: cheapest playing keeper that rotates home/away with the starter.
        if need["GKP"] > 0:
            row = rotation_gk()
            if row is not None:
                take(row, "gk2")
        # DEF cover: cheapest DEF with CS or DC at/above the DEF median.
        if need["DEF"] > 0:
            defs = remaining("DEF")
            dc = pd.to_numeric(defs.get("p_dc"), errors="coerce") if "p_dc" in defs.columns else None
            cs = pd.to_numeric(defs.get("p_clean_sheet"), errors="coerce") if "p_clean_sheet" in defs.columns else None
            qual = pd.Series(True, index=defs.index)
            if dc is not None or cs is not None:
                q = pd.Series(False, index=defs.index)
                if dc is not None and dc.notna().any():
                    q |= dc >= float(dc.median())
                if cs is not None and cs.notna().any():
                    q |= cs >= float(cs.median())
                qual = q
            row = _pick(defs[qual].sort_values(["price_m", "chip_score"], ascending=[True, False], kind="mergesort"),
                        counts, max_per_team, headroom("DEF"))
            if row is None:
                row = cheapest("DEF")
            if row is not None:
                take(row, "def_cover")
        # DC midfielder: cheapest MID reaching the DC threshold often enough;
        # fallback a DEF with the same floor.
        dc_floor = float(config.CHIP_BENCH_MID_DC_PROB)
        if need["MID"] > 0 or need["DEF"] > 0:
            row = None
            if need["MID"] > 0 and "p_dc" in pool.columns:
                mids = remaining("MID")
                mids = mids[pd.to_numeric(mids["p_dc"], errors="coerce").fillna(0.0) >= dc_floor]
                row = _pick(mids.sort_values(["price_m", "chip_score"], ascending=[True, False], kind="mergesort"),
                            counts, max_per_team, headroom("MID"))
            if row is None and need["DEF"] > 0 and "p_dc" in pool.columns:
                defs = remaining("DEF")
                defs = defs[pd.to_numeric(defs["p_dc"], errors="coerce").fillna(0.0) >= dc_floor]
                row = _pick(defs.sort_values(["price_m", "chip_score"], ascending=[True, False], kind="mergesort"),
                            counts, max_per_team, headroom("DEF"))
                if row is not None:
                    notes.append("dc_mid fallback: DEF (no midfielder reaches the DC floor under budget)")
            # Best-effort: the MID with the highest DC odds under budget, as long
            # as it is a real DC body (>= CHIP_BENCH_MID_DC_MIN_PROB). Only then
            # the cheapest body — that is what the user asked us to avoid.
            if row is None and need["MID"] > 0 and "p_dc" in pool.columns:
                mids = remaining("MID").copy()
                mids["_p_dc"] = pd.to_numeric(mids["p_dc"], errors="coerce").fillna(0.0)
                mids = mids[mids["_p_dc"] >= float(config.CHIP_BENCH_MID_DC_MIN_PROB)]
                row = _pick(mids.sort_values(["_p_dc", "price_m"], ascending=[False, True], kind="mergesort").drop(columns=["_p_dc"]),
                            counts, max_per_team, headroom("MID"))
                if row is not None:
                    notes.append(f"dc_mid: best available DC odds {float(row['p_dc']):.0%} (no midfielder reaches the {dc_floor:.0%} floor under budget)")
            if row is None:
                pos = "MID" if need["MID"] > 0 else "DEF"
                row = cheapest(pos)
                if row is not None:
                    notes.append(f"dc_mid fallback: cheapest {pos} (no DC body under budget)")
            if row is not None:
                take(row, "dc_mid")
        # Free slot(s): best score among still-needed positions, gem-preferred.
        while sum(need.values()) > 0 and len(picked) < 4:
            needed = [p for p, n in need.items() if n > 0]
            row = best(needed, prefer=gem_filter)
            if row is None:
                row = next((r for r in (cheapest(p) for p in needed) if r is not None), None)
            if row is None:
                break
            take(row, "free")
    else:
        slots_enabler = 4 if mode == "enablers" else 3
        for pos in POS_ORDER:
            while need[pos] > 0 and len(picked) < slots_enabler:
                row = rotation_gk() if pos == "GKP" else cheapest(pos)
                if row is None:
                    break
                take(row, "enabler")
        while sum(need.values()) > 0 and len(picked) < 4:
            needed = [p for p, n in need.items() if n > 0]
            row = best(needed, prefer=gem_filter) if mode == "enablers_gem" else None
            if row is None:
                row = next((r for r in (cheapest(p) for p in needed) if r is not None), None)
            if row is None:
                break
            take(row, "free" if mode == "enablers_gem" else "enabler")

    if sum(need.values()) > 0:
        notes.append("bench incomplete: " + ", ".join(f"{p} x{n}" for p, n in need.items() if n > 0))
    bench = pd.DataFrame(picked).reset_index(drop=True) if picked else pd.DataFrame(columns=list(market.columns) + ["role"])
    return bench, notes
