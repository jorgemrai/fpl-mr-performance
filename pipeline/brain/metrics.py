"""Piezas extra para el brain sobre pipeline/metrics/xp.py: P(min) por jugador y xP simplificado de porteros."""

from __future__ import annotations

import polars as pl

from pipeline.metrics.xp import availability_expr, match_goal_expectations, pmin_recent

GK_CS_POINTS = 4


def pmin_and_gk_xp(table: pl.DataFrame, fixtures: pl.DataFrame, results: pl.DataFrame, next_gw: int) -> pl.DataFrame:
    """[id, pmin, gk_xp]. gk_xp (solo porteros) = P(min)·chance·Σ partidos (2 + 4·exp(−goles en contra)).

    Sin paradas ni bonus: sirve para elegir portero titular, no como predicción fina.
    """
    pmin, _ = pmin_recent(results.filter(pl.col("gw") < next_gw), next_gw)
    cs = (
        match_goal_expectations(fixtures, [next_gw])
        .group_by("team")
        .agg(n=pl.len(), cs=(-pl.col("lam_against")).exp().sum())
    )
    return (
        table.select("id", "team", "position", "status", "chance_of_playing_next_round")
        .join(pmin, on="id", how="left")
        .join(cs, on="team", how="left")
        .with_columns(_avail=availability_expr())
        .with_columns(
            gk_xp=pl.when(pl.col("position") == "GKP").then(
                pl.col("pmin").fill_null(0) * pl.col("_avail") * (2 * pl.col("n").fill_null(0) + GK_CS_POINTS * pl.col("cs").fill_null(0))
            )
        )
        .select("id", "pmin", "gk_xp")
    )
