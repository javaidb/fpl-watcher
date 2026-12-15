"""The elite managers' season so far: backfilled from public data, and what their transfers say.

Backfill (gather): each manager's history (points, rank, bank, transfers made, bench points per GW;
chips; past seasons), their transfer list (with the prices paid), and their picks for every past
gameweek. Past picks never change, so they are cached for good; about 17 requests a manager the
first time, 2 after.

Strategy (analyse), per manager and as a median across them, with you alongside:
  activity   transfers per normal week, how often they roll, hits, how many free transfers they
             had when they moved (do they bank?), chips and when
  outcomes   each transfer's in-player minus out-player actual points over that GW and the 2 after,
             hits taken off; Wildcard and Free Hit weeks apart
  timing     how long before the deadline they move (early, chasing price rises, or late, for news)
  squad      money left in the bank, bench points, what the bench and backup keeper cost
  captaincy  their captain's points against the best in their XI
  model      where their buys ranked in our own projections at the time (as the backtest rebuilds
             them), and how those buys did against our top pick at the same position and price

tally_as_of(g) rebuilds the elite signal as it stood at a past deadline, for the backtest.
"""
from __future__ import annotations

import datetime as dt
import logging
import statistics
from collections import Counter

from .api import FplClient, FplError
from .compile import estimate_free_transfers
from .config import EliteSettings
from .elites import Tally, tally

log = logging.getLogger(__name__)

WINDOW = 3                    # a transfer is judged on its GW and the 2 after
CHIP_WEEKS = ("wildcard", "freehit")


# ---- backfill ------------------------------------------------------------------------------------

def gather_history(client: FplClient, managers, gws: list[int]) -> dict[int, dict]:
    out = {}
    for m in managers:
        try:
            history = client.history(m.id)
            transfers = client.transfers(m.id)
        except FplError as e:
            log.warning("elite %s (%s): %s", m.name, m.id, e)
            continue
        played = {h["event"] for h in history.get("current") or []}
        picks = {}
        for g in gws:
            if g in played:
                try:
                    picks[g] = client.past_picks(m.id, g)
                except FplError as e:
                    log.warning("elite %s GW%s picks: %s", m.name, g, e)
        out[m.id] = {"name": m.name, "history": history, "transfers": transfers, "picks": picks}
    return out


def record_for(entry_id: int, name: str, history: dict, transfers: list, picks: dict) -> dict:
    """The same shape for any manager (you, alongside them)."""
    return {"name": name, "history": history, "transfers": transfers, "picks": picks}


def tally_as_of(records: dict[int, dict], g: int, es: EliteSettings, elements: dict[int, dict],
                live: dict | None = None) -> Tally | None:
    """The elite signal as it stood at gameweek g's deadline: squads going into g (before a Free Hit
    in g-1), captains at g-1, transfers made before g."""
    raw = {}
    for mid, r in records.items():
        prev = r["picks"].get(g - 1)
        if not prev:
            continue
        squad = prev
        if prev.get("active_chip") == "freehit" and r["picks"].get(g - 2):
            squad = r["picks"][g - 2]
        hist = {**r["history"], "current": [h for h in r["history"].get("current") or [] if h["event"] < g],
                "chips": [c for c in r["history"].get("chips") or [] if c["event"] < g]}
        raw[mid] = {"name": r["name"], "history": hist, "picks": prev, "picks_gw": g - 1, "squad": squad,
                    "transfers": [t for t in r["transfers"] if (t.get("event") or 0) < g]}
    live_before = {k: v for k, v in (live or {}).items() if int(k) < g}
    return tally({"elites": raw, "live": live_before}, es, g, elements) if raw else None


# ---- strategy ------------------------------------------------------------------------------------

def _median(xs):
    xs = [x for x in xs if x is not None]
    return round(statistics.median(xs), 2) if xs else None


def _mean(xs):
    xs = [x for x in xs if x is not None]
    return round(sum(xs) / len(xs), 2) if xs else None


