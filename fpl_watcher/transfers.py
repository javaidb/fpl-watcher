"""Transfer advice: the best 1, 2, ... transfers, and whether to make them or roll.

Prices are in tenths of a million, as the API gives them.

A squad's worth is lineup.squad_value (best XI each GW over the horizon, discounted). For n
transfers the score is
    gain(n) - hit_cost x max(0, n - FT) + ft_value x (free transfers carried to next week)
and the n with the best score wins; n = 0 means roll.
"""
from __future__ import annotations

import itertools
from collections import Counter
from dataclasses import dataclass, field

from .config import SuggestSettings
from .lineup import squad_value
from .projection import POSITIONS

MAX_PER_CLUB = 3
MAX_FREE_TRANSFERS = 5


# ---- selling prices ------------------------------------------------------------------------------

def selling_price(purchase: int, now: int) -> int:
    """FPL keeps half of any rise (rounded down), and passes on all of any fall."""
    return purchase + (now - purchase) // 2 if now > purchase else now


def purchase_prices(squad: list[int], elements: dict[int, dict], transfers: list[dict],
                    freehit_gws: set[int]) -> dict[int, int]:
    """What each squad player was bought for: their latest transfer in (Free Hit weeks don't count,
    that squad reverted), else their start-of-season price (owned since the start)."""
    bought: dict[int, tuple] = {}
    for t in transfers or []:
        if t.get("event") in freehit_gws:
            continue
        key = (t.get("event") or 0, t.get("time") or "")
        pid = t["element_in"]
        if pid not in bought or key > bought[pid][0]:
            bought[pid] = (key, t["element_in_cost"])
    out = {}
    for pid in squad:
        el = elements[pid]
        out[pid] = bought[pid][1] if pid in bought else el["now_cost"] - (el.get("cost_change_start") or 0)
    return out


# ---- search --------------------------------------------------------------------------------------

@dataclass
class Move:
    out: int
    into: int


@dataclass
class Option:
    moves: list[Move]
    value: float              # squad value after the moves
    bank: int                 # left in the bank, tenths
    gain: float = 0.0
    hit: float = 0.0
    score: float = 0.0
    next_ft: int | None = None


@dataclass
class Search:
    squad: list[int]
    bank: int
    sells: dict[int, int]
    elements: dict[int, dict]
    proj: dict[int, dict]
    gws: list[int]
    s: SuggestSettings
    positions: dict[int, str] = field(init=False)
    candidates: dict[str, list[int]] = field(init=False)

    def __post_init__(self):
        self.positions = {pid: POSITIONS.get(el["element_type"], "?") for pid, el in self.elements.items()}
        owned = set(self.squad)
        pool: dict[str, list[int]] = {}
        for pid, el in self.elements.items():
            pos = self.positions[pid]
            if pos == "?" or pid in owned or el.get("removed") or el.get("can_select") is False:
                continue
            chance = el.get("chance_of_playing_next_round")
            if chance is not None and chance < self.s.min_chance_in:
                continue
            if el.get("status", "a") not in ("a", "d"):
                continue
            pool.setdefault(pos, []).append(pid)
        n = self.s.candidates_per_position
        self.candidates = {pos: sorted(ids, key=lambda i: -self.proj[i]["horizon_value"])[:n]
                           for pos, ids in pool.items()}

    def value(self, squad: list[int]) -> float:
        return squad_value(squad, self.positions, self.proj, self.gws, self.s.decay, self.s.bench_weight)

    def _clubs_ok(self, squad: list[int], moves: list[Move]) -> bool:
        """Only the clubs of players coming in are checked: a squad is never blocked by a
        limit it already broke (FPL won't allow that, but bad data shouldn't stop the advice)."""
        counts = Counter(self.elements[p]["team"] for p in squad)
        return all(counts[self.elements[m.into]["team"]] <= MAX_PER_CLUB for m in moves)

    def _sell(self, pid: int) -> int:
        return self.sells.get(pid, self.elements[pid]["now_cost"])

    def apply(self, squad: list[int], bank: int, moves: list[Move]) -> tuple[list[int], int] | None:
        squad = list(squad)
        for m in moves:
            bank += self._sell(m.out) - self.elements[m.into]["now_cost"]
            squad[squad.index(m.out)] = m.into
        if bank < 0 or not self._clubs_ok(squad, moves):
            return None
        return squad, bank

    def best_singles(self, squad: list[int], bank: int, frozen: set[int] = frozenset(), top: int = 3) -> list[Option]:
        found = []
        for out in squad:
            if out in frozen:
                continue
            for cand in self.candidates.get(self.positions[out], []):
                if cand in squad or cand in frozen:
                    continue
                moves = [Move(out, cand)]
                res = self.apply(squad, bank, moves)
                if res:
                    found.append(Option(moves, self.value(res[0]), res[1]))
        found.sort(key=lambda o: -o.value)
        return found[:top]

    def best_pair(self, squad: list[int], bank: int) -> Option | None:
        best = None
        for o1, o2 in itertools.combinations(squad, 2):
            c1s = self.candidates.get(self.positions[o1], [])
            c2s = self.candidates.get(self.positions[o2], [])
            for c1 in c1s:
                for c2 in c2s:
                    if c1 == c2:
                        continue
                    moves = [Move(o1, c1), Move(o2, c2)]
                    res = self.apply(squad, bank, moves)
                    if not res:
                        continue
                    v = self.value(res[0])
                    if best is None or v > best.value:
                        best = Option(moves, v, res[1])
        return best


def advise(search: Search, free_transfers: int | None) -> dict:
    s = search.s
    base = search.value(search.squad)
    options: dict[int, Option] = {0: Option([], base, search.bank)}
    singles = search.best_singles(search.squad, search.bank)
    if singles:
        options[1] = singles[0]
    if s.max_transfers >= 2:
        pair = search.best_pair(search.squad, search.bank)
        if pair:
            options[2] = pair
    # 3+: greedy, the best single on top of the previous option
    n = 2
    while n < s.max_transfers and n in options:
        prev = options[n]
        res = search.apply(search.squad, search.bank, prev.moves)
        frozen = {m.out for m in prev.moves} | {m.into for m in prev.moves}
        more = search.best_singles(res[0], res[1], frozen, top=1)
        if not more:
            break
        options[n + 1] = Option(prev.moves + more[0].moves, more[0].value, more[0].bank)
        n += 1

    for o in singles:
        o.gain = o.value - base
    for k, o in options.items():
        o.gain = o.value - base
        if free_transfers is None:            # first deadline not passed: unlimited
            o.hit, o.next_ft = 0.0, None
            o.score = o.gain
        else:
            o.hit = s.hit_cost * max(0, k - free_transfers)
            o.next_ft = min(MAX_FREE_TRANSFERS, max(free_transfers - k, 0) + 1)
            o.score = o.gain - o.hit + s.ft_value * o.next_ft
    choice = max(options, key=lambda k: (round(options[k].score, 6), -k))
    return {"base_value": base, "options": options, "choice": choice,
            "alternatives": singles[1:], "free_transfers": free_transfers}
