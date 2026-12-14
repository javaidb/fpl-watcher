from fpl_watcher.lineup import best_xi, squad_value


def squad(def_pts=(9, 9, 9, 9, 9), mid_pts=(5, 5, 5, 5, 5), fwd_pts=(4, 4, 4)):
    players = [(1, "GKP", 3.0), (2, "GKP", 5.0)]
    pid = 3
    for pos, pts in (("DEF", def_pts), ("MID", mid_pts), ("FWD", fwd_pts)):
        for p in pts:
            players.append((pid, pos, float(p)))
            pid += 1
    return players


def counts(players, ids):
    pos = {p[0]: p[1] for p in players}
    out = {}
    for i in ids:
        out[pos[i]] = out.get(pos[i], 0) + 1
    return out


def test_formation_caps_defenders():
    players = squad()
    xi = best_xi(players)
    c = counts(players, xi.starting)
    assert len(xi.starting) == 11 and c == {"GKP": 1, "DEF": 5, "MID": 4, "FWD": 1}


def test_formation_minimums():
    players = squad(def_pts=(1, 1, 1, 1, 1), mid_pts=(1, 1, 1, 1, 1), fwd_pts=(9, 9, 9))
    c = counts(players, best_xi(players).starting)
    assert c["DEF"] >= 3 and c["MID"] >= 2 and c["FWD"] == 3


def test_captain_and_bench():
    players = squad(mid_pts=(5, 5, 12, 5, 5))
    xi = best_xi(players)
    assert xi.captain == 10 and xi.vice in {3, 4, 5, 6, 7}
    assert xi.starting[0] == 2                   # the better keeper starts
    assert xi.bench[0] == 1                      # the other keeper is first on the bench
    assert xi.points == sum(p[2] for p in players if p[0] in xi.starting) + 12


def test_squad_value_discounts_later_gws():
    players = squad()
    pos = {p[0]: p[1] for p in players}
    proj = {p[0]: {"by_gw": {1: p[2], 2: p[2]}} for p in players}
    one = squad_value(list(pos), pos, proj, [1], 0.5, 0.0)
    two = squad_value(list(pos), pos, proj, [1, 2], 0.5, 0.0)
    assert two == one * 1.5
