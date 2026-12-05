"""Head-to-head hedge in optimize_lineup: own GK/DEF vs own attackers."""
import pandas as pd

from src import config, optimizer

# team ids: 1 = BRE, 2 = MCI (they meet), others are neutral.
SQUAD = [
    # id, name, pos, team, xpts
    (1, "Trafford", "GKP", 3, 4.4),
    (2, "Kinsky", "GKP", 4, 3.6),
    (3, "Hill", "DEF", 5, 6.24),
    (4, "Ajer", "DEF", 1, 4.52),       # BRE, faces MCI
    (5, "VanHecke", "DEF", 6, 4.45),
    (6, "Jacquet", "DEF", 7, 4.2),
    (7, "Konsa", "DEF", 8, 3.5),
    (8, "Barnes", "MID", 9, 6.79),
    (9, "Tavernier", "MID", 5, 5.66),
    (10, "Wirtz", "MID", 10, 5.56),
    (11, "GibbsWhite", "MID", 11, 5.13),
    (12, "Rogers", "MID", 8, 3.9),
    (13, "CalvertLewin", "FWD", 12, 5.71),
    (14, "Barry", "FWD", 13, 5.56),
    (15, "Haaland", "FWD", 2, 5.29),   # MCI, faces BRE
]
OPPONENTS = {1: {2}, 2: {1}}


def _frames():
    squad = pd.DataFrame([{"player_id": i, "web_name": n, "pos": p, "team": t} for i, n, p, t, _ in SQUAD])
    proj = pd.DataFrame([{"id": i, "team": t, "xpts_gw15": x} for i, _, _, t, x in SQUAD])
    return squad, proj


def _xi_ids(res):
    return set(int(x) for x in res["starting_xi"]["player_id"])


def test_without_opponents_lineup_is_pure_xpts():
    squad, proj = _frames()
    res = optimizer.optimize_lineup(squad, proj, "xpts_gw15")
    assert {4, 15} <= _xi_ids(res)
    assert res.get("h2h_conflicts", []) == []


def test_close_alternative_benches_the_clashing_defender():
    squad, proj = _frames()
    plain = optimizer.optimize_lineup(squad, proj, "xpts_gw15")
    res = optimizer.optimize_lineup(squad, proj, "xpts_gw15", opponents=OPPONENTS)
    ids = _xi_ids(res)
    assert 15 in ids and 4 not in ids and 6 in ids  # Jacquet in for Ajer (−0.32 < 0.75)
    assert res["h2h_conflicts"] == []
    # Reported points never include the penalty: exactly the 0.32 given up.
    assert round(plain["projected_points_with_captain"] - res["projected_points_with_captain"], 2) == 0.32


def test_clearly_better_player_still_starts_and_is_reported(monkeypatch):
    squad, proj = _frames()
    proj.loc[proj["id"] == 4, "xpts_gw15"] = 6.0  # Ajer now 1.8 clear of Jacquet
    res = optimizer.optimize_lineup(squad, proj, "xpts_gw15", opponents=OPPONENTS)
    assert {4, 15} <= _xi_ids(res)
    assert res["h2h_conflicts"] == [
        {"defender_id": 4, "defender": "Ajer", "attacker_id": 15, "attacker": "Haaland"}
    ]


def test_penalty_zero_disables(monkeypatch):
    monkeypatch.setattr(config, "LINEUP_H2H_CONFLICT_PENALTY", 0.0)
    squad, proj = _frames()
    res = optimizer.optimize_lineup(squad, proj, "xpts_gw15", opponents=OPPONENTS)
    assert {4, 15} <= _xi_ids(res)


def test_team_falls_back_to_projections_when_squad_has_none():
    squad, proj = _frames()
    squad = squad.drop(columns=["team"])
    res = optimizer.optimize_lineup(squad, proj, "xpts_gw15", opponents=OPPONENTS)
    assert 4 not in _xi_ids(res)
