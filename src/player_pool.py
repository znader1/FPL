"""Every player with a price and per-GW xPts: the pool the frontend's
Fixture Planner searches when you swap one of your fifteen for someone else.

Pure: takes the bootstrap and an already-built projection frame (the same
``project_elements_next_gws`` output the recommendations use), so it is
testable without network. Missing numbers are ``None``, never 0.
"""
import pandas as pd

from src.utils import safe_float, safe_int


def _xpts(row, gw):
    v = row.get(f"xpts_gw{gw}")
    if v is None or pd.isna(v):
        return None
    return round(float(v), 2)


def build_player_pool(bootstrap, proj, gws):
    """``{"gws": [...], "players": [...]}``, players sorted by total xPts over
    ``gws`` (best first). A player the projection does not cover keeps his
    price and status with ``xpts`` all ``None``, so he can still be found."""
    gws = [int(g) for g in gws]
    pos_map = {safe_int(t.get("id")): t.get("singular_name_short") for t in bootstrap.get("element_types", [])}
    team_map = {safe_int(t.get("id")): t.get("short_name") for t in bootstrap.get("teams", [])}

    proj_by_id = {}
    if proj is not None and not proj.empty and "id" in proj.columns:
        for rec in proj.to_dict("records"):
            pid = safe_int(rec.get("id"))
            if pid is not None:
                proj_by_id[pid] = rec

    players = []
    for el in bootstrap.get("elements", []):
        pid = safe_int(el.get("id"))
        if pid is None:
            continue
        rec = proj_by_id.get(pid, {})
        xpts = {str(g): _xpts(rec, g) for g in gws}
        known = [v for v in xpts.values() if v is not None]
        own = safe_float(el.get("selected_by_percent"), default=None)
        players.append({
            "player_id": pid,
            "web_name": el.get("web_name"),
            "pos": pos_map.get(safe_int(el.get("element_type"))),
            "team_short": team_map.get(safe_int(el.get("team"))),
            "price_m": round((safe_int(el.get("now_cost")) or 0) / 10.0, 1),
            "status": el.get("status"),
            "chance": safe_int(el.get("chance_of_playing_next_round")),
            "news": el.get("news") or None,
            "ownership_pct": round(float(own), 1) if own is not None else None,
            "xpts": xpts,
            "xpts_total": round(sum(known), 2) if known else None,
        })
    players.sort(key=lambda p: (p["xpts_total"] is None, -(p["xpts_total"] or 0.0)))
    return {"gws": gws, "players": players}
