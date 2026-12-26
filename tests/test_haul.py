"""p_haul (10+ puntos): distribución exacta por partido, doble jornada, blank, disponibilidad y backtest."""

import math
import subprocess
from pathlib import Path

import polars as pl
import pytest

from pipeline.metrics import haul

ROOT = Path(__file__).parents[1]


def test_poisson_pmf_sums_to_one_with_tail():
    for lam in (0.0, 0.3, 2.5, 9.0):
        pmf = haul.poisson_pmf(lam)
        assert sum(pmf) == pytest.approx(1.0)
        assert pmf[0] == pytest.approx(math.exp(-lam))


def test_bonus_assumption():
    assert [haul.bonus_for_goals(g) for g in (0, 1, 2, 5)] == [0, 2, 3, 3]


def test_match_pmf_degenerate_cases():
    assert haul.match_points_pmf(0, 0, 0.0, 5, 1) == {2: pytest.approx(1.0)}  # solo aparición
    assert haul.match_points_pmf(0, 0, 1.0, 6, 4) == {6: pytest.approx(1.0)}  # DEF con portería a cero
    assert haul.match_points_pmf(0, 0, 1.0, 4, 0) == {2: pytest.approx(1.0)}  # FWD: CS no suma


def test_haul_probability_exact_for_goals_only_midfielder():
    # MID, sin asistencias ni CS: 0 goles → 2, 1 gol → 2+5+2 = 9, 2+ goles → ≥ 2+10+3 = 15.
    lam = 0.8
    p = haul.prob_at_least(haul.match_points_pmf(lam, 0, 0.0, 5, 1))
    assert p == pytest.approx(1 - math.exp(-lam) * (1 + lam))  # P(goles ≥ 2)


def test_assists_and_clean_sheet_add_up():
    # DEF: 1 asistencia (3) + CS (4) + aparición (2) = 9; con 2 asistencias = 12 → haul.
    pmf = haul.match_points_pmf(0, 1.0, 1.0, 6, 4)
    assert pmf[9] == pytest.approx(math.exp(-1) * 1)
    assert haul.prob_at_least(pmf) == pytest.approx(1 - math.exp(-1) * 2)  # P(asist ≥ 2)


def test_double_gameweek_convolves_both_matches():
    single = haul.haul_probability([(0.3, 0.2, 0.3)], 5, 1, 1.0)
    double = haul.haul_probability([(0.3, 0.2, 0.3), (0.3, 0.2, 0.3)], 5, 1, 1.0)
    assert double > single
    # Dos partidos sin nada: 2 + 2 = 4 → nunca haul; la convolución es exacta
    assert haul.convolve({2: 1.0}, {2: 1.0}) == {4: 1.0}
    assert haul.haul_probability([(0, 0, 0), (0, 0, 0)], 5, 1, 1.0) == 0.0


def test_blank_and_play_probability():
    assert haul.haul_probability([], 5, 1, 1.0) == 0.0  # blank
    full = haul.haul_probability([(0.6, 0.3, 0.4)], 5, 1, 1.0)
    assert haul.haul_probability([(0.6, 0.3, 0.4)], 5, 1, 0.5) == pytest.approx(full / 2)


# ------------------------------------------------------------------ tabla


FIX = pl.DataFrame(
    {
        "id": [10, 11, 12, 30, 40, 41],
        "event": [1, 2, 2, 3, 4, 4],
        "team_h": [1, 2, 3, 1, 1, 3],
        "team_a": [2, 1, 2, 2, 3, 1],
        "finished": [True, True, True, False, False, False],
        "team_h_score": [2, 1, 0, None, None, None],
        "team_a_score": [0, 1, 1, None, None, None],
        "team_h_difficulty": [3] * 6,
        "team_a_difficulty": [3] * 6,
    }
)
RES = pl.DataFrame({"gw": [1, 2, 1, 2], "id": [1, 1, 3, 3], "minutes": [90, 90, 90, 90]})


def row(**kw):
    return {
        "id": 1, "team": 1, "position": "MID", "status": "a", "chance_of_playing_next_round": None,
        "minutes": 900, "expected_goals": 5.0, "expected_assists": 3.0,
    } | kw


def table(rows, gw):
    return {r["id"]: r["p_haul"] for r in haul.p_haul_table(pl.DataFrame(rows), FIX, RES, gw).iter_rows(named=True)}


def test_table_blank_injured_doubtful_gk_and_dgw():
    base = table([row()], 3)[1]
    assert 0 < base < 1
    assert table([row(id=3, team=3)], 3)[3] == 0.0, "blank"
    assert table([row(status="i", chance_of_playing_next_round=0)], 3)[1] == 0.0, "lesionado"
    assert table([row(status="d", chance_of_playing_next_round=50)], 3)[1] == pytest.approx(base / 2)
    assert table([row(position="GKP")], 3)[1] is None, "porteros null"
    assert table([row(id=9)], 3)[9] is None, "sin minutos previos (P(min) desconocido)"
    single = haul.p_haul_table(pl.DataFrame([row()]), FIX.filter(pl.col("id") != 41), RES, 4)["p_haul"][0]
    assert table([row()], 4)[1] > single > 0, "doble jornada (GW4) > un solo partido"


def test_p_haul_does_not_touch_xp_v1():
    """Importar/usar haul no cambia el modelo xp-v1 (mismas constantes y funciones)."""
    from pipeline.metrics import xp

    assert xp.MODEL == "xp-v1" and haul.GOAL_PTS is xp.GOAL_PTS and haul.CS_PTS is xp.CS_PTS


# --------------------------------------------------------------- backtest


def test_brier_and_calibration_helpers():
    from pipeline import haul_backtest as hb

    df = pl.DataFrame({"p_haul": [0.0, 0.005, 0.03, 0.5, 0.5], "haul": [0, 1, 0, 1, 0]}, schema_overrides={"haul": pl.Int8})
    assert hb.brier(df["p_haul"], df["haul"]) == pytest.approx((0 + 0.995**2 + 0.03**2 + 0.25 + 0.25) / 5)
    cal = {r["tramo"]: r for r in hb.calibration(df).iter_rows(named=True)}
    assert cal["0%–1%"]["n"] == 2 and cal["0%–1%"]["hauls"] == 1
    assert cal["20%–100%"]["n"] == 2 and cal["20%–100%"]["real"] == pytest.approx(0.5)


def _full_history() -> bool:
    out = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "--is-shallow-repository"], capture_output=True, text=True)
    return out.returncode == 0 and out.stdout.strip() == "false"


@pytest.mark.skipif(not _full_history(), reason="necesita historial completo de git (clon no shallow)")
def test_backtest_uses_only_pre_deadline_data():
    from pipeline import haul_backtest as hb

    r = hb.run(8, 9)
    assert r["gws"] == [8, 9]
    assert set(r["preds"]["gw"].unique()) == {8, 9}
    assert r["preds"]["p_haul"].is_between(0, 1).all()
    # La tasa base previa de la GW8 solo usa GW1-7
    assert r["preds"].filter(pl.col("gw") == 8)["base_prior"].n_unique() == 1
    assert r["top"]["hauls_p_haul"].sum() <= 2 * hb.TOP_N
