"""Modelo "xp" en sombra: fórmula, P(min), tasas de goles, ranking y registro junto al modelo actual."""

import json
import math
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

import polars as pl
import pytest

from pipeline import export, ingest
from pipeline.metrics import xp

ROOT = Path(__file__).parents[1]
CFG = ROOT / "config" / "captain.yml"

# Mini liga inline: 1 y 2 han jugado (1 ganó 2-0 en casa y 1-1 fuera), 3 jugó una vez (0-1 en casa ante 2).
FIX = pl.DataFrame(
    {
        "id": [10, 11, 12, 20, 21],
        "event": [1, 2, 3, 4, 4],
        "team_h": [1, 2, 3, 1, 3],
        "team_a": [2, 1, 2, 3, 2],
        "finished": [True, True, True, False, False],
        "team_h_score": [2, 1, 0, None, None],
        "team_a_score": [0, 1, 1, None, None],
        "team_h_difficulty": [3, 3, 3, 2, 3],
        "team_a_difficulty": [3, 3, 3, 4, 3],
    }
)


def test_team_goal_rates_use_only_finished_matches():
    rates, avg = xp.team_goal_rates(FIX)
    r = {t: (gf, ga) for t, gf, ga in rates.iter_rows()}
    assert r[1] == (1.5, 0.5)  # 2-0 y 1-1
    assert r[2] == pytest.approx((2 / 3, 1.0))  # 0-2, 1-1, 1-0 → gf 1/3·2, ga (2+1+0)/3
    assert r[3] == (0.0, 1.0)
    assert avg == pytest.approx(5 / 6)  # 5 goles en 6 actuaciones


def test_goal_expectations_home_away_factors_and_mult_floor():
    out = {r["team"]: r for r in xp.team_goal_expectations(FIX, 4).iter_rows(named=True)}
    avg = 5 / 6
    # Equipo 1 en casa ante 3: λ = gf1 * ga3 / avg * 1.1 ; contra = ga1 * gf3 / avg * 0.9
    assert out[1]["lam_for"] == pytest.approx(1.5 * 1.0 / avg * 1.1)
    assert out[1]["lam_against"] == pytest.approx(0.5 * 0.0 / avg * 0.9)
    assert out[1]["mult"] == pytest.approx(out[1]["lam_for"] / 1.5)
    # Equipo 3 tiene gf = 0 → mult usa el suelo 0.3
    assert out[3]["mult"] == pytest.approx(out[3]["lam_for"] / 0.3)
    # Equipo 2 juega fuera ante 3 → factor 0.9 a favor, 1.1 en contra
    assert out[2]["lam_for"] == pytest.approx((2 / 3) * 1.0 / avg * 0.9)


def test_double_gameweek_sums_both_matches():
    dgw = FIX.with_columns(event=pl.when(pl.col("id") == 21).then(4).otherwise(pl.col("event")))
    extra = dgw.filter(pl.col("id") == 20).with_columns(id=pl.lit(22, dtype=pl.Int64), team_a=pl.lit(2, dtype=pl.Int64))
    dgw = pl.concat([dgw, extra])
    out = {r["team"]: r for r in xp.team_goal_expectations(dgw, 4).iter_rows(named=True)}
    single = {r["team"]: r for r in xp.team_goal_expectations(FIX, 4).iter_rows(named=True)}
    assert out[1]["lam_for"] > single[1]["lam_for"]


def test_pmin_last_three_previous_gws_capped():
    res = pl.DataFrame(
        {"gw": [2, 3, 4, 5, 2, 5], "id": [7, 7, 7, 7, 8, 8], "minutes": [90, 90, 90, 90, 90, 0]}
    )
    out = dict(xp.minutes_last_gws(res, 5).iter_rows())
    assert out == {7: 270, 8: 90}  # GW2-4; la GW5 (objetivo) no cuenta
    assert xp.pmin_gws(2) == [1]


def _player(**kw):
    base = {
        "id": 1, "team": 1, "position": "MID", "minutes": 900, "expected_goals": 3.0,
        "expected_assists": 2.0, "bps": 200, "own": 10.0, "min_last": 270, "mult": 1.2, "lam_against": 0.8,
    }
    return pl.DataFrame([base | kw])


