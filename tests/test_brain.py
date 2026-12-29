"""Brain: estado del equipo (API pública), decisiones, email, plan de envío y privacidad.

Los JSON de equipo siguen la estructura verificada con el workflow "FPL API probe" (claves reales);
los valores son mínimos e inline. El modo prueba usa los fixtures reales de tests/ con un equipo ficticio.
"""

import json
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from pipeline.brain import __main__ as brain
from pipeline.brain import decide as dc
from pipeline.brain import team as tm

ROOT = Path(__file__).parents[1]
CFG = brain.load_config()


# ------------------------------------------------------------------ transfers libres


def hist(*rows):
    return [{"event": e, "event_transfers": t, "event_transfers_cost": c} for e, t, c in rows]


def test_free_transfers_roll_over_and_cap():
    # GW1 (inicio) → 1 para GW2; GW2 0 fichajes → 2; GW3 0 → 3 … tope 5
    h = hist((1, 0, 0), (2, 0, 0), (3, 0, 0), (4, 0, 0), (5, 0, 0), (6, 0, 0))
    assert tm.free_transfers(h, [], 3) == 2
    assert tm.free_transfers(h, [], 7) == 5


def test_free_transfers_spend_and_hits():
    h = hist((1, 0, 0), (2, 1, 0), (3, 3, 4))  # GW2 gasta 1 de 1 → 1 para GW3; GW3 hace 3 (hit) → 0 + 1
    assert tm.free_transfers(h, [], 3) == 1
    assert tm.free_transfers(h, [], 4) == 1


def test_free_transfers_wildcard_and_free_hit_do_not_spend():
    h = hist((1, 0, 0), (2, 0, 0), (3, 9, 0), (4, 11, 0))
    chips = [{"name": "wildcard", "event": 3}, {"name": "freehit", "event": 4}]
    assert tm.free_transfers(h, chips, 5) == 4  # 1 → 2 → 3 (WC) → 4 (FH)


def test_free_transfers_late_start():
    assert tm.free_transfers(hist((5, 7, 0)), [], 6) == 1  # primera GW: fichajes libres antes del deadline
    assert tm.free_transfers([], [], 1) == 1


# ------------------------------------------------------------------ precios de venta


def test_selling_price_rule():
    assert tm.selling_price(50, 50) == 5.0
    assert tm.selling_price(50, 53) == 5.1  # +0.3 → vende +0.1 (redondeo abajo)
    assert tm.selling_price(50, 54) == 5.2
    assert tm.selling_price(50, 47) == 4.7  # si baja, precio actual


def test_purchase_price_last_transfer_in_ignoring_free_hit():
    transfers = [
        {"element_in": 7, "element_in_cost": 60, "element_out": 1, "element_out_cost": 50, "entry": 1, "event": 3, "time": "2026-09-01T10:00:00Z"},
        {"element_in": 7, "element_in_cost": 63, "element_out": 2, "element_out_cost": 50, "entry": 1, "event": 5, "time": "2026-09-20T10:00:00Z"},
        {"element_in": 7, "element_in_cost": 70, "element_out": 3, "element_out_cost": 50, "entry": 1, "event": 6, "time": "2026-09-27T10:00:00Z"},
    ]
    chips = [{"name": "freehit", "event": 6}]
    buy = tm.purchase_prices(transfers, chips, [7, 9], {7: 55, 9: 45})
    assert buy == {7: 63, 9: 45}  # el fichaje del Free Hit (GW6) no cuenta; 9 = precio de inicio


# ------------------------------------------------------------------ chips


def test_chips_available_uses_bootstrap_windows(bootstrap):
    defs = bootstrap["chips"]
    assert len(defs) == 8
    first_half = tm.chips_available(defs, [], 7)
    assert set(first_half) == {"wildcard", "freehit", "bboost", "3xc"}
    used = [{"name": "wildcard", "event": 4}]
    assert "wildcard" not in tm.chips_available(defs, used, 7)
    late = max(d["start_event"] for d in defs)
    assert "wildcard" in tm.chips_available(defs, used, late), "el segundo periodo tiene su propio Wildcard"


