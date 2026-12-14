from fpl_watcher.config import SuggestSettings
from fpl_watcher.projection import (Norms, fixture_multiplier, minutes_factor, per_appearance, project_player, team_matches_played,
                                    xg_points)

from .conftest import element

S = SuggestSettings(ep_next_weight=0.0, fixture_model="fdr")


def test_easier_fixture_beats_harder():
    el = element(1, 1)
    easy = project_player(el, {5: [{"fdr": 2, "home": True}]}, [5], 4, S)["by_gw"][5]
    hard = project_player(el, {5: [{"fdr": 4, "home": False}]}, [5], 4, S)["by_gw"][5]
    assert easy > hard > 0


def test_blank_is_zero_double_sums():
    el = element(1, 1)
    single = project_player(el, {5: [{"fdr": 3, "home": True}]}, [5, 6], 4, S)["by_gw"]
    double = project_player(el, {5: [{"fdr": 3, "home": True}, {"fdr": 3, "home": True}]}, [5, 6], 4, S)["by_gw"]
    assert single[6] == 0.0
    assert double[5] == 2 * single[5]


def test_injured_now_recovers_later():
    el = element(1, 1, status="i", chance=0)
    by_gw = project_player(el, {g: [{"fdr": 3, "home": True}] for g in (5, 6, 7)}, [5, 6, 7], 4, S)["by_gw"]
    assert by_gw[5] == 0.0 and 0 < by_gw[6] < by_gw[7]


def test_missing_underlying_numbers():
    el = element(1, 1)
    for k in ("expected_goals_per_90", "expected_assists_per_90"):
        el.pop(k)
    assert xg_points(el, "MID") is None
    assert per_appearance(el, "MID", S) == (0.25 * 3.5 + 0.40 * 4.1) / 0.65


def test_minutes_factor_and_played():
    assert minutes_factor({"starts": 2}, 4) == 0.5
    assert minutes_factor({"starts": 9}, 4) == 1.0
    assert minutes_factor({"starts": 0}, 0) == 1.0           # season start
    fx = [{"team_h": 1, "team_a": 2, "finished": True},
          {"team_h": 1, "team_a": 3, "finished": False, "finished_provisional": True},
          {"team_h": 2, "team_a": 3, "finished": False}]
    assert team_matches_played(fx) == {1: 2, 2: 1, 3: 1}


def test_ep_next_blend_only_next_gw():
    el = element(1, 1, ep="10.0")
    s = SuggestSettings(ep_next_weight=1.0, fixture_model="fdr")
    by_gw = project_player(el, {5: [{"fdr": 3, "home": True}], 6: [{"fdr": 3, "home": True}]}, [5, 6], 4, s)["by_gw"]
    assert by_gw[5] == 10.0 and by_gw[6] != 10.0


def test_ratings_multiplier_by_position():
    s = SuggestSettings(ep_next_weight=0.0)
    norms = Norms(lam=1.5, cs=0.25)
    easy = {"fdr": 3, "home": True, "lam": 2.5, "cs": 0.45}     # weak opponent
    hard = {"fdr": 3, "home": True, "lam": 0.8, "cs": 0.08}     # strong opponent
    for pos in ("GKP", "DEF", "MID", "FWD"):
        assert fixture_multiplier(easy, pos, s, norms) > 1 > fixture_multiplier(hard, pos, s, norms)
    avg = {"fdr": 3, "home": True, "lam": 1.5, "cs": 0.25}
    assert fixture_multiplier(avg, "DEF", s, norms) == 1.0
    # a defender leans on clean sheets more than a forward does
    cs_only = {"fdr": 3, "home": True, "lam": 1.5, "cs": 0.5}
    assert fixture_multiplier(cs_only, "DEF", s, norms) > fixture_multiplier(cs_only, "FWD", s, norms) == 1.0


def test_fdr_mode_ignores_model():
    s = SuggestSettings(fixture_model="fdr")
    fx = {"fdr": 2, "home": True, "lam": 3.0, "cs": 0.9}
    assert fixture_multiplier(fx, "MID", s, Norms(1.5, 0.25)) == 1.12 * 1.05