def test_xp_formula_hand_computed():
    v = _player().select(xp.xp_expr()).item()
    n90 = 10
    expected = 1 * (2 + 1.2 * (5 * 3 / n90 + 3 * 2 / n90) + 1 * math.exp(-0.8) + 200 / n90 / 30)
    assert v == pytest.approx(expected)


def test_xp_pmin_cap_cs_by_position_and_missing_minutes():
    fwd = _player(position="FWD", lam_against=0.0).select(xp.xp_expr()).item()
    fwd_cs = _player(position="FWD", lam_against=5.0).select(xp.xp_expr()).item()
    assert fwd == pytest.approx(fwd_cs), "delantero: la portería a cero no suma"
    over = _player(min_last=400).select(xp.xp_expr()).item()
    assert over == pytest.approx(_player().select(xp.xp_expr()).item()), "P(min) tope 1"
    assert _player(min_last=None).select(xp.xp_expr()).item() == 0.0, "sin minutos previos → 0"
    half = _player(min_last=135).select(xp.xp_expr()).item()
    assert half == pytest.approx(_player().select(xp.xp_expr()).item() / 2)


def test_ranking_ties_by_ownership_and_vice_not_same_match():
    players = pl.DataFrame(
        {
            "id": [1, 2, 3], "team": [1, 1, 3], "position": ["MID"] * 3, "minutes": [900] * 3,
            "expected_goals": [1.0] * 3, "expected_assists": [1.0] * 3, "bps": [100] * 3,
            "selected_by_percent": ["5.0", "20.0", "1.0"],
        }
    )
    res = pl.DataFrame({"gw": [3, 3, 3], "id": [1, 2, 3], "minutes": [90, 90, 90]})
    block = xp.xp_block([1, 2, 3], 4, players, FIX, res)
    order = [row[0] for row in block["candidates"]]
    assert order.index(2) < order.index(1), "mismo xP (compañeros) → desempata ownership"
    assert block["captain"] in (1, 2)
    assert block["vice"] != (1 if block["captain"] == 2 else 2) or block["vice"] is None
    # 1, 2 (equipo 1) y 3 (equipo 3) juegan el mismo partido 20 en la GW4 → no hay vice posible
    assert block["vice"] is None


# ------------------------------------------------------------------ real GW6


def _deadline(bootstrap):
    nxt = next(e for e in bootstrap["events"] if e.get("is_next"))
    return datetime.fromisoformat(nxt["deadline_time"].replace("Z", "+00:00"))


def test_export_logs_xp_next_to_current_without_touching_web(tmp_path, fpl_transport, bootstrap):
    snap = tmp_path / "data" / "snapshots"
    ingest.run(snap, transport=fpl_transport, results_dir=tmp_path / "data" / "results")
    export.run(snap, tmp_path / "out", CFG, now=_deadline(bootstrap) - timedelta(hours=1))
    cap = json.loads((tmp_path / "out" / "captain.json").read_text())
    log = json.loads(next((tmp_path / "data" / "captain_log").glob("gw*.json")).read_text())
    assert "xp" not in cap, "la web no cambia"
    assert log["xp"]["model"] == xp.MODEL
    assert {r[0] for r in log["xp"]["candidates"]} == {r[0] for r in log["candidates"]}, "mismos candidatos"
    assert log["captain"] == next(t["id"] for t in cap["top"] if t["role"] == "C"), "el actual no cambia"


# --------------------------------------------- reconstrucción GW8-16 (historial git)


def _full_history() -> bool:
    try:
        out = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "--is-shallow-repository"], capture_output=True, text=True)
        return out.returncode == 0 and out.stdout.strip() == "false"
    except OSError:
        return False


@pytest.mark.skipif(not _full_history(), reason="necesita historial completo de git (clon no shallow)")
def test_reconstructed_xp_matches_committed_logs():
    from pipeline.backfill_xp import backfill

    redone = backfill(list(range(8, 17)), write=False)
    for gw, block in redone.items():
        log = json.loads((ROOT / "data" / "captain_log" / f"gw{gw}.json").read_text())
        assert log["xp"]["reconstructed"] is True
        assert block["candidates"] == log["xp"]["candidates"]
        assert (block["captain"], block["vice"]) == (log["xp"]["captain"], log["xp"]["vice"])
