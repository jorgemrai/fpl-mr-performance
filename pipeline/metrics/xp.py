"""Modelo de capitán "xp" (puntos esperados), en sombra: no cambia la web ni el modelo actual.

Traducción a Polars de `vars.py` (análisis del usuario), sin ajustar nada a resultados:

    xP = P(min) * (2 + mult * (pts_gol * xG90 + 3 * xA90) + pts_CS * exp(-goles_en_contra) + BPS90 / 30)

- P(min)          = minutos de las 3 GW anteriores a la objetivo / 270, máximo 1 (GW sin datos → 0 min).
- Tasas por equipo = media de goles a favor (gf) y en contra (ga) en sus partidos TERMINADOS; avg = media de gf.
- goles esperados = Σ por partido de la GW objetivo: gf_equipo * ga_rival / avg * (1.1 local | 0.9 visitante).
- mult            = goles esperados / max(gf_equipo, 0.3).
- goles_en_contra = Σ por partido: ga_equipo * gf_rival / avg * (0.9 local | 1.1 visitante).
- pts_gol: DEF 6, MID 5, FWD 4 · pts_CS: DEF 4, MID 1, FWD 0 · xG90/xA90/BPS90 de la temporada.
Doble jornada: los goles esperados y en contra se suman por partido (como en vars.py).
"""

from __future__ import annotations

import polars as pl

MODEL = "xp-v1"
HOME_BOOST, AWAY_FACTOR = 1.1, 0.9
MULT_FLOOR = 0.3
PMIN_GWS = 3
GOAL_PTS = {"DEF": 6, "MID": 5, "FWD": 4}
CS_PTS = {"DEF": 4, "MID": 1, "FWD": 0}


def team_goal_rates(fixtures: pl.DataFrame) -> tuple[pl.DataFrame, float | None]:
    """[team, gf, ga]: media de goles a favor y en contra en partidos terminados, y la media global de gf."""
    fin = fixtures.filter(pl.col("finished"))
    sides = pl.concat(
        [
            fin.select(team="team_h", gf="team_h_score", ga="team_a_score"),
            fin.select(team="team_a", gf="team_a_score", ga="team_h_score"),
        ]
    ).with_columns(pl.col("gf", "ga").cast(pl.Float64))
    avg = sides["gf"].mean() if sides.height else None
    return sides.group_by("team").agg(pl.col("gf").mean(), pl.col("ga").mean()), avg


def team_goal_expectations(fixtures: pl.DataFrame, target_gw: int) -> pl.DataFrame:
    """[team, lam_for, lam_against, mult] de cada equipo con partido en la GW objetivo."""
    rates, avg = team_goal_rates(fixtures)
    if not avg:
        return pl.DataFrame(schema={"team": pl.Int64, "lam_for": pl.Float64, "lam_against": pl.Float64, "mult": pl.Float64})
    gw = fixtures.filter(pl.col("event") == target_gw)
    matches = pl.concat(
        [
            gw.select(team="team_h", opp="team_a", home=pl.lit(True)),
            gw.select(team="team_a", opp="team_h", home=pl.lit(False)),
        ]
    )
    own = rates.rename({"gf": "gf_t", "ga": "ga_t"})
    opp = rates.rename({"team": "opp", "gf": "gf_o", "ga": "ga_o"})
    for_factor = pl.when(pl.col("home")).then(HOME_BOOST).otherwise(AWAY_FACTOR)
    against_factor = pl.when(pl.col("home")).then(AWAY_FACTOR).otherwise(HOME_BOOST)
    return (
        matches.join(own, on="team", how="inner")
        .join(opp, on="opp", how="inner")
        .group_by("team")
        .agg(
            lam_for=(pl.col("gf_t") * pl.col("ga_o") / avg * for_factor).sum(),
            lam_against=(pl.col("ga_t") * pl.col("gf_o") / avg * against_factor).sum(),
            gf_t=pl.col("gf_t").first(),
        )
        .with_columns(mult=pl.col("lam_for") / pl.max_horizontal(pl.col("gf_t"), pl.lit(MULT_FLOOR)))
        .drop("gf_t")
    )


def pmin_gws(target_gw: int, n: int = PMIN_GWS) -> list[int]:
    return list(range(max(1, target_gw - n), target_gw))


