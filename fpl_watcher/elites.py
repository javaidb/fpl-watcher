"""What the elite managers (config.yaml `elites:`) are doing, set against my plan.

From their public squads at the last deadline and their transfers:
  validation   my captain, each transfer in and out, and my squad after the plan: how many of
               them own it, captain it, bought or sold it lately
  captaincy    who they captained
  activity     their net buys and sales over the last `recent_gws` gameweeks
  suggestions  players they back (owned by min_owners+, or net-bought by min_net_buys+) that my
               planned squad lacks, each with the best single swap for it, scored like any transfer
  backing      Tally.backing(pid) feeds the transfer score itself (suggest.elite_weight): the plan
               leans toward players they own and are buying, and away from ones they're selling

Their squads are the ones going into the next deadline (before a Free Hit, which reverts); their
captains are the ones they actually chose at the last deadline. Transfers in Free Hit weeks are
left out. Transfers for the coming deadline aren't public until it passes.
"""
from __future__ import annotations

import math
import statistics
from collections import Counter
from dataclasses import dataclass, field

from .config import EliteSettings
from .transfers import Move, Search


def _ids(picks: dict | None) -> list[int]:
    return [p["element"] for p in (picks or {}).get("picks") or []]


def _role(picks: dict | None, flag: str) -> int | None:
    return next((p["element"] for p in (picks or {}).get("picks") or [] if p.get(flag)), None)


def net_moves(transfers: list[dict], gws: set[int]) -> tuple[set[int], set[int]]:
    """One manager's players in and out over `gws`; a player bought and sold again cancels."""
    ins = {t["element_in"] for t in transfers if t.get("event") in gws}
    outs = {t["element_out"] for t in transfers if t.get("event") in gws}
    return ins - outs, outs - ins


TRANSFER_WINDOW = 3          # a transfer is judged on its GW and the 2 after


def live_points(live: dict) -> dict[int, dict[int, int]]:
    """gw -> player -> points, from event/{gw}/live."""
    return {int(g): {el["id"]: (el.get("stats") or {}).get("total_points") or 0 for el in d.get("elements") or []}
            for g, d in (live or {}).items()}


def transfer_record(transfers: list[dict], history: dict, points: dict[int, dict[int, int]],
                    next_gw: int) -> tuple[float, int]:
    """What a manager's transfers gained this season: in minus out actual points over each one's GW
    and the 2 after, minus hits, for every transfer whose window has finished before next_gw.
    Wildcard and Free Hit weeks are left out. (total, transfers judged)"""
    chips = {c["event"]: c["name"] for c in history.get("chips") or []}
    rows = {h["event"]: h for h in history.get("current") or []}
    start = min(rows, default=1)
    total, n, weeks = 0.0, 0, set()
    for t in transfers:
        g = t.get("event") or 0
        window = range(g, g + TRANSFER_WINDOW)
        if g <= start or chips.get(g) in ("wildcard", "freehit") or g + TRANSFER_WINDOW > next_gw \
                or any(w not in points for w in window):
            continue
        total += sum(points[w].get(t["element_in"], 0) - points[w].get(t["element_out"], 0) for w in window)
        n += 1
        weeks.add(g)
    total -= sum((rows.get(g) or {}).get("event_transfers_cost") or 0 for g in weeks)
    return total, n


