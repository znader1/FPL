"""Player pool for the Fixture Planner's swap picker (src/player_pool.py + GET /players/pool)."""
import importlib

import pandas as pd
import pytest

from src import player_pool

BOOT = {
    "events": [{"id": 13, "is_current": True, "finished": True}, {"id": 14, "is_next": True}, {"id": 15}],
    "element_types": [{"id": 3, "singular_name_short": "MID"}, {"id": 4, "singular_name_short": "FWD"}],
    "teams": [{"id": 1, "short_name": "LIV"}, {"id": 2, "short_name": "MCI"}],
    "elements": [
        {"id": 1, "web_name": "Salah", "element_type": 3, "team": 1, "now_cost": 131, "status": "a", "selected_by_percent": "45.2"},
        {"id": 2, "web_name": "Haaland", "element_type": 4, "team": 2, "now_cost": 145, "status": "d",
         "chance_of_playing_next_round": 75, "news": "Knock", "selected_by_percent": "60.0"},
        {"id": 3, "web_name": "Unprojected", "element_type": 3, "team": 1, "now_cost": 45, "status": "u", "selected_by_percent": "0.1"},
    ],
}
PROJ = pd.DataFrame({"id": [1, 2], "xpts_gw14": [6.0, 8.0], "xpts_gw15": [5.5, float("nan")]})


def test_pool_has_price_status_and_per_gw_xpts_best_first():
    out = player_pool.build_player_pool(BOOT, PROJ, [14, 15])
    assert out["gws"] == [14, 15]
    ids = [p["player_id"] for p in out["players"]]
    assert ids == [1, 2, 3]  # 11.5, 8.0, then the unprojected one last
    salah, haaland, unproj = out["players"]
    assert salah["price_m"] == 13.1 and salah["pos"] == "MID" and salah["team_short"] == "LIV"
    assert salah["xpts"] == {"14": 6.0, "15": 5.5} and salah["xpts_total"] == 11.5
    assert haaland["xpts"]["15"] is None  # missing is None, never 0
    assert haaland["chance"] == 75 and haaland["news"] == "Knock" and haaland["status"] == "d"
    assert unproj["xpts"] == {"14": None, "15": None} and unproj["xpts_total"] is None
    assert unproj["news"] is None


def test_pool_without_projection_still_lists_everyone():
    out = player_pool.build_player_pool(BOOT, None, [14])
    assert len(out["players"]) == 3 and all(p["xpts_total"] is None for p in out["players"])


@pytest.fixture()
def client(monkeypatch):
    monkeypatch.setenv("FPL_API_KEY", "k3y")
    from fastapi.testclient import TestClient
    import api.main as main
    importlib.reload(main)
    calls = []

    def fake_proj(gw, h, finished_gw_max=None):
        calls.append((gw, h, finished_gw_max))
        return PROJ

    monkeypatch.setattr(main, "get_bootstrap_cached", lambda: BOOT)
    monkeypatch.setattr(main, "get_projections_cached", fake_proj)
    monkeypatch.setattr(main.player_knowledge, "apply", lambda proj, gws, **kw: (proj, []))
    return TestClient(main.app, headers={"X-API-Key": "k3y"}), calls


def test_route_defaults_to_next_gw_and_clips_to_the_season(client):
    c, calls = client
    res = c.get("/players/pool")
    assert res.status_code == 200, res.text
    body = res.json()
    # Window starts at the next GW and stops at the last event (15), not 14+5.
    assert body["gws"] == [14, 15] and calls == [(14, 2, 13)]
    assert body["xpts_source"] == "model"
    assert body["players"][0]["web_name"] == "Salah"


def test_route_needs_auth(client):
    c, _ = client
    assert c.get("/players/pool", headers={"X-API-Key": "wrong"}).status_code == 401


def test_route_survives_a_projection_failure(client, monkeypatch):
    c, _ = client
    import api.main as main

    def boom(*a, **k):
        raise RuntimeError("model down")

    monkeypatch.setattr(main, "get_projections_cached", boom)
    body = c.get("/players/pool", params={"gw_start": 14, "horizon_gws": 1}).json()
    assert body["gws"] == [14] and body["xpts_source"] is None
    assert all(p["xpts_total"] is None for p in body["players"])