def minutes_last_gws(results: pl.DataFrame, target_gw: int, n: int = PMIN_GWS) -> pl.DataFrame:
    """[id, min_last]: minutos sumados en las n GW anteriores a la objetivo (results = [gw, id, minutes, …])."""
    return (
        results.filter(pl.col("gw").is_in(pmin_gws(target_gw, n)))
        .group_by("id")
        .agg(min_last=pl.col("minutes").fill_null(0).sum())
    )


def xp_expr() -> pl.Expr:
    """xP con columnas: position, minutes, expected_goals, expected_assists, bps, min_last, mult, lam_against."""
    n90 = pl.when(pl.col("minutes") > 0).then(pl.col("minutes") / 90)
    xg90 = pl.col("expected_goals") / n90
    xa90 = pl.col("expected_assists") / n90
    bps90 = pl.col("bps") / n90
    goal = pl.col("position").replace_strict(GOAL_PTS, default=None, return_dtype=pl.Float64)
    cs = (-pl.col("lam_against")).exp() * pl.col("position").replace_strict(CS_PTS, default=0, return_dtype=pl.Float64)
    pmin = (pl.col("min_last").fill_null(0) / (90 * PMIN_GWS)).clip(0, 1)
    return pmin * (2 + pl.col("mult") * (goal * xg90 + 3 * xa90) + cs + bps90 / 30)


def score_xp(players: pl.DataFrame, fixtures: pl.DataFrame, results: pl.DataFrame, target_gw: int) -> pl.DataFrame:
    """Calcula xP para `players` (ids de la tabla/snapshot) → ordenado por xP desc, desempate ownership desc, id.

    `players` necesita: id, team, position, minutes, expected_goals, expected_assists, bps y `own`
    (o selected_by_percent).
    """
    df = players
    if "own" not in df.columns:
        df = df.with_columns(own=pl.col("selected_by_percent").cast(pl.Float64, strict=False))
    df = df.with_columns(pl.col("expected_goals", "expected_assists").cast(pl.Float64, strict=False))
    return (
        df.join(team_goal_expectations(fixtures, target_gw), on="team", how="left")
        .join(minutes_last_gws(results, target_gw), on="id", how="left")
        .with_columns(pmin=(pl.col("min_last").fill_null(0) / (90 * PMIN_GWS)).clip(0, 1), xp=xp_expr())
        .sort(["xp", "own", "id"], descending=[True, True, False], nulls_last=True)
    )


def xp_log_section(scored: pl.DataFrame, target_fixtures: dict[int, list[int]], gws_with_results: list[int]) -> dict:
    """Bloque "xp" de data/captain_log/gw{N}.json: ranking completo + C/V (el vice no comparte partido)."""
    order = scored["id"].to_list()
    cap = order[0] if order else None
    cap_fx = set(target_fixtures.get(cap, [])) if cap is not None else set()
    vice = next((i for i in order[1:] if not cap_fx & set(target_fixtures.get(i, []))), None)
    rnd = lambda v, nd=3: None if v is None else round(float(v), nd)  # noqa: E731
    return {
        "model": MODEL,
        "captain": cap,
        "vice": vice,
        "top": order[:5],
        "pminGws": gws_with_results,
        "cols": ["id", "xp", "pmin", "mult", "lam_against"],
        "candidates": [
            [r["id"], rnd(r["xp"]), rnd(r["pmin"]), rnd(r["mult"]), rnd(r["lam_against"])]
            for r in scored.iter_rows(named=True)
        ],
    }


def xp_block(ids: list[int], target_gw: int, players: pl.DataFrame, fixtures: pl.DataFrame, results: pl.DataFrame) -> dict:
    """Bloque "xp" del captain_log para los MISMOS candidatos que el modelo actual (mismo filtro de titularidad).

    De `results` solo usa GW anteriores a la objetivo.
    """
    from pipeline.captain import team_fixtures  # import local: captain no depende de este módulo

    past = results.filter(pl.col("gw") < target_gw)
    scored = score_xp(players.filter(pl.col("id").is_in(ids)), fixtures, past, target_gw)
    by_team = dict(team_fixtures(fixtures, target_gw, 1).group_by("team").agg(pl.col("fixture")).iter_rows())
    target = {r["id"]: by_team.get(r["team"], []) for r in scored.select("id", "team").iter_rows(named=True)}
    have = sorted(set(past["gw"].to_list()) & set(pmin_gws(target_gw)))
    return xp_log_section(scored, target, have)


