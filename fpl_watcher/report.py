"""A snapshot as plain text, for the terminal (and later the phone)."""
from __future__ import annotations

import datetime as dt


def _fx(fxs: list[dict]) -> str:
    """MUN(H)70/34: opponent, venue, win % / clean-sheet % (FDR instead when there are no odds)."""
    if not fxs:
        return "-"
    def one(f):
        venue = "(H)" if f["home"] else "(a)"
        if "win" in f:
            return f"{f['opponent']}{venue}{f['win'] * 100:.0f}/{f['cs'] * 100:.0f}"
        return f"{f['opponent']}{venue}{f['fdr'] or '?'}"
    return "+".join(one(f) for f in fxs)


def _odds_shown(snap: dict) -> bool:
    return any("win" in f for p in snap.get("squad", []) for fs in p["fixtures"].values() for f in fs) \
        or any("win" in f for t in snap.get("teams_fdr", []) for fs in t["fixtures"].values() for f in fs)


def _deadline(iso: str | None) -> str:
    if not iso:
        return "?"
    try:
        d = dt.datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone()
        return d.strftime("%a %d %b %H:%M")
    except ValueError:
        return iso


def _rank(n) -> str:
    return f"{n:,}" if isinstance(n, int) else "?"


def render(snap: dict, teams_shown: int = 6) -> str:
    m, meta, flags = snap["manager"], snap["meta"], snap["flags"]
    gw = str(meta["gameweek"])
    out = [f"GW{gw} — deadline {_deadline(meta['deadline'])}"]
    out.append(f"{m['team_name']}: {m['total_points']} pts, overall rank {_rank(m['overall_rank'])}")
    if m["last_gw"]:
        out.append(f"GW{m['last_gw']}: {m['last_gw_points']} pts (rank {_rank(m['last_gw_rank'])})"
                   + (f", -{m['last_gw_transfer_cost']} hit" if m["last_gw_transfer_cost"] else ""))
    ft = "unlimited" if m["free_transfers"] is None else f"~{m['free_transfers']}"
    out.append(f"Bank £{m['bank']:.1f}m · value £{m['squad_value']:.1f}m · free transfers {ft}")
    chips = m["chips"]
    if chips["available"] is not None:
        out.append("Chips: " + (", ".join(c["label"] for c in chips["available"]) or "none left in this window"))
    elif chips["used"]:
        out.append("Chips used: " + ", ".join(f"{c['label']} (GW{c['gw']})" for c in chips["used"]))
    if m["last_chip"] == "freehit":
        out.append(f"(Free Hit last week: squad shown is GW{m['squad_from_gw']}'s)")

    if snap.get("suggestions"):
        out.append("")
        out.extend(render_suggestions(snap["suggestions"]))
        if snap["suggestions"].get("elites"):
            out.append("")
            out.extend(render_elites(snap["suggestions"]["elites"]))

    horizon = [str(g) for g in meta["horizon"]]
    out.append("")
    odds = _odds_shown(snap)
    out.append(f"Squad (as at GW{m['squad_from_gw']} deadline) — next {len(horizon)}: GW{horizon[0]}–{horizon[-1]}"
               + ("  [fixtures: win% / clean-sheet%]" if odds else "")
               if snap["squad"] else "No squad yet (first deadline not passed).")
    for p in snap["squad"]:
        if p["slot"] == 12:
            out.append("  -- bench --")
        tag = " (C)" if p["captain"] else " (V)" if p["vice_captain"] else ""
        status = ""
        if p["status"] != "available" or p["chance_next"] not in (None, 100):
            status = f"  ! {p['status']}" + (f" {p['chance_next']}%" if p["chance_next"] is not None else "")
        runs = " ".join(_fx(p["fixtures"].get(g, [])) for g in horizon)
        avg = p["fixture_summary"]["avg_fdr"]
        out.append(f"  {p['position']:<3} {p['name'] + tag:<18} {p['team']:<4} £{p['price']:<4.1f} "
                   f"form {p['form']:<4} xP {p['ep_next'] if p['ep_next'] is not None else '?':<4} "
                   f"FDR {avg if avg is not None else '-':<4} {runs}{status}")

    out.append("")
    out.append(f"Starting XI xP (captain doubled): {flags['starting_xi_ep_next']} · bench xP {flags['bench_ep_next']}")
    for u in flags["unavailable"]:
        out.append(f"  ! {u['name']}: {u['status']}"
                   + (f" ({u['chance_next']}%)" if u["chance_next"] is not None else "")
                   + (f" — {u['news']}" if u["news"] else ""))
    if flags["blank_next"]:
        out.append(f"  Blank in GW{gw}: {', '.join(flags['blank_next'])}")
    if flags["double_next"]:
        out.append(f"  Double in GW{gw}: {', '.join(flags['double_next'])}")

    out.append("")
    run = lambda t: " ".join(_fx(t["fixtures"].get(g, [])) for g in horizon)
    if odds and all(t.get("xg_for_total") is not None for t in snap["teams_fdr"]):
        out.append(f"Best runs to attack GW{horizon[0]}–{horizon[-1]} (expected goals for):")
        for t in sorted(snap["teams_fdr"], key=lambda t: -t["xg_for_total"])[:teams_shown]:
            out.append(f"  {t['team']:<4} {t['xg_for_total']:<5} {run(t)}")
        out.append("Best runs to defend (expected clean sheets):")
        for t in sorted(snap["teams_fdr"], key=lambda t: -t["cs_total"])[:teams_shown]:
            out.append(f"  {t['team']:<4} {t['cs_total']:<5} {run(t)}")
    else:
        out.append(f"Easiest runs GW{horizon[0]}–{horizon[-1]}:")
        for t in snap["teams_fdr"][:teams_shown]:
            out.append(f"  {t['team']:<4} avg {t['avg_fdr']}  {run(t)}")
        out.append("Hardest:")
        for t in [t for t in snap["teams_fdr"] if t["avg_fdr"] is not None][-3:][::-1]:
            out.append(f"  {t['team']:<4} avg {t['avg_fdr']}  {run(t)}")

    if snap.get("teams"):
        out.append("")
        out.extend(render_teams(snap["teams"], snap.get("team_model") or {}))

    for lg in snap["leagues"]:
        out.append("")
        move = ""
        if lg["my_rank"] and lg["my_last_rank"]:
            d = lg["my_last_rank"] - lg["my_rank"]
            move = f" ({'+' if d > 0 else ''}{d})" if d else " (=)"
        gap = lg["behind_leader"]
        lead = "" if gap is None else ", leading" if gap <= 0 else f", {gap} behind the leader"
        out.append(f"{lg['name']}: {lg['my_rank'] or '?'}{move}{lead}")
        if lg["above"]:
            out.append(f"  {lg['above']['gap']} pts to {lg['above']['team']} above")
        if lg["below"]:
            out.append(f"  {lg['below']['gap']} pts ahead of {lg['below']['team']} below")

    for r in snap["rivals"]:
        out.append("")
        gap = r["points_gap"]
        out.append(f"Rival {r['team_name']}: {abs(gap)} pts {'ahead of' if gap > 0 else 'behind'} you"
                   + (f", captain {r['captain']}" if r["captain"] else ""))
        if r["only_they_have"]:
            out.append(f"  only they have: {', '.join(r['only_they_have'])}")
        if r["only_i_have"]:
            out.append(f"  only you have: {', '.join(r['only_i_have'])}")
    return "\n".join(out)


