"""The best legal starting XI for one gameweek, and a squad's value over the horizon.

Rules: 1 goalkeeper; at least 3 DEF, 2 MID, 1 FWD; at most 5 DEF, 5 MID, 3 FWD; 11 in all.
Greedy is optimal here: fill each position's minimum with its best players, then add the best
remaining outfielders while their position has room.

Keepers: one keeper starts every week of the horizon, the one with the most points over it. Two
keepers rotate (each week the better one starts) only when that beats the single keeper by at least
`rotation_margin` points: projections are noisy, and taking the better of two each week would
otherwise make a second playing keeper look worth buying when it rarely is.
"""
from __future__ import annotations

from dataclasses import dataclass

MIN_OUTFIELD = {"DEF": 3, "MID": 2, "FWD": 1}
MAX_OUTFIELD = {"DEF": 5, "MID": 5, "FWD": 3}


@dataclass
class Lineup:
    starting: list[int]          # player ids, GK first
    bench: list[int]             # bench order: GK, then outfielders best first
    captain: int | None
    vice: int | None
    points: float                # starting XI with the captain doubled
    bench_points: float


def best_xi(players: list[tuple[int, str, float]], keeper: int | None = None,
            captain_bonus: dict[int, float] | None = None) -> Lineup:
    """players: (id, position, projected points). keeper: start this goalkeeper (else the best).
    captain_bonus: points added to a player's projection when choosing the captain and vice only
    (the elites' captaincy); the lineup's points are the plain projection."""
    ranked = sorted(players, key=lambda p: -p[2])
    gks = [p for p in ranked if p[1] == "GKP"]
    if keeper is not None:
        gks.sort(key=lambda p: p[0] != keeper)
    outfield = [p for p in ranked if p[1] != "GKP"]
    start = gks[:1]
    counts = {pos: 0 for pos in MIN_OUTFIELD}
    chosen = set()
    for pos, need in MIN_OUTFIELD.items():
        for p in outfield:
            if counts[pos] >= need:
                break
            if p[1] == pos:
                start.append(p); chosen.add(p[0]); counts[pos] += 1
    for p in outfield:
        if len(start) >= 11:
            break
        if p[0] not in chosen and counts[p[1]] < MAX_OUTFIELD[p[1]]:
            start.append(p); chosen.add(p[0]); counts[p[1]] += 1
    start_ids = {p[0] for p in start}
    bench = gks[1:] + [p for p in outfield if p[0] not in start_ids]
    bonus = captain_bonus or {}
    by_pts = sorted(start, key=lambda p: -(p[2] + bonus.get(p[0], 0.0)))
    captain = by_pts[0] if by_pts else None
    vice = by_pts[1] if len(by_pts) > 1 else None
    pts = sum(p[2] for p in start) + (captain[2] if captain else 0)
    order = {"GKP": 0, "DEF": 1, "MID": 2, "FWD": 3}
    start.sort(key=lambda p: (order[p[1]], -p[2]))
    return Lineup([p[0] for p in start], [p[0] for p in bench], captain and captain[0],
                  vice and vice[0], round(pts, 2), round(sum(p[2] for p in bench), 2))


@dataclass
class KeeperPlan:
    by_gw: dict[int, int]        # gameweek -> the keeper who starts
    rotating: bool
    rotation_gain: float         # what rotating adds over the best single keeper (0 if one keeper)
    keeper: int | None           # the single keeper (the better one when rotating)


def keeper_plan(squad: list[int], positions: dict[int, str], proj: dict[int, dict], gws: list[int],
                decay: float, rotation_margin: float | None) -> KeeperPlan:
    """rotation_margin None: the better keeper each week, always (the old behaviour)."""
    gks = [pid for pid in squad if positions[pid] == "GKP"]
    if not gks:
        return KeeperPlan({}, False, 0.0, None)
    pts = lambda pid, g: proj[pid]["by_gw"].get(g, 0.0)
    total = {k: sum(decay ** i * pts(k, g) for i, g in enumerate(gws)) for k in gks}
    best = max(gks, key=lambda k: total[k])
    weekly = {g: max(gks, key=lambda k: pts(k, g)) for g in gws}
    gain = sum(decay ** i * pts(weekly[g], g) for i, g in enumerate(gws)) - total[best]
    if rotation_margin is None or (gain >= rotation_margin and len(set(weekly.values())) > 1):
        return KeeperPlan(weekly, len(set(weekly.values())) > 1, round(gain, 2), best)
    return KeeperPlan({g: best for g in gws}, False, round(gain, 2), best)


def squad_value(squad: list[int], positions: dict[int, str], proj: dict[int, dict], gws: list[int],
                decay: float, bench_weight: float, rotation_margin: float | None = None,
                keeper_bench_weight: float | None = None) -> float:
    """Sum over the horizon of decay^i x (best XI points + bench_weight x bench outfielders' points
    + keeper_bench_weight x the backup keeper's), with the keepers as keeper_plan() sets them.
    keeper_bench_weight None: the same as bench_weight."""
    kbw = bench_weight if keeper_bench_weight is None else keeper_bench_weight
    plan = keeper_plan(squad, positions, proj, gws, decay, rotation_margin)
    total = 0.0
    for i, g in enumerate(gws):
        xi = best_xi([(pid, positions[pid], proj[pid]["by_gw"].get(g, 0.0)) for pid in squad], plan.by_gw.get(g))
        gk = sum(proj[pid]["by_gw"].get(g, 0.0) for pid in xi.bench if positions[pid] == "GKP")
        total += decay ** i * (xi.points + bench_weight * (xi.bench_points - gk) + kbw * gk)
    return total
