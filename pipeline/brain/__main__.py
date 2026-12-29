"""Brain: email antes de cada deadline con tus decisiones de FPL.

    python -m pipeline.brain plan                 # ¿toca enviar? (ventana 24h / 3h) y secrets que faltan
    python -m pipeline.brain send --slot 24h      # calcula y envía (necesita los secrets)
    python -m pipeline.brain test --out brain.html  # equipo FICTICIO con los fixtures de tests: genera el HTML, no envía

Privacidad (repo público): nunca imprime el equipo, el entry id ni el correo; los errores se resumen
sin URLs. Secrets: FPL_ENTRY_ID, SMTP_HOST, SMTP_PORT, SMTP_USER, SMTP_PASSWORD, MAIL_TO (+ opcional
FPL_FREE_TRANSFERS para fijar a mano los transfers libres).
"""

from __future__ import annotations

import argparse
import json
import os
import smtplib
import sys
from datetime import UTC, datetime
from email.message import EmailMessage
from pathlib import Path

import httpx
import polars as pl
import yaml

from pipeline import backtest, export, ingest
from pipeline.brain.decide import decide, player_rows
from pipeline.brain.metrics import pmin_and_gk_xp
from pipeline.brain.render import render
from pipeline.brain.team import TeamState, build_team, fetch_team
from pipeline.captain_log import load_results
from pipeline.metrics.xp import xp_table_metrics

ROOT = Path(__file__).parents[2]
CONFIG = ROOT / "config" / "brain.yml"
REQUIRED_SECRETS = ["FPL_ENTRY_ID", "SMTP_HOST", "SMTP_PORT", "SMTP_USER", "SMTP_PASSWORD", "MAIL_TO"]


def load_config(path: Path = CONFIG) -> dict:
    return yaml.safe_load(path.read_text())


def missing_secrets(env=os.environ) -> list[str]:
    return [k for k in REQUIRED_SECRETS if not env.get(k)]


def slot_for(hours_left: float, windows: dict) -> str | None:
    """Ventana de envío según las horas que faltan al deadline ([min, max] horas)."""
    for name, (lo, hi) in windows.items():
        if lo < hours_left <= hi:
            return name
    return None


def next_deadline(events: list[dict]) -> tuple[int | None, str | None]:
    nxt = next((e for e in events if e.get("is_next")), None)
    return (nxt["id"], nxt["deadline_time"]) if nxt else (None, None)


def previous_gw_finished(events: list[dict]) -> bool:
    cur = next((e for e in events if e.get("is_current")), None)
    return True if cur is None else bool(cur.get("finished"))


def players_for(bootstrap: dict, fixtures_json: list, results: pl.DataFrame, next_gw: int) -> dict[int, dict]:
    """Tabla del sitio + xp/xp5_m/edge + P(min) y xP de porteros, con datos frescos de la API."""
    players = ingest.build_snapshot(bootstrap, datetime.now(UTC))
    fixtures = ingest.build_fixtures(fixtures_json)
    table = export.build_table(players, fixtures, next_gw=next_gw)
    xp_cols, _ = xp_table_metrics(table, fixtures, results, next_gw)
    table = table.join(xp_cols, on="id", how="left")
    return player_rows(table, pmin_and_gk_xp(table, fixtures, results, next_gw))


def scoreboard() -> dict:
    """Aciertos del capitán del modelo xp (5+ puntos) en las GW con log y resultados."""
    try:
        _, summary, _ = backtest.run()
        s = summary.get("xp")
        return {"hits": s["hit5"], "gws": s["gws"]} if s else {"hits": 0, "gws": 0}
    except Exception:  # noqa: BLE001 — el marcador nunca debe impedir el email
        return {"hits": 0, "gws": 0}


def notes_for(team: TeamState) -> list[str]:
    out = [
        f"Equipo leído de la API pública tal como quedó en el deadline de la GW{team.last_gw}: si ya hiciste "
        "fichajes para la próxima GW, no se ven hasta su deadline.",
        "Precios de venta calculados (compra + mitad de la subida); la API pública no los publica.",
        "Porteros: xP simplificado (aparición + portería a cero, sin paradas ni bonus).",
    ]
    if team.free_transfers_source == "calculado":
        out.append("Transfers libres calculados con tu historial; si no coinciden, fíjalos con el secret FPL_FREE_TRANSFERS.")
    return out


def build_email(bootstrap, fixtures_json, team: TeamState, results, cfg, now: datetime) -> tuple[str, str]:
    gw, deadline = next_deadline(bootstrap["events"])
    players = players_for(bootstrap, fixtures_json, results, gw)
    d = decide(players, team, cfg)
    ctx = {
        "gw": gw,
        "deadline": deadline,
        "preliminary": not previous_gw_finished(bootstrap["events"]),
        "scoreboard": scoreboard(),
        "notes": notes_for(team),
        "transfer_mode": cfg.get("transfer_mode", "xi"),
    }
    return render(d, players, team, ctx)


def send_email(subj: str, html: str, env=os.environ) -> None:
    msg = EmailMessage()
    msg["Subject"], msg["From"], msg["To"] = subj, env["SMTP_USER"], env["MAIL_TO"]
    msg.set_content("Tu cliente de correo no muestra HTML. Abre este email en un cliente compatible.")
    msg.add_alternative(html, subtype="html")
    port = int(env["SMTP_PORT"])
    if port == 465:
        with smtplib.SMTP_SSL(env["SMTP_HOST"], port, timeout=30) as s:
            s.login(env["SMTP_USER"], env["SMTP_PASSWORD"])
            s.send_message(msg)
    else:
        with smtplib.SMTP(env["SMTP_HOST"], port, timeout=30) as s:
            s.starttls()
            s.login(env["SMTP_USER"], env["SMTP_PASSWORD"])
            s.send_message(msg)