def _move(m: dict) -> str:
    o, i = m["out"], m["in"]
    return (f"{o['name']} ({o['team']}, sell £{o['sell']:.1f}m) -> {i['name']} ({i['team']}, £{i['cost']:.1f}m)"
            f"  next GW {o['next_gw']:.1f}->{i['next_gw']:.1f}")


def render_suggestions(sg: dict) -> list[str]:
    if sg.get("skipped"):
        return [f"Suggestions: {sg['skipped']}"]
    out = ["== SUGGESTIONS ==", f"Transfers: {sg['verdict']}"]
    if sg.get("why"):
        out.append(f"  Why: {sg['why']}")
    for o in sg["options"]:
        tag = "  <- suggested" if o["transfers"] == sg["choice"] else ""
        hit = f", -{o['hit']:g} hit" if o["hit"] else ""
        parts = ""
        if "points" in o:
            parts = (f" (points {o['points']:+.1f}, money {o['money']:+.1f}"
                     + (f", elites {o['elite']:+.1f}" if o.get("elite") else "") + ")")
        score = f", score {o['score']:.1f}" if "score" in o else ""
        out.append(f"  {o['transfers']} transfer{'s' if o['transfers'] > 1 else ''}: "
                   f"{o['gain']:+.1f}{parts}{hit}, bank after £{o['bank_after']:.1f}m{score}{tag}")
        for m in o["moves"]:
            out.append(f"    {_move(m)}")
    if sg["alternatives"]:
        out.append("  Other single moves:")
        for o in sg["alternatives"]:
            out.append(f"    {_move(o['moves'][0])}  (+{o['gain']})")

    lu = sg["lineup"]
    cap, vice = lu["captain"], lu["vice"]
    kp = sg.get("keepers")
    out.append("")
    if kp and kp.get("keeper"):
        if kp["rotating"]:
            weeks = ", ".join(f"GW{g} {k}" for g, k in kp["by_gw"].items())
            out.append(f"Keepers rotate (+{kp['rotation_gain']:.1f} over one keeper): {weeks}")
        else:
            extra = f" (rotating would add only +{kp['rotation_gain']:.1f})" if kp["rotation_gain"] > 0 else ""
            out.append(f"Keeper: {kp['keeper']} every week{extra}")
    out.append(f"GW{lu['gameweek']} lineup{' after those transfers' if sg['choice'] else ''} "
               f"(projected {lu['projected_points']} pts):")
    if cap:
        out.append(f"  Captain {cap['name']} ({cap['next_gw']:.1f})"
                   + (f", vice {vice['name']} ({vice['next_gw']:.1f})" if vice else "")
                   + ("  <- change of captain" if lu["captain_changed"] else ""))
    by_pos: dict[str, list[str]] = {}
    for p in lu["starting"]:
        by_pos.setdefault(p["position"], []).append(f"{p['name']} {p['next_gw']:.1f}")
    shape = "-".join(str(len(by_pos.get(k, []))) for k in ("DEF", "MID", "FWD"))
    out.append(f"  XI ({shape}): " + " | ".join(", ".join(v) for v in by_pos.values()))
    gk = [f"GK {p['name']} {p['next_gw']:.1f}" for p in lu["bench"] if p["position"] == "GKP"]
    outfield = [p for p in lu["bench"] if p["position"] != "GKP"]
    out.append("  Bench: " + ", ".join(gk + [f"{i}. {p['name']} {p['next_gw']:.1f}"
                                            for i, p in enumerate(outfield, 1)]))
    for n in sg["rival_notes"]:
        parts = []
        if n["owned_by"]:
            parts.append("owned by " + ", ".join(n["owned_by"]))
        if n["not_owned_by"]:
            parts.append("not owned by " + ", ".join(n["not_owned_by"]))
        out.append(f"  Rivals, {n['player']} ({n['role']}): " + "; ".join(parts))
    return out