def _hours_before(t: dict, deadlines: dict[int, dt.datetime]) -> float | None:
    try:
        made = dt.datetime.fromisoformat(t["time"].replace("Z", "+00:00"))
        return (deadlines[t["event"]] - made).total_seconds() / 3600
    except (KeyError, ValueError, TypeError, AttributeError):
        return None


def manager_strategy(r: dict, points: dict[int, dict[int, int]], complete: list[int], elements: dict[int, dict],
                     deadlines: dict[int, dt.datetime], ranks: dict[int, dict[int, int]] | None = None,
                     best_alt: dict[int, dict[str, list]] | None = None) -> dict:
    """points: gw -> player -> actual points. ranks: gw -> player -> rank in our projection within
    his position at that deadline. best_alt: gw -> position (element_type) -> [(price, actual
    points over the window)] for our top picks, best projected first: each buy is compared with the
    first of them that cost no more."""
    hist = r["history"]
    rows = {h["event"]: h for h in hist.get("current") or []}
    chips = {c["event"]: c["name"] for c in hist.get("chips") or []}
    started = min(rows, default=1)
    gws = [g for g in sorted(rows) if g in complete]
    by_gw: dict[int, list[dict]] = {}
    for t in r["transfers"]:
        by_gw.setdefault(t.get("event"), []).append(t)

    def window(g):
        return [w for w in range(g, g + WINDOW) if w in points]

    def net(t, g):
        return sum(points[w].get(t["element_in"], 0) - points[w].get(t["element_out"], 0) for w in window(g))

    normal = [g for g in gws if g > started and chips.get(g) not in CHIP_WEEKS]
    moves_per_week = [len(by_gw.get(g, [])) for g in normal]
    fts_when_moved, fts_all = [], []
    for g in normal:
        ft = estimate_free_transfers(hist, started, g)
        fts_all.append(ft)
        if by_gw.get(g):
            fts_when_moved.append(ft)

    outcomes, chip_outcomes, timing, model_rank, vs_model = [], [], [], [], []
    for g, ts in by_gw.items():
        if g not in rows or g <= started:
            continue
        judged = len(window(g)) == WINDOW
        for t in ts:
            hrs = _hours_before(t, deadlines)
            if hrs is not None and chips.get(g) != "freehit":
                timing.append(hrs)
            if not judged:
                continue
            if chips.get(g) in CHIP_WEEKS:
                chip_outcomes.append(net(t, g))
                continue
            outcomes.append(net(t, g))
            if ranks and g in ranks and t["element_in"] in ranks[g]:
                model_rank.append(ranks[g][t["element_in"]])
            pos = (elements.get(t["element_in"]) or {}).get("element_type")
            if best_alt and g in best_alt and pos in best_alt[g]:
                price = t.get("element_in_cost") or 0
                # our top-projected pick at the position costing no more than theirs (+£0.5m)
                alts = [pts for p, pts in best_alt[g][pos] if p <= price + 5]
                if alts:
                    got = sum(points[w].get(t["element_in"], 0) for w in window(g))
                    vs_model.append(got - alts[0])
    hits = sum((rows[g].get("event_transfers_cost") or 0) for g in gws)

    # Captains and the bench, from the picks
    cap_pts, best_pts, bench_cost, backup_gk = [], [], [], []
    for g, p in sorted(r["picks"].items()):
        if g not in points or p.get("active_chip") in ("bboost",):
            continue
        xi = [x for x in p["picks"] if x["position"] <= 11]
        cap = next((x["element"] for x in p["picks"] if x.get("is_captain")), None)
        if cap and xi:
            cap_pts.append(points[g].get(cap, 0))
            best_pts.append(max(points[g].get(x["element"], 0) for x in xi))
    latest = r["picks"].get(max(r["picks"], default=0))
    if latest:
        paid = purchase_costs(r["transfers"], elements)
        bench = [x["element"] for x in latest["picks"] if x["position"] > 11]
        bench_cost = [paid.get(b) for b in bench]
        gk2 = next((x["element"] for x in latest["picks"] if x["position"] == 12), None)
        if gk2:
            backup_gk = [paid.get(gk2), (elements.get(gk2) or {}).get("minutes")]

    last = rows[max(rows)] if rows else {}
    past = [{"season": s.get("season_name"), "rank": s.get("rank")} for s in hist.get("past") or []][-5:]
    early = [h for h in timing if h >= 24]
    return {
        "name": r["name"], "total": last.get("total_points"), "rank": last.get("overall_rank"),
        "past_seasons": past,
        "weeks": len(normal),
        "transfers": sum(moves_per_week),
        "per_week": _mean(moves_per_week),
        "rolled": sum(1 for n in moves_per_week if n == 0),
        "hits": hits, "hit_weeks": sum(1 for g in gws if (rows[g].get("event_transfers_cost") or 0) > 0),
        "ft_when_moving": _mean(fts_when_moved),
        "max_banked": max([f for f in fts_all if f is not None], default=None),
        "chips": [{"name": n, "gw": g} for g, n in sorted(chips.items())],
        "outcome": {"transfers": len(outcomes), "net": sum(outcomes), "per_transfer": _mean(outcomes),
                    "positive_share": round(sum(o > 0 for o in outcomes) / len(outcomes), 2) if outcomes else None,
                    "after_hits": sum(outcomes) - hits},
        "chip_outcome": {"transfers": len(chip_outcomes), "net": sum(chip_outcomes)},
        "timing": {"median_hours_before": _median(timing), "early_share": round(len(early) / len(timing), 2) if timing else None},
        "bank": {"median": _median([(rows[g].get("bank") or 0) / 10 for g in gws]),
                 "max": max([(rows[g].get("bank") or 0) / 10 for g in gws], default=None)},
        "bench_points_per_gw": _mean([rows[g].get("points_on_bench") for g in gws if chips.get(g) != "bboost"]),
        "bench_cost": round(sum(c for c in bench_cost if c) / 10, 1) if bench_cost else None,
        "backup_gk": {"cost": backup_gk[0] / 10 if backup_gk and backup_gk[0] else None,
                      "minutes": backup_gk[1] if backup_gk else None},
        "captain": {"weeks": len(cap_pts), "points": sum(cap_pts), "best": sum(best_pts)},
        "model": {"median_rank": _median(model_rank), "top5_share": round(sum(r <= 5 for r in model_rank) / len(model_rank), 2)
                  if model_rank else None, "vs_our_pick": _mean(vs_model), "compared": len(vs_model)},
    }


