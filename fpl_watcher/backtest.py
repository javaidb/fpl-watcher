"""Backtest: replay past deadlines with only the data that existed then, and score the advice
against what actually happened.

For each past gameweek g:
  - Player stats are rebuilt from the gameweeks before g (event/{gw}/live): points, minutes,
    starts, bonus, saves, xG, xA, xGC; form = points per team match over the last 4 GWs.
  - Fixtures from g on are treated as unplayed, so the team model only sees earlier results.
  - Projections for g are compared with the points players actually scored in g, for the model
    and for simple baselines.
  - Your squad at g (public picks): our captain and XI against yours, in actual points.
  - Your squad, bank and free transfers going into g: our transfer advice against the transfers
    you actually made, by the moved players' actual points over g and the 2 GWs after.

Not available for past deadlines, so left out (not guessed): injury news and chance of playing,
FPL's own ep_next. FDR values are today's. Players are on their current club. These favour no
variant in particular, but they make every projection a little worse than a live one.
"""
from __future__ import annotations

import logging
import math
from dataclasses import dataclass, replace

from .api import FplClient, FplError
from .compile import estimate_free_transfers
from .config import EliteSettings, SuggestSettings, TeamSettings
from .lineup import best_xi
from .projection import POSITIONS, project_all
from .teams import build_model
from .transfers import Search, advise, purchase_prices, selling_price

log = logging.getLogger(__name__)

FORM_GWS = 4                 # FPL's form is the last 30 days: about 4 gameweeks
TRANSFER_WINDOW = 3          # a transfer is judged on g and the 2 GWs after
VARIANTS = ("ratings", "fdr", "ppg", "form")


def _f(v) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0


# ---- the world as it was ------------------------------------------------------------------------

def fixtures_as_of(fixtures: list[dict], gw: int) -> list[dict]:
    """Fixtures with every match from gw on reset to unplayed."""
    out = []
    for fx in fixtures:
        if (fx.get("event") or 10_000) >= gw:
            fx = {**fx, "finished": False, "finished_provisional": False, "team_h_score": None,
                  "team_a_score": None}
        out.append(fx)
    return out


def team_matches_in(fixtures: list[dict], gws: set[int]) -> dict[int, int]:
    n: dict[int, int] = {}
    for fx in fixtures:
        if fx.get("event") in gws:
            for t in (fx["team_h"], fx["team_a"]):
                n[t] = n.get(t, 0) + 1
    return n


def elements_as_of(elements: list[dict], live_by_gw: dict[int, dict], fixtures: list[dict], gw: int,
                   prices: dict[int, int] | None = None) -> list[dict]:
    """Each player as he looked at the gw deadline: season numbers from the GWs before it."""
    sums: dict[int, dict] = {}
    recent: dict[int, float] = {}
    form_gws = set(range(gw - FORM_GWS, gw))
    for g, live in live_by_gw.items():
        if g >= gw:
            continue
        for el in live.get("elements") or []:
            st = el.get("stats") or {}
            s = sums.setdefault(el["id"], {"minutes": 0, "starts": 0, "points": 0, "bonus": 0, "saves": 0,
                                           "xg": 0.0, "xa": 0.0, "xgc": 0.0, "games": 0})
            mins = st.get("minutes") or 0
            s["minutes"] += mins
            s["starts"] += st.get("starts") or 0
            s["points"] += st.get("total_points") or 0
            s["bonus"] += st.get("bonus") or 0
            s["saves"] += st.get("saves") or 0
            s["xg"] += _f(st.get("expected_goals"))
            s["xa"] += _f(st.get("expected_assists"))
            s["xgc"] += _f(st.get("expected_goals_conceded"))
            s["games"] += 1 if mins else 0
            if g in form_gws:
                recent[el["id"]] = recent.get(el["id"], 0) + (st.get("total_points") or 0)
    team_recent = team_matches_in(fixtures, form_gws)

    out = []
    for el in elements:
        s = sums.get(el["id"], {})
        mins = s.get("minutes", 0)
        per90 = lambda v: v * 90 / mins if mins else 0.0
        e = {
            **el,
            "minutes": mins, "starts": s.get("starts", 0), "total_points": s.get("points", 0),
            "bonus": s.get("bonus", 0),
            "points_per_game": s["points"] / s["games"] if s.get("games") else 0.0,
            "form": recent.get(el["id"], 0) / team_recent[el["team"]] if team_recent.get(el["team"]) else 0.0,
            "expected_goals_per_90": per90(s.get("xg", 0.0)),
            "expected_assists_per_90": per90(s.get("xa", 0.0)),
            "expected_goals_conceded_per_90": per90(s.get("xgc", 0.0)),
            "saves_per_90": per90(s.get("saves", 0)),
            "chance_of_playing_next_round": None, "status": "a", "news": "", "ep_next": None,
        }
        if prices and el["id"] in prices:
            e["now_cost"] = prices[el["id"]]
        out.append(e)
    return out


