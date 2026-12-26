"""Backtest del capitán: métricas del #1 por GW y acumulado, para el modelo actual y el xp."""

import json

import polars as pl

from pipeline import backtest


def test_top_share_ties_count_in_favour():
    pts = [10, 8, 8, 6, 5, 4, 3, 2, 2, 1, 0]  # 11 candidatos → top 10% = 2 plazas
    assert backtest.is_top_share(10, pts)
    assert backtest.is_top_share(8, pts), "solo 1 por encima < 2 plazas"
    assert not backtest.is_top_share(6, pts)
    assert backtest.is_top_share(0, [0, 0, 0]), "todos empatados"


def test_evaluate_gw_no_play_counts_zero_and_hit5():
    orders = {"actual": [1, 2, 3], "xp": [3, 1, 2]}
    points = {1: 12, 3: 4}  # 2 no aparece: no jugó
    minutes = {1: 90, 3: 60}
    out = backtest.evaluate_gw(orders, points, minutes)
    assert out["actual"] | {} == {"id": 1, "pts": 12, "min": 90, "hit5": True, "top10": True, "best": 12, "n": 3}
    assert (out["xp"]["pts"], out["xp"]["hit5"], out["xp"]["top10"]) == (4, False, False)
    out2 = backtest.evaluate_gw({"actual": [2, 1]}, points, minutes)
    assert (out2["actual"]["pts"], out2["actual"]["min"]) == (0, 0)


def test_summary_accumulates_only_where_model_exists():
    per_gw = {
        8: backtest.evaluate_gw({"actual": [1], "xp": [2]}, {1: 2, 2: 9}, {1: 90, 2: 90}),
        9: backtest.evaluate_gw({"actual": [1]}, {1: 6}, {1: 0}),
    }
    s = backtest.summarize(per_gw)
    assert s["actual"] == {"gws": 2, "pts": 8, "hit5": 1, "top10": 2, "hit5_rate": 0.5, "top10_rate": 1.0, "no_play": 1}
    assert s["xp"]["gws"] == 1 and s["xp"]["pts"] == 9


def test_run_on_committed_logs_and_results(tmp_path):
    """Con los logs y resultados reales del repo: el #1 de cada modelo es el C de su log."""
    per_gw, summary, skipped = backtest.run()
    assert per_gw, "debe haber GW con log y resultados"
    for gw, row in per_gw.items():
        log = json.loads((backtest.LOG_DIR / f"gw{gw}.json").read_text())
        assert row["actual"]["id"] == log["candidates"][0][0]
        if "xp" in log:
            assert row["xp"]["id"] == log["xp"]["candidates"][0][0]
        pts = dict(pl.read_parquet(backtest.RESULTS_DIR / f"gw{gw}.parquet").select("id", "total_points").iter_rows())
        assert row["actual"]["pts"] == pts.get(row["actual"]["id"], 0)
    assert skipped.get(7) == "log parcial (solo top 5)"
    text = backtest.render(per_gw, summary, skipped)
    assert "actual:" in text and "| GW |" in text
