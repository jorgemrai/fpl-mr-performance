"""Email HTML del brain: asunto + cuerpo para móvil (tablas y estilos en línea; los clientes de correo no
soportan variables CSS, por eso los colores de la paleta están aquí y no en web/styles/theme.css)."""

from __future__ import annotations

from datetime import datetime
from html import escape
from zoneinfo import ZoneInfo

ECUADOR = ZoneInfo("America/Guayaquil")
# Paleta del sitio (theme.css), en línea para email.
PURPLE, PURPLE_MID, GREEN, PINK, CYAN, WHITE, MUTED = "#37003c", "#5a1a63", "#00ff85", "#e90052", "#04f5ff", "#ffffff", "#cebad0"
PITCH = "#0b6e3d"
CHIP_NAMES = {"wildcard": "Wildcard", "freehit": "Free Hit", "bboost": "Bench Boost", "3xc": "Triple Capitán"}
DISCLAIMER = "Proyecto no oficial, sin afiliación con la Premier League ni con Fantasy Premier League."


def deadline_ecuador(iso: str) -> str:
    dt = datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone(ECUADOR)
    dias = ["lun", "mar", "mié", "jue", "vie", "sáb", "dom"]
    meses = ["ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sep", "oct", "nov", "dic"]
    return f"{dias[dt.weekday()]} {dt.day} {meses[dt.month - 1]}, {dt:%H:%M} (hora Ecuador)"


def gain_text(t, mode: str) -> str:
    """Ganancia del fichaje: en modo xi, la del once y, entre paréntesis, la "por jugador" para comparar."""
    if mode == "xi":
        return f"{t.gain:+.1f} xP en el once ({t.gain_player:+.1f} xP por jugador)"
    return f"{t.gain:+.1f} xP en 5 GW"


def transfer_text(d, players, mode: str = "xi") -> tuple[str, str]:
    """(línea corta para el asunto, detalle)."""
    t = d.transfer
    if t.reason:
        extra = ""
        if t.in_id is not None and mode == "xi":
            extra = f" Mejor opción: {players[t.out_id]['name']} → {players[t.in_id]['name']}, {gain_text(t, mode)}."
        return "Guarda el transfer", t.reason + extra
    out, inn = players[t.out_id], players[t.in_id]
    detail = f"Sale {out['name']} ({out['team']}) · entra {inn['name']} ({inn['team']}, £{inn['price']:.1f}m): {gain_text(t, mode)}, a 5 GW."
    if t.note:
        detail += f" {t.note}"
    return f"{out['name']} → {inn['name']}", detail


def subject(d, players, gw: int, deadline: str, preliminary: bool, mode: str = "xi") -> str:
    short, _ = transfer_text(d, players, mode)
    pre = "[Preliminar] " if preliminary else ""
    return f"{pre}FPL GW{gw}: {short} · C {players[d.captain.id]['name']} · deadline {deadline_ecuador(deadline)}"


def _card(title: str, body: str, accent: str) -> str:
    return (
        f'<tr><td style="padding:6px 0"><table role="presentation" width="100%" cellpadding="0" cellspacing="0" '
        f'style="background:{PURPLE_MID};border-left:4px solid {accent};border-radius:8px"><tr><td style="padding:12px 14px">'
        f'<div style="font-size:12px;color:{MUTED};text-transform:uppercase;letter-spacing:.5px">{escape(title)}</div>'
        f'<div style="font-size:15px;color:{WHITE};margin-top:4px;line-height:1.4">{body}</div></td></tr></table></td></tr>'
    )


def _pitch(d, players) -> str:
    rows = []
    for pos in ("FWD", "MID", "DEF", "GKP"):
        ids = [i for i in d.xi if players[i]["position"] == pos]
        cells = "".join(
            f'<td align="center" style="padding:4px;color:{WHITE};font-size:12px">'
            f'<div style="font-weight:700">{escape(players[i]["name"])}'
            f'{" (C)" if i == d.captain.id else " (V)" if i == d.vice.id else ""}</div>'
            f'<div style="color:{GREEN}">{(players[i]["xp"] or 0):.1f}</div></td>'
            for i in ids
        )
        rows.append(f'<tr><td><table role="presentation" width="100%"><tr>{cells}</tr></table></td></tr>')
    bench = " · ".join(f"{k}. {escape(players[i]['name'])} ({(players[i]['xp'] or 0):.1f})" for k, i in enumerate(d.bench, 1))
    return (
        f'<tr><td style="padding:6px 0"><table role="presentation" width="100%" cellpadding="0" cellspacing="0" '
        f'style="background:{PITCH};border-radius:8px">{"".join(rows)}</table>'
        f'<div style="color:{MUTED};font-size:13px;margin-top:6px">Formación {d.formation} · Banca: {bench}</div>'
        f'<div style="color:{WHITE};font-size:15px;margin-top:4px"><b>xP total del XI: {d.xi_xp:.1f}</b> '
        f'<span style="color:{MUTED};font-size:12px">(capitán ×2)</span></div></td></tr>'
    )