def actual_points(live: dict) -> dict[int, int]:
    return {el["id"]: (el.get("stats") or {}).get("total_points") or 0 for el in live.get("elements") or []}


# ---- projection accuracy ------------------------------------------------------------------------

def _spearman(xs: list[float], ys: list[float]) -> float | None:
    def ranks(v):
        order = sorted(range(len(v)), key=lambda i: v[i])
        r = [0.0] * len(v)
        i = 0
        while i < len(order):
            j = i
            while j + 1 < len(order) and v[order[j + 1]] == v[order[i]]:
                j += 1
            for k in range(i, j + 1):
                r[order[k]] = (i + j) / 2
            i = j + 1
        return r
    return _pearson(ranks(xs), ranks(ys))


def _pearson(xs: list[float], ys: list[float]) -> float | None:
    n = len(xs)
    if n < 3:
        return None
    mx, my = sum(xs) / n, sum(ys) / n
    sx = math.sqrt(sum((x - mx) ** 2 for x in xs))
    sy = math.sqrt(sum((y - my) ** 2 for y in ys))
    if not sx or not sy:
        return None
    return sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / (sx * sy)


def accuracy(pred: dict[int, float], actual: dict[int, int], pool: list[int], top: int = 20,
             regulars: dict[int, str] | None = None) -> dict:
    """regulars: {player: position} for regular starters, to measure bias by position."""
    xs = [pred.get(i, 0.0) for i in pool]
    ys = [actual.get(i, 0) for i in pool]
    n = len(pool)
    best = sorted(pool, key=lambda i: -pred.get(i, 0.0))[:top]
    return {
        "players": n,
        "mae": round(sum(abs(x - y) for x, y in zip(xs, ys)) / n, 3) if n else None,
        "bias": round(sum(x - y for x, y in zip(xs, ys)) / n, 3) if n else None,
        "pearson": _pearson(xs, ys), "spearman": _spearman(xs, ys),
        f"top{top}_actual": round(sum(actual.get(i, 0) for i in best) / len(best), 2) if best else None,
        "by_position": {pos: {"n": len(ids), "bias": sum(pred.get(i, 0.0) - actual.get(i, 0) for i in ids) / len(ids)}
                        for pos in ("GKP", "DEF", "MID", "FWD")
                        for ids in [[i for i, p in (regulars or {}).items() if p == pos]] if ids},
    }


def variant_predictions(variant: str, elements: list[dict], fixtures: list[dict], gw: int,
                        s: SuggestSettings, model) -> dict[int, float]:
    if variant in ("ratings", "fdr"):
        proj = project_all(elements, fixtures, [gw], replace(s, fixture_model=variant), model)
        return {i: p["by_gw"][gw] for i, p in proj.items()}
    # Baselines: last season-to-date points per game, or form, for players with a match in gw
    has_match = {fx["team_h"] for fx in fixtures if fx.get("event") == gw} | \
                {fx["team_a"] for fx in fixtures if fx.get("event") == gw}
    key = "points_per_game" if variant == "ppg" else "form"
    return {e["id"]: (_f(e.get(key)) if e["team"] in has_match else 0.0) for e in elements}


# ---- the replay ---------------------------------------------------------------------------------

