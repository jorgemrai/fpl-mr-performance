"""Registro congelado de las métricas experimentales (xp, xp5_m, edge) para backtesting."""

import subprocess
from datetime import timedelta
from pathlib import Path

import polars as pl
import pytest

from pipeline import export, ingest

ROOT = Path(__file__).parents[1]
CFG = ROOT / "config" / "captain.yml"


@pytest.fixture
def snap(tmp_path, fpl_transport):
    d = tmp_path / "data" / "snapshots"
    ingest.run(d, transport=fpl_transport, results_dir=tmp_path / "data" / "results")
    return d


def _deadline(bootstrap):
    from datetime import datetime

    nxt = next(e for e in bootstrap["events"] if e.get("is_next"))
    return nxt["id"], datetime.fromisoformat(nxt["deadline_time"].replace("Z", "+00:00"))


def test_metric_log_written_before_deadline_and_matches_players_json(snap, tmp_path, bootstrap):
    import json

    gw, dl = _deadline(bootstrap)
    export.run(snap, tmp_path / "out", CFG, now=dl - timedelta(hours=1))
    path = tmp_path / "data" / "metric_log" / f"gw{gw}.parquet"
    df = pl.read_parquet(path)
    assert {"id", "xp", "xp5_m", "edge", "price", "own", "gw", "deadline", "pmin_gws", "horizon_gws"} <= set(df.columns)
    assert df["gw"].unique().to_list() == [gw] and df["reconstructed"].unique().to_list() == [False]
    players = {p["id"]: p for p in json.loads((tmp_path / "out" / "players.json").read_text())}
    for r in df.iter_rows(named=True):
        assert players[r["id"]]["xp"] == (None if r["xp"] is None else round(r["xp"], 2))
    assert df.filter(pl.col("position") == "GKP")["xp"].null_count() == df.filter(pl.col("position") == "GKP").height


def test_metric_log_frozen_after_deadline(snap, tmp_path, bootstrap):
    gw, dl = _deadline(bootstrap)
    export.run(snap, tmp_path / "out", CFG, now=dl - timedelta(minutes=5))
    path = tmp_path / "data" / "metric_log" / f"gw{gw}.parquet"
    before = path.read_bytes()
    mtime = path.stat().st_mtime_ns
    export.run(snap, tmp_path / "out", CFG, now=dl + timedelta(minutes=1))
    assert path.read_bytes() == before and path.stat().st_mtime_ns == mtime


def test_metric_log_not_written_when_deadline_passed(snap, tmp_path, bootstrap):
    _, dl = _deadline(bootstrap)
    export.run(snap, tmp_path / "out", CFG, now=dl + timedelta(days=1))
    assert not list((tmp_path / "data" / "metric_log").glob("gw*.parquet"))


def _full_history() -> bool:
    out = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "--is-shallow-repository"], capture_output=True, text=True)
    return out.returncode == 0 and out.stdout.strip() == "false"


@pytest.mark.skipif(not _full_history(), reason="necesita historial completo de git (clon no shallow)")
def test_reconstructed_metric_logs_match_committed_files():
    from pipeline.backfill_xp import backfill_metric_logs

    redone = backfill_metric_logs(list(range(8, 18)), write=False)
    for gw, df in redone.items():
        saved = pl.read_parquet(ROOT / "data" / "metric_log" / f"gw{gw}.parquet")
        assert saved["reconstructed"].all()
        cols = ["id", "xp", "xp5_m", "edge"]
        assert saved.select(cols).sort("id").equals(df.select(cols).sort("id"))