def test_build_team_from_api_shaped_payload(bootstrap):
    els = bootstrap["elements"][:15]
    raw = {
        "picks": {
            "active_chip": None,
            "automatic_subs": [],
            "entry_history": {"event": 6, "bank": 15, "value": 1000, "event_transfers": 0, "event_transfers_cost": 0},
            "picks": [{"element": e["id"], "position": k + 1, "multiplier": 1, "is_captain": k == 0, "is_vice_captain": k == 1, "element_type": e["element_type"]} for k, e in enumerate(els)],
        },
        "history": {"current": hist((1, 0, 0), (2, 0, 0), (3, 1, 0), (4, 0, 0), (5, 0, 0), (6, 0, 0)), "past": [], "chips": []},
        "transfers": [],
    }
    t = tm.build_team(raw, bootstrap["elements"], bootstrap["chips"], 7)
    # GW1 inicio → 1; GW2 sin fichajes → 2; GW3 gasta 1 → 2; GW4 → 3; GW5 → 4; GW6 → 5 para la GW7
    assert t.squad == [e["id"] for e in els] and t.bank == 1.5 and t.free_transfers == 5
    assert t.free_transfers_source == "calculado"
    assert tm.build_team(raw, bootstrap["elements"], bootstrap["chips"], 7, ft_override=2).free_transfers == 2


# ------------------------------------------------------------------ decisiones


def P(i, pos, team, xp, own=10.0, price=5.0, xp5=None, status="a", chance=None, edge=None, pmin=1.0):
    return {"id": i, "name": f"P{i}", "team": team, "position": pos, "xp": xp, "own": own, "price": price,
            "xp5": xp5 if xp5 is not None else (None if xp is None else xp * 5), "status": status, "chance": chance,
            "news": None, "edge": edge if edge is not None else (None if xp is None else xp * (1 - own / 100)), "pmin": pmin}


def squad_players():
    rows = [P(1, "GKP", "A", 3.0), P(2, "GKP", "B", 2.0)]
    rows += [P(10 + k, "DEF", "CDEF"[k % 4] + "x", 3 + k * 0.1) for k in range(5)]
    rows += [P(20 + k, "MID", "EFGH"[k % 4] + "y", 4 + k * 0.5) for k in range(5)]
    rows += [P(30 + k, "FWD", "IJK"[k] + "z", 5 + k) for k in range(3)]
    return {r["id"]: r for r in rows}


def test_best_xi_valid_formation_and_bench_order():
    pl_ = squad_players()
    xi, bench, formation, total = dc.best_xi(pl_, list(pl_))
    pos = [pl_[i]["position"] for i in xi]
    assert len(xi) == 11 and pos.count("GKP") == 1
    assert 3 <= pos.count("DEF") <= 5 and 2 <= pos.count("MID") <= 5 and 1 <= pos.count("FWD") <= 3
    assert formation == "3-5-2" or formation.count("-") == 2
    assert pl_[bench[0]]["position"] == "GKP", "el portero suplente va primero en la banca"
    out = bench[1:]
    assert [pl_[i]["xp"] for i in out] == sorted((pl_[i]["xp"] for i in out), reverse=True)
    assert total == pytest.approx(sum(pl_[i]["xp"] for i in xi))


def test_injured_starter_goes_to_bench():
    pl_ = squad_players()
    pl_[32] = P(32, "FWD", "Kz", 0.0, status="i", chance=0)  # el mejor FWD, lesionado → xp 0
    xi, *_ = dc.best_xi(pl_, list(pl_))
    assert 32 not in xi


def test_captain_tie_break_prefers_lower_ownership():
    pl_ = squad_players()
    pl_[32]["own"], pl_[31]["own"] = 60.0, 5.0
    pl_[31]["xp"] = pl_[32]["xp"] - 0.3  # a menos de 0.5
    xi, *_ = dc.best_xi(pl_, list(pl_))
    cap, vice = dc.captain_vice(pl_, xi, 0.5)
    assert cap.id == 31 and "menor propiedad" in cap.note
    assert vice.id == 32
    cap2, _ = dc.captain_vice(pl_, xi, 0.1)  # sin empate técnico → el de más xP
    assert cap2.id == 32 and cap2.note is None


