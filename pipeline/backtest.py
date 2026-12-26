"""Backtest del capitán, por GW y acumulado, para el modelo actual y el modelo "xp" (sin página pública).

Lee data/captain_log/gw{N}.json (ranking congelado antes del deadline) y data/results/gw{N}.parquet
(puntos reales). Para el #1 de cada modelo:

- puntos  = puntos reales del #1 en esa GW (si no jugó, 0: no se mira el resultado para elegir).
- 5+      = el #1 hizo 5 puntos o más.
- top 10% = el #1 está en el 10% de candidatos con más puntos esa GW (empates a favor):
            cuántos candidatos hicieron MÁS puntos que él < ceil(10% de los candidatos).

    uv run python -m pipeline.backtest                 # todas las GW con log y resultados
    uv run python -m pipeline.backtest --from 10 --to 16 --json salida.json
"""

from __future__ import annotations

import argparse
import json
import math
from pathlib import Path

import polars as pl

from pipeline.captain_log import load_results

ROOT = Path(__file__).parents[1]
LOG_DIR = ROOT / "data" / "captain_log"
RESULTS_DIR = ROOT / "data" / "results"
MODELS = ("actual", "xp")
HIT_POINTS = 5
TOP_SHARE = 0.10


def model_orders(log: dict) -> dict[str, list[int]]:
    """Orden de candidatos de cada modelo presente en el log (el actual siempre; xp si existe)."""
    out = {"actual": [row[0] for row in log["candidates"]]}
    if "xp" in log:
        out["xp"] = [row[0] for row in log["xp"]["candidates"]]
    return out


def is_top_share(p1: int, candidate_points: list[int], share: float = TOP_SHARE) -> bool:
    k = max(1, math.ceil(share * len(candidate_points)))
    return sum(p > p1 for p in candidate_points) < k


def evaluate_gw(orders: dict[str, list[int]], points: dict[int, int], minutes: dict[int, int]) -> dict[str, dict]:
    """Métricas del #1 de cada modelo en una GW. Candidatos sin fila en results = 0 puntos (no jugaron)."""
    out = {}
    for model, order in orders.items():
        if not order:
            continue
        first = order[0]
        cand_pts = [points.get(i, 0) for i in order]
        p1 = points.get(first, 0)
        out[model] = {
            "id": first,
            "pts": p1,
            "min": minutes.get(first, 0),
            "hit5": p1 >= HIT_POINTS,
            "top10": is_top_share(p1, cand_pts),
            "best": max(cand_pts),
            "n": len(order),
        }
    return out


def summarize(per_gw: dict[int, dict[str, dict]]) -> dict[str, dict]:
    """Acumulado por modelo, solo sobre las GW en las que ese modelo existe."""
    out = {}
    for model in MODELS:
        rows = [gw[model] for gw in per_gw.values() if model in gw]
        if not rows:
            continue
        n = len(rows)
        out[model] = {
            "gws": n,
            "pts": sum(r["pts"] for r in rows),
            "hit5": sum(r["hit5"] for r in rows),
            "top10": sum(r["top10"] for r in rows),
            "hit5_rate": sum(r["hit5"] for r in rows) / n,
            "top10_rate": sum(r["top10"] for r in rows) / n,
            "no_play": sum(r["min"] == 0 for r in rows),
        }
    return out


def run(gw_from: int | None = None, gw_to: int | None = None, log_dir: Path = LOG_DIR, results_dir: Path = RESULTS_DIR):
    results = load_results(results_dir)
    per_gw: dict[int, dict[str, dict]] = {}
    skipped: dict[int, str] = {}
    for path in sorted(log_dir.glob("gw*.json"), key=lambda p: int(p.stem[2:])):
        log = json.loads(path.read_text())
        gw = log["gw"]
        if (gw_from and gw < gw_from) or (gw_to and gw > gw_to):
            continue
        if log.get("partial"):
            skipped[gw] = "log parcial (solo top 5)"
            continue
        res = results.filter(pl.col("gw") == gw)
        if res.is_empty():
            skipped[gw] = "sin resultados todavía"
            continue
        points = dict(res.select("id", "total_points").iter_rows())
        minutes = dict(res.select("id", "minutes").iter_rows())
        per_gw[gw] = evaluate_gw(model_orders(log), points, minutes)
    return per_gw, summarize(per_gw), skipped


def render(per_gw: dict[int, dict[str, dict]], summary: dict[str, dict], skipped: dict[int, str], names: dict[int, str] | None = None) -> str:
    names = names or {}
    nm = lambda i: names.get(i, f"#{i}")  # noqa: E731
    mark = lambda b: "✓" if b else "·"  # noqa: E731
    lines = ["| GW | Actual #1 | pts | 5+ | top10% | xp #1 | pts | 5+ | top10% | mejor |", "|---|---|---|---|---|---|---|---|---|---|"]
    for gw, row in per_gw.items():
        cells = [str(gw)]
        for model in MODELS:
            r = row.get(model)
            if r is None:
                cells += ["—", "", "", ""]
                continue
            who = nm(r["id"]) + (" (no jugó)" if r["min"] == 0 else "")
            cells += [who, str(r["pts"]), mark(r["hit5"]), mark(r["top10"])]
        cells.append(str(max(r["best"] for r in row.values())))
        lines.append("| " + " | ".join(cells) + " |")
    lines.append("")
    for model, s in summary.items():
        lines.append(
            f"{model:>6}: {s['gws']} GW · {s['pts']} pts del #1 · 5+ en {s['hit5']}/{s['gws']} ({s['hit5_rate']:.0%})"
            f" · top 10% en {s['top10']}/{s['gws']} ({s['top10_rate']:.0%}) · no jugó {s['no_play']}"
        )
    for gw, why in skipped.items():
        lines.append(f"GW{gw} fuera: {why}")
    return "\n".join(lines)


def player_names() -> dict[int, str]:
    """Nombres del players.json publicado (solo para mostrar)."""
    path = ROOT / "web" / "public" / "data" / "players.json"
    try:
        return {p["id"]: p["name"] for p in json.loads(path.read_text())}
    except (OSError, ValueError, KeyError):
        return {}


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--from", dest="gw_from", type=int)
    ap.add_argument("--to", dest="gw_to", type=int)
    ap.add_argument("--json", type=Path, help="guardar el detalle en JSON (fuera de web/, no se publica)")
    args = ap.parse_args(argv)
    per_gw, summary, skipped = run(args.gw_from, args.gw_to)
    print(render(per_gw, summary, skipped, player_names()))
    if args.json:
        args.json.write_text(json.dumps({"per_gw": per_gw, "summary": summary, "skipped": skipped}, indent=1))


if __name__ == "__main__":
    main()
