from __future__ import annotations

from decimal import Decimal

import pytest

from app.core.errors import Conflict, ValidationFailed
from app.risk.engine import DEFAULT_RULES
from helpers import make_test_signal, register_inst, seed_ticker, spot_inst, swap_inst

BTC = "BTC-USDT"
SWAP = "BTC-USDT-SWAP"


def _setup(state):
    register_inst(state, spot_inst(BTC, tick="0.01", lot="0.0001", min_sz="0.0001"))
    register_inst(state, swap_inst(SWAP, tick="0.1", lot="1", min_sz="1", ct_val="0.01"))
    seed_ticker(state, BTC, 100.0)
    seed_ticker(state, SWAP, 100.0, inst_type="SWAP")


def _eval(state, sig, balance="10000", open_positions=0, same=False, paused=False):
    return state.risk_engine.evaluate_entry(sig, Decimal(balance), open_positions, same, paused)


def test_default_rules_and_audit_scope(state):
    info = state.risk_engine.get_rules()
    assert info["rules_version"] == "risk-rules-v1" and info["scope"] == "PAPER_ONLY"
    for k, v in DEFAULT_RULES.items():
        assert info["rules"][k] == v
    assert info["live_rules_editable"] is False


def test_approved_entry_and_sizing_by_risk_budget(state):
    _setup(state)
    sig = make_test_signal("trend_following", BTC, "SPOT", "LONG", 100.0, 97.0, 106.0)
    res = _eval(state, sig)
    assert res["approved"] is True and res["violations"] == []
    sz = res["sizing"]
    # risk budget = 10000 * 0.5% = 50 USDT; stop distance 3 → qty_by_risk = 16.6666 ; cap 25% of equity = 2500/100 = 25 → min = 16.6666
    assert Decimal(sz["qty"]) == Decimal("16.6666")
    assert Decimal(sz["planned_loss"]) <= Decimal("50")
    assert Decimal(sz["planned_loss"]) > Decimal("49.9")
    assert Decimal(sz["notional"]) < Decimal("2500")


def test_sizing_capped_by_max_position_pct(state):
    _setup(state)
    # very tight stop → qty_by_risk huge → capped by max_position_pct 25% → 2500/100=25
    sig = make_test_signal("trend_following", BTC, "SPOT", "LONG", 100.0, 99.9, 110.0)
    res = _eval(state, sig)
    assert res["approved"]
    assert Decimal(res["sizing"]["qty"]) == Decimal("25")
    assert Decimal(res["sizing"]["notional"]) == Decimal("2500")


def test_stop_required_and_invalid_stop(state):
    _setup(state)
    res = _eval(state, make_test_signal("breakout", BTC, "SPOT", "LONG", 100.0, None, 110.0))
    assert not res["approved"] and any(v["rule_id"] == "STOP_REQUIRED" for v in res["violations"])
    res = _eval(state, make_test_signal("breakout", BTC, "SPOT", "LONG", 100.0, 101.0, 110.0))
    assert not res["approved"] and any(v["rule_id"] == "INVALID_STOP" for v in res["violations"])


def test_stale_or_missing_ticker_blocks_entry(state):
    _setup(state)
    sig = make_test_signal("trend_following", BTC, "SPOT", "LONG", 100.0, 97.0, 106.0)
    state.cache.tickers[BTC]["received_at"] -= 120
    res = _eval(state, sig)
    assert not res["approved"] and any(v["rule_id"] == "MARKET_DATA_STALE" for v in res["violations"])
    # missing ticker completely
    state.cache.tickers.pop(BTC)
    res = _eval(state, sig)
    assert not res["approved"] and any(v["rule_id"] == "MARKET_DATA_STALE" for v in res["violations"])


def test_spread_liquidity_paused_expired_and_untradable(state):
    _setup(state)
    sig = make_test_signal("trend_following", BTC, "SPOT", "LONG", 100.0, 97.0, 106.0)
    seed_ticker(state, BTC, 100.0, spread_bps=80)
    ids = {v["rule_id"] for v in _eval(state, sig)["violations"]}
    assert "SPREAD_TOO_WIDE" in ids
    seed_ticker(state, BTC, 100.0, turnover=50000)
    ids = {v["rule_id"] for v in _eval(state, sig)["violations"]}
    assert "LOW_LIQUIDITY" in ids
    seed_ticker(state, BTC, 100.0)
    ids = {v["rule_id"] for v in _eval(state, sig, paused=True)["violations"]}
    assert "PAPER_ENGINE_PAUSED" in ids
    expired = make_test_signal("trend_following", BTC, "SPOT", "LONG", 100.0, 97.0, 106.0, created_offset_ms=-10 * 3_600_000, valid_ms=3_600_000)
    ids = {v["rule_id"] for v in _eval(state, expired)["violations"]}
    assert "SIGNAL_EXPIRED" in ids
    # untradable instrument (not registered)
    ids = {v["rule_id"] for v in _eval(state, make_test_signal("trend_following", "DOGE-USDT", "SPOT", "LONG", 1.0, 0.9, 1.2))["violations"]}
    assert "INSTRUMENT_NOT_TRADABLE" in ids


def test_position_limits_and_duplicates(state):
    _setup(state)
    sig = make_test_signal("trend_following", BTC, "SPOT", "LONG", 100.0, 97.0, 106.0)
    assert not _eval(state, sig, open_positions=1)["approved"]
    ids = {v["rule_id"] for v in _eval(state, sig, open_positions=1, same=True)["violations"]}
    assert {"MAX_CONCURRENT_POSITIONS", "DUPLICATE_POSITION"} <= ids