@dataclass
class Inputs:
    bootstrap: dict
    fixtures: list[dict]
    live: dict[int, dict]
    entry: dict
    history: dict
    transfers: list[dict]
    picks: dict[int, dict]              # gw -> that gw's picks


def gather(client: FplClient, entry_id: int, refresh: bool = False) -> Inputs:
    from .compile import gather_live
    boot = client.bootstrap(refresh=refresh)
    fixtures = client.fixtures(refresh=refresh)
    live = gather_live(client, fixtures)
    entry = client.entry(entry_id)
    started = entry.get("started_event") or 1
    picks = {}
    for g in sorted(live):
        if g >= started:
            try:
                picks[g] = client.past_picks(entry_id, g)
            except FplError as e:
                log.warning("GW%s picks: %s", g, e)
    return Inputs(boot, fixtures, live, entry, client.history(entry_id), client.transfers(entry_id), picks)


def complete_gws(fixtures: list[dict], live: dict) -> list[int]:
    """Gameweeks whose every match has been played and whose live stats we have."""
    by_gw: dict[int, list] = {}
    for fx in fixtures:
        if fx.get("event"):
            by_gw.setdefault(fx["event"], []).append(fx)
    return sorted(g for g, fxs in by_gw.items() if g in live and
                  all(f.get("finished") or f.get("finished_provisional") for f in fxs))


def squad_going_into(picks: dict[int, dict], gw: int) -> tuple[list[int], int | None]:
    """The squad before gw's transfers: gw-1's picks, or gw-2's after a Free Hit in gw-1."""
    prev = picks.get(gw - 1)
    if prev and prev.get("active_chip") == "freehit" and picks.get(gw - 2):
        prev = picks[gw - 2]
    if not prev:
        return [], None
    return [p["element"] for p in prev["picks"]], (prev.get("entry_history") or {}).get("bank")


def price_at(summary: dict, gw: int) -> int | None:
    rows = sorted(summary.get("history") or [], key=lambda h: h.get("round") or 0)
    before = [h for h in rows if (h.get("round") or 0) <= gw]
    if before:
        return before[-1]["value"]
    return rows[0]["value"] if rows else None


