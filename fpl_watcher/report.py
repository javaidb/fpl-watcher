"""A snapshot as plain text, for the terminal (and later the phone)."""
from __future__ import annotations

import datetime as dt


def _fx(fxs: list[dict]) -> str:
    if not fxs:
        return "-"
    return "+".join(f"{f['opponent']}{'(H)' if f['home'] else '(a)'}{f['fdr'] or '?'}" for f in fxs)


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

    horizon = [str(g) for g in meta["horizon"]]
    out.append("")
    out.append(f"Squad (as at GW{m['squad_from_gw']} deadline) — next {len(horizon)}: GW{horizon[0]}–{horizon[-1]}"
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
    out.append(f"Easiest runs GW{horizon[0]}–{horizon[-1]}:")
    for t in snap["teams_fdr"][:teams_shown]:
        out.append(f"  {t['team']:<4} avg {t['avg_fdr']}  " + " ".join(_fx(t["fixtures"].get(g, [])) for g in horizon))
    out.append("Hardest:")
    for t in [t for t in snap["teams_fdr"] if t["avg_fdr"] is not None][-3:][::-1]:
        out.append(f"  {t['team']:<4} avg {t['avg_fdr']}  " + " ".join(_fx(t["fixtures"].get(g, [])) for g in horizon))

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
