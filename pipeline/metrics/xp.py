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