def track_records(histories: dict[int, dict], es: EliteSettings,
                  transfer_gains: dict[int, tuple[float, int]] | None = None) -> dict[int, dict]:
    """Each manager's weight from their track record, against the group: what their transfers
    gained this season, points per gameweek this season, past 3 seasons' finishing ranks.
    Weights average 1."""
    ppg_raw, past = {}, {}
    for mid, h in histories.items():
        rows = h.get("current") or []
        if rows:
            ppg_raw[mid] = (rows[-1].get("total_points") or 0, len(rows))
        ranks = [s["rank"] for s in (h.get("past") or [])[-3:] if s.get("rank")]
        if ranks:
            past[mid] = statistics.median(math.log10(r) for r in ranks)
    avg = statistics.median(t / n for t, n in ppg_raw.values()) if ppg_raw else 0.0
    k0 = es.track_shrink_gws
    ppg = {mid: (t + avg * k0) / (n + k0) for mid, (t, n) in ppg_raw.items()}

    def z(values: dict[int, float], floor: float) -> dict[int, float]:
        if len(values) < 2:
            return {m: 0.0 for m in values}
        mean = statistics.mean(values.values())
        sd = max(statistics.pstdev(values.values()), floor)
        return {m: (v - mean) / sd for m, v in values.items()}

    gains = {mid: total / (n + es.track_shrink_transfers) for mid, (total, n) in (transfer_gains or {}).items()}
    zs, zp, zt = z(ppg, 1.0), z(past, 0.25), z(gains, 0.5)
    out = {}
    for mid in histories:
        score = (es.track_transfer_share * zt.get(mid, 0.0) + es.track_season_share * zs.get(mid, 0.0)
                 - es.track_past_share * zp.get(mid, 0.0))                           # a lower rank is better
        tg = (transfer_gains or {}).get(mid)
        out[mid] = {"weight": min(2.0, max(0.25, 1 + es.track_record * score)), "z": round(score, 2),
                    "ppg": round(ppg_raw[mid][0] / ppg_raw[mid][1], 1) if mid in ppg_raw else None,
                    "past_rank": round(10 ** past[mid]) if mid in past else None,
                    "transfer_gain": round(tg[0] / tg[1], 1) if tg and tg[1] else None,
                    "transfers_judged": tg[1] if tg else 0}
    mean_w = statistics.mean(r["weight"] for r in out.values()) if out else 1.0
    for r in out.values():
        r["weight"] = round(r["weight"] / mean_w, 3)
    return out


@dataclass
class Tally:
    n: int
    window: set[int]
    owners: Counter = field(default_factory=Counter)        # head counts, for display
    captains: Counter = field(default_factory=Counter)
    bought: Counter = field(default_factory=Counter)
    sold: Counter = field(default_factory=Counter)
    managers: list[dict] = field(default_factory=list)
    # the same, each manager counted by his track-record weight (weights average 1, so these sum
    # like head counts): these drive the scoring
    w_owners: Counter = field(default_factory=Counter)
    w_captains: Counter = field(default_factory=Counter)
    w_bought: Counter = field(default_factory=Counter)
    w_sold: Counter = field(default_factory=Counter)

    def backing(self, pid: int) -> float:
        """0 (none of them) to ~1.5: owned by all and bought by all lately. Selling counts against."""
        if not self.n:
            return 0.0
        return max(0.0, (self.w_owners[pid] + 0.5 * (self.w_bought[pid] - self.w_sold[pid])) / self.n)

    def captaincy(self, pid: int) -> float:
        """0 to 1: the share who captained him at the last deadline and the share who own him, averaged."""
        if not self.n:
            return 0.0
        return (self.w_captains[pid] + self.w_owners[pid]) / (2 * self.n)

    def backed(self, es: EliteSettings) -> set[int]:
        """Players they back enough to be always searched as buys."""
        return {p for p in set(self.owners) | set(self.bought)
                if self.w_owners[p] >= es.min_owners or self.w_bought[p] - self.w_sold[p] >= es.min_net_buys}