def replay(inp: Inputs, gws: list[int], s: SuggestSettings, ts: TeamSettings,
           client: FplClient | None = None, transfers: bool = True, elites: dict | None = None,
           es: EliteSettings | None = None, model_out: dict | None = None) -> dict:
    """elites: the elite managers' backfilled records (elite_history.gather_history); with them each
    week's advice sees the elite signal as it stood at that deadline. model_out, if given, is filled
    with gw -> {"ranks": player -> rank in our projection within his position, "alts": position ->
    [(price, actual points over the window)] for our top picks}: elite_history compares buys with it."""
    s = replace(s, ep_next_weight=0.0)                    # FPL's ep_next for past GWs isn't kept
    es = es or EliteSettings()
    boot = inp.bootstrap
    elements_now = boot["elements"]
    by_id = {e["id"]: e for e in elements_now}
    positions = {e["id"]: POSITIONS.get(e["element_type"], "?") for e in elements_now}
    chips = {c["event"]: c["name"] for c in inp.history.get("chips") or []}
    started = inp.entry.get("started_event") or 1
    last_complete = max(complete_gws(inp.fixtures, inp.live) or [0])
    price_cache: dict[int, dict] = {}

    def prices_for(ids: set[int], gw: int) -> dict[int, int]:
        out = {}
        for pid in ids:
            if client is None:
                continue
            if pid not in price_cache:
                try:
                    price_cache[pid] = client.element_summary(pid, need_round=last_complete)
                except FplError as e:
                    log.warning("player %s history: %s", pid, e)
                    price_cache[pid] = {}
            p = price_at(price_cache[pid], gw)
            if p is not None:
                out[pid] = p
        return out

    weeks = []
    for g in gws:
        fx_g = fixtures_as_of(inp.fixtures, g)
        live_before = {k: v for k, v in inp.live.items() if k < g}
        model, _ = build_model({"bootstrap": boot, "fixtures": fx_g, "live": live_before}, ts)
        els = elements_as_of(elements_now, inp.live, inp.fixtures, g)
        actual = actual_points(inp.live[g])
        pool = [e["id"] for e in els if e["minutes"] > 0]        # players who had played before g
        # Regular starters: started at least half of the gameweeks so far
        regulars = {e["id"]: positions[e["id"]] for e in els
                    if e["starts"] >= max(1, (g - 1) / 2) and positions[e["id"]] != "?"}
        week = {"gw": g, "accuracy": {}}
        preds = {}
        for v in VARIANTS:
            preds[v] = variant_predictions(v, els, fx_g, g, s, model)
            week["accuracy"][v] = accuracy(preds[v], actual, pool, regulars=regulars)

        t = None
        if elites:
            from .elite_history import tally_as_of
            t = tally_as_of(elites, g, es, by_id, inp.live)

        # Captain and XI, from the squad you actually fielded in g
        mine = inp.picks.get(g)
        if mine:
            squad = [p["element"] for p in mine["picks"]]
            proj = preds["ratings"]
            bonus = {i: s.elite_captain_weight * t.captaincy(i) for i in squad} if t else None
            xi = best_xi([(i, positions[i], proj.get(i, 0.0)) for i in squad], captain_bonus=bonus)
            your_xi = [p["element"] for p in mine["picks"] if p["position"] <= 11]
            your_cap = next((p["element"] for p in mine["picks"] if p.get("is_captain")), None)
            best_cap = max(your_xi, key=lambda i: actual.get(i, 0)) if your_xi else None
            pts = lambda ids, cap: sum(actual.get(i, 0) for i in ids) + (actual.get(cap, 0) if cap else 0)
            week["captain"] = {
                "ours": by_id[xi.captain]["web_name"] if xi.captain else None, "ours_pts": actual.get(xi.captain, 0),
                "yours": by_id[your_cap]["web_name"] if your_cap else None, "yours_pts": actual.get(your_cap, 0),
                "best": by_id[best_cap]["web_name"] if best_cap else None, "best_pts": actual.get(best_cap, 0),
            }
            week["lineup"] = {"ours": pts(xi.starting, xi.captain), "yours": pts(your_xi, your_cap),
                              "chip": chips.get(g)}

        # Transfers going into g (not on a Wildcard or Free Hit week, which the advice doesn't plan)
        if transfers and g > started and chips.get(g) not in ("wildcard", "freehit"):
            week["transfers"] = _transfer_week(inp, g, s, model, fx_g, els, preds["ratings"], prices_for,
                                               positions, by_id, last_complete, started, t, es, model_out)
        weeks.append(week)
    return {"gameweeks": gws, "weeks": weeks, "summary": summarise(weeks)}


