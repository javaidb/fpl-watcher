"""The best legal starting XI for one gameweek, and a squad's value over the horizon.

Rules: 1 goalkeeper; at least 3 DEF, 2 MID, 1 FWD; at most 5 DEF, 5 MID, 3 FWD; 11 in all.
Greedy is optimal here: fill each position's minimum with its best players, then add the best
remaining outfielders while their position has room.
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


def best_xi(players: list[tuple[int, str, float]]) -> Lineup:
    """players: (id, position, projected points)."""
    ranked = sorted(players, key=lambda p: -p[2])
    gks = [p for p in ranked if p[1] == "GKP"]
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
    by_pts = sorted(start, key=lambda p: -p[2])
    captain = by_pts[0] if by_pts else None
    vice = by_pts[1] if len(by_pts) > 1 else None
    pts = sum(p[2] for p in start) + (captain[2] if captain else 0)
    order = {"GKP": 0, "DEF": 1, "MID": 2, "FWD": 3}
    start.sort(key=lambda p: (order[p[1]], -p[2]))
    return Lineup([p[0] for p in start], [p[0] for p in bench], captain and captain[0],
                  vice and vice[0], round(pts, 2), round(sum(p[2] for p in bench), 2))


def squad_value(squad: list[int], positions: dict[int, str], proj: dict[int, dict], gws: list[int],
                decay: float, bench_weight: float) -> float:
    """Sum over the horizon of decay^i x (best XI points + bench_weight x bench points)."""
    total = 0.0
    for i, g in enumerate(gws):
        xi = best_xi([(pid, positions[pid], proj[pid]["by_gw"].get(g, 0.0)) for pid in squad])
        total += decay ** i * (xi.points + bench_weight * xi.bench_points)
    return total
