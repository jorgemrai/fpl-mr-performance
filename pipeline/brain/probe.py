"""Sondeo de la API pública de un equipo FPL: imprime SOLO la estructura (claves y tipos), nunca valores.

Sirve para verificar qué expone la API sin filtrar datos personales en los logs de un repo público.
Usa el líder de la clasificación general (liga 314) o PROBE_ENTRY_ID si se define.

    uv run python -m pipeline.brain.probe
"""

from __future__ import annotations

import os

import httpx

from pipeline.ingest import BASE_URL, HEADERS, TIMEOUT_S, get_json


def shape(obj, depth: int = 0, max_depth: int = 3) -> str:
    """Estructura sin valores: dict → {clave: tipo}, list → [tipo del primer elemento] (n)."""
    pad = "  " * depth
    if isinstance(obj, dict):
        if depth >= max_depth:
            return "{…}"
        inner = "\n".join(f"{pad}  {k}: {shape(v, depth + 1, max_depth)}" for k, v in obj.items())
        return "{\n" + inner + f"\n{pad}}}"
    if isinstance(obj, list):
        if not obj:
            return "[] (vacía)"
        return f"[{shape(obj[0], depth + 1, max_depth)}] (n={len(obj)})"
    return type(obj).__name__


def main() -> None:
    with httpx.Client(headers=HEADERS, timeout=TIMEOUT_S) as c:
        boot = get_json(c, f"{BASE_URL}/bootstrap-static/")
        current = next((e["id"] for e in boot["events"] if e.get("is_current")), None)
        entry = os.environ.get("PROBE_ENTRY_ID")
        if not entry:
            st = get_json(c, f"{BASE_URL}/leagues-classic/314/standings/")
            entry = st["standings"]["results"][0]["entry"]
        print("bootstrap.chips:", shape(boot.get("chips"), 0, 4))
        print("element (campos de precio):", sorted(k for k in boot["elements"][0] if "cost" in k or "price" in k))
        endpoints = {
            "entry": f"{BASE_URL}/entry/{entry}/",
            "history": f"{BASE_URL}/entry/{entry}/history/",
            "transfers": f"{BASE_URL}/entry/{entry}/transfers/",
            f"picks(gw actual={current})": f"{BASE_URL}/entry/{entry}/event/{current}/picks/",
            "my-team (requiere login)": f"{BASE_URL}/my-team/{entry}/",
        }
        for name, url in endpoints.items():
            try:
                print(f"\n=== {name} ===\n{shape(get_json(c, url, attempts=2))}")
            except httpx.HTTPStatusError as exc:
                print(f"\n=== {name} === HTTP {exc.response.status_code} (no accesible sin login)")


if __name__ == "__main__":
    main()
