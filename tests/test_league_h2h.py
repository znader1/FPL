"""Head-to-head comparison (src/league_h2h.py) and the GET /league/h2h route."""
import importlib

import pandas as pd
import pytest

from src import league_h2h


def _pick(el, mult=1, cap=False):
    return {"element": el, "multiplier": mult, "is_captain": cap}


PLAYERS = {
    1: {"name": "Keeper", "pos": "GKP", "team": "ARS", "xpts": 4.0},
    2: {"name": "Salah", "pos": "MID", "team": "LIV", "xpts": 8.0},
    3: {"name": "Haaland", "pos": "FWD", "team": "MCI", "xpts": 9.0},
    4: {"name": "Diff", "pos": "MID", "team": "BOU", "xpts": 5.0},
    5: {"name": "Other", "pos": "DEF", "team": "CHE", "xpts": None},
}


def test_groups_captains_and_edges():
    me = [_pick(1), _pick(2, 2, cap=True), _pick(3), _pick(4)]
    them = [_pick(1), _pick(2), _pick(3, 2, cap=True), _pick(5)]
    pts = {1: 2, 2: 10, 3: 5, 4: 6, 5: 1}
    out = league_h2h.compare(me, them, PLAYERS, pts)
    assert [r["id"] for r in out["same"]] == [1, 2, 3]  # GKP, MID, FWD order
    assert [r["id"] for r in out["only_me"]] == [4]
    assert [r["id"] for r in out["only_them"]] == [5]
    assert out["my_captain"]["name"] == "Salah" and out["their_captain"]["name"] == "Haaland"
    assert out["same_captain"] is False
    # Salah +1×8, Haaland −1×9, Diff +1×5, Other −1×None(0) → +4
    assert out["x_diff"] == 4.0
    # Salah +10, Haaland −5, Diff +6, Other −1 → +10
    assert out["pts_diff"] == 10


def test_identical_squads_cancel_and_missing_points_are_none():
    me = [_pick(2, 2, cap=True), _pick(3)]
    out = league_h2h.compare(me, list(me), PLAYERS, {})
    assert out["same_captain"] is True
    assert out["x_diff"] is None  # nothing differs, so no edge to report
    assert out["pts_diff"] is None  # no live points known
    assert out["only_me"] == [] and out["only_them"] == []


def test_benched_player_counts_against_a_starter():
    out = league_h2h.compare([_pick(4, 0)], [_pick(4, 1)], PLAYERS, {4: 6})
    assert out["same"][0]["my_mult"] == 0 and out["same"][0]["their_mult"] == 1
    assert out["x_diff"] == -5.0 and out["pts_diff"] == -6


def test_default_opponent_is_the_manager_above_else_the_leader():
    entries = [{"entry_id": 10, "rank": 1}, {"entry_id": 20, "rank": 2}, {"entry_id": 30, "rank": 3}]
    assert league_h2h.default_opponent(entries, 30) == 20
    assert league_h2h.default_opponent(entries, 10) == 20
    assert league_h2h.default_opponent(entries, 99) == 10
    assert league_h2h.default_opponent([{"entry_id": 10, "rank": 1}], 10) is None


@pytest.fixture()
def client(monkeypatch):
    monkeypatch.setenv("FPL_API_KEY", "k3y")
    from fastapi.testclient import TestClient
    import api.main as main
    importlib.reload(main)
    bootstrap = {
        "events": [{"id": 13, "is_current": True, "is_next": False}, {"id": 14, "is_current": False, "is_next": True}],
        "element_types": [{"id": 3, "singular_name_short": "MID"}],
        "teams": [{"id": 1, "short_name": "LIV"}],
        "elements": [{"id": i, "web_name": f"P{i}", "element_type": 3, "team": 1, "ep_next": "1.0"} for i in (1, 2, 3)],
    }
    monkeypatch.setattr(main, "get_bootstrap_cached", lambda: bootstrap)
    monkeypatch.setattr(main, "get_projections_cached", lambda gw, h, finished_gw_max=None: pd.DataFrame({"id": [1, 2, 3], "xpts_gw14": [3.0, 6.0, 2.0]}))
    monkeypatch.setattr(main, "get_event_live_cached", lambda ev: {1: {"total_points": 2}, 2: {"total_points": 12}, 3: {"total_points": 1}})
    monkeypatch.setattr(main.league_mod, "fetch_league_standings", lambda lid, max_entries=50: {
        "league_id": lid, "league_name": "Mates",
        "entries": [{"entry_id": 7, "player_name": "Rival", "entry_name": "Top", "rank": 1, "total": 800},
                    {"entry_id": 5, "player_name": "Me", "entry_name": "Mine", "rank": 2, "total": 780}],
    })
    picks = {
        5: {"active_chip": None, "entry_history": {"points": 50, "event_transfers_cost": 4}, "picks": [_pick(1), _pick(2, 2, cap=True)]},
        7: {"active_chip": "3xc", "entry_history": {"points": 60, "event_transfers_cost": 0}, "picks": [_pick(1), _pick(3, 3, cap=True)]},
    }
    calls = []

    def fake_picks(eid, ev):
        calls.append((eid, ev))
        return picks[eid]

    monkeypatch.setattr(main.fpl_client, "get_entry_picks", fake_picks)
    return TestClient(main.app, headers={"X-API-Key": "k3y"}), calls


def test_route_compares_with_the_manager_above_by_default(client):
    c, calls = client
    res = c.get("/league/h2h", params={"entry_id": 5, "league_id": 99})
    assert res.status_code == 200, res.text
    body = res.json()
    assert sorted(calls) == [(5, 13), (7, 13)]
    assert body["event_id"] == 13 and body["xpts_event_id"] == 14 and body["xpts_source"] == "model"
    assert body["opponent"]["entry_name"] == "Top" and body["opponent"]["active_chip"] == "triple_captain" and body["me"]["active_chip"] is None
    assert body["gap"] == 20
    cmp = body["comparison"]
    assert [r["id"] for r in cmp["same"]] == [1]
    assert cmp["x_diff"] == 6.0 * 2 - 2.0 * 3
    assert cmp["pts_diff"] == 12 * 2 - 1 * 3
    assert len(body["standings"]) == 2


def test_route_needs_auth(client):
    c, _ = client
    assert c.get("/league/h2h", params={"entry_id": 5, "league_id": 99}, headers={"X-API-Key": "wrong"}).status_code == 401


def test_route_needs_ids_and_survives_missing_picks(client, monkeypatch):
    c, _ = client
    assert c.get("/league/h2h", params={"entry_id": 5}).status_code == 400
    import api.main as main

    def boom(eid, ev):
        raise RuntimeError("404")

    monkeypatch.setattr(main.fpl_client, "get_entry_picks", boom)
    body = c.get("/league/h2h", params={"entry_id": 5, "league_id": 99, "opponent_id": 7}).json()
    assert body["comparison"] is None and body["opponent"]["has_picks"] is False
