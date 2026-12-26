"""Backtest de p_haul (10+ puntos) — reporte para revisión, NO se publica en la web.

Para cada GW cerrada desde la 8: la foto de datos del commit que congeló su captain_log (antes del
deadline) y solo resultados de GW anteriores. Se evalúa sobre todos los jugadores de campo con p_haul.

- Brier score de p_haul vs una tasa base constante:
    · tasa base previa = % de 10+ entre jugadores de campo en las GW anteriores (sin mirar el futuro);
    · tasa base de la muestra = % de 10+ en las GW evaluadas (referencia optimista).
- Calibración: predicho medio vs frecuencia real por tramos de p_haul.
- Top 10 por p_haul vs top 10 por xP (misma GW): cuántos hicieron 10+.

    uv run python -m pipeline.haul_backtest            # GW8 → última con resultados
    uv run python -m pipeline.haul_backtest --md reporte.md
Necesita el historial completo de git (como backfill_xp).
"""

from __future__ import annotations

import argparse
import json
from datetime import datetime
from pathlib import Path

import polars as pl

from pipeline.backfill_xp import LOG_DIR, load_results, log_commit, snapshot_at
from pipeline.metrics.haul import HAUL_POINTS, p_haul_table
from pipeline.metrics.xp import xp_table_metrics

FIRST_GW = 8
TOP_N = 10
BINS = [0.0, 0.01, 0.02, 0.05, 0.10, 0.20, 1.0000001]


def table_from_snapshot(snap: pl.DataFrame) -> pl.DataFrame:
    """Columnas que necesitan p_haul y xp a partir de un snapshot crudo."""
    return snap.with_columns(
        price=pl.col("now_cost") / 10,
        own=pl.col("selected_by_percent").cast(pl.Float64, strict=False),
    )


def predictions_for_gw(gw: int, deadline: str, results: pl.DataFrame) -> pl.DataFrame:
    """[gw, id, team, p_haul, xp, pts, haul] con datos anteriores al deadline de `gw`."""
    snap, fixtures = snapshot_at(log_commit(gw, deadline))
    fetched = datetime.fromisoformat(snap["fetched_at"][0])
    if fetched >= datetime.fromisoformat(deadline.replace("Z", "+00:00")):
        raise SystemExit(f"GW{gw}: la foto ({fetched}) es posterior al deadline")
    table = table_from_snapshot(snap)
    past = results.filter(pl.col("gw") < gw)
    ph = p_haul_table(table, fixtures, past, gw)
    xp_cols, _ = xp_table_metrics(table, fixtures, past, gw)
    real = results.filter(pl.col("gw") == gw).select("id", pts=pl.col("total_points"))
    return (
        table.filter(pl.col("position") != "GKP")
        .select("id", "web_name", "team", "position")
        .join(ph, on="id", how="left")
        .join(xp_cols.select("id", "xp"), on="id", how="left")
        .join(real, on="id", how="left")
        .with_columns(gw=pl.lit(gw), pts=pl.col("pts").fill_null(0))
        .with_columns(haul=(pl.col("pts") >= HAUL_POINTS).cast(pl.Int8))
        .filter(pl.col("p_haul").is_not_null())
    )


def prior_base_rate(results: pl.DataFrame, positions: dict[int, str], gw: int) -> float:
    """% de 10+ entre jugadores de campo en las GW anteriores a `gw` (solo datos previos)."""
    past = results.filter(pl.col("gw") < gw).filter(pl.col("id").replace_strict(positions, default="GKP") != "GKP")
    return float((past["total_points"] >= HAUL_POINTS).mean()) if past.height else 0.0


def brier(p: pl.Series, y: pl.Series) -> float:
    return float(((p - y.cast(pl.Float64)) ** 2).mean())


def calibration(df: pl.DataFrame) -> pl.DataFrame:
    """Tramos [a, b) de p_haul: n, predicho medio, frecuencia real de 10+ y nº de hauls."""
    expr = pl.lit(None, pl.Int32)
    for i in reversed(range(len(BINS) - 1)):
        expr = pl.when((pl.col("p_haul") >= BINS[i]) & (pl.col("p_haul") < BINS[i + 1])).then(pl.lit(i)).otherwise(expr)
    labels = {i: f"{BINS[i]:.0%}–{min(BINS[i + 1], 1):.0%}" for i in range(len(BINS) - 1)}
    return (
        df.with_columns(_bin=expr)
        .group_by("_bin")
        .agg(n=pl.len(), predicho=pl.col("p_haul").mean(), real=pl.col("haul").mean(), hauls=pl.col("haul").sum())
        .sort("_bin")
        .with_columns(tramo=pl.col("_bin").replace_strict(labels, return_dtype=pl.String))
        .drop("_bin")
    )


def top_comparison(df: pl.DataFrame, n: int = TOP_N) -> pl.DataFrame:
    rows = []
    for gw, g in df.group_by("gw", maintain_order=True):
        gw = gw[0]
        top_p = g.sort(["p_haul", "id"], descending=[True, False]).head(n)
        top_x = g.sort(["xp", "id"], descending=[True, False], nulls_last=True).head(n)
        rows.append(
            {
                "gw": gw,
                "hauls_p_haul": int(top_p["haul"].sum()),
                "hauls_xp": int(top_x["haul"].sum()),
                "pts_p_haul": int(top_p["pts"].sum()),
                "pts_xp": int(top_x["pts"].sum()),
                "solapan": len(set(top_p["id"]) & set(top_x["id"])),
                "hauls_gw": int(g["haul"].sum()),
            }
        )
    return pl.DataFrame(rows).sort("gw")


