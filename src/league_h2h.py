"""
Head-to-head: your squad against one mini-league rival for one gameweek.

Pure: no I/O. The `/league/h2h` route fetches picks, standings, live points and
projections, and this module turns them into the comparison the League page
shows -- who is in both squads, who only one of you owns, the captains, and two
edges:

- ``x_diff``: sum over both squads of (your multiplier - theirs) x xPts. Positive
  means your team projects higher. Shared players at the same multiplier cancel.
- ``pts_diff``: the same sum over real points this gameweek, before auto-subs
  and hits.

A missing number is ``None``, never 0, so the page can say "no projection yet".
"""

POS_ORDER = {"GKP": 0, "GK": 0, "DEF": 1, "MID": 2, "FWD": 3}


def default_opponent(entries, entry_id):
    """Whoever sits directly above you; if you lead (or aren't on the page), the
    best-ranked other manager."""
    me = int(entry_id)
    ranked = sorted(
        (e for e in entries if e.get("entry_id") is not None),
        key=lambda e: (e.get("rank") is None, e.get("rank") or 0),
    )
    for i, e in enumerate(ranked):
        if int(e["entry_id"]) == me and i > 0:
            return int(ranked[i - 1]["entry_id"])
    for e in ranked:
        if int(e["entry_id"]) != me:
            return int(e["entry_id"])
    return None


def _mults(picks):
    return {int(p["element"]): int(p.get("multiplier") or 0) for p in picks or [] if p.get("element") is not None}


def _captain(picks):
    for p in picks or []:
        if p.get("is_captain"):
            return int(p["element"])
    return None


def compare(my_picks, their_picks, players, live_points):
    """
    my_picks / their_picks: FPL pick dicts (element, multiplier, is_captain).
    players: {id: {"name", "pos", "team", "xpts"}}; xpts may be None.
    live_points: {id: points} for the picks' gameweek; empty when unknown.
    """
    mine = _mults(my_picks)
    theirs = _mults(their_picks)
    rows = []
    for pid in set(mine) | set(theirs):
        meta = players.get(pid) or {}
        rows.append({
            "id": pid,
            "name": meta.get("name") or f"#{pid}",
            "pos": meta.get("pos") or "",
            "team": meta.get("team") or "",
            "xpts": meta.get("xpts"),
            "my_mult": mine.get(pid),
            "their_mult": theirs.get(pid),
            "points": live_points.get(pid) if live_points else None,
        })
    rows.sort(key=lambda r: (POS_ORDER.get(r["pos"], 9), -(r["xpts"] if r["xpts"] is not None else -1), r["name"]))

    def diff(r):
        return (r["my_mult"] or 0) - (r["their_mult"] or 0)

    by_id = {r["id"]: r for r in rows}
    my_cap = _captain(my_picks)
    their_cap = _captain(their_picks)
    any_x = any(diff(r) != 0 and r["xpts"] is not None for r in rows)
    any_pts = bool(live_points)
    return {
        "same": [r for r in rows if r["my_mult"] is not None and r["their_mult"] is not None],
        "only_me": [r for r in rows if r["my_mult"] is not None and r["their_mult"] is None],
        "only_them": [r for r in rows if r["my_mult"] is None and r["their_mult"] is not None],
        "my_captain": by_id.get(my_cap),
        "their_captain": by_id.get(their_cap),
        "same_captain": my_cap is not None and my_cap == their_cap,
        "x_diff": round(sum(diff(r) * (r["xpts"] or 0.0) for r in rows), 2) if any_x else None,
        "pts_diff": sum(diff(r) * (r["points"] or 0) for r in rows) if any_pts else None,
    }
