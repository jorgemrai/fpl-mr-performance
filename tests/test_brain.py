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


def transfer(pl_, squad, **kw):
    args = {"bank": 0.0, "selling": {i: pl_[i]["price"] for i in squad}, "free_transfers": 1, "min_gain": 0.0, "tie_xp": 0.0}
    return dc.best_transfer(pl_, squad, **(args | kw))


def test_transfer_xi_mode_discounts_bench_swap():
    pl_ = squad_players()
    squad = list(pl_)
    pl_[10].update(xp=0.0, xp5=0.0)  # DEF de banca; titulares DEF: 12, 13 y 14 (xp5 16 / 16.5 / 17)
    pl_[90] = P(90, "DEF", "Zz", 3.0)  # xp5 15: mejora la banca, no llega al once
    for i in squad:
        if i != 10:
            pl_[i]["price"] = 4.0  # solo se puede pagar vendiendo al 10
    t = transfer(pl_, squad)
    assert (t.out_id, t.in_id, t.mode) == (10, 90, "xi")
    assert t.gain_player == pytest.approx(15.0)
    assert t.gain == pytest.approx(0.15 * 15.0)
    assert transfer(pl_, squad, bench_weight=0.0).gain == pytest.approx(0.0)
    keep = transfer(pl_, squad, min_gain=3.0)
    assert keep.reason == "El mejor cambio solo gana 2.2 xP en el once a 5 GW (umbral 3.0)."
    assert keep.gain_player == pytest.approx(15.0)


def test_transfer_xi_mode_counts_starter_upgrade():
    pl_ = squad_players()
    squad = list(pl_)
    pl_[90] = P(90, "FWD", "Zz", 9.0, price=6.0)
    pl_[32]["price"] = 6.0  # solo se puede pagar vendiendo al 32, titular (xp5 35 → 45)
    t = transfer(pl_, squad)
    assert (t.out_id, t.in_id) == (32, 90)
    assert t.gain == pytest.approx(10.0) and t.gain_player == pytest.approx(10.0)
    # Suplente → titular: el once sube lo que va del titular desplazado (20, xp5 22.5) al nuevo, no lo que va del que sale
    pl_[91] = P(91, "MID", "Yy", 6.5)
    opt = next(o for o in dc.transfer_options(pl_, squad, 0.0, {}, "xi", 0.0) if (o["out"], o["id"]) == (20, 91))
    assert opt["gain"] == pytest.approx(32.5 - 22.5) and opt["gain_player"] == pytest.approx(32.5 - 20.0)


def test_transfer_player_mode_keeps_old_criterion():
    pl_ = squad_players()
    squad = list(pl_)
    pl_[92] = P(92, "MID", "Zz", 6.5)
    t = transfer(pl_, squad, mode="player", min_gain=2.0, tie_xp=0.5)
    assert (t.out_id, t.in_id, t.reason) == (20, 92, None)
    assert t.gain == t.gain_player == pytest.approx(12.5)
    keep = transfer(pl_, squad, mode="player", min_gain=99)
    assert keep.reason == "El mejor cambio solo gana 12.5 xP en 5 GW (umbral 99)."
    pl_[93] = P(93, "MID", "Yy", 6.45, own=1.0)
    assert "de ganancia de xP)" in transfer(pl_, squad, mode="player", tie_xp=0.5).note
    assert "de ganancia en el once (5 GW))" in transfer(pl_, squad, mode="xi", tie_xp=0.5).note
    with pytest.raises(ValueError, match="transfer_mode"):
        transfer(pl_, squad, mode="once")


def test_goalkeepers_without_xp5_use_simplified_xp():
    pl_ = squad_players()
    pl_[1]["xp5"] = pl_[2]["xp5"] = None  # como en producción: xp5_m es null para porteros
    assert dc.value(pl_[1], "xp5") == pytest.approx(15.0)
    assert dc.value(pl_[1] | {"xp": None}, "xp5") == 0.0
    xi, bench, _, total = dc.best_xi(pl_, list(pl_), key="xp5")
    assert 1 in xi and bench[0] == 2
    assert total == pytest.approx(5 * sum(pl_[i]["xp"] for i in xi))
    assert dc.bench_value(pl_, bench, "xp5") == pytest.approx(5 * sum(pl_[i]["xp"] for i in bench))
    squad = list(pl_)
    pl_[90] = P(90, "FWD", "Zz", 9.0)
    assert transfer(pl_, squad).in_id == 90


def test_transfer_text_shows_both_gains():
    from pipeline.brain.render import transfer_text

    pl_ = squad_players()

    def text(**kw):
        return transfer_text(SimpleNamespace(transfer=dc.Transfer(10, 11, **kw)), pl_)[1]

    assert "+1.1 xP en el once a 5 GW (+8.4 xP por jugador)" in text(gain=1.1, gain_player=8.4)
    assert text(gain=1.1, gain_player=8.4, reason="Poco.") == "Poco. Por jugador: +8.4 xP."
    player = text(gain=8.4, gain_player=8.4, mode="player")
    assert "+8.4 xP en 5 GW" in player and "once" not in player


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