def _of(x: dict, n: int) -> str:
    return f"{x['name']} {x['owners']}/{n}"


def elite_lines(e: dict) -> dict[str, list[str]]:
    """The elite comparison in pieces, shared by the terminal report and the phone digest."""
    n, v = e["count"], e["validation"]
    out: dict[str, list[str]] = {"check": [], "selling": [], "trend": [], "picks": [], "managers": []}
    cap = v["captain"]
    if cap:
        top = e["captaincy"][0] if e["captaincy"] else None
        alt = f" (most: {top['name']} {top['count']})" if top and top["name"] != cap["name"] else ""
        out["check"].append(f"Captain {cap['name']}: captained by {cap['captained']}/{n}, owned by {cap['owners']}/{n}{alt}")
    if v["transfers_in"]:
        out["check"].append("Your buys: " + ", ".join(
            _of(x, n) + (f" (bought by {x['bought']})" if x["bought"] else "") + (f" (sold by {x['sold']})" if x["sold"] else "")
            for x in v["transfers_in"]))
        out["check"].append("Your sales: " + ", ".join(
            _of(x, n) + (f" (sold by {x['sold']})" if x["sold"] else "") for x in v["transfers_out"]))
    selling = [x for x in v["squad"] if x["sold"]]
    if selling:
        out["selling"].append("They're selling, you have: " + ", ".join(
            f"{x['name']} (sold by {x['sold']}, owned {x['owners']}/{n})" for x in selling))
    none = [x["name"] for x in v["squad"] if not x["owners"]]
    if none:
        out["selling"].append("Only you: " + ", ".join(none))
    act = e["activity"]
    if act["bought"]:
        out["trend"].append("Buying: " + ", ".join(f"{x['name']} {x['count']}" for x in act["bought"][:6]))
    if act["sold"]:
        out["trend"].append("Selling: " + ", ".join(f"{x['name']} {x['count']}" for x in act["sold"][:6]))
    for x in e["suggestions"]:
        why = [f"owned {x['owners']}/{n}"] + ([f"bought by {x['bought']}"] if x["bought"] else []) \
            + ([f"sold by {x['sold']}"] if x["sold"] else [])
        if x["swap"]:
            sw = x["swap"]
            detail = f" (points {sw['points']:+.1f}, money {sw['money']:+.1f}, elites {sw['elite']:+.1f})" \
                if "points" in sw else ""
            verdict = f"for {sw['out']} {sw['gain']:+.1f}{detail}"
        else:
            verdict = x["blocked"]
        flag = f" ⚠ {x['flag']}" if x["flag"] else ""
        out["picks"].append(f"{x['name']} ({x['team']} {x['position']} £{x['cost']:.1f}m) {', '.join(why)}: {verdict}{flag}")
    for m in e["managers"]:
        chip = f" [{m['chip']}]" if m["chip"] else ""
        rec = ""
        if m.get("weight") is not None:
            tg = (f", transfers {m['transfer_gain']:+.1f} each ({m['transfers_judged']})"
                  if m.get("transfer_gain") is not None else "")
            rec = f" · weight {m['weight']:.2f}{tg}"
        out["managers"].append(f"{m['name']}: {_rank(m['rank'])}, GW{m['gw']} {m['gw_points']} pts, C {m['captain']}{chip}{rec}")
    return out


