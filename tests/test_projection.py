from fpl_watcher.config import SuggestSettings
from dataclasses import replace

import pytest

from fpl_watcher.projection import (Norms, fixture_adjustment, fixture_multiplier, minutes_factor, position_priors, shrink, per_appearance, project_player, team_matches_played,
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
    assert per_appearance(el, "MID", S) == pytest.approx((S.weight_form * 3.5 + S.weight_ppg * 4.1) / (S.weight_form + S.weight_ppg))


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


def test_fixture_adjustment_follows_fpl_scoring():
    s = SuggestSettings()
    norms = Norms(lam=1.5, cs=0.25, lam_against=1.5)
    fwd = {**element(1, 1, etype=4), "expected_goals_per_90": "0.50", "expected_assists_per_90": "0.10"}
    gk = {**element(2, 1, etype=1), "expected_goals_per_90": "0.0", "expected_assists_per_90": "0.0"}
    avg = {"fdr": 3, "home": True, "lam": 1.5, "lam_against": 1.5, "cs": 0.25}
    assert fixture_adjustment(avg, fwd, "FWD", s, norms) == 0 and fixture_adjustment(avg, gk, "GKP", s, norms) == 0
    # the forward's goal/assist points (4 x 0.5 + 3 x 0.1 = 2.3) scale with team expected goals: +50% -> +1.15
    easy_attack = {**avg, "lam": 2.25}
    assert fixture_adjustment(easy_attack, fwd, "FWD", s, norms) == pytest.approx(1.15)
    # a keeper: clean sheet 4 x (0.39 - 0.25) = 0.56, conceded -0.5 x (1.0 - 1.5) = +0.25
    easy_defence = {**avg, "cs": 0.39, "lam_against": 1.0}
    assert fixture_adjustment(easy_defence, gk, "GKP", s, norms) == pytest.approx(0.81)
    assert fixture_adjustment(easy_defence, gk, "GKP", replace(s, fixture_strength=0), norms) == 0


def test_shrink_toward_position_average():
    assert shrink(12.0, 2, 4.0, 8) == pytest.approx(5.6)
    assert shrink(12.0, 2, None, 8) == 12.0 and shrink(12.0, 2, 4.0, 0) == 12.0
    priors = position_priors([{"element_type": 3, "starts": 6, "points_per_game": "5", "form": "4"},
                              {"element_type": 3, "starts": 6, "points_per_game": "3", "form": "2"},
                              {"element_type": 3, "starts": 1, "points_per_game": "20", "form": "20"}])
    assert priors == {"MID": {"ppg": 4.0, "form": 3.0}}


def test_fdr_mode_ignores_model():
    s = SuggestSettings(fixture_model="fdr")
    fx = {"fdr": 2, "home": True, "lam": 3.0, "cs": 0.9}
    assert fixture_multiplier(fx, "MID", s, Norms(1.5, 0.25)) == 1.12 * 1.05
