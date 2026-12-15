"""What the elite managers (config.yaml `elites:`) are doing, set against my plan.

From their public squads at the last deadline and their transfers:
  validation   my captain, each transfer in and out, and my squad after the plan: how many of
               them own it, captain it, bought or sold it lately
  captaincy    who they captained
  activity     their net buys and sales over the last `recent_gws` gameweeks
  suggestions  players they back (owned by min_owners+, or net-bought by min_net_buys+) that my
               planned squad lacks, each with the best single swap for it and what my own
               projections make of that swap. Nothing here changes the plan: it's a second opinion.

Their squads are the ones going into the next deadline (before a Free Hit, which reverts); their
captains are the ones they actually chose at the last deadline. Transfers in Free Hit weeks are
left out. Transfers for the coming deadline aren't public until it passes.
"""
from __future__ import annotations

from collections import Counter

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


def analyse(raw: dict, es: EliteSettings, search: Search, squad: list[int], bank: int,
            planned: list[int], planned_bank: int, moves: list[Move], captain: int | None,
            next_gw: int, player) -> dict | None:
    """`player(pid)` gives the snapshot's player dict (name, team, position, projections)."""
    elites = {mid: e for mid, e in (raw.get("elites") or {}).items() if e.get("squad")}
    if not elites:
        return None
    n = len(elites)
    elements = search.elements
    window = set(range(max(1, next_gw - es.recent_gws), next_gw))

    owners: Counter = Counter()
    captains: Counter = Counter()
    bought: Counter = Counter()
    sold: Counter = Counter()
    managers = []
    for mid, e in elites.items():
        owners.update(set(_ids(e["squad"])))
        cap, vice = _role(e["picks"], "is_captain"), _role(e["picks"], "is_vice_captain")
        if cap:
            captains[cap] += 1
        fh = {c["event"] for c in e["history"].get("chips") or [] if c["name"] == "freehit"}
        ins, outs = net_moves(e.get("transfers") or [], window - fh)
        bought.update(ins)
        sold.update(outs)
        eh = (e["picks"] or {}).get("entry_history") or {}
        current = (e["history"].get("current") or [{}])[-1]
        managers.append({
            "id": mid, "name": e["name"], "total": current.get("total_points"), "rank": current.get("overall_rank"),
            "gw": e["picks_gw"], "gw_points": eh.get("points"),
            "captain": elements[cap]["web_name"] if cap in elements else None,
            "vice": elements[vice]["web_name"] if vice in elements else None,
            "chip": (e["picks"] or {}).get("active_chip"),
            "bought": [elements[p]["web_name"] for p in sorted(ins) if p in elements],
            "sold": [elements[p]["web_name"] for p in sorted(outs) if p in elements]})
    managers.sort(key=lambda m: m["rank"] or 10**9)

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

    # (b) players they back that the planned squad lacks
    have = set(planned)
    backed = [pid for pid in elements if pid not in have and elements[pid].get("element_type") in (1, 2, 3, 4)
              and (owners[pid] >= es.min_owners or bought[pid] - sold[pid] >= es.min_net_buys)]
    backed.sort(key=lambda p: (-(owners[p] + bought[p] - sold[p]), -search.proj[p]["horizon_value"]))
    base = search.value(planned)
    suggestions = []
    for pid in backed[:es.max_suggestions]:
        best = None
        for out in planned:
            if search.positions[out] != search.positions[pid]:
                continue
            res = search.apply(planned, planned_bank, [Move(out, pid)])
            if res is None:
                continue
            gain = search.value(res[0]) - base
            if best is None or gain > best[1]:
                best = (out, gain, res[1])
        el = elements[pid]
        chance = el.get("chance_of_playing_next_round")
        suggestions.append({
            **player(pid), "cost": round(el["now_cost"] / 10, 1), **stats(pid),
            "flag": None if el.get("status", "a") == "a" else f"{el.get('status')} {chance if chance is not None else '?'}%",
            "swap": {"out": elements[best[0]]["web_name"], "gain": round(best[1], 1), "bank_after": round(best[2] / 10, 1)}
            if best else None,
            "blocked": None if best else "no affordable swap (budget or 3-per-club)"})

    return {
        "count": n,
        "window": [min(window), max(window)] if window else None,
        "managers": managers,
        "captaincy": [{"name": elements[p]["web_name"], "count": c} for p, c in captains.most_common(4) if p in elements],
        "activity": {
            "bought": [{"name": elements[p]["web_name"], "count": c} for p, c in bought.most_common(8) if p in elements],
            "sold": [{"name": elements[p]["web_name"], "count": c} for p, c in sold.most_common(8) if p in elements],
        },
        "validation": validation,
        "suggestions": suggestions,
    }