def purchase_costs(transfers: list[dict], elements: dict[int, dict]) -> dict[int, int]:
    """What each player cost when bought: the latest transfer in, else his start price."""
    out = {pid: el["now_cost"] - (el.get("cost_change_start") or 0) for pid, el in elements.items()}
    for t in sorted(transfers, key=lambda t: (t.get("event") or 0, t.get("time") or "")):
        out[t["element_in"]] = t.get("element_in_cost") or out.get(t["element_in"])
    return out


def analyse(records: dict[int, dict], you: dict | None, points: dict[int, dict[int, int]], complete: list[int],
            elements: dict[int, dict], deadlines: dict[int, dt.datetime], ranks=None, best_alt=None) -> dict:
    managers = [manager_strategy(r, points, complete, elements, deadlines, ranks, best_alt) for r in records.values()]
    managers.sort(key=lambda m: m["rank"] or 10**9)
    me = manager_strategy(you, points, complete, elements, deadlines, ranks, best_alt) if you else None
    med = lambda f: _median([f(m) for m in managers])
    summary = {
        "per_week": med(lambda m: m["per_week"]),
        "rolled_share": med(lambda m: m["rolled"] / m["weeks"] if m["weeks"] else None),
        "hits": med(lambda m: m["hits"]),
        "ft_when_moving": med(lambda m: m["ft_when_moving"]),
        "per_transfer": med(lambda m: m["outcome"]["per_transfer"]),
        "positive_share": med(lambda m: m["outcome"]["positive_share"]),
        "median_hours_before": med(lambda m: m["timing"]["median_hours_before"]),
        "early_share": med(lambda m: m["timing"]["early_share"]),
        "bank_median": med(lambda m: m["bank"]["median"]),
        "bench_points_per_gw": med(lambda m: m["bench_points_per_gw"]),
        "bench_cost": med(lambda m: m["bench_cost"]),
        "backup_gk_cost": med(lambda m: m["backup_gk"]["cost"]),
        "captain_share": med(lambda m: m["captain"]["points"] / m["captain"]["best"] if m["captain"]["best"] else None),
        "model_median_rank": med(lambda m: m["model"]["median_rank"]),
        "model_top5_share": med(lambda m: m["model"]["top5_share"]),
        "vs_our_pick": med(lambda m: m["model"]["vs_our_pick"]),
    }
    chip_weeks = Counter((c["name"], c["gw"]) for m in managers for c in m["chips"])
    return {"managers": managers, "you": me, "median": summary, "gameweeks": [min(complete), max(complete)] if complete else None,
            "chips": [{"name": n, "gw": g, "count": c} for (n, g), c in sorted(chip_weeks.items(), key=lambda x: (x[0][0], x[0][1]))]}