def render_elites(e: dict) -> list[str]:
    parts = elite_lines(e)
    w = e.get("window")
    head = f"== ELITE MANAGERS ({e['count']}" + (f"; transfers GW{w[0]}–{w[1]}" if w else "") + ") =="
    out = [head] + [f"  {x}" for x in parts["check"] + parts["selling"] + parts["trend"]]
    if parts["picks"]:
        out.append("  Their picks you don't have (best swap, scored like any transfer):")
        out += [f"    {x}" for x in parts["picks"]]
    out.append("  Managers:")
    out += [f"    {x}" for x in parts["managers"]]
    return out


def render_teams(teams: list[dict], model: dict) -> list[str]:
    arrow = {"rising": "↑", "falling": "↓", "steady": "·", None: " "}
    out = [f"Team form (strength: attack x / defence x league average; {model.get('matches', '?')} matches)",
           "        att   def   last5  ppg5  xG5 for-agst   season xG for-agst"]
    for t in teams:
        f5, s = t["form5"], t["season"]
        xg5 = f"{f5['xgf']:.2f}-{f5['xga']:.2f}" if f5.get("xgf") is not None else "  -  "
        xgs = f"{s['xgf']:.2f}-{s['xga']:.2f}" if s.get("xgf") is not None else "  -  "
        out.append(f"  {t['team']:<4}  {t['attack']:.2f}  {t['defence']:.2f}  {f5.get('results', ''):<5}  "
                   f"{f5.get('ppg', 0):<4}  {xg5:<11}  {arrow[t['trend']]}  {xgs}")
    if model.get("xg_estimated_rows"):
        out.append(f"  ({model['xg_estimated_rows']} team-matches have xG split from a double gameweek)")
    return out