# ---------------------------------------------------------------------------------------------
# Métricas de tabla (experimentales): xP de la próxima GW, xP por £m en 5 GW y "ventaja".
# Reutilizan las tasas de goles y la fórmula de arriba; NO cambian el modelo "xp-v1" del captain_log.
# Diferencias con xp-v1 (a propósito):
#   - P(min) = minutos en las últimas 3 GW CON resultados / (90 · nº de esas GW), tope 1 (una GW sin
#     resultados no cuenta como 0 minutos; sin ninguna GW con resultados → null).
#   - × chance_of_playing_next_round/100 (null = 1); status distinto de "a"/"d" → 0. Porteros → null.
#   - Doble jornada: se suma partido a partido (2 pts de aparición y portería a cero por partido).
# ---------------------------------------------------------------------------------------------

HORIZON_GWS = 5
AVAILABLE_STATUSES = ("a", "d")


def match_goal_expectations(fixtures: pl.DataFrame, gws: list[int]) -> pl.DataFrame:
    """Una fila por (equipo, partido) en `gws`: [team, gw, lam_for, lam_against, mult] del partido."""
    rates, avg = team_goal_rates(fixtures)
    schema = {"team": pl.Int64, "gw": pl.Int64, "lam_for": pl.Float64, "lam_against": pl.Float64, "mult": pl.Float64}
    if not avg:
        return pl.DataFrame(schema=schema)
    up = fixtures.filter(pl.col("event").is_in(gws))
    matches = pl.concat(
        [
            up.select(team="team_h", opp="team_a", gw="event", home=pl.lit(True)),
            up.select(team="team_a", opp="team_h", gw="event", home=pl.lit(False)),
        ]
    )
    own = rates.rename({"gf": "gf_t", "ga": "ga_t"})
    opp = rates.rename({"team": "opp", "gf": "gf_o", "ga": "ga_o"})
    for_factor = pl.when(pl.col("home")).then(HOME_BOOST).otherwise(AWAY_FACTOR)
    against_factor = pl.when(pl.col("home")).then(AWAY_FACTOR).otherwise(HOME_BOOST)
    return (
        matches.join(own, on="team", how="inner")
        .join(opp, on="opp", how="inner")
        .with_columns(
            lam_for=pl.col("gf_t") * pl.col("ga_o") / avg * for_factor,
            lam_against=pl.col("ga_t") * pl.col("gf_o") / avg * against_factor,
        )
        .with_columns(mult=pl.col("lam_for") / pl.max_horizontal(pl.col("gf_t"), pl.lit(MULT_FLOOR)))
        .select(pl.col("team").cast(pl.Int64), pl.col("gw").cast(pl.Int64), "lam_for", "lam_against", "mult")
    )


def recent_result_gws(results: pl.DataFrame, target_gw: int, n: int = PMIN_GWS) -> list[int]:
    """Las últimas n GW anteriores a la objetivo que TIENEN resultados."""
    return sorted(g for g in set(results["gw"].to_list()) if g < target_gw)[-n:]


def pmin_recent(results: pl.DataFrame, target_gw: int, n: int = PMIN_GWS) -> tuple[pl.DataFrame, list[int]]:
    """[id, pmin]: minutos en las últimas n GW con resultados / (90 · nº de esas GW), tope 1.

    Un jugador sin fila en una de esas GW cuenta 0 minutos en ella. Sin GW con resultados → vacío (null).
    """
    gws = recent_result_gws(results, target_gw, n)
    if not gws:
        return pl.DataFrame(schema={"id": pl.Int64, "pmin": pl.Float64}), gws
    out = (
        results.filter(pl.col("gw").is_in(gws))
        .group_by("id")
        .agg(pmin=(pl.col("minutes").fill_null(0).sum() / (90 * len(gws))).clip(0, 1))
        .with_columns(pl.col("id").cast(pl.Int64))
    )
    return out, gws