def test_transfer_respects_bank_and_club_limit_and_threshold():
    pl_ = squad_players()
    squad = list(pl_)
    pl_[90] = P(90, "MID", "Ex", 9.0, price=9.0)  # gana mucho pero caro
    pl_[91] = P(91, "MID", "Ey", 8.0, price=5.0)  # club Ey ya tiene 3 en el equipo
    pl_[92] = P(92, "MID", "Zz", 6.5, price=5.0)
    pl_[20]["team"], pl_[24]["team"] = "Wq", "Vq"  # ningún MID del club Ey
    for i in (10, 11, 12):  # 3 defensas del club Ey: un MID de Ey solo podría entrar vendiendo un MID → bloqueado
        pl_[i]["team"] = "Ey"
    selling = {i: pl_[i]["price"] for i in squad}
    t = dc.best_transfer(pl_, squad, bank=0.5, selling=selling, free_transfers=1, min_gain=2.0, tie_xp=0.5)
    assert t.in_id == 92 and t.out_id == 20 and t.reason is None  # 90 no se puede pagar; 91 rompe el máx. 3
    # Vender a uno del mismo club sí libera la plaza (regla FPL): con un MID de Ey, 91 (Ey) entra por él
    pl_[20]["team"] = "Ey"
    pl_[10]["team"] = "Uq"
    t2 = dc.best_transfer(pl_, squad, bank=0.5, selling=selling, free_transfers=1, min_gain=2.0, tie_xp=0.5)
    assert t2.in_id == 91 and pl_[t2.out_id]["team"] == "Ey"
    keep = dc.best_transfer(pl_, squad, bank=0.5, selling=selling, free_transfers=1, min_gain=99, tie_xp=0.5)
    assert keep.reason and "umbral" in keep.reason
    nofree = dc.best_transfer(pl_, squad, bank=10, selling=selling, free_transfers=0, min_gain=0, tie_xp=0.5)
    assert nofree.in_id is None and "hits" in nofree.reason


# ---------------------------------------- ganancia del fichaje: modo "xi" (once) vs "player"
# Plantilla de prueba (xp5 = 5·xp): POR 15/10 · DEF 15, 15.5, 16, 16.5, 17 · MED 20, 22.5, 25, 27.5, 30 ·
# DEL 25, 30, 35. Mejor once por xp5: 3-4-3; banca = POR 2, DEF 10, DEF 11, MED 20.


def _xi_gain(pl_, squad, out_id, in_id, bw=0.15):
    """Ganancia esperada en modo xi calculada a mano con best_xi/bench_value."""
    _, bench_b, _, xi_b = dc.best_xi(pl_, squad, key="xp5")
    new = [in_id if i == out_id else i for i in squad]
    _, bench_a, _, xi_a = dc.best_xi(pl_, new, key="xp5")
    return (xi_a - xi_b) + bw * (dc.bench_value(pl_, bench_a, "xp5") - dc.bench_value(pl_, bench_b, "xp5"))


def test_case_a_bench_swap_counts_only_bench_weight():
    """Un DEF que entra pero no llega al once (sustituye a un DEF de banca): gain = 0.15 · delta de banca."""
    pl_ = squad_players()
    squad = list(pl_)
    pl_[90] = P(90, "DEF", "Nn", 3.15, price=5.0)  # xp5 15.75: no supera a los 3 DEF titulares (16, 16.5, 17)
    selling = {i: pl_[i]["price"] for i in squad}
    t = dc.best_transfer(pl_, squad, bank=0.0, selling=selling, free_transfers=1, min_gain=0.0, tie_xp=0.0, mode="xi")
    assert (t.out_id, t.in_id) == (10, 90)  # sale el peor DEF de la banca
    assert t.gain_player == pytest.approx(15.75 - 15.0)
    assert t.gain == pytest.approx(0.15 * (15.75 - 15.0))
    assert t.gain < t.gain_player / 5
    xi, *_ = dc.best_xi(pl_, [90 if i == 10 else i for i in squad], key="xp5")
    assert 90 not in xi


def test_case_b_swap_into_the_xi_gains_the_xi_difference():
    """Un MED que sí entra al once: gain = delta del once (+ 0.15 · delta de banca)."""
    pl_ = squad_players()
    squad = list(pl_)
    pl_[99] = P(99, "MID", "Nn", 7.0, price=5.0)  # xp5 35: entra al once
    selling = {i: pl_[i]["price"] for i in squad}
    t = dc.best_transfer(pl_, squad, bank=0.0, selling=selling, free_transfers=1, min_gain=0.0, tie_xp=0.0, mode="xi")
    assert t.in_id == 99 and t.out_id == 20  # vender al MED de banca deja al antiguo 4.º MED en la banca
    assert t.gain == pytest.approx(_xi_gain(pl_, squad, 20, 99))
    assert t.gain == pytest.approx((35 - 22.5) + 0.15 * (22.5 - 20))  # +12.5 en el once, +2.5 en la banca
    assert t.gain_player == pytest.approx(35 - 20)
    xi, *_ = dc.best_xi(pl_, [99 if i == 20 else i for i in squad], key="xp5")
    assert 99 in xi


