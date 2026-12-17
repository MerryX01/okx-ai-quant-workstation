from __future__ import annotations

from decimal import Decimal

import pytest

from helpers import make_test_signal, register_inst, seed_ticker, spot_inst, swap_inst

BTC = "BTC-USDT"
SWAP = "BTC-USDT-SWAP"


def _setup(state):
    register_inst(state, spot_inst(BTC, tick="0.01", lot="0.0001", min_sz="0.0001"))
    register_inst(state, swap_inst(SWAP, tick="0.1", lot="1", min_sz="1", ct_val="0.01"))
    seed_ticker(state, BTC, 100.0)
    seed_ticker(state, SWAP, 100.0, inst_type="SWAP")


def test_spot_order_fill_and_accounting(state):
    _setup(state)
    pe = state.paper_engine
    sig = make_test_signal("trend_following", BTC, "SPOT", "LONG", 100.0, 97.0, 106.0)
    res = pe.execute_signal(sig, {})
    assert res["status"] == "FILLED" and res["env"] == "LOCAL_PAPER"
    qty = Decimal("16.6666")
    # mark 100 + 5bps = 100.05 exactly → tick 0.01 ok
    fill_px = Decimal(res["price"])
    assert fill_px == Decimal("100.05")
    fee = qty * fill_px * Decimal("0.0005")
    accs = pe.accounts()
    assert len(accs) == 1
    acc = accs[0]
    assert acc["strategy_id"] == "trend_following" and acc["initial_balance"] == "10000"
    assert Decimal(acc["balance"]) == pytest.approx(Decimal("10000") - qty * fill_px - fee, abs=Decimal("0.0001"))
    # equity = balance + unrealized ; mark 100 → unrealized = (100 - 100.05) * qty
    expected_equity = Decimal(acc["balance"]) + (Decimal("100") - fill_px) * qty
    assert Decimal(acc["equity"]) == pytest.approx(expected_equity, abs=Decimal("0.01"))
    assert len(acc["positions"]) == 1 and acc["positions"][0]["env"] == "LOCAL_PAPER"
    orders = pe.orders()
    assert orders[0]["status"] == "FILLED"
    fills = pe.fills()
    assert fills[0]["note"] == "OPEN" and Decimal(fills[0]["cash_delta"]) < 0
    # balance == initial + sum(cash_delta)
    assert Decimal(acc["balance"]) == pytest.approx(Decimal("10000") + sum(Decimal(f["cash_delta"]) for f in fills), abs=Decimal("0.0001"))


def test_close_position_realized_pnl_and_balance(state):
    _setup(state)
    pe = state.paper_engine
    sig = make_test_signal("trend_following", BTC, "SPOT", "LONG", 100.0, 97.0, 106.0)
    pe.execute_signal(sig, {})
    pos = pe.positions()[0]
    out = pe.close_position(pos["id"], price=Decimal("102"), reason="MANUAL_CLOSE")
    # exit fill = 102*(1-0.0005) = 101.949 → tick 0.01 round DOWN = 101.94
    assert Decimal(out["exit_price"]) == Decimal("101.94")
    entry_fill = Decimal(pos["entry_price"])
    qty = Decimal(pos["size"])
    exp_pnl = (Decimal("101.94") - entry_fill) * qty - qty * entry_fill * Decimal("0.0005") - qty * Decimal("101.94") * Decimal("0.0005")
    assert Decimal(out["pnl"]) == pytest.approx(exp_pnl, abs=Decimal("0.0005"))
    acc = pe.accounts()[0]
    assert acc["positions"] == []
    expected_balance = Decimal("10000") + sum(Decimal(f["cash_delta"]) for f in pe.fills())
    assert Decimal(acc["balance"]) == pytest.approx(expected_balance, abs=Decimal("0.0001"))
    assert Decimal(acc["balance"]) == pytest.approx(Decimal("10000") + Decimal(out["pnl"]), abs=Decimal("0.001"))
    assert pe.positions() == []


