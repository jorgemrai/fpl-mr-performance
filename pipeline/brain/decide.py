"""Decisiones del brain (puras): XI, banca, capitán/vice, fichaje, alertas y diferenciales.

Usa las métricas experimentales de pipeline/metrics/xp.py (xp, xp5_m, edge). Porteros: esas métricas son
null, así que para ordenar porteros se usa un xP simplificado = P(min)·chance·(2 + 4·P(portería a cero)),
sin paradas ni bonus (se indica en el email).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from itertools import product

import polars as pl

POSITIONS = ("GKP", "DEF", "MID", "FWD")
FORMATION_LIMITS = {"DEF": (3, 5), "MID": (2, 5), "FWD": (1, 3)}
MAX_PER_CLUB = 3
HORIZON_GWS = 5  # GW que suma xp5
TRANSFER_MODES = ("xi", "player")


@dataclass
class Choice:
    id: int
    xp: float
    note: str | None = None  # p. ej. desempate por propiedad


@dataclass
class Transfer:
    out_id: int | None
    in_id: int | None
    gain: float  # xP a 5 GW según el modo: "xi" = cambio del once + bench_weight · cambio de banca; "player" = gain_player
    note: str | None = None
    reason: str | None = None  # por qué "guardar"
    gain_player: float = 0.0  # xp5(entra) − xp5(sale), sin mirar el once (para comparar criterios)
    mode: str = "xi"  # criterio con el que se calculó `gain`


@dataclass
class Decisions:
    xi: list[int]
    bench: list[int]  # orden de banca: [GK suplente, 1.º, 2.º, 3.º]
    formation: str
    xi_xp: float
    captain: Choice
    vice: Choice
    transfer: Transfer
    alerts: list[str] = field(default_factory=list)
    differentials: list[dict] = field(default_factory=list)


def value(row: dict, key: str = "xp") -> float:
    """Valor de `key` (null = 0). Porteros sin xp5: 5 · xp (el xP simplificado de la próxima GW)."""
    if key == "xp5" and row["xp5"] is None and row["position"] == "GKP":
        return HORIZON_GWS * value(row)
    return row[key] if row[key] is not None else 0.0


def best_xi(players: dict[int, dict], squad: list[int], key: str = "xp") -> tuple[list[int], list[int], str, float]:
    """Mejor XI válido (1 POR, 3-5 DEF, 2-5 MED, 1-3 DEL) por `key`; banca = POR suplente + resto por `key`."""

    def order(i: int) -> tuple[float, int]:
        return -value(players[i], key), i

    by_pos = {p: sorted((i for i in squad if players[i]["position"] == p), key=order) for p in POSITIONS}
    best = None
    for d, m, f in product(range(3, 6), range(2, 6), range(1, 4)):
        if d + m + f != 10 or d > len(by_pos["DEF"]) or m > len(by_pos["MID"]) or f > len(by_pos["FWD"]):
            continue
        xi = by_pos["GKP"][:1] + by_pos["DEF"][:d] + by_pos["MID"][:m] + by_pos["FWD"][:f]
        total = sum(value(players[i], key) for i in xi)
        if best is None or total > best[0] + 1e-9:
            best = (total, xi, f"{d}-{m}-{f}")
    total, xi, formation = best
    outfield_bench = sorted((i for i in squad if i not in xi and players[i]["position"] != "GKP"), key=order)
    bench = by_pos["GKP"][1:2] + outfield_bench
    return xi, bench, formation, total


def bench_value(players: dict[int, dict], bench: list[int], key: str = "xp") -> float:
    """Suma del valor de la banca, portero suplente incluido."""
    return sum(value(players[i], key) for i in bench)


def tie_break(options: list[dict], tie_xp: float, key: str = "xp", what: str = "xP") -> tuple[dict, str | None]:
    """El mejor por `key`; si el segundo está a menos de `tie_xp`, gana el de menor propiedad (y se explica)."""
    ranked = sorted(options, key=lambda o: (-(o[key] or 0), o["own"] or 0, o["id"]))
    top = ranked[0]
    close = [o for o in ranked if (top[key] or 0) - (o[key] or 0) < tie_xp]
    if len(close) > 1:
        pick = min(close, key=lambda o: (o["own"] or 0, -(o[key] or 0), o["id"]))
        if pick["id"] != top["id"]:
            return pick, (
                f"Empate técnico (< {tie_xp} de {what}) con {top['name']}: elegido {pick['name']} por menor "
                f"propiedad ({pick['own']:.1f}% vs {top['own']:.1f}%)."
            )
    return top, None


def captain_vice(players: dict[int, dict], xi: list[int], tie_xp: float) -> tuple[Choice, Choice]:
    opts = [players[i] for i in xi if players[i]["position"] != "GKP"]
    cap, note = tie_break(opts, tie_xp)
    vice, _ = tie_break([o for o in opts if o["id"] != cap["id"]], 0.0)
    return Choice(cap["id"], value(cap), note), Choice(vice["id"], value(vice))


def club_counts(players: dict[int, dict], squad: list[int]) -> dict[str, int]:
    out: dict[str, int] = {}
    for i in squad:
        out[players[i]["team"]] = out.get(players[i]["team"], 0) + 1
    return out


def transfer_options(
    players: dict[int, dict], squad: list[int], bank: float, selling: dict[int, float], mode: str = "xi", bench_weight: float = 0.15
) -> list[dict]:
    """Todos los cambios 1x1 posibles (banco, máx. 3 por club, status a/d, misma posición, sin porteros) con `gain` y `gain_player`."""
    if mode not in TRANSFER_MODES:
        raise ValueError(f"transfer_mode desconocido: {mode!r} (usa {' | '.join(TRANSFER_MODES)})")

    def squad_value(ids: list[int]) -> float:
        _, bench, _, total = best_xi(players, ids, key="xp5")
        return total + bench_weight * bench_value(players, bench, "xp5")

    before = squad_value(squad) if mode == "xi" else 0.0
    clubs = club_counts(players, squad)
    options = []
    for out_id in squad:
        out = players[out_id]
        if out["position"] == "GKP" or out["xp5"] is None:
            continue
        budget = bank + selling.get(out_id, out["price"])
        rest = [i for i in squad if i != out_id]
        for p in players.values():
            if p["id"] in squad or p["position"] != out["position"] or p["xp5"] is None or p["status"] not in ("a", "d"):
                continue
            if p["price"] > budget + 1e-9:
                continue
            if p["team"] != out["team"] and clubs.get(p["team"], 0) >= MAX_PER_CLUB:
                continue
            gain_player = p["xp5"] - out["xp5"]
            gain = squad_value([*rest, p["id"]]) - before if mode == "xi" else gain_player
            options.append({"id": p["id"], "name": p["name"], "own": p["own"], "out": out_id, "gain": gain, "gain_player": gain_player})
    return options


def best_transfer(
    players: dict[int, dict], squad: list[int], bank: float, selling: dict[int, float], free_transfers: int, min_gain: float, tie_xp: float,
    mode: str = "xi", bench_weight: float = 0.15,
) -> Transfer:
    """Mejor fichaje 1x1 por ganancia de xP a 5 GW. Sin hits. Porteros fuera.

    mode="xi": Δ del mejor once + bench_weight · Δ de la banca. mode="player": xp5(entra) − xp5(sale).
    """
    if free_transfers < 1:
        return Transfer(None, None, 0.0, reason="No tienes transfers libres y no se proponen hits.", mode=mode)
    options = transfer_options(players, squad, bank, selling, mode, bench_weight)
    if not options:
        return Transfer(None, None, 0.0, reason="No hay fichajes posibles con tu banco y el límite de 3 por club.", mode=mode)
    pick, note = tie_break(options, tie_xp, key="gain", what="ganancia en el once (5 GW)" if mode == "xi" else "ganancia de xP")
    reason = None
    if pick["gain"] < min_gain:
        note = None
        where = "en el once a 5 GW" if mode == "xi" else "en 5 GW"
        reason = f"El mejor cambio solo gana {pick['gain']:.1f} xP {where} (umbral {min_gain})."
    return Transfer(pick["out"], pick["id"], pick["gain"], note=note, reason=reason, gain_player=pick["gain_player"], mode=mode)


def alerts(players: dict[int, dict], squad: list[int], xi: list[int], low_pmin: float) -> list[str]:
    out = []
    for i in squad:
        p = players[i]
        where = "titular" if i in xi else "banca"
        if p["status"] not in ("a",) or (p["chance"] is not None and p["chance"] < 100):
            chance = f" · {p['chance']}% de jugar" if p["chance"] is not None else ""
            out.append(f"{p['name']} ({where}): {STATUS.get(p['status'], p['status'])}{chance}{' · ' + p['news'] if p['news'] else ''}")
        elif p["pmin"] is not None and p["pmin"] < low_pmin:
            out.append(f"{p['name']} ({where}): pocos minutos recientes (P(min) {p['pmin']:.0%})")
    for club, n in sorted(club_counts(players, squad).items()):
        if n >= MAX_PER_CLUB:
            out.append(f"Tienes {n} jugadores de {club} (máximo permitido: {MAX_PER_CLUB}).")
    return out


STATUS = {"a": "disponible", "d": "duda", "i": "lesionado", "s": "sancionado", "u": "no disponible", "n": "no disponible"}


def differentials(players: dict[int, dict], squad: list[int], bank: float, selling: dict[int, float], n: int) -> list[dict]:
    """Top n por Ventaja fuera de tu equipo; "puedes pagarlo" = existe alguien de su posición cuya venta + banco
    lo cubre sin pasar de 3 por club."""
    clubs = club_counts(players, squad)
    cands = sorted((p for p in players.values() if p["id"] not in squad and p["edge"] is not None and p["status"] in ("a", "d")), key=lambda p: -p["edge"])
    out = []
    for p in cands[:n]:
        sellers = [i for i in squad if players[i]["position"] == p["position"]]
        affordable = any(
            p["price"] <= bank + selling.get(i, players[i]["price"]) + 1e-9
            and (players[i]["team"] == p["team"] or clubs.get(p["team"], 0) < MAX_PER_CLUB)
            for i in sellers
        )
        out.append({"id": p["id"], "name": p["name"], "team": p["team"], "xp": p["xp"], "own": p["own"], "price": p["price"], "affordable": affordable})
    return out


def decide(players: dict[int, dict], team, cfg: dict) -> Decisions:
    xi, bench, formation, total = best_xi(players, team.squad)
    cap, vice = captain_vice(players, xi, cfg["tie_xp"])
    tr = best_transfer(
        players, team.squad, team.bank, team.selling, team.free_transfers, cfg["transfer_min_gain"], cfg["tie_xp"],
        mode=cfg.get("transfer_mode", "xi"), bench_weight=cfg.get("bench_weight", 0.15),
    )
    total_with_c = total + cap.xp  # el capitán dobla
    return Decisions(
        xi=xi,
        bench=bench,
        formation=formation,
        xi_xp=total_with_c,
        captain=cap,
        vice=vice,
        transfer=tr,
        alerts=alerts(players, team.squad, xi, cfg["low_pmin"]),
        differentials=differentials(players, team.squad, team.bank, team.selling, cfg["differentials"]),
    )


def player_rows(table: pl.DataFrame, extra: pl.DataFrame) -> dict[int, dict]:
    """id → fila con lo que necesitan las decisiones. `extra` = [id, pmin, gk_xp] (brain/metrics.py);
    `table` ya trae xp, xp5_m y edge de pipeline/metrics/xp.py."""
    df = table.join(extra, on="id", how="left").with_columns(
        xp=pl.when(pl.col("position") == "GKP").then(pl.col("gk_xp")).otherwise(pl.col("xp")),
        xp5=pl.col("xp5_m") * pl.col("price"),
    )
    cols = ["id", "web_name", "team_short", "position", "status", "chance", "news", "price", "own", "xp", "xp5", "edge", "pmin"]
    out = {}
    for r in df.select([c for c in cols if c in df.columns]).iter_rows(named=True):
        r["name"] = r.pop("web_name")
        r["team"] = r.pop("team_short")
        r.setdefault("pmin", None)
        out[r["id"]] = r
    return out