def test_case_c_player_mode_reproduces_current_results():
    """mode="player": misma elección y gain = xp5(entra) − xp5(sale), como antes."""
    pl_ = squad_players()
    squad = list(pl_)
    pl_[90] = P(90, "MID", "Ex", 9.0, price=9.0)
    pl_[91] = P(91, "MID", "Ey", 8.0, price=5.0)
    pl_[92] = P(92, "MID", "Zz", 6.5, price=5.0)
    pl_[20]["team"], pl_[24]["team"] = "Wq", "Vq"
    for i in (10, 11, 12):
        pl_[i]["team"] = "Ey"
    selling = {i: pl_[i]["price"] for i in squad}
    t = dc.best_transfer(pl_, squad, bank=0.5, selling=selling, free_transfers=1, min_gain=2.0, tie_xp=0.5, mode="player")
    assert (t.out_id, t.in_id) == (20, 92)
    assert t.gain == t.gain_player == pytest.approx((6.5 - 4.0) * 5)
    keep = dc.best_transfer(pl_, squad, bank=0.5, selling=selling, free_transfers=1, min_gain=99, tie_xp=0.5, mode="player")
    assert keep.reason == f"El mejor cambio solo gana {keep.gain:.1f} xP en 5 GW (umbral 99)."
    keep_xi = dc.best_transfer(pl_, squad, bank=0.5, selling=selling, free_transfers=1, min_gain=99, tie_xp=0.5, mode="xi")
    assert keep_xi.reason == f"El mejor cambio solo gana {keep_xi.gain:.1f} xP en el once a 5 GW (umbral 99)."
    assert keep_xi.gain_player != 0.0


def test_case_d_goalkeeper_xp5_fallback_and_bench_includes_gk():
    """Porteros con xp5 = None: valen 5 · xp (no 0); la banca incluye al portero suplente."""
    pl_ = squad_players()
    pl_[1]["xp5"] = pl_[2]["xp5"] = None
    assert dc.value(pl_[1], "xp5") == pytest.approx(15.0) and dc.value(pl_[2], "xp5") == pytest.approx(10.0)
    assert dc.value(pl_[1]) == pytest.approx(3.0)  # key por defecto sin cambios
    xi, bench, formation, total = dc.best_xi(pl_, list(pl_), key="xp5")
    assert xi[0] == 1 and bench[0] == 2
    assert dc.bench_value(pl_, bench, "xp5") == pytest.approx(10.0 + 15.0 + 15.5 + 20.0)
    assert total == pytest.approx(15.0 + 17 + 16.5 + 16 + 30 + 27.5 + 25 + 22.5 + 35 + 30 + 25)
    pl_[2]["xp"] = None  # sin xp tampoco: 0, sin explotar
    assert dc.value(pl_[2], "xp5") == 0.0
    t = dc.best_transfer(pl_, list(pl_), bank=0.0, selling={i: 5.0 for i in pl_}, free_transfers=1, min_gain=0, tie_xp=0)
    assert t.out_id is None or pl_[t.out_id]["position"] != "GKP"


def test_unknown_transfer_mode_fails_loudly():
    pl_ = squad_players()
    with pytest.raises(ValueError, match="transfer_mode"):
        dc.best_transfer(pl_, list(pl_), bank=0, selling={}, free_transfers=1, min_gain=0, tie_xp=0, mode="once")


def test_decide_uses_config_mode_and_render_shows_both_gains():
    from pipeline.brain.render import transfer_text

    pl_ = squad_players()
    squad = list(pl_)
    pl_[99] = P(99, "MID", "Nn", 7.0, price=5.0)
    team = tm.TeamState(squad=squad, bank=0.0, free_transfers=1, free_transfers_source="calculado",
                        selling={i: 5.0 for i in squad}, chips_available=[], last_gw=6)
    d = dc.decide(pl_, team, CFG | {"transfer_mode": "xi", "transfer_min_gain": 0.0})
    _, detail = transfer_text(d, pl_, "xi")
    assert "xP en el once" in detail and "por jugador" in detail
    assert f"{d.transfer.gain:+.1f}" in detail and f"{d.transfer.gain_player:+.1f}" in detail
    d2 = dc.decide(pl_, team, CFG | {"transfer_mode": "player", "transfer_min_gain": 0.0})
    _, detail2 = transfer_text(d2, pl_, "player")
    assert "xP en 5 GW" in detail2 and d2.transfer.gain == d2.transfer.gain_player