def _transfer_week(inp, g, s, model, fx_g, els, proj_next, prices_for, positions, by_id, last_complete, started,
                   t=None, es=None, model_out=None):
    squad, bank = squad_going_into(inp.picks, g)
    if not squad or bank is None:
        return None
    window = [w for w in range(g, g + TRANSFER_WINDOW) if w <= last_complete and w in inp.live]
    horizon = [w for w in range(g, g + 5)]
    proj = project_all(els, fx_g, horizon, s, model)

    # Prices as at g: for the squad and for the players the search would consider buying
    pool_ids = set(squad) | (t.backed(es) if t else set())
    for pos in ("GKP", "DEF", "MID", "FWD"):
        ids = [e["id"] for e in els if positions[e["id"]] == pos and e["id"] not in squad]
        pool_ids |= set(sorted(ids, key=lambda i: -proj[i]["horizon_value"])[:s.candidates_per_position])
    prices = prices_for(pool_ids, g)
    if not prices:
        return None
    els_priced = {e["id"]: {**e, "now_cost": prices.get(e["id"], e["now_cost"])} for e in els if e["id"] in pool_ids}

    fh = {c["event"] for c in inp.history.get("chips") or [] if c["name"] == "freehit"}
    earlier = [t for t in inp.transfers if (t.get("event") or 0) < g]
    bought = purchase_prices(squad, {i: els_priced[i] for i in squad}, earlier, fh)
    sells = {i: selling_price(bought[i], els_priced[i]["now_cost"]) for i in squad}
    ft = estimate_free_transfers(inp.history, started, g)
    search = Search(squad, bank, sells, els_priced, proj, horizon, s,
                    elite={pid: t.backing(pid) for pid in els_priced} if t else {},
                    elite_backed=t.backed(es) & set(els_priced) if t else set())
    adv = advise(search, ft)
    if model_out is not None and window:
        ranks, alts = {}, {}
        for pos in ("GKP", "DEF", "MID", "FWD"):
            ids = sorted((e["id"] for e in els if positions[e["id"]] == pos and e["minutes"] > 0),
                         key=lambda i: -proj[i]["horizon_value"])
            ranks.update({i: n for n, i in enumerate(ids, 1)})
            alts[{"GKP": 1, "DEF": 2, "MID": 3, "FWD": 4}[pos]] = [
                (els_priced[i]["now_cost"], sum(actual_points(inp.live[w]).get(i, 0) for w in window))
                for i in ids[:s.candidates_per_position] if i in els_priced]
        model_out[g] = {"ranks": ranks, "alts": alts}
    chosen = adv["options"][adv["choice"]]

    def realised(moves_in: list[int], moves_out: list[int]) -> int:
        return sum(actual_points(inp.live[w]).get(i, 0) for w in window for i in moves_in) - \
               sum(actual_points(inp.live[w]).get(i, 0) for w in window for i in moves_out)

    ours = realised([m.into for m in chosen.moves], [m.out for m in chosen.moves]) - chosen.hit
    yours_rows = [t for t in inp.transfers if t.get("event") == g]
    cost = next((h.get("event_transfers_cost", 0) for h in inp.history.get("current") or [] if h["event"] == g), 0)
    yours = realised([t["element_in"] for t in yours_rows], [t["element_out"] for t in yours_rows]) - cost
    name = lambda i: by_id[i]["web_name"] if i in by_id else str(i)
    return {
        "free_transfers": ft, "window": window,
        "elites": t.n if t else 0,
        "ours": {"moves": [f"{name(m.out)} -> {name(m.into)}" for m in chosen.moves], "hit": chosen.hit,
                 "net": ours, "projected_gain": round(chosen.gain, 1)},
        "yours": {"moves": [f"{name(t['element_out'])} -> {name(t['element_in'])}" for t in yours_rows],
                  "hit": cost, "net": yours},
    }


def summarise(weeks: list[dict]) -> dict:
    out: dict = {"accuracy": {}}
    for v in VARIANTS:
        rows = [w["accuracy"][v] for w in weeks if w["accuracy"].get(v, {}).get("players")]
        if not rows:
            continue
        avg = lambda k: round(sum(r[k] for r in rows if r[k] is not None) / max(1, sum(r[k] is not None for r in rows)), 3)
        by_pos = {}
        for pos in ("GKP", "DEF", "MID", "FWD"):
            cells = [r["by_position"][pos] for r in rows if pos in r.get("by_position", {})]
            n = sum(c["n"] for c in cells)
            if n:
                by_pos[pos] = round(sum(c["bias"] * c["n"] for c in cells) / n, 2)
        out["accuracy"][v] = {"mae": avg("mae"), "bias": avg("bias"), "pearson": avg("pearson"),
                              "spearman": avg("spearman"), "top20_actual": avg("top20_actual"),
                              "bias_by_position": by_pos}
    caps = [w["captain"] for w in weeks if w.get("captain")]
    if caps:
        out["captain"] = {"weeks": len(caps), "ours": sum(c["ours_pts"] for c in caps),
                          "yours": sum(c["yours_pts"] for c in caps), "best": sum(c["best_pts"] for c in caps),
                          "ours_better": sum(c["ours_pts"] > c["yours_pts"] for c in caps),
                          "yours_better": sum(c["ours_pts"] < c["yours_pts"] for c in caps)}
    lus = [w["lineup"] for w in weeks if w.get("lineup")]
    if lus:
        out["lineup"] = {"weeks": len(lus), "ours": sum(l["ours"] for l in lus), "yours": sum(l["yours"] for l in lus)}
    trs = [w["transfers"] for w in weeks if w.get("transfers")]
    if trs:
        out["transfers"] = {"weeks": len(trs), "ours": sum(t["ours"]["net"] for t in trs),
                            "ours_hits": sum(t["ours"]["hit"] for t in trs),
                            "yours_hits": sum(t["yours"]["hit"] for t in trs),
                            "yours": sum(t["yours"]["net"] for t in trs),
                            "ours_rolled": sum(not t["ours"]["moves"] for t in trs),
                            "yours_rolled": sum(not t["yours"]["moves"] for t in trs)}
    return out


