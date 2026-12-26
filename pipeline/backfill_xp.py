"""Reconstruye el bloque "xp" de data/captain_log/gw{N}.json para GW que ya pasaron (una vez, a mano).

Para cada GW usa la MISMA foto de datos que el modelo actual tenía antes del deadline: el snapshot del
commit que escribió por última vez su captain_log (antes del deadline). De data/results solo usa GW
anteriores a la objetivo. Así no entra información posterior al deadline.

    uv run python -m pipeline.backfill_xp            # GW con log sin "xp" (salta logs parciales)
    uv run python -m pipeline.backfill_xp --gw 8 9   # solo esas

Necesita el historial completo de git (`git fetch --unshallow`). Marca el bloque con "reconstructed".
"""

from __future__ import annotations

import argparse
import io
import json
import re
import subprocess
from datetime import UTC, datetime
from pathlib import Path

import polars as pl

from pipeline.captain_log import is_before_deadline

from pipeline.metrics.xp import xp_block

ROOT = Path(__file__).parents[1]
LOG_DIR = ROOT / "data" / "captain_log"
RESULTS_DIR = ROOT / "data" / "results"


def git(*args: str) -> bytes:
    return subprocess.run(["git", "-C", str(ROOT), *args], capture_output=True, check=True).stdout


def log_commit(gw: int, deadline: str) -> str:
    """Último commit que modificó data/captain_log/gw{gw}.json ANTES del deadline (= estado congelado).

    Commits posteriores (p. ej. el que añadió el bloque xp reconstruido) no cuentan.
    """
    return git("log", "-1", f"--before={deadline}", "--format=%H", "--", f"data/captain_log/gw{gw}.json").decode().strip()


def snapshot_at(commit: str) -> tuple[pl.DataFrame, pl.DataFrame]:
    names = git("ls-tree", "--name-only", commit, "data/snapshots/").decode().split()
    gws = [int(m.group(1)) for n in names if (m := re.fullmatch(r"data/snapshots/gw(\d+)\.parquet", n))]
    gw = max(gws)
    read = lambda name: pl.read_parquet(io.BytesIO(git("show", f"{commit}:data/snapshots/{name}")))  # noqa: E731
    return read(f"gw{gw}.parquet"), read(f"gw{gw}.fixtures.parquet")


def load_results(results_dir: Path = RESULTS_DIR) -> pl.DataFrame:
    from pipeline.captain_log import load_results as _load

    return _load(results_dir)


def xp_for_log(log: dict, players: pl.DataFrame, fixtures: pl.DataFrame, results: pl.DataFrame) -> dict:
    return xp_block([row[0] for row in log["candidates"]], log["gw"], players, fixtures, results)


def backfill(gws: list[int] | None = None, write: bool = True) -> dict[int, dict]:
    results = load_results()
    out = {}
    for path in sorted(LOG_DIR.glob("gw*.json"), key=lambda p: int(p.stem[2:])):
        log = json.loads(path.read_text())
        gw = log["gw"]
        if (gws and gw not in gws) or log.get("partial") or ("xp" in log and not gws):
            continue
        if is_before_deadline(log.get("deadline"), datetime.now(UTC)):
            continue  # todavía abierta: el export diario escribe su xp en vivo
        commit = log_commit(gw, log["deadline"])
        players, fixtures = snapshot_at(commit)
        fetched = datetime.fromisoformat(players["fetched_at"][0])
        deadline = datetime.fromisoformat(log["deadline"].replace("Z", "+00:00"))
        if fetched >= deadline:
            raise SystemExit(f"GW{gw}: la foto del commit {commit[:7]} es posterior al deadline")
        block = xp_for_log(log, players, fixtures, results)
        block |= {"reconstructed": True, "source": f"snapshot del commit {commit[:7]} ({players['fetched_at'][0][:16]})"}
        out[gw] = block
        if write:
            log["xp"] = block
            path.write_text(json.dumps(log, ensure_ascii=False, separators=(",", ":")))
        print(f"GW{gw}: xp C={block['captain']} V={block['vice']} ({len(block['candidates'])} candidatos)")
    return out


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--gw", type=int, nargs="*", help="GW concretas (por defecto, las que no tienen xp)")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--metrics", action="store_true", help="reconstruir data/metric_log (xp, xp5_m, edge)")
    args = ap.parse_args(argv)
    if args.metrics:
        backfill_metric_logs(args.gw, write=not args.dry_run)
    else:
        backfill(args.gw, write=not args.dry_run)



def backfill_metric_logs(gws: list[int] | None = None, write: bool = True) -> dict[int, pl.DataFrame]:
    """Reconstruye data/metric_log/gw{N}.parquet de GW cerradas con la foto previa a su deadline.

    Usa los mismos captain_log para saber qué GW y qué deadline; solo resultados de GW anteriores.
    """
    from pipeline.metric_log import build_metric_log
    from pipeline.metrics.xp import xp_table_metrics

    results = load_results()
    metric_dir = ROOT / "data" / "metric_log"
    out = {}
    for path in sorted(LOG_DIR.glob("gw*.json"), key=lambda p: int(p.stem[2:])):
        log = json.loads(path.read_text())
        gw = log["gw"]
        target = metric_dir / f"gw{gw}.parquet"
        if (gws and gw not in gws) or log.get("partial") or (target.exists() and not gws):
            continue
        if is_before_deadline(log.get("deadline"), datetime.now(UTC)):
            continue  # todavía abierta: el export diario la escribe en vivo
        snap, fixtures = snapshot_at(log_commit(gw, log["deadline"]))
        fetched = snap["fetched_at"][0]
        if datetime.fromisoformat(fetched) >= datetime.fromisoformat(log["deadline"].replace("Z", "+00:00")):
            raise SystemExit(f"GW{gw}: la foto es posterior al deadline")
        table = snap.with_columns(price=pl.col("now_cost") / 10, own=pl.col("selected_by_percent").cast(pl.Float64, strict=False))
        cols, info = xp_table_metrics(table, fixtures, results.filter(pl.col("gw") < gw), gw)
        df = build_metric_log(table.join(cols, on="id", how="left"), gw, log["deadline"], fetched, info, reconstructed=True)
        out[gw] = df
        if write:
            metric_dir.mkdir(parents=True, exist_ok=True)
            df.write_parquet(target)
        print(f"GW{gw}: metric_log {df.height} jugadores (P(min) con GW {info['pminGws']})")
    return out


if __name__ == "__main__":
    main()