def render(d, players, team, ctx: dict) -> tuple[str, str]:
    """→ (asunto, html). ctx: gw, deadline, preliminary, scoreboard{hits,gws}, notes[list]."""
    gw, deadline = ctx["gw"], ctx["deadline"]
    mode = ctx.get("transfer_mode", "xi")
    subj = subject(d, players, gw, deadline, ctx["preliminary"], mode)
    _, tr_detail = transfer_text(d, players, mode)
    ft = f"{team.free_transfers} transfer(s) libre(s) ({team.free_transfers_source}) · banco £{team.bank:.1f}m"
    cap, vice = players[d.captain.id], players[d.vice.id]
    cap_body = (
        f"<b>C: {escape(cap['name'])}</b> ({cap['xp']:.1f} xP) · V: {escape(vice['name'])} ({vice['xp']:.1f} xP)"
        + (f'<div style="color:{MUTED};font-size:13px;margin-top:4px">{escape(d.captain.note)}</div>' if d.captain.note else "")
    )
    chips = ", ".join(CHIP_NAMES.get(c, c) for c in team.chips_available) or "ninguno"
    chip_body = f"Disponibles: {escape(chips)}<div style='color:{MUTED};font-size:13px;margin-top:4px'>Solo informativo: el brain no recomienda chips.</div>"
    alerts = "".join(f"<li style='margin:3px 0'>{escape(a)}</li>" for a in d.alerts) or "<li>Sin alertas.</li>"
    diffs = "".join(
        f"<tr><td style='padding:4px 6px;color:{WHITE}'>{escape(x['name'])} <span style='color:{MUTED}'>{x['team']}</span></td>"
        f"<td style='padding:4px 6px;color:{GREEN}' align='right'>{(x['xp'] or 0):.1f}</td>"
        f"<td style='padding:4px 6px;color:{WHITE}' align='right'>{x['own']:.1f}%</td>"
        f"<td style='padding:4px 6px;color:{WHITE}' align='right'>£{x['price']:.1f}m</td>"
        f"<td style='padding:4px 6px;color:{GREEN if x['affordable'] else PINK}' align='center'>{'sí' if x['affordable'] else 'no'}</td></tr>"
        for x in d.differentials
    )
    sb = ctx["scoreboard"]
    score = f"Capitán xP con 5+ puntos: <b>{sb['hits']}/{sb['gws']}</b> GW evaluadas." if sb["gws"] else "Aún no hay GW evaluadas."
    banner = (
        f"<tr><td style='padding:8px 12px;background:{PINK};color:{WHITE};border-radius:8px;font-size:13px'>"
        "<b>Preliminar:</b> la GW anterior aún no ha terminado; minutos y puntos pueden cambiar.</td></tr>"
        if ctx["preliminary"]
        else ""
    )
    notes = "".join(f"<li>{escape(n)}</li>" for n in ctx.get("notes", []))
    html = f"""<!DOCTYPE html><html lang="es"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{escape(subj)}</title></head>
<body style="margin:0;padding:0;background:{PURPLE};font-family:Inter,Arial,Helvetica,sans-serif">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background:{PURPLE}"><tr><td align="center" style="padding:12px">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="max-width:560px">
<tr><td style="padding:6px 0;color:{WHITE}"><div style="font-size:20px;font-weight:800">Mr FPL <span style="color:{GREEN}">Brain</span> · GW{gw}</div>
<div style="color:{MUTED};font-size:13px">Deadline: {escape(deadline_ecuador(deadline))}</div></td></tr>
{banner}
{_card("Fichaje", escape(tr_detail) + f"<div style='color:{MUTED};font-size:13px;margin-top:4px'>{escape(ft)}</div>", GREEN)}
{_card("Capitán / vice", cap_body, CYAN)}
{_card("Chips", chip_body, PINK)}
<tr><td style="padding:10px 0 2px;color:{WHITE};font-weight:700">Tu XI</td></tr>
{_pitch(d, players)}
<tr><td style="padding:10px 0 2px;color:{WHITE};font-weight:700">Alertas</td></tr>
<tr><td style="color:{WHITE};font-size:14px"><ul style="margin:0;padding-left:18px">{alerts}</ul></td></tr>
<tr><td style="padding:10px 0 2px;color:{WHITE};font-weight:700">Diferenciales (Ventaja, fuera de tu equipo)</td></tr>
<tr><td><table role="presentation" width="100%" style="font-size:13px;background:{PURPLE_MID};border-radius:8px">
<tr style="color:{MUTED}"><td style="padding:4px 6px">Jugador</td><td align="right" style="padding:4px 6px">xP</td><td align="right" style="padding:4px 6px">Prop.</td><td align="right" style="padding:4px 6px">Precio</td><td align="center" style="padding:4px 6px">¿Pagable?</td></tr>
{diffs}</table></td></tr>
<tr><td style="padding:10px 0 2px;color:{WHITE};font-weight:700">Marcador</td></tr>
<tr><td style="color:{WHITE};font-size:14px">{score}</td></tr>
<tr><td style="padding-top:12px;color:{MUTED};font-size:12px"><ul style="margin:0;padding-left:18px">{notes}</ul>
<p>Métricas experimentales (xP): ranking por proceso, no garantiza resultado.</p><p>{DISCLAIMER}</p></td></tr>
</table></td></tr></table></body></html>"""
    return subj, html
