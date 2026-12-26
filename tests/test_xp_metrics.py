"""Métricas experimentales de tabla: xp (próxima GW), xp5_m (xP/£m en 5 GW) y edge (ventaja)."""

import json
import math
from datetime import UTC, datetime
from pathlib import Path

import polars as pl
import pytest

from pipeline import export, ingest
from pipeline.metrics import xp

ROOT = Path(__file__).parents[1]

# Mini liga: GW1-2 jugadas; GW3: 1-2 y 3 en blanco; GW4: 1-3 y 3-1 (doble para 1 y 3) y 2 en blanco.
FIX = pl.DataFrame(
    {
        "id": [10, 11, 12, 30, 40, 41],
        "event": [1, 2, 2, 3, 4, 4],
        "team_h": [1, 2, 3, 1, 1, 3],
        "team_a": [2, 3, 1, 2, 3, 1],
        "finished": [True, True, True, False, False, False],
        "team_h_score": [2, 1, 0, None, None, None],
        "team_a_score": [0, 1, 1, None, None, None],
        "team_h_difficulty": [3] * 6,
        "team_a_difficulty": [3] * 6,
    }
)
RESULTS = pl.DataFrame({"gw": [1, 2, 1, 2], "id": [1, 1, 2, 2], "minutes": [90, 90, 90, 45]})


def player(**kw) -> dict:
    return {
        "id": 1, "team": 1, "position": "MID", "status": "a", "chance_of_playing_next_round": None,
        "minutes": 900, "expected_goals": 3.0, "expected_assists": 2.0, "bps": 200, "price": 8.0, "own": 20.0,
    } | kw


def metrics(rows: list[dict], next_gw: int = 3, horizon: int = 5, results=RESULTS):
    df, info = xp.xp_table_metrics(pl.DataFrame(rows), FIX, results, next_gw, horizon)
    return {r["id"]: r for r in df.iter_rows(named=True)}, info


def single_match_v1(p: dict, gw: int, pmin: float) -> float:
    """Valor de la fórmula xp-v1 (xp_expr) para un partido, con el mismo P(min)."""
    exp = xp.team_goal_expectations(FIX, gw).filter(pl.col("team") == p["team"]).row(0, named=True)
    df = pl.DataFrame([p | {"min_last": pmin * 270, "mult": exp["mult"], "lam_against": exp["lam_against"]}])
    return df.select(xp.xp_expr()).item()


def test_single_match_equals_xp_v1_formula():
    out, info = metrics([player()])
    assert info["pminGws"] == [1, 2]
    assert out[1]["xp"] == pytest.approx(single_match_v1(player(), 3, 1.0))
    assert out[1]["edge"] == pytest.approx(out[1]["xp"] * 0.8)


def test_blank_gameweek_is_zero():
    out, _ = metrics([player(team=3)])  # equipo 3 sin partido en la GW3 (con minutos previos)
    assert out[1]["xp"] == 0.0 and out[1]["edge"] == 0.0


def test_double_gameweek_sums_both_matches():
    out, _ = metrics([player()], next_gw=4)
    m = xp.match_goal_expectations(FIX, [4]).filter(pl.col("team") == 1)
    assert m.height == 2
    n90 = 10
    attack = 5 * 3 / n90 + 3 * 2 / n90
    expected = sum(2 + r["mult"] * attack + 1 * math.exp(-r["lam_against"]) + 200 / n90 / 30 for r in m.iter_rows(named=True))
    assert out[1]["xp"] == pytest.approx(expected)


def test_xp5_sums_horizon_fixed_pmin_and_chance_divided_by_price():
    out, info = metrics([player(chance_of_playing_next_round=75)], next_gw=3, horizon=2)
    assert info["gws"] == [3, 4]
    one = metrics([player(chance_of_playing_next_round=75)], next_gw=3, horizon=1)[0][1]["xp"]
    four = metrics([player(chance_of_playing_next_round=75)], next_gw=4, horizon=1)[0][1]["xp"]
    assert out[1]["xp5_m"] == pytest.approx((one + four) / 8.0)


@pytest.mark.parametrize("status, chance, factor", [("i", 0, 0.0), ("s", None, 0.0), ("u", None, 0.0), ("d", 50, 0.5), ("a", None, 1.0)])
def test_injured_and_doubtful(status, chance, factor):
    base = metrics([player()])[0][1]["xp"]
    out = metrics([player(status=status, chance_of_playing_next_round=chance)])[0][1]
    assert out["xp"] == pytest.approx(base * factor)
    if factor == 0:
        assert out["xp5_m"] == 0.0 and out["edge"] == 0.0


def test_goalkeepers_null():
    out = metrics([player(position="GKP")])[0][1]
    assert out["xp"] is None and out["xp5_m"] is None and out["edge"] is None


def test_gw_without_results_is_skipped_not_zero():
    # Resultados de GW1 y GW3 (falta la GW2) con objetivo GW5: P(min) usa GW1 y GW3 → (90+90)/180.
    res = pl.DataFrame({"gw": [1, 3], "id": [1, 1], "minutes": [90, 90]})
    pm, gws = xp.pmin_recent(res, 5)
    assert gws == [1, 3] and dict(pm.iter_rows()) == {1: 1.0}
    # Jugador con 45' en una de 2 GW con resultados → 0.25
    assert dict(xp.pmin_recent(RESULTS, 3)[0].iter_rows())[2] == pytest.approx((90 + 45) / 180)
    # Solo cuenta lo anterior a la GW objetivo y como mucho 3 GW
    many = pl.DataFrame({"gw": [1, 2, 3, 4, 5], "id": [1] * 5, "minutes": [0, 90, 90, 90, 0]})
    assert xp.pmin_recent(many, 5)[1] == [2, 3, 4]
    # Sin ninguna GW con resultados → P(min) null → xP null (no se inventa)
    assert metrics([player()], results=RESULTS.head(0))[0][1]["xp"] is None


def test_export_writes_metrics_to_players_json(tmp_path, fpl_transport):
    snap = tmp_path / "data" / "snapshots"
    ingest.run(snap, transport=fpl_transport, results_dir=tmp_path / "data" / "results")
    # Resultados reales no hay en el fixture: sin P(min) los valores son null, pero las claves existen.
    export.run(snap, tmp_path / "out", ROOT / "config" / "captain.yml", now=datetime(2026, 10, 1, tzinfo=UTC))
    players = json.loads((tmp_path / "out" / "players.json").read_text())
    assert all({"xp", "xp5_m", "edge"} <= p.keys() for p in players)
    assert all(p["xp"] is None for p in players if p["pos"] == "GKP")
    meta = json.loads((tmp_path / "out" / "meta.json").read_text())
    assert meta["xpTable"]["gws"][0] == meta["nextGw"] and len(meta["xpTable"]["gws"]) == 5