def availability_expr() -> pl.Expr:
    """chance_of_playing_next_round/100 (null = 1) si status es "a" o "d"; si no, 0."""
    chance = pl.col("chance_of_playing_next_round").cast(pl.Float64).fill_null(100) / 100
    return pl.when(pl.col("status").is_in(AVAILABLE_STATUSES)).then(chance).otherwise(0.0)


def _window_sums(matches: pl.DataFrame, gws: list[int], prefix: str) -> pl.DataFrame:
    """Por equipo: nº de partidos, Σ mult y Σ exp(-goles en contra) en `gws` (las piezas que varían por partido)."""
    return (
        matches.filter(pl.col("gw").is_in(gws))
        .group_by("team")
        .agg(
            pl.len().cast(pl.Float64).alias(f"{prefix}_n"),
            pl.col("mult").sum().alias(f"{prefix}_mult"),
            (-pl.col("lam_against")).exp().sum().alias(f"{prefix}_cs"),
        )
    )


def _xp_sum_expr(prefix: str) -> pl.Expr:
    """Σ por partido de pmin·avail·(2 + mult·(gol·xG90 + 3·xA90) + CS·exp(-gc) + BPS90/30)."""
    n90 = pl.when(pl.col("minutes") > 0).then(pl.col("minutes") / 90)
    attack = pl.col("_goal") * pl.col("expected_goals") / n90 + 3 * pl.col("expected_assists") / n90
    bps = pl.col("bps") / n90 / 30
    n, mult, cs = (pl.col(f"{prefix}_{k}").fill_null(0) for k in ("n", "mult", "cs"))  # blank → 0 partidos
    total = pl.col("pmin") * pl.col("_avail") * (n * (2 + bps) + mult * attack + pl.col("_cs_pts") * cs)
    return (
        pl.when(pl.col("position") == "GKP")
        .then(None)
        .when(pl.col("_avail") == 0)
        .then(0.0)  # lesionado / sancionado / no disponible
        .otherwise(total)
    )


def xp_table_metrics(
    players: pl.DataFrame,
    fixtures: pl.DataFrame,
    results: pl.DataFrame,
    next_gw: int | None,
    horizon: int = HORIZON_GWS,
) -> tuple[pl.DataFrame, dict]:
    """→ ([id, xp, xp5_m, edge], info). `players` necesita: id, team, position, status,
    chance_of_playing_next_round, minutes, expected_goals, expected_assists, bps, price y own.

    xp    = xP de la próxima GW (0 si su equipo no juega).
    xp5_m = Σ xP de las próximas `horizon` GW / precio en £m (P(min) y chance fijos en las 5 GW).
    edge  = xp × (1 − ownership/100).
    """
    empty = players.select("id", xp=pl.lit(None, pl.Float64), xp5_m=pl.lit(None, pl.Float64), edge=pl.lit(None, pl.Float64))
    if next_gw is None:
        return empty, {"gws": [], "pminGws": []}
    gws = list(range(next_gw, next_gw + horizon))
    matches = match_goal_expectations(fixtures, gws)
    pmin, pmin_gws_used = pmin_recent(results.filter(pl.col("gw") < next_gw), next_gw)
    df = (
        players.with_columns(pl.col("expected_goals", "expected_assists").cast(pl.Float64, strict=False))
        .join(pmin, on="id", how="left")
        .join(_window_sums(matches, [next_gw], "w1"), on="team", how="left")
        .join(_window_sums(matches, gws, "w5"), on="team", how="left")
        .with_columns(
            _goal=pl.col("position").replace_strict(GOAL_PTS, default=None, return_dtype=pl.Float64),
            _cs_pts=pl.col("position").replace_strict(CS_PTS, default=0, return_dtype=pl.Float64),
            _avail=availability_expr(),
        )
        .with_columns(xp=_xp_sum_expr("w1"), _xp5=_xp_sum_expr("w5"))
        .with_columns(
            xp5_m=pl.when(pl.col("price") > 0).then(pl.col("_xp5") / pl.col("price")),
            edge=pl.col("xp") * (1 - pl.col("own").cast(pl.Float64) / 100),
        )
    )
    return df.select("id", "xp", "xp5_m", "edge"), {"gws": gws, "pminGws": pmin_gws_used}
