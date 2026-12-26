"""Registro de las métricas experimentales de tabla (xp, xp5_m, edge) congeladas en el deadline.

`data/metric_log/gw{N}.parquet` se sobrescribe en cada export mientras el deadline de la GW N (la
próxima) no haya pasado; después queda fijo = lo último publicado antes del deadline. Sirve para
backtesting bajo demanda; no se despliega en Pages.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import polars as pl

from pipeline.captain_log import is_before_deadline

COLUMNS = ["id", "position", "team", "status", "price", "own", "xp", "xp5_m", "edge"]


def build_metric_log(
    table: pl.DataFrame,
    gw: int,
    deadline: str | None,
    data_fetched_at: str | None,
    info: dict,
    reconstructed: bool = False,
) -> pl.DataFrame:
    """Una fila por jugador con las métricas y el contexto para evaluarlas (precio, ownership, GW usadas)."""
    return table.select(
        [c for c in COLUMNS if c in table.columns]
    ).with_columns(
        pl.col("own").cast(pl.Float64, strict=False),
        gw=pl.lit(gw, pl.Int32),
        deadline=pl.lit(deadline),
        data_fetched_at=pl.lit(data_fetched_at),
        horizon_gws=pl.lit(",".join(map(str, info.get("gws", [])))),
        pmin_gws=pl.lit(",".join(map(str, info.get("pminGws", [])))),
        reconstructed=pl.lit(reconstructed),
    )


def write_metric_log(
    table: pl.DataFrame,
    gw: int | None,
    deadline: str | None,
    data_fetched_at: str | None,
    info: dict,
    log_dir: Path,
    now: datetime | None = None,
) -> Path | None:
    """Escribe gw{N}.parquet si aún no pasó el deadline de la GW N; si pasó, no toca nada."""
    now = now or datetime.now(UTC)
    if gw is None or not is_before_deadline(deadline, now):
        return None
    log_dir.mkdir(parents=True, exist_ok=True)
    path = log_dir / f"gw{gw}.parquet"
    build_metric_log(table, gw, deadline, data_fetched_at, info).write_parquet(path)
    return path
