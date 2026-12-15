"""Transfer advice: the best 1, 2, ... transfers, and whether to make them or roll.

Prices are in tenths of a million, as the API gives them.

A squad's worth has three parts:
    points  lineup.squad_value: the best XI each GW over the horizon, discounted, one keeper
            unless rotating two genuinely pays, the bench barely counted
    money   money_value x £m left in the bank (it pays for a later upgrade)
    elites  elite_weight x the squad's elite backing (owned by the elite managers, and bought by
            them lately); 0 without elites configured
A transfer's gain is the change in all three. For n transfers the score is
    gain(n) - hit_cost x max(0, n - FT) + ft_value x (free transfers carried to next week)
and the n with the best score wins, n = 0 being roll. Each transfer must raise the score by at least
min_transfer_gain over one fewer, i.e. beat its own cost (a hit, or the free transfer it uses up)
by a clear margin: a near-tie means keep the transfer.

Buys are searched among each position's best projected players, best points per £, cheapest
(bench fodder: money saved there buys points elsewhere) and the elite-backed.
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
    value: float              # squad worth after the moves (points + money + elites)
    bank: int                 # left in the bank, tenths
    points: float = 0.0       # the parts of value
    money: float = 0.0
    elite: float = 0.0
    gain: float = 0.0
    hit: float = 0.0
    score: float = 0.0
    next_ft: int | None = None
    marginal: float = 0.0     # what the last transfer added on its own


@dataclass
class Search:
    squad: list[int]
    bank: int
    sells: dict[int, int]
    elements: dict[int, dict]
    proj: dict[int, dict]
    gws: list[int]
    s: SuggestSettings
    elite: dict[int, float] = field(default_factory=dict)        # player -> elite backing, 0..~1.5
    elite_backed: set[int] = field(default_factory=set)          # always considered as buys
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
        s = self.s
        hv = lambda i: self.proj[i]["horizon_value"]
        cost = lambda i: self.elements[i]["now_cost"]
        self.candidates = {}
        for pos, ids in pool.items():
            chosen = sorted(ids, key=lambda i: -hv(i))[:s.candidates_per_position]
            chosen += sorted(ids, key=lambda i: -hv(i) / max(cost(i), 1))[:s.value_candidates]
            chosen += sorted(ids, key=lambda i: (cost(i), -hv(i)))[:s.cheap_candidates]
            chosen += [i for i in ids if i in self.elite_backed]
            self.candidates[pos] = list(dict.fromkeys(chosen))

    def parts(self, squad: list[int], bank: int) -> tuple[float, float, float]:
        s = self.s
        points = squad_value(squad, self.positions, self.proj, self.gws, s.decay, s.bench_weight,
                             s.keeper_rotation_margin, s.keeper_bench_weight)
        return points, s.money_value * bank / 10, s.elite_weight * sum(self.elite.get(p, 0.0) for p in squad)

    def value(self, squad: list[int], bank: int | None = None) -> float:
        return sum(self.parts(squad, self.bank if bank is None else bank))

    def option(self, moves: list[Move], squad: list[int], bank: int) -> Option:
        pts, money, elite = self.parts(squad, bank)
        return Option(moves, pts + money + elite, bank, pts, money, elite)

    def steps(self, moves: list[Move], free_transfers: int | None) -> list[dict]:
        """An option's score, transfer by transfer, the most valuable first. Each step is what that
        transfer adds on top of the ones before it, so the steps sum to the option's whole score.
        The bank may dip below 0 part-way: FPL takes the transfers together."""
        s, squad, bank, left, out = self.s, list(self.squad), self.bank, list(moves), []

        def after(m: Move):
            new = [m.into if p == m.out else p for p in squad]
            money = bank + self._sell(m.out) - self.elements[m.into]["now_cost"]
            return new, money, self.parts(new, money)

        now = self.parts(squad, bank)
        while left:
            m = max(left, key=lambda m: sum(after(m)[2]))
            left.remove(m)
            squad, bank, parts = after(m)
            hit = ft = 0.0
            if free_transfers is not None:
                n = len(out)
                carried = lambda k: min(MAX_FREE_TRANSFERS, max(free_transfers - k, 0) + 1)
                hit = -s.hit_cost * (n >= free_transfers)
                ft = s.ft_value * (carried(n + 1) - carried(n))
            pts, money, elite = (a - b for a, b in zip(parts, now))
            out.append({"move": m, "points": pts, "money": money, "elite": elite, "ft": ft, "hit": hit,
                        "net": pts + money + elite + ft + hit})
            now = parts
        return out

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
                    found.append(self.option(moves, *res))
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
                    v = self.value(res[0], res[1])
                    if best is None or v > best.value:
                        best = Option(moves, v, res[1])
        return best and self.option(best.moves, *self.apply(squad, bank, best.moves))


def advise(search: Search, free_transfers: int | None) -> dict:
    s = search.s
    base_opt = search.option([], search.squad, search.bank)
    base = base_opt.value
    options: dict[int, Option] = {0: base_opt}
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
        options[n + 1] = Option(prev.moves + more[0].moves, more[0].value, more[0].bank,
                                more[0].points, more[0].money, more[0].elite)
        n += 1

    for o in singles:
        o.gain = o.value - base
    eligible = {0}
    for k in sorted(options):
        o = options[k]
        o.gain = o.value - base
        if free_transfers is None:            # first deadline not passed: unlimited
            o.hit, o.next_ft = 0.0, None
            o.score = o.gain
        else:
            o.hit = s.hit_cost * max(0, k - free_transfers)
            o.next_ft = min(MAX_FREE_TRANSFERS, max(free_transfers - k, 0) + 1)
            o.score = o.gain - o.hit + s.ft_value * o.next_ft
        if k:
            prev = options.get(k - 1)
            o.marginal = o.gain - prev.gain if prev else o.gain
            bar = s.min_hit_gain if o.hit > prev.hit else s.min_transfer_gain
            if k - 1 in eligible and o.score - prev.score >= bar:
                eligible.add(k)
    choice = max(eligible, key=lambda k: (round(options[k].score, 6), -k))
    return {"base_value": base, "base": base_opt, "options": options, "choice": choice, "eligible": eligible,
            "alternatives": singles[1:], "free_transfers": free_transfers}