def test_stop_loss_and_take_profit_by_tick_with_fresh_quotes(state):
    _setup(state)
    pe = state.paper_engine
    # --- stop loss
    pe.execute_signal(make_test_signal("trend_following", BTC, "SPOT", "LONG", 100.0, 97.0, 106.0), {})
    pos = pe.positions()[0]
    seed_ticker(state, BTC, 96.0)   # below stop 97, fresh
    closed = pe.tick()
    assert len(closed) == 1 and closed[0]["reason"] == "STOP_LOSS" and Decimal(closed[0]["pnl"]) < 0
    assert pe.positions() == []
    assert state.risk_engine.status()["consecutive_losses"] == 1
    # --- take profit
    pe.execute_signal(make_test_signal("momentum", BTC, "SPOT", "LONG", 96.0, 93.0, 101.0), {})
    seed_ticker(state, BTC, 102.0)
    closed = pe.tick()
    assert len(closed) == 1 and closed[0]["reason"] == "TAKE_PROFIT" and Decimal(closed[0]["pnl"]) > 0
    assert state.risk_engine.status()["consecutive_losses"] == 0


def test_tick_never_acts_on_stale_quotes(state):
    _setup(state)
    pe = state.paper_engine
    pe.execute_signal(make_test_signal("trend_following", BTC, "SPOT", "LONG", 100.0, 97.0, 106.0), {})
    seed_ticker(state, BTC, 90.0)
    state.cache.tickers[BTC]["received_at"] -= 600   # stale
    assert pe.tick() == []
    assert len(pe.positions()) == 1


def test_paused_engine_rejects_new_orders(state):
    _setup(state)
    pe = state.paper_engine
    pe.pause()
    assert pe.is_paused() is True
    res = pe.execute_signal(make_test_signal("trend_following", BTC, "SPOT", "LONG", 100.0, 97.0, 106.0), {})
    assert res["status"] == "REJECTED" and "PAPER_ENGINE_PAUSED" in res["reason"]
    assert {v["rule_id"] for v in res["risk"]["violations"]} >= {"PAPER_ENGINE_PAUSED"}
    assert pe.positions() == []
    pe.start()
    res2 = pe.execute_signal(make_test_signal("trend_following", BTC, "SPOT", "LONG", 100.0, 97.0, 106.0), {})
    assert res2["status"] == "FILLED"


def test_duplicate_position_and_risk_halt_block_orders(state):
    _setup(state)
    pe = state.paper_engine
    first = pe.execute_signal(make_test_signal("trend_following", BTC, "SPOT", "LONG", 100.0, 97.0, 106.0), {})
    assert first["status"] == "FILLED"
    second = pe.execute_signal(make_test_signal("breakout", BTC, "SPOT", "LONG", 100.0, 97.0, 106.0), {})
    assert second["status"] == "REJECTED"
    assert "DUPLICATE_POSITION" in second["reason"] and "MAX_CONCURRENT_POSITIONS" in second["reason"]
    # manual halt blocks all new paper entries; existing position remains manageable
    state.risk_engine.halt("USER_HALT")
    pe.close_position(pe.positions()[0]["id"], reason="MANUAL_CLOSE")
    third = pe.execute_signal(make_test_signal("breakout", BTC, "SPOT", "LONG", 100.0, 97.0, 106.0), {})
    assert third["status"] == "REJECTED" and "RISK_HALTED" in third["reason"]


def test_isolated_subaccounts_per_strategy(state):
    _setup(state)
    pe = state.paper_engine
    a = pe.execute_signal(make_test_signal("trend_following", BTC, "SPOT", "LONG", 100.0, 97.0, 106.0), {})
    assert a["status"] == "FILLED"
    acc1 = [x for x in pe.accounts() if x["strategy_id"] == "trend_following"][0]
    assert Decimal(acc1["balance"]) < Decimal("10000")
    # another strategy account has its own 10000 ; but portfolio-level max_concurrent_positions=1 blocks a 2nd open position by default
    b = pe.execute_signal(make_test_signal("momentum", SWAP, "SWAP", "LONG", 100.0, 98.0, 105.0), {})
    assert b["status"] == "REJECTED"
    state.risk_engine.update_rules({"max_concurrent_positions": 2})
    b2 = pe.execute_signal(make_test_signal("momentum", SWAP, "SWAP", "LONG", 100.0, 98.0, 105.0), {})
    assert b2["status"] == "FILLED"
    accs = {x["strategy_id"]: x for x in pe.accounts()}
    assert set(accs) == {"trend_following", "momentum"}
    assert accs["momentum"]["initial_balance"] == "10000" and accs["momentum"]["currency"] == "USDT"
    perf = pe.performance()
    assert perf["summary"]["accounts"] == 2 and Decimal(perf["summary"]["total_initial"]) == Decimal("20000")


