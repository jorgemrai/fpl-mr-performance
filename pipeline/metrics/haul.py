"""p_haul: probabilidad de que un jugador de campo haga 10+ puntos en la próxima GW (cálculo exacto).

EXPERIMENTAL — no se publica en la web hasta revisar el backtest (pipeline/haul_backtest.py).
No cambia el modelo "xp-v1".

Por partido, reutilizando las piezas de pipeline/metrics/xp.py:
    goles        ~ Poisson(mult · xG90)
    asistencias  ~ Poisson(mult · xA90)
    portería a 0 ~ Bernoulli(exp(−goles en contra))
    puntos = 2 + goles·pts_gol + 3·asistencias + CS·pts_CS + bonus
    bonus (SUPUESTO a calibrar) = 0 sin goles, 2 con 1 gol, 3 con 2 o más.
Doble jornada: convolución de las distribuciones de ambos partidos. Blank: 0.
p_haul = P(puntos ≥ 10) · P(juega), con P(juega) = P(min) · chance de las métricas xp/xp5_m.
"""

from __future__ import annotations

import math

import polars as pl

from pipeline.metrics.xp import CS_PTS, GOAL_PTS, HORIZON_GWS, availability_expr, match_goal_expectations, pmin_recent

HAUL_POINTS = 10
MAX_EVENTS = 12  # goles/asistencias por partido; la cola de Poisson se acumula en el último valor


def bonus_for_goals(goals: int) -> int:
    """Supuesto a calibrar: 2 por 1 gol, 3 por 2 o más, 0 si no marca."""
    return 0 if goals == 0 else 2 if goals == 1 else 3


def poisson_pmf(lam: float, kmax: int = MAX_EVENTS) -> list[float]:
    """P(X = k) para k = 0..kmax; la última posición acumula P(X ≥ kmax) para que sume 1."""
    lam = max(lam, 0.0)
    pmf = [math.exp(-lam) * lam**k / math.factorial(k) for k in range(kmax)]
    pmf.append(max(0.0, 1.0 - sum(pmf)))
    return pmf


def match_points_pmf(lam_goals: float, lam_assists: float, p_cs: float, goal_pts: int, cs_pts: int) -> dict[int, float]:
    """Distribución exacta de puntos de UN partido (jugando), como {puntos: probabilidad}."""
    goals, assists = poisson_pmf(lam_goals), poisson_pmf(lam_assists)
    out: dict[int, float] = {}
    for g, pg in enumerate(goals):
        if pg == 0:
            continue
        for a, pa in enumerate(assists):
            if pa == 0:
                continue
            base = 2 + g * goal_pts + 3 * a + bonus_for_goals(g)
            for cs, pc in ((1, p_cs), (0, 1.0 - p_cs)):
                if pc > 0:
                    pts = base + cs * cs_pts
                    out[pts] = out.get(pts, 0.0) + pg * pa * pc
    return out


def convolve(a: dict[int, float], b: dict[int, float]) -> dict[int, float]:
    out: dict[int, float] = {}
    for x, px in a.items():
        for y, py in b.items():
            out[x + y] = out.get(x + y, 0.0) + px * py
    return out


def prob_at_least(pmf: dict[int, float], points: int = HAUL_POINTS) -> float:
    return sum(p for pts, p in pmf.items() if pts >= points)


def haul_probability(matches: list[tuple[float, float, float]], goal_pts: int, cs_pts: int, p_play: float) -> float:
    """matches = [(λ goles, λ asistencias, P(CS)), …] uno por partido de la GW. Blank (lista vacía) → 0."""
    if not matches or p_play <= 0:
        return 0.0
    pmf = {0: 1.0}
    for lg, la, pcs in matches:
        pmf = convolve(pmf, match_points_pmf(lg, la, pcs, goal_pts, cs_pts))
    return prob_at_least(pmf) * p_play


def p_haul_table(
    players: pl.DataFrame, fixtures: pl.DataFrame, results: pl.DataFrame, next_gw: int | None
) -> pl.DataFrame:
    """→ [id, p_haul] para la próxima GW. Porteros y jugadores sin datos (sin minutos o sin P(min)): null.

    `players` necesita: id, team, position, status, chance_of_playing_next_round, minutes,
    expected_goals, expected_assists.
    """
    if next_gw is None:
        return players.select("id", p_haul=pl.lit(None, pl.Float64))
    matches = match_goal_expectations(fixtures, [next_gw])
    by_team: dict[int, list[tuple[float, float]]] = {}
    for r in matches.iter_rows(named=True):
        by_team.setdefault(r["team"], []).append((r["mult"], r["lam_against"]))
    pmin, _ = pmin_recent(results.filter(pl.col("gw") < next_gw), next_gw)
    df = (
        players.with_columns(pl.col("expected_goals", "expected_assists").cast(pl.Float64, strict=False))
        .join(pmin, on="id", how="left")
        .with_columns(_avail=availability_expr())
    )
    out = []
    for r in df.iter_rows(named=True):
        pos = r["position"]
        if pos not in GOAL_PTS:  # portero
            out.append((r["id"], None))
            continue
        if r["_avail"] == 0:
            out.append((r["id"], 0.0))  # lesionado / sancionado / no disponible
            continue
        if not r["minutes"] or r["pmin"] is None:
            out.append((r["id"], None))  # sin datos para estimar
            continue
        n90 = r["minutes"] / 90
        xg90, xa90 = (r["expected_goals"] or 0.0) / n90, (r["expected_assists"] or 0.0) / n90
        per_match = [(mult * xg90, mult * xa90, math.exp(-lam_ag)) for mult, lam_ag in by_team.get(r["team"], [])]
        p = haul_probability(per_match, GOAL_PTS[pos], CS_PTS[pos], r["pmin"] * r["_avail"])
        out.append((r["id"], p))
    return pl.DataFrame(out, schema={"id": pl.Int64, "p_haul": pl.Float64}, orient="row")


__all__ = [
    "HAUL_POINTS",
    "HORIZON_GWS",
    "bonus_for_goals",
    "convolve",
    "haul_probability",
    "match_points_pmf",
    "p_haul_table",
    "poisson_pmf",
    "prob_at_least",
]
