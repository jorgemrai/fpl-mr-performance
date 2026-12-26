"""Estado del equipo del usuario a partir de la API pública (verificada con el workflow FPL API probe).

Público (sin login): picks del último deadline, banco, historial (fichajes y coste por GW, chips usados) y
fichajes con su precio de compra. NO público (`my-team` da 403): transfers libres, precios de venta y los
fichajes ya hechos para la próxima GW. Por eso:
- transfers libres: se CALCULAN con el historial (o se fijan a mano con FPL_FREE_TRANSFERS);
- precio de venta: se CALCULA con el precio de compra (último fichaje de entrada fuera de un Free Hit; si no
  hay, el precio de inicio de temporada) y la regla de la FPL: compra + mitad de la subida, redondeando abajo.
Todo puro salvo `fetch_team`.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import httpx

from pipeline.ingest import BASE_URL, get_json

MAX_FREE_TRANSFERS = 5
FT_CHIPS = {"wildcard", "freehit"}  # sus fichajes no gastan transfers libres


@dataclass
class TeamState:
    squad: list[int]  # 15 ids, orden de picks (1-11 titulares, 12-15 banca)
    bank: float  # £m
    free_transfers: int
    free_transfers_source: str  # "calculado" | "manual"
    selling: dict[int, float]  # id → precio de venta £m
    chips_available: list[str]
    chips_used: list[dict] = field(default_factory=list)
    last_gw: int = 0  # GW de los picks (último deadline)


def fetch_team(client: httpx.Client, entry_id: str, current_gw: int) -> dict:
    """Las 3 llamadas públicas necesarias. No se registran en logs (datos personales)."""
    return {
        "picks": get_json(client, f"{BASE_URL}/entry/{entry_id}/event/{current_gw}/picks/"),
        "history": get_json(client, f"{BASE_URL}/entry/{entry_id}/history/"),
        "transfers": get_json(client, f"{BASE_URL}/entry/{entry_id}/transfers/"),
    }


def free_transfers(history_current: list[dict], chips_used: list[dict], next_gw: int) -> int:
    """Transfers libres para `next_gw` según el historial público.

    Regla (FPL 2024/25+): tras tu primera GW tienes 1; cada GW se gastan los fichajes hechos (salvo con
    Wildcard/Free Hit, que no gastan) y se suma 1, con tope 5. Los fichajes de pago (hits) dejan 0.
    """
    rows = sorted((r for r in history_current if r["event"] < next_gw), key=lambda r: r["event"])
    if not rows:
        return 1
    chip_by_gw = {c["event"]: c["name"] for c in chips_used}
    ft = None
    for r in rows:
        if ft is None:  # primera GW jugada: fichajes ilimitados antes de su deadline
            ft = 1
            continue
        used = 0 if chip_by_gw.get(r["event"]) in FT_CHIPS else r["event_transfers"]
        ft = min(MAX_FREE_TRANSFERS, max(0, ft - used) + 1)
    return ft


def purchase_prices(transfers: list[dict], chips_used: list[dict], squad: list[int], start_price: dict[int, int]) -> dict[int, int]:
    """Precio de compra (décimas) de cada jugador del equipo: último fichaje de entrada que no fue en un Free Hit."""
    fh_gws = {c["event"] for c in chips_used if c["name"] == "freehit"}
    last_in: dict[int, tuple[str, int]] = {}
    for t in transfers:
        if t["event"] in fh_gws:
            continue
        prev = last_in.get(t["element_in"])
        if prev is None or t["time"] > prev[0]:
            last_in[t["element_in"]] = (t["time"], t["element_in_cost"])
    return {pid: last_in[pid][1] if pid in last_in else start_price[pid] for pid in squad}


def selling_price(purchase: int, now: int) -> float:
    """Regla FPL en décimas: si subió, compra + floor(subida / 2); si bajó, el precio actual."""
    sell = purchase + (now - purchase) // 2 if now > purchase else now
    return sell / 10


def chips_available(chip_defs: list[dict], chips_used: list[dict], next_gw: int) -> list[str]:
    """Chips cuyo periodo incluye `next_gw` y que no se han usado dentro de ese periodo."""
    out = []
    for c in sorted(chip_defs, key=lambda c: (c["start_event"], c["name"])):
        if not c["start_event"] <= next_gw <= c["stop_event"]:
            continue
        used = any(u["name"] == c["name"] and c["start_event"] <= u["event"] <= c["stop_event"] for u in chips_used)
        if not used and c["name"] not in out:
            out.append(c["name"])
    return out


def build_team(raw: dict, elements: list[dict], chip_defs: list[dict], next_gw: int, ft_override: int | None = None) -> TeamState:
    picks = sorted(raw["picks"]["picks"], key=lambda p: p["position"])
    squad = [p["element"] for p in picks]
    hist = raw["history"]
    chips_used = hist.get("chips") or []
    now = {e["id"]: e["now_cost"] for e in elements}
    start = {e["id"]: e["now_cost"] - e.get("cost_change_start", 0) for e in elements}
    buy = purchase_prices(raw["transfers"], chips_used, squad, start)
    ft = ft_override if ft_override is not None else free_transfers(hist["current"], chips_used, next_gw)
    return TeamState(
        squad=squad,
        bank=raw["picks"]["entry_history"]["bank"] / 10,
        free_transfers=ft,
        free_transfers_source="manual" if ft_override is not None else "calculado",
        selling={pid: selling_price(buy[pid], now[pid]) for pid in squad},
        chips_available=chips_available(chip_defs, chips_used, next_gw),
        chips_used=chips_used,
        last_gw=raw["picks"]["entry_history"]["event"],
    )