def write_output(**kv) -> None:
    """Salidas para GitHub Actions (sin datos personales)."""
    path = os.environ.get("GITHUB_OUTPUT")
    lines = [f"{k}={v}" for k, v in kv.items()]
    if path:
        with open(path, "a") as f:
            f.write("\n".join(lines) + "\n")
    print(" ".join(lines))


def cmd_plan(args) -> None:
    cfg = load_config()
    missing = missing_secrets()
    with httpx.Client(headers=ingest.HEADERS, timeout=ingest.TIMEOUT_S) as c:
        boot = ingest.get_json(c, f"{ingest.BASE_URL}/bootstrap-static/")
    gw, deadline = next_deadline(boot["events"])
    slot = ""
    if gw is not None:
        hours = (datetime.fromisoformat(deadline.replace("Z", "+00:00")) - datetime.now(UTC)).total_seconds() / 3600
        slot = slot_for(hours, cfg["send_windows"]) or ""
        print(f"GW{gw}: faltan {hours:.1f} h para el deadline → ventana: {slot or 'ninguna'}")
    if missing:
        print(f"::warning::Brain sin configurar: faltan los secrets {', '.join(missing)} (ver README, sección Brain).")
    write_output(gw=gw or "", slot=slot, ready="false" if missing else "true")


def cmd_send(args) -> None:
    if missing_secrets():
        print(f"::warning::Faltan secrets: {', '.join(missing_secrets())}. No se envía nada.")
        return
    cfg = load_config()
    ft_override = os.environ.get("FPL_FREE_TRANSFERS")
    try:
        with httpx.Client(headers=ingest.HEADERS, timeout=ingest.TIMEOUT_S) as c:
            boot, fixtures_json = ingest.fetch_core(c)
            current = ingest.current_gw(boot["events"])
            raw = fetch_team(c, os.environ["FPL_ENTRY_ID"], current)
    except httpx.HTTPStatusError as exc:  # sin URL: incluiría el entry id
        sys.exit(f"No se pudo leer la API de la FPL (HTTP {exc.response.status_code}).")
    except httpx.TransportError:
        sys.exit("No se pudo conectar con la API de la FPL.")
    gw, _ = next_deadline(boot["events"])
    team = build_team(raw, boot["elements"], boot.get("chips") or [], gw, int(ft_override) if ft_override else None)
    subj, html = build_email(boot, fixtures_json, team, load_results(ROOT / "data" / "results"), cfg, datetime.now(UTC))
    try:
        send_email(subj, html)
    except (smtplib.SMTPException, OSError) as exc:
        sys.exit(f"No se pudo enviar el email ({type(exc).__name__}).")
    print(f"Email enviado: GW{gw} ({args.slot}).")


def fictitious_team(bootstrap: dict, next_gw: int) -> TeamState:
    """Equipo ficticio y determinista (no es de nadie): 2/5/5/3, máx. 3 por club, los de más puntos."""
    need = {1: 2, 2: 5, 3: 5, 4: 3}
    clubs: dict[int, int] = {}
    squad: list[int] = []
    for e in sorted(bootstrap["elements"], key=lambda e: (-e["total_points"], e["id"])):
        if need.get(e["element_type"], 0) and clubs.get(e["team"], 0) < 3 and e["status"] == "a":
            squad.append(e["id"])
            need[e["element_type"]] -= 1
            clubs[e["team"]] = clubs.get(e["team"], 0) + 1
    now = {e["id"]: e["now_cost"] / 10 for e in bootstrap["elements"]}
    from pipeline.brain.team import chips_available

    return TeamState(
        squad=squad, bank=1.5, free_transfers=1, free_transfers_source="ficticio",
        selling={i: now[i] for i in squad}, chips_available=chips_available(bootstrap.get("chips") or [], [], next_gw),
        last_gw=next_gw - 1,
    )


def cmd_test(args) -> None:
    """Modo prueba sin red ni secrets: fixtures reales de tests/ + equipo ficticio. No envía nada."""
    fx = ROOT / "tests" / "fixtures"
    boot = json.loads((fx / "bootstrap-static.json").read_text())
    fixtures_json = json.loads((fx / "fixtures.json").read_text())
    gw, _ = next_deadline(boot["events"])
    team = fictitious_team(boot, gw)
    results = load_results(ROOT / "data" / "results").filter(pl.col("gw") < gw)
    subj, html = build_email(boot, fixtures_json, team, results, load_config(), datetime.now(UTC))
    args.out.write_text(html)
    print(f"Modo prueba (equipo ficticio, GW{gw}): HTML en {args.out} · asunto: {subj}")


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("plan").set_defaults(fn=cmd_plan)
    p = sub.add_parser("send")
    p.add_argument("--slot", required=True)
    p.set_defaults(fn=cmd_send)
    t = sub.add_parser("test")
    t.add_argument("--out", type=Path, default=Path("brain_test.html"))
    t.set_defaults(fn=cmd_test)
    args = ap.parse_args(argv)
    args.fn(args)


if __name__ == "__main__":
    main()