def test_alerts_and_differentials():
    pl_ = squad_players()
    pl_[31].update(status="d", chance=50, news="Knock")
    pl_[21]["pmin"] = 0.2
    for i in (10, 14):
        pl_[i]["team"] = "Cx"  # 10 y 14 ya eran Cx → junto con 14? fuerza 3 del mismo club
    pl_[12]["team"] = "Cx"
    xi, *_ = dc.best_xi(pl_, list(pl_))
    al = dc.alerts(pl_, list(pl_), xi, 0.6)
    assert any("P31" in a and "50%" in a and "Knock" in a for a in al)
    assert any("P21" in a and "pocos minutos" in a for a in al)
    assert any("3 jugadores de Cx" in a for a in al)
    squad = list(pl_)
    pl_[95] = P(95, "FWD", "Qz", 7.0, own=2.0, price=20.0)  # mejor Ventaja pero impagable
    pl_[96] = P(96, "MID", "Rz", 6.0, own=1.0, price=4.0)
    d = dc.differentials(pl_, squad, bank=0.0, selling={i: pl_[i]["price"] for i in squad}, n=2)
    assert [x["id"] for x in d] == [95, 96]
    assert d[0]["affordable"] is False and d[1]["affordable"] is True


# ------------------------------------------------------------------ envío y privacidad


def test_send_windows():
    w = CFG["send_windows"]
    assert brain.slot_for(24.2, w) == "24h"
    assert brain.slot_for(3.0, w) == "3h"
    assert brain.slot_for(30, w) is None and brain.slot_for(5, w) is None and brain.slot_for(-1, w) is None


def test_missing_secrets_named_and_send_is_noop(capsys, monkeypatch):
    for k in brain.REQUIRED_SECRETS:
        monkeypatch.delenv(k, raising=False)
    assert brain.missing_secrets() == brain.REQUIRED_SECRETS
    monkeypatch.setattr(brain, "send_email", lambda *a, **k: pytest.fail("no debe enviar sin secrets"))
    brain.cmd_send(SimpleNamespace(slot="24h"))
    out = capsys.readouterr().out
    assert "::warning::" in out and "FPL_ENTRY_ID" in out


def test_api_errors_do_not_leak_entry_id(monkeypatch):
    for k in brain.REQUIRED_SECRETS:
        monkeypatch.setenv(k, "587" if k == "SMTP_PORT" else "x")
    monkeypatch.setenv("FPL_ENTRY_ID", "9876543")

    def boom(client):
        req = httpx.Request("GET", "https://fantasy.premierleague.com/api/entry/9876543/")
        raise httpx.HTTPStatusError("404", request=req, response=httpx.Response(404, request=req))

    monkeypatch.setattr(brain.ingest, "fetch_core", boom)
    with pytest.raises(SystemExit) as exc:
        brain.cmd_send(SimpleNamespace(slot="3h"))
    assert "9876543" not in str(exc.value) and "404" in str(exc.value)


def test_test_mode_renders_without_sending(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(brain, "send_email", lambda *a, **k: pytest.fail("el modo prueba no envía"))
    out = tmp_path / "b.html"
    brain.cmd_test(SimpleNamespace(out=out))
    html = out.read_text()
    for section in ("Fichaje", "Capitán / vice", "Chips", "Tu XI", "Alertas", "Diferenciales", "Marcador", "hora Ecuador"):
        assert section in html
    assert "Proyecto no oficial" in html
    line = capsys.readouterr().out
    assert "GW7" in line and "deadline" in line


def test_subject_and_preliminary_banner(bootstrap):
    from pipeline.brain.render import render

    pl_ = squad_players()
    team = tm.TeamState(squad=list(pl_), bank=1.0, free_transfers=1, free_transfers_source="calculado",
                        selling={i: 5.0 for i in pl_}, chips_available=["wildcard"], last_gw=6)
    d = dc.decide(pl_, team, CFG)
    ctx = {"gw": 7, "deadline": "2026-10-17T10:00:00Z", "preliminary": True, "scoreboard": {"hits": 5, "gws": 9}, "notes": []}
    subj, html = render(d, pl_, team, ctx)
    assert subj.startswith("[Preliminar] FPL GW7:") and "05:00 (hora Ecuador)" in subj and "C P" in subj
    assert "Preliminar:" in html and "5/9" in html and "Wildcard" in html
    ctx["preliminary"] = False
    assert "Preliminar" not in render(d, pl_, team, ctx)[0]


def test_workflow_never_logs_or_uploads_personal_data():
    wf = (ROOT / ".github" / "workflows" / "brain.yml").read_text()
    assert "upload-artifact" in wf and "brain_test.html" in wf  # solo el HTML ficticio del modo prueba
    assert "if: inputs.mode == 'test'" in wf
    assert "echo $FPL_ENTRY_ID" not in wf and "echo ${{ secrets" not in wf