def run(gw_from: int = FIRST_GW, gw_to: int | None = None) -> dict:
    results = load_results()
    closed = sorted(set(results["gw"].to_list()))
    gws = [g for g in closed if g >= gw_from and (gw_to is None or g <= gw_to)]
    preds, priors = [], {}
    for gw in gws:
        log = json.loads((LOG_DIR / f"gw{gw}.json").read_text())
        df = predictions_for_gw(gw, log["deadline"], results)
        # Tasa base previa sobre la misma población (jugadores de campo evaluados en esta GW)
        priors[gw] = prior_base_rate(results, dict(df.select("id", "position").iter_rows()), gw)
        preds.append(df.with_columns(base_prior=pl.lit(priors[gw])))
    all_df = pl.concat(preds)
    in_sample = float(all_df["haul"].mean())
    b_model = brier(all_df["p_haul"], all_df["haul"])
    b_prior = brier(all_df["base_prior"], all_df["haul"])
    b_sample = brier(pl.Series([in_sample] * all_df.height), all_df["haul"])
    per_gw = (
        all_df.group_by("gw")
        .agg(
            n=pl.len(),
            hauls=pl.col("haul").sum(),
            p_medio=pl.col("p_haul").mean(),
            brier_modelo=((pl.col("p_haul") - pl.col("haul")) ** 2).mean(),
            brier_base_previa=((pl.col("base_prior") - pl.col("haul")) ** 2).mean(),
        )
        .sort("gw")
    )
    return {
        "gws": gws,
        "rows": all_df.height,
        "hauls": int(all_df["haul"].sum()),
        "in_sample_rate": in_sample,
        "brier": {"modelo": b_model, "base_previa": b_prior, "base_muestra": b_sample},
        "skill": {"vs_base_previa": 1 - b_model / b_prior, "vs_base_muestra": 1 - b_model / b_sample},
        "per_gw": per_gw,
        "calibration": calibration(all_df),
        "top": top_comparison(all_df),
        "preds": all_df,
    }


def render(r: dict) -> str:
    fmt = lambda x: f"{x:.4f}"  # noqa: E731
    out = [
        f"# Backtest p_haul (10+ puntos) · GW{r['gws'][0]}–GW{r['gws'][-1]}",
        "",
        f"{r['rows']} predicciones jugador-GW (jugadores de campo con p_haul) · {r['hauls']} hauls reales "
        f"({r['in_sample_rate']:.2%}).",
        "",
        "## Brier score (menor = mejor)",
        "| Predicción | Brier | Skill del modelo |",
        "|---|---|---|",
        f"| p_haul | {fmt(r['brier']['modelo'])} | — |",
        f"| Tasa base previa (GW anteriores) | {fmt(r['brier']['base_previa'])} | {r['skill']['vs_base_previa']:+.1%} |",
        f"| Tasa base de la muestra (optimista) | {fmt(r['brier']['base_muestra'])} | {r['skill']['vs_base_muestra']:+.1%} |",
        "",
        "## Por GW",
        "| GW | jugadores | hauls | p medio | Brier p_haul | Brier base previa |",
        "|---|---|---|---|---|---|",
    ]
    for row in r["per_gw"].iter_rows(named=True):
        out.append(
            f"| {row['gw']} | {row['n']} | {row['hauls']} | {row['p_medio']:.3f} | {fmt(row['brier_modelo'])} | {fmt(row['brier_base_previa'])} |"
        )
    out += ["", "## Calibración", "| Tramo p_haul | n | predicho medio | real | hauls |", "|---|---|---|---|---|"]
    for row in r["calibration"].iter_rows(named=True):
        out.append(f"| {row['tramo']} | {row['n']} | {row['predicho']:.2%} | {row['real']:.2%} | {row['hauls']} |")
    t = r["top"]
    out += [
        "",
        f"## Top {TOP_N} por p_haul vs top {TOP_N} por xP (10+ dentro del top)",
        "| GW | hauls top p_haul | hauls top xP | pts top p_haul | pts top xP | jugadores en común | hauls en la GW |",
        "|---|---|---|---|---|---|---|",
    ]
    for row in t.iter_rows(named=True):
        out.append(
            f"| {row['gw']} | {row['hauls_p_haul']} | {row['hauls_xp']} | {row['pts_p_haul']} | {row['pts_xp']} | {row['solapan']} | {row['hauls_gw']} |"
        )
    out.append(
        f"| **Total** | **{t['hauls_p_haul'].sum()}** | **{t['hauls_xp'].sum()}** | **{t['pts_p_haul'].sum()}** | **{t['pts_xp'].sum()}** | {t['solapan'].mean():.1f} de media | {t['hauls_gw'].sum()} |"
    )
    return "\n".join(out)


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--from", dest="gw_from", type=int, default=FIRST_GW)
    ap.add_argument("--to", dest="gw_to", type=int)
    ap.add_argument("--md", type=Path, help="guardar el reporte en Markdown (fuera de web/)")
    args = ap.parse_args(argv)
    report = render(run(args.gw_from, args.gw_to))
    print(report)
    if args.md:
        args.md.write_text(report + "\n")


if __name__ == "__main__":
    main()