def render(result: dict) -> str:
    sm, weeks = result["summary"], result["weeks"]
    g = result["gameweeks"]
    out = [f"Backtest GW{g[0]}–{g[-1]} ({len(weeks)} gameweeks, data as at each deadline)", ""]
    out.append("Projection accuracy (players who had played; next-GW points):")
    out.append("  variant   MAE    bias   rank corr  top-20 avg actual")
    for v, a in sm["accuracy"].items():
        out.append(f"  {v:<8}  {a['mae']:<5}  {a['bias']:<+6}  {a['spearman']:<9}  {a['top20_actual']}")
    out.append("  (ratings = our team model; fdr = FPL difficulty; ppg / form = the plain number, no fixture)")
    out.append("  Bias for regular starters (projected - actual, points a week):")
    for v, a in sm["accuracy"].items():
        if a.get("bias_by_position"):
            out.append(f"    {v:<8} " + "  ".join(f"{p} {b:+.2f}" for p, b in a["bias_by_position"].items()))
    if "captain" in sm:
        c = sm["captain"]
        out += ["", f"Captain ({c['weeks']} GWs, captain's own points, not doubled):",
                f"  ours {c['ours']} · yours {c['yours']} · best in your XI {c['best']} "
                f"(ours better {c['ours_better']}x, yours {c['yours_better']}x)"]
    if "lineup" in sm:
        l = sm["lineup"]
        out += ["", f"Lineup from your squad ({l['weeks']} GWs, captain doubled, no auto-subs or chips):",
                f"  ours {l['ours']} · yours {l['yours']} ({l['ours'] - l['yours']:+})"]
    if "transfers" in sm:
        t = sm["transfers"]
        out += ["", f"Transfers ({t['weeks']} GWs; moved players' actual points over that GW and the next 2, minus hits):",
                f"  ours {t['ours']:+g} · yours {t['yours']:+g} after hits (hits: ours -{t['ours_hits']:g}, yours -{t['yours_hits']:g}; "
                f"rolled: ours {t['ours_rolled']}x, yours {t['yours_rolled']}x)",
                "  Each week's advice starts from your real squad, so ours isn't held back by its own earlier",
                "  moves, and nothing credits the free transfers you kept by rolling: read it as the value of",
                "  each week's advice on its own, not a season you could have had."]
    out += ["", "By gameweek:", "  GW  MAE(ratings/ppg)  captain ours/yours  XI ours/yours  transfers ours/yours"]
    for w in weeks:
        a = w["accuracy"]
        cap = w.get("captain") or {}
        lu = w.get("lineup") or {}
        tr = w.get("transfers") or {}
        tr_txt = ""
        if tr:
            hit = f" -{tr['ours']['hit']:g}" if tr["ours"]["hit"] else ""
            tr_txt = (f"{tr['ours']['net']:+g} [{', '.join(tr['ours']['moves']) or 'roll'}{hit}] / "
                      f"{tr['yours']['net']:+} [{', '.join(tr['yours']['moves']) or 'roll'}]")
        out.append(f"  {w['gw']:<3} {a['ratings']['mae']}/{a['ppg']['mae']:<9} "
                   f"{cap.get('ours', '-')} {cap.get('ours_pts', '')}/{cap.get('yours', '-')} {cap.get('yours_pts', '')}  "
                   f"{lu.get('ours', '-')}/{lu.get('yours', '-')}  {tr_txt}")
    out += ["", "Not known for past deadlines, so left out: injury news and chance of playing, FPL's ep_next.",
            "FDR is today's; players count for their current club."]
    return "\n".join(out)