def test_spot_short_forbidden_and_swap_short_switch(state):
    _setup(state)
    short_spot = make_test_signal("breakout", BTC, "SPOT", "SHORT", 100.0, 103.0, 94.0)
    ids = {v["rule_id"] for v in _eval(state, short_spot)["violations"]}
    assert "SPOT_SHORT_FORBIDDEN" in ids
    short_swap = make_test_signal("breakout", SWAP, "SWAP", "SHORT", 100.0, 103.0, 94.0)
    res = _eval(state, short_swap)
    assert res["approved"], res["violations"]
    assert res["sizing"]["contracts"] is not None and Decimal(res["sizing"]["contracts"]) > 0
    state.risk_engine.update_rules({"allow_short_swap": False})
    ids = {v["rule_id"] for v in _eval(state, short_swap)["violations"]}
    assert "SHORT_SWAP_DISABLED" in ids


def test_swap_sizing_contracts_and_margin(state):
    _setup(state)
    sig = make_test_signal("breakout", SWAP, "SWAP", "LONG", 100.0, 98.0, 105.0)
    res = _eval(state, sig)
    assert res["approved"], res["violations"]
    sz = res["sizing"]
    # risk 50 / (stop_dist 2 * ct_val 0.01) = 2500 contracts ; notional cap 2500 / (100*0.01) = 2500 → 2500
    assert Decimal(sz["contracts"]) == Decimal("2500")
    assert Decimal(sz["qty"]) == Decimal("25")
    assert Decimal(sz["margin"]) == Decimal("2500")  # default leverage 1 → margin = notional
    assert Decimal(sz["leverage"]) == Decimal("1")


def test_halt_and_resume_flow(state, tmp_path=None):
    _setup(state)
    state.risk_engine.halt("USER_HALT")
    st = state.risk_engine.status()
    assert st["halted"] is True and st["status"] == "RISK_HALTED"
    sig = make_test_signal("trend_following", BTC, "SPOT", "LONG", 100.0, 97.0, 106.0)
    ids = {v["rule_id"] for v in _eval(state, sig)["violations"]}
    assert "RISK_HALTED" in ids
    state.risk_engine.resume()
    assert state.risk_engine.status()["halted"] is False
    assert _eval(state, sig)["approved"] is True
    alerts = state.risk_engine.alerts()
    assert any(a["rule_id"] == "USER_HALT" and a["level"] == "CRITICAL" for a in alerts)


def test_consecutive_loss_circuit_breaker_and_resume_blocked(state):
    _setup(state)
    state.risk_engine.record_trade_closed(Decimal("10"))
    assert state.risk_engine.status()["consecutive_losses"] == 0
    for _ in range(3):
        state.risk_engine.record_trade_closed(Decimal("-1"))
    st = state.risk_engine.status()
    assert st["halted"] is True and st["halt_reason"] == "CONSECUTIVE_LOSSES"
    with pytest.raises(Conflict) as ei:
        state.risk_engine.resume()
    assert ei.value.code == "RISK_CONDITIONS_UNMET"
    # relaxing the threshold lets a manual resume succeed (still audited)
    state.risk_engine.update_rules({"max_consecutive_losses": 5})
    st = state.risk_engine.resume()
    assert st["halted"] is False and st["consecutive_losses"] == 0


def test_daily_loss_limit_triggers_breaker(state):
    _setup(state)
    # paper equity = 0 accounts → 0 → roll sets day_start 0; simulate account equity 10000 vs day start 10200 → -1.96%
    paper = state.paper_engine
    acc = paper.create_account("test-acc", strategy_id="manual", initial_balance="10000")
    st0 = state.risk_engine.status(evaluate=False)
    assert st0["day_start_equity"] == "10000"
    rs = state.risk_engine._get("risk_state")
    rs["day_start_equity"] = "10200"
    state.risk_engine._set("risk_state", rs)
    st = state.risk_engine.status(evaluate=True)
    assert st["halted"] is True and st["halt_reason"] == "DAILY_LOSS_LIMIT"
    assert float(st["day_pnl_pct"]) <= -1.5


def test_max_drawdown_alert_triggers_breaker(state):
    _setup(state)
    state.paper_engine.create_account("acc", strategy_id="manual", initial_balance="10000")
    rs = state.risk_engine._get("risk_state")
    rs["peak_equity"] = "11000"     # drawdown 9.09% > 8%
    rs["day_start_equity"] = "10000"
    state.risk_engine._set("risk_state", rs)
    st = state.risk_engine.status(evaluate=True)
    assert st["halted"] is True and st["halt_reason"] == "MAX_DRAWDOWN_ALERT"


def test_update_rules_validation_and_audit(state):
    with pytest.raises(ValidationFailed):
        state.risk_engine.update_rules({"not_a_param": 1})
    with pytest.raises(ValidationFailed):
        state.risk_engine.update_rules({"risk_per_trade_pct": -1})
    with pytest.raises(ValidationFailed):
        state.risk_engine.update_rules({"risk_per_trade_pct": 0})
    with pytest.raises(ValidationFailed):
        state.risk_engine.update_rules({"default_leverage": 3, "max_leverage": 2})
    with pytest.raises(ValidationFailed):
        state.risk_engine.update_rules({"allow_short_swap": "yes"})
    out = state.risk_engine.update_rules({"risk_per_trade_pct": 1.0, "max_concurrent_positions": 2})
    assert out["rules"]["risk_per_trade_pct"] == 1.0 and out["rules"]["max_concurrent_positions"] == 2
    from app.storage.models import AuditEvent
    with state.db.session() as s:
        rows = s.query(AuditEvent).filter_by(action="risk.rules.update").all()
        assert rows and "risk_per_trade_pct" in rows[-1].before_json and "1.0" in rows[-1].after_json