def tally(raw: dict, es: EliteSettings, next_gw: int, elements: dict[int, dict]) -> Tally | None:
    elites = {mid: e for mid, e in (raw.get("elites") or {}).items() if e.get("squad")}
    if not elites:
        return None
    t = Tally(len(elites), set(range(max(1, next_gw - es.recent_gws), next_gw)))
    points = live_points(raw.get("live") or {})
    gains = {mid: transfer_record(e.get("transfers") or [], e["history"], points, next_gw) for mid, e in elites.items()}
    record = track_records({mid: e["history"] for mid, e in elites.items()}, es, gains)
    for mid, e in elites.items():
        w = record[mid]["weight"]
        squad = set(_ids(e["squad"]))
        t.owners.update(squad)
        t.w_owners.update({p: w for p in squad})
        cap, vice = _role(e["picks"], "is_captain"), _role(e["picks"], "is_vice_captain")
        if cap:
            t.captains[cap] += 1
            t.w_captains[cap] += w
        fh = {c["event"] for c in e["history"].get("chips") or [] if c["name"] == "freehit"}
        ins, outs = net_moves(e.get("transfers") or [], t.window - fh)
        t.bought.update(ins)
        t.sold.update(outs)
        t.w_bought.update({p: w for p in ins})
        t.w_sold.update({p: w for p in outs})
        eh = (e["picks"] or {}).get("entry_history") or {}
        current = (e["history"].get("current") or [{}])[-1]
        t.managers.append({
            "id": mid, "name": e["name"], "total": current.get("total_points"), "rank": current.get("overall_rank"),
            "weight": w, "ppg": record[mid]["ppg"], "past_rank": record[mid]["past_rank"],
            "transfer_gain": record[mid]["transfer_gain"], "transfers_judged": record[mid]["transfers_judged"],
            "gw": e["picks_gw"], "gw_points": eh.get("points"),
            "captain": elements[cap]["web_name"] if cap in elements else None,
            "vice": elements[vice]["web_name"] if vice in elements else None,
            "chip": (e["picks"] or {}).get("active_chip"),
            "bought": [elements[p]["web_name"] for p in sorted(ins) if p in elements],
            "sold": [elements[p]["web_name"] for p in sorted(outs) if p in elements]})
    t.managers.sort(key=lambda m: m["rank"] or 10**9)
    return t


def analyse(t: Tally, es: EliteSettings, search: Search, planned: list[int], planned_bank: int,
            moves: list[Move], captain: int | None, player) -> dict:
    """`player(pid)` gives the snapshot's player dict (name, team, position, projections)."""
    n, elements = t.n, search.elements
    owners, captains, bought, sold = t.owners, t.captains, t.bought, t.sold

    def stats(pid: int) -> dict:
        return {"owners": owners[pid], "captained": captains[pid], "bought": bought[pid], "sold": sold[pid]}

    def named(pid: int) -> dict:
        return {"name": elements[pid]["web_name"], **stats(pid)}

    validation = {
        "captain": named(captain) if captain else None,
        "transfers_in": [named(m.into) for m in moves],
        "transfers_out": [named(m.out) for m in moves],
        "squad": sorted((named(p) for p in planned), key=lambda x: (-x["owners"], x["name"])),
    }

    # (b) players they back that the planned squad lacks, each with its best swap, fully scored
    have = set(planned)
    backed = [pid for pid in t.backed(es) if pid not in have and pid in elements
              and elements[pid].get("element_type") in (1, 2, 3, 4)]
    backed.sort(key=lambda p: (-(owners[p] + bought[p] - sold[p]), -search.proj[p]["horizon_value"]))
    base = search.option([], planned, planned_bank)
    suggestions = []
    for pid in backed[:es.max_suggestions]:
        best = None
        for out in planned:
            if search.positions[out] != search.positions[pid]:
                continue
            res = search.apply(planned, planned_bank, [Move(out, pid)])
            if res is None:
                continue
            o = search.option([Move(out, pid)], *res)
            if best is None or o.value > best[1].value:
                best = (out, o)
        el = elements[pid]
        chance = el.get("chance_of_playing_next_round")
        swap = None
        if best:
            o = best[1]
            swap = {"out": elements[best[0]]["web_name"], "gain": round(o.value - base.value, 1),
                    "points": round(o.points - base.points, 1), "money": round(o.money - base.money, 1),
                    "elite": round(o.elite - base.elite, 1), "bank_after": round(o.bank / 10, 1)}
        suggestions.append({
            **player(pid), "cost": round(el["now_cost"] / 10, 1), **stats(pid),
            "flag": None if el.get("status", "a") == "a" else f"{el.get('status')} {chance if chance is not None else '?'}%",
            "swap": swap, "blocked": None if best else "no affordable swap (budget or 3-per-club)"})

    w = sorted(t.window)
    return {
        "count": n,
        "window": [w[0], w[-1]] if w else None,
        "managers": t.managers,
        "captaincy": [{"name": elements[p]["web_name"], "count": c} for p, c in captains.most_common(4) if p in elements],
        "activity": {
            "bought": [{"name": elements[p]["web_name"], "count": c} for p, c in bought.most_common(8) if p in elements],
            "sold": [{"name": elements[p]["web_name"], "count": c} for p, c in sold.most_common(8) if p in elements],
        },
        "validation": validation,
        "suggestions": suggestions,
    }