def test_swap_short_margin_fee_and_close_accounting(state):
    _setup(state)
    pe = state.paper_engine
    sig = make_test_signal("breakout", SWAP, "SWAP", "SHORT", 100.0, 105.0, 90.0)
    res = pe.execute_signal(sig, {})
    assert res["status"] == "FILLED", res
    # sizing: risk 50 / (5 * 0.01) = 1000 contracts → qty 10
    assert Decimal(res["size"]) == Decimal("10")
    # short entry sell price: 100*(1-0.0005)=99.95 → tick 0.1 ROUND_DOWN = 99.9
    assert Decimal(res["price"]) == Decimal("99.9")
    pos = pe.positions()[0]
    assert pos["side"] == "SHORT" and Decimal(pos["margin"]) == Decimal("1000")   # notional at ref price 100 / leverage 1
    acc = pe.accounts()[0]
    fee_entry = Decimal("999") * Decimal("0.0005")
    assert Decimal(acc["balance"]) == pytest.approx(Decimal("10000") - fee_entry, abs=Decimal("0.0001"))
    # mark drops to 90 → unrealized profit = (99.9 - 90) * 10 = 99
    seed_ticker(state, SWAP, 90.0, inst_type="SWAP")
    pos = pe.positions()[0]
    assert Decimal(pos["unrealized_pnl"]) == pytest.approx(Decimal("99"), abs=Decimal("0.01"))
    # tick at 90 hits TP (tp=90 → price <= tp)
    closed = pe.tick()
    assert len(closed) == 1 and closed[0]["reason"] == "TAKE_PROFIT"
    # exit buy price: 90*(1+0.0005)=90.045 → tick 0.1 ROUND_UP = 90.1
    assert Decimal(closed[0]["exit_price"]) == Decimal("90.1")
    acc = pe.accounts()[0]
    total_cash = sum(Decimal(f["cash_delta"]) for f in pe.fills())
    assert Decimal(acc["balance"]) == pytest.approx(Decimal("10000") + total_cash, abs=Decimal("0.001"))
    assert Decimal(acc["balance"]) == pytest.approx(Decimal("10000") + Decimal(closed[0]["pnl"]), abs=Decimal("0.001"))


def test_swap_funding_accrual_and_pnl_inclusion(state):
    _setup(state)
    pe = state.paper_engine
    pe.execute_signal(make_test_signal("breakout", SWAP, "SWAP", "SHORT", 100.0, 130.0, 50.0), {})
    pos = pe.positions()[0]
    from app.storage.models import PaperPosition
    with state.db.session() as s:
        row = s.get(PaperPosition, pos["id"])
        meta = __import__("json").loads(row.meta_json)
        meta["last_funding_ms"] = int(__import__("time").time() * 1000) - 9 * 3_600_000
        row.meta_json = __import__("json").dumps(meta)
        s.commit()
    with state.db.session() as s:
        orm_pos = s.get(PaperPosition, pos["id"])
    pe._apply_funding(orm_pos, Decimal("100"), Decimal("0.0001"))
    with state.db.session() as s:
        row = s.get(PaperPosition, pos["id"])
        meta = __import__("json").loads(row.meta_json)
    # short receives funding: funding_paid negative
    assert Decimal(meta["funding_paid"]) < 0
    received = -Decimal(meta["funding_paid"])
    qty0 = Decimal(pos["size"])
    assert qty0 == Decimal("1.66")
    assert received == pytest.approx(Decimal("100") * qty0 * Decimal("0.0001") * Decimal(1), abs=Decimal("0.01"))
    # second call immediately → no new boundary crossed
    pe._apply_funding(orm_pos, Decimal("100"), Decimal("0.0001"))
    with state.db.session() as s:
        meta2 = __import__("json").loads(s.get(PaperPosition, pos["id"]).meta_json)
    assert meta2["funding_paid"] == meta["funding_paid"]
    out = pe.close_position(pos["id"], price=Decimal("100"), reason="MANUAL_CLOSE")
    assert Decimal(out["funding"]) == Decimal(meta["funding_paid"])
    qty = qty0
    gross = (Decimal(out["entry_price"]) - Decimal(out["exit_price"])) * qty
    fees = qty * Decimal(out["entry_price"]) * Decimal("0.0005") + qty * Decimal(out["exit_price"]) * Decimal("0.0005")
    assert Decimal(out["pnl"]) == pytest.approx(gross - fees - Decimal(out["funding"]), abs=Decimal("0.001"))