def advice_habits(weeks: list[dict]) -> dict:
    """The same habits for our own advice, from a backtest replay. Each week starts from your real
    squad, so this is what the advice would do that week, not a season it played."""
    trs = [w["transfers"] for w in weeks if w.get("transfers")]
    caps = [w["captain"] for w in weeks if w.get("captain")]
    moves = [len(t["ours"]["moves"]) for t in trs]
    gross = sum(t["ours"]["net"] + t["ours"]["hit"] for t in trs)
    return {
        "weeks": len(trs), "per_week": _mean(moves),
        "rolled_share": round(sum(m == 0 for m in moves) / len(moves), 2) if moves else None,
        "hits": sum(t["ours"]["hit"] for t in trs),
        "per_transfer": round(gross / sum(moves), 2) if sum(moves) else None,
        "net": sum(t["ours"]["net"] for t in trs),
        "captain_share": round(sum(c["ours_pts"] for c in caps) / sum(c["best_pts"] for c in caps), 2)
        if caps and sum(c["best_pts"] for c in caps) else None,
        "captain_points": sum(c["ours_pts"] for c in caps),
    }


# ---- text ----------------------------------------------------------------------------------------

def _x(v, fmt="{:g}", none="-"):
    return none if v is None else fmt.format(v)


def render(a: dict) -> str:
    g = a["gameweeks"]
    med, me = a["median"], a["you"]
    out = [f"Elite managers' transfers, GW{g[0]}–{g[1]} ({len(a['managers'])} managers; you alongside)", ""]

    adv = a.get("advice") or {}

    def row(label, key_med, key_me, fmt="{:g}", key_adv=None):
        out.append(f"  {label:<44} {_x(key_med, fmt):>8}   {_x(key_me, fmt):>8}   {_x(key_adv, fmt):>8}")

    out.append(f"  {'':<44} {'elites':>8}   {'you':>8}   {'advice':>8}")
    m = me or {}
    mo = m.get("outcome", {})
    row("transfers a week (normal weeks)", med["per_week"], m.get("per_week"), key_adv=adv.get("per_week"))
    row("weeks rolled (share)", med["rolled_share"], m["rolled"] / m["weeks"] if m.get("weeks") else None, "{:.0%}",
        adv.get("rolled_share"))
    row("hit points taken", med["hits"], m.get("hits"), key_adv=adv.get("hits"))
    row("free transfers held when moving", med["ft_when_moving"], m.get("ft_when_moving"))
    row("points a transfer gained (3 GWs)", med["per_transfer"], mo.get("per_transfer"), "{:+.2f}", adv.get("per_transfer"))
    row("transfers that gained (share)", med["positive_share"], mo.get("positive_share"), "{:.0%}")
    row("hours before the deadline they moved", med["median_hours_before"], (m.get("timing") or {}).get("median_hours_before"), "{:.0f}")
    row("moves made 24 h+ early (share)", med["early_share"], (m.get("timing") or {}).get("early_share"), "{:.0%}")
    row("money in the bank (£m, typical)", med["bank_median"], (m.get("bank") or {}).get("median"), "{:.1f}")
    row("bench points a week (not Bench Boost)", med["bench_points_per_gw"], m.get("bench_points_per_gw"), "{:.1f}")
    row("bench cost now (£m, 4 players)", med["bench_cost"], m.get("bench_cost"), "{:.1f}")
    row("backup keeper cost (£m)", med["backup_gk_cost"], (m.get("backup_gk") or {}).get("cost"), "{:.1f}")
    cs = lambda x: x["captain"]["points"] / x["captain"]["best"] if x.get("captain", {}).get("best") else None
    row("captain points vs best in XI", med["captain_share"], cs(m) if m else None, "{:.0%}", adv.get("captain_share"))
    row("their buys' rank in our projection", med["model_median_rank"], (m.get("model") or {}).get("median_rank"), "{:.0f}")
    row("buys in our top 5 for the position", med["model_top5_share"], (m.get("model") or {}).get("top5_share"), "{:.0%}")
    row("buys v our top pick at that price (3 GWs)", med["vs_our_pick"], (m.get("model") or {}).get("vs_our_pick"), "{:+.2f}")
    if a["chips"]:
        by = {}
        for c in a["chips"]:
            by.setdefault(c["name"], []).append(f"GW{c['gw']}" + (f"×{c['count']}" if c["count"] > 1 else ""))
        out += ["", "Chips played: " + "; ".join(f"{n} {', '.join(v)}" for n, v in by.items())]
    out += ["", "Each manager (normal weeks; a transfer judged on its GW and the 2 after, hits off the total):",
            f"  {'':<16}{'rank':>10} {'moves':>6} {'/wk':>5} {'roll':>5} {'hits':>5} {'FT@move':>8} "
            f"{'net':>6} {'/move':>6} {'h before':>9} {'bank':>5} {'bench£':>7}  past finishes"]
    for x in a["managers"] + ([{**me, "name": "you"}] if me else []):
        o = x["outcome"]
        past = ", ".join(f"{p['season'][-5:]} {p['rank']:,}" for p in x["past_seasons"][-3:] if p.get("rank"))
        out.append(f"  {x['name'][:16]:<16}{_x(x['rank'], '{:,}'):>10} {x['transfers']:>6} {_x(x['per_week'], '{:.1f}'):>5} "
                   f"{x['rolled']:>5} {x['hits']:>5} {_x(x['ft_when_moving'], '{:.1f}'):>8} {o['after_hits']:>+6} "
                   f"{_x(o['per_transfer'], '{:+.1f}'):>6} {_x(x['timing']['median_hours_before'], '{:.0f}'):>9} "
                   f"{_x(x['bank']['median'], '{:.1f}'):>5} {_x(x['bench_cost'], '{:.1f}'):>7}  {past}")
    bt = a.get("backtest")
    if bt and bt.get("without_elites") and bt.get("with_elites"):
        w0, w1 = bt["without_elites"], bt["with_elites"]
        out += ["", f"Backtest of your transfer advice with their signal as it stood each deadline "
                    f"(elite_weight {bt['elite_weight']:g}):",
                f"  without +{w0['ours']:g} (hits -{w0['ours_hits']:g}) · with +{w1['ours']:g} (hits -{w1['ours_hits']:g})"
                f" · your own +{w0['yours']:g}"]
        for wk in bt["weeks"]:
            x, y = wk.get("without"), wk.get("with")
            if x and y and sorted(x["moves"]) != sorted(y["moves"]):
                out.append(f"  GW{wk['gw']}: {', '.join(x['moves']) or 'roll'} ({x['net']:+g})  ->  "
                           f"{', '.join(y['moves']) or 'roll'} ({y['net']:+g})")
    out += ["", "Notes: 'net' is every normal-week transfer's in minus out actual points over 3 GWs, minus hits;",
            "Wildcard and Free Hit weeks are left out of it. Ranks in our projection are rebuilt as the backtest",
            "does (no injury news then). Bench cost is what they paid; the backup keeper is position 12."]
    return "\n".join(out)
