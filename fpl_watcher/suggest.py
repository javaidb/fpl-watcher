"""Suggestions for the next deadline: transfers (or roll), then the XI, captain and bench of the
squad those transfers leave, plus which rivals own the players involved.

Reads the raw API data gathered by compile.gather and the phase 1 snapshot; returns plain dicts
(JSON-ready) for snapshot["suggestions"].
"""
from __future__ import annotations

import logging

from . import elites as elite_view
from .config import EliteSettings, SuggestSettings
from .lineup import best_xi
from .projection import POSITIONS, project_all
from .teams import TeamModel
from .transfers import Search, advise, purchase_prices, selling_price

log = logging.getLogger(__name__)


def _m(tenths: int | float) -> float:
    return round(tenths / 10, 1)


def suggest(raw: dict, snap: dict, s: SuggestSettings, model: TeamModel | None = None,
            elites: EliteSettings | None = None) -> dict:
    picks = (raw.get("picks") or {}).get("picks") or []
    if not picks:
        return {"skipped": "no squad yet (first deadline not passed)"}
    boot = raw["bootstrap"]
    elements = {e["id"]: e for e in boot["elements"]}
    teams = {t["id"]: t["short_name"] for t in boot["teams"]}
    gws = snap["meta"]["horizon"]
    next_gw = gws[0]
    proj = project_all(boot["elements"], raw["fixtures"], gws, s, model)

    squad = [p["element"] for p in picks if p["element"] in elements]
    freehit_gws = {c["event"] for c in (raw.get("history") or {}).get("chips") or [] if c["name"] == "freehit"}
    bought = purchase_prices(squad, elements, raw.get("my_transfers") or [], freehit_gws)
    sells = {pid: selling_price(bought[pid], elements[pid]["now_cost"]) for pid in squad}
    entry = raw["entry"]
    bank = entry.get("last_deadline_bank")
    if bank is None:
        bank = round(snap["manager"]["bank"] * 10)

    search = Search(squad, bank, sells, elements, proj, gws, s)
    ft = snap["manager"]["free_transfers"]
    adv = advise(search, ft)

    def player(pid: int) -> dict:
        el = elements[pid]
        return {"id": pid, "name": el["web_name"], "team": teams.get(el["team"]),
                "position": POSITIONS.get(el["element_type"]),
                "next_gw": proj[pid]["by_gw"].get(next_gw, 0.0), "horizon": proj[pid]["horizon_value"]}

    def option(n: int, o) -> dict:
        return {
            "transfers": n,
            "moves": [{"out": {**player(m.out), "sell": _m(sells.get(m.out, elements[m.out]["now_cost"]))},
                       "in": {**player(m.into), "cost": _m(elements[m.into]["now_cost"])}} for m in o.moves],
            "gain": round(o.gain, 1), "hit": o.hit, "net": round(o.gain - o.hit, 1),
            "bank_after": _m(o.bank), "next_ft": o.next_ft, "score": round(o.score, 2),
        }

    choice = adv["choice"]
    chosen = adv["options"][choice]
    new_squad, new_bank = search.apply(squad, bank, chosen.moves)
    xi = best_xi([(pid, search.positions[pid], proj[pid]["by_gw"].get(next_gw, 0.0)) for pid in new_squad])

    if choice == 0:
        verdict = "Roll the transfer" + (f" (you'll have {chosen.next_ft} next week)" if chosen.next_ft else "")
    else:
        verdict = f"Make {choice} transfer{'s' if choice > 1 else ''}"
        if chosen.hit:
            verdict += f" (-{chosen.hit:g} hit)"

    # Rival notes: who owns the players in play (nothing is filtered by this)
    rivals = {rid: {"name": r["entry"].get("name") or str(rid),
                    "owns": {p["element"] for p in (r.get("picks") or {}).get("picks") or []}}
              for rid, r in (raw.get("rivals") or {}).items()}

    def ownership(pid: int, role: str) -> dict:
        return {"player": elements[pid]["web_name"], "role": role,
                "owned_by": [r["name"] for r in rivals.values() if pid in r["owns"]],
                "not_owned_by": [r["name"] for r in rivals.values() if pid not in r["owns"]]}

    notes = []
    if rivals:
        notes = [ownership(m.into, "transfer in") for m in chosen.moves]
        if xi.captain:
            notes.append(ownership(xi.captain, "captain"))

    current_captain = next((p["element"] for p in picks if p.get("is_captain")), None)
    elite = elite_view.analyse(raw, elites or EliteSettings(), search, squad, bank, new_squad, new_bank,
                               chosen.moves, xi.captain, next_gw, player) if raw.get("elites") else None
    return {
        "verdict": verdict,
        "free_transfers": ft,
        "choice": choice,
        "options": [option(n, o) for n, o in sorted(adv["options"].items()) if n > 0],
        "alternatives": [option(1, o) for o in adv["alternatives"]],
        "lineup": {
            "gameweek": next_gw,
            "starting": [player(p) for p in xi.starting],
            "bench": [player(p) for p in xi.bench],
            "captain": player(xi.captain) if xi.captain else None,
            "vice": player(xi.vice) if xi.vice else None,
            "captain_changed": xi.captain != current_captain,
            "projected_points": xi.points,
        },
        "rival_notes": notes,
        "elites": elite,
        "squad_projections": {elements[p]["web_name"]: proj[p]["by_gw"] for p in squad},
        "selling_prices": {elements[p]["web_name"]: _m(sells[p]) for p in squad},
        "fixture_model": s.fixture_model if model is not None or s.fixture_model == "fdr" else "fdr",
        "assumptions": "Heuristic projections (form, points per game, xG/xA, minutes, availability, and "
                       "each fixture's expected goals and clean-sheet chance from the team model). "
                       "Squad as at the last deadline; free transfers estimated.",
    }
