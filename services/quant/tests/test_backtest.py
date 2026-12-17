from __future__ import annotations

from decimal import Decimal

import pytest

from app.backtest.engine import BacktestParams, _boundaries_between, execution_audit, run_backtest
from app.backtest.metrics import compute_metrics
from app.backtest.runner import lookahead_check
from app.core.clock import from_ms, iso
from app.core.decimals import D
from app.strategies.base import Signal, get_strategy, load_builtin_strategies, make_signal
from helpers import H1, TS0, breakout_candles, spot_inst, swap_inst

load_builtin_strategies()


class StubStrategy:
    """Fires a scripted signal at the close of the bar whose ts is in plan (once)."""

    def __init__(self, plan: dict[int, dict]):
        self.plan = plan
        self.fired: set[int] = set()

    def warmup_requirements(self):
        return {"bars": 5}

    def evaluate(self, candles, config, inst_id, inst_type, bar="1H"):
        ts = int(candles[-1]["ts"])
        p = self.plan.get(ts)
        if p is None or ts in self.fired:
            return Signal(signal_id=f"nt-{ts}", strategy_id="stub", strategy_version="0", inst_id=inst_id, inst_type=inst_type, timeframe=bar,
                          direction="NONE", signal_type="NO_TRADE", created_at=iso(from_ms(ts + H1)), valid_until=iso(from_ms(ts + H1)),
                          entry_reference="", stop_reference=None, take_profit_reference=None, evidence={}, risk_tags=[], explanation="no trade")
        self.fired.add(ts)
        return make_signal("stub", "0", inst_id, inst_type, bar, ts + H1, H1, p["direction"], "ENTRY_CANDIDATE",
                           D(str(p["entry"])), D(str(p["stop"])) if p.get("stop") is not None else None,
                           D(str(p["tp"])) if p.get("tp") is not None else None, {}, "scripted", [], 1)


def _flat_bars(n: int, price: str = "100", start_ts: int = TS0) -> list[dict]:
    return [{"ts": start_ts + i * H1, "open": price, "high": price, "low": price, "close": price, "volume": "100", "confirm": 1} for i in range(n)]


def _set_bar(bars, idx, o, h, l, c):
    bars[idx].update({"open": str(o), "high": str(h), "low": str(l), "close": str(c)})


# ---------------- timing / price rules ----------------
def test_signal_fills_at_next_bar_open_with_adverse_slippage():
    bars = _flat_bars(8)
    _set_bar(bars, 4, 101.0, 101.2, 100.8, 101.0)   # next bar open = 101
    _set_bar(bars, 5, 101.0, 106.0, 100.9, 105.5)
    bars[8 - 1] = {**bars[7], "open": "105", "high": "105", "low": "105", "close": "105"}
    plan = {bars[3]["ts"]: {"direction": "LONG", "entry": 95.0, "stop": 90.0, "tp": 130.0}}
    inst = spot_inst("BTC-USDT", tick="0.01", lot="0.0001", min_sz="0.0001")
    params = BacktestParams(initial_capital=Decimal("10000"), fee_rate_taker=Decimal("0.001"), slippage_bps=Decimal("10"), spread_bps=Decimal("0"))
    res = run_backtest(StubStrategy(plan), {"plan": plan}, inst, bars, "1H", params)
    assert len(res["trades"]) == 1
    t = res["trades"][0]
    assert t["entry_ts"] == bars[4]["ts"]            # bar AFTER signal bar
    # 101 * (1 + 0.001) = 101.101 → rounded UP to tick 0.01 = 101.11 (adverse)
    assert Decimal(t["entry_price"]) == Decimal("101.11")
    assert t["exit_reason"] == "END_OF_DATA" or t["exit_reason"] == "TAKE_PROFIT"
    audit = execution_audit(bars, res["trades"], Decimal("10"), Decimal("0"))
    assert audit == []
    # cash conservation: final equity = initial + sum(pnl)
    total_pnl = sum(Decimal(x["pnl"]) for x in res["trades"])
    assert Decimal(res["final_equity"]) == pytest.approx(Decimal("10000") + total_pnl, abs=Decimal("0.01"))


def test_same_bar_stop_and_tp_uses_stop_first_conservative():
    bars = _flat_bars(8)
    _set_bar(bars, 1, 100, 100.5, 99.5, 100)
    _set_bar(bars, 2, 100, 110, 90, 102)   # touches BOTH stop 95 and tp 105
    plan = {bars[1]["ts"]: {"direction": "LONG", "entry": 100, "stop": 95, "tp": 105}}
    inst = spot_inst(tick="0.01", lot="0.001", min_sz="0.001")
    res = run_backtest(StubStrategy(plan), {"plan": plan}, inst, bars, "1H", BacktestParams(slippage_bps=Decimal("0"), fee_rate_taker=Decimal("0")))
    t = res["trades"][0]
    assert t["exit_reason"] == "STOP_LOSS" and Decimal(t["exit_price"]) == Decimal("95")
    assert Decimal(t["pnl"]) < 0


def test_gap_through_stop_fills_at_worse_open():
    bars = _flat_bars(8)
    _set_bar(bars, 1, 100, 100.5, 99.5, 100)
    _set_bar(bars, 2, 100, 100.5, 99.0, 100)   # entry bar (opens 100, holds above stop)
    _set_bar(bars, 3, 92, 92.5, 91, 92)        # next bar gaps far below stop 95 → fill at open
    plan = {bars[1]["ts"]: {"direction": "LONG", "entry": 100, "stop": 95, "tp": 120}}
    inst = spot_inst(tick="0.01", lot="0.001", min_sz="0.001")
    res = run_backtest(StubStrategy(plan), {"plan": plan}, inst, bars, "1H", BacktestParams(slippage_bps=Decimal("0"), fee_rate_taker=Decimal("0")))
    t = res["trades"][0]
    assert t["exit_reason"] == "STOP_LOSS" and Decimal(t["exit_price"]) == Decimal("92")


def test_gap_above_tp_fills_at_open_gap_price():
    bars = _flat_bars(8)
    _set_bar(bars, 1, 100, 100.5, 99.5, 100)
    _set_bar(bars, 2, 100, 100.5, 99.0, 100)   # entry bar
    _set_bar(bars, 3, 108, 109, 107, 108)      # gaps above tp 105 → fill at open
    plan = {bars[1]["ts"]: {"direction": "LONG", "entry": 100, "stop": 95, "tp": 105}}
    inst = spot_inst(tick="0.01", lot="0.001", min_sz="0.001")
    res = run_backtest(StubStrategy(plan), {"plan": plan}, inst, bars, "1H", BacktestParams(slippage_bps=Decimal("0"), fee_rate_taker=Decimal("0")))
    t = res["trades"][0]
    assert t["exit_reason"] == "TAKE_PROFIT" and Decimal(t["exit_price"]) == Decimal("108")


def test_entry_skipped_when_open_already_beyond_stop():
    bars = _flat_bars(8)
    _set_bar(bars, 2, 90, 91, 89, 90)   # opens below stop
    plan = {bars[1]["ts"]: {"direction": "LONG", "entry": 100, "stop": 95, "tp": 120}}
    res = run_backtest(StubStrategy(plan), {"plan": plan}, spot_inst(tick="0.01", lot="0.001", min_sz="0.001"), bars, "1H", BacktestParams())
    assert res["trades"] == [] and res["skipped_entries"] == 1 and Decimal(res["final_equity"]) == Decimal("10000")


# ---------------- swap specifics ----------------
def test_swap_short_contracts_rounding_and_cash_conservation():
    bars = _flat_bars(8)
    _set_bar(bars, 2, 100, 100.5, 99.0, 100)   # entry bar at 100, stays inside [95, 105]
    _set_bar(bars, 3, 106, 107, 105.5, 106)    # gaps above stop 105 → fill at max(stop, open)=106
    _set_bar(bars, 7, 106, 106, 106, 106)
    plan = {bars[1]["ts"]: {"direction": "SHORT", "entry": 100, "stop": 105, "tp": 95}}
    inst = swap_inst("BTC-USDT-SWAP", tick="0.1", lot="10", min_sz="10", ct_val="0.01", ct_mult="1")
    params = BacktestParams(initial_capital=Decimal("10000"), fee_rate_taker=Decimal("0.0005"), slippage_bps=Decimal("5"), leverage=Decimal("2"), funding_rate_8h=Decimal("0"))
    res = run_backtest(StubStrategy(plan), {"plan": plan}, inst, bars, "1H", params)
    t = res["trades"][0]
    contracts = Decimal(t["contracts"])
    assert contracts % 10 == 0 and contracts > 0
    assert Decimal(t["qty"]) == contracts * Decimal("0.01")
    # short entry sells at open*(1 - slip) rounded DOWN to tick (adverse)
    assert Decimal(t["entry_price"]) == ((Decimal("100") * (Decimal(1) - Decimal("0.0005"))) / Decimal("0.1")).to_integral_value(rounding="ROUND_DOWN") * Decimal("0.1")
    # short exit buys back at stop*(1+slip) rounded UP to tick (adverse)
    assert t["exit_reason"] == "STOP_LOSS"
    raw_exit = Decimal("106") * (Decimal(1) + Decimal("0.0005"))
    expected_exit = (raw_exit / Decimal("0.1")).to_integral_value(rounding="ROUND_UP") * Decimal("0.1")
    assert Decimal(t["exit_price"]) == expected_exit
    total_pnl = sum(Decimal(x["pnl"]) for x in res["trades"])
    assert Decimal(res["final_equity"]) == pytest.approx(Decimal("10000") + total_pnl, abs=Decimal("0.01"))


def test_funding_rate_reduces_long_and_pays_short():
    inst = swap_inst("BTC-USDT-SWAP", tick="0.1", lot="1", min_sz="1", ct_val="0.01", ct_mult="1")
    # start at 06:00 UTC so bars cross 08:00, 16:00 → 2 boundaries per 8h
    start = TS0 + 7 * H1   # 07:00 UTC: the 07:00-08:00 bar crosses the 08:00 funding boundary
    bars = _flat_bars(10, price="100", start_ts=start)
    assert _boundaries_between(start, H1) == 1 and _boundaries_between(start + H1, H1) == 0
    plan_long = {bars[1]["ts"]: {"direction": "LONG", "entry": 100, "stop": 80, "tp": 150}}
    plan_short = {bars[1]["ts"]: {"direction": "SHORT", "entry": 100, "stop": 150, "tp": 80}}
    p0 = BacktestParams(fee_rate_taker=Decimal("0"), slippage_bps=Decimal("0"), leverage=Decimal("1"), funding_rate_8h=Decimal("0"))
    p1 = BacktestParams(fee_rate_taker=Decimal("0"), slippage_bps=Decimal("0"), leverage=Decimal("1"), funding_rate_8h=Decimal("0.001"))
    long0 = run_backtest(StubStrategy(plan_long), {"plan": plan_long}, inst, bars, "1H", p0)
    long1 = run_backtest(StubStrategy(plan_long), {"plan": plan_long}, inst, bars, "1H", p1)
    short0 = run_backtest(StubStrategy(plan_short), {"plan": plan_short}, inst, bars, "1H", p0)
    short1 = run_backtest(StubStrategy(plan_short), {"plan": plan_short}, inst, bars, "1H", p1)
    # no funding → flat price, zero fees → exactly breakeven
    assert Decimal(long0["final_equity"]) == Decimal("10000")
    assert Decimal(short0["final_equity"]) == Decimal("10000")
    # positive funding: long pays, short receives; and final cash must reflect it once (no double counting)
    assert Decimal(long1["final_equity"]) < Decimal("10000")
    assert Decimal(short1["final_equity"]) > Decimal("10000")
    assert Decimal(long1["trades"][0]["funding"]) > 0
    assert Decimal(short1["trades"][0]["funding"]) < 0
    assert Decimal(long1["final_equity"]) == pytest.approx(Decimal("10000") + sum(Decimal(t["pnl"]) for t in long1["trades"]), abs=Decimal("0.01"))
    assert Decimal(short1["final_equity"]) == pytest.approx(Decimal("10000") + sum(Decimal(t["pnl"]) for t in short1["trades"]), abs=Decimal("0.01"))


def test_spot_never_shorts_and_budget_never_negative():
    rows = breakout_candles()
    inst = spot_inst(tick="0.01", lot="0.0001", min_sz="0.0001")
    st = get_strategy("breakout")
    res = run_backtest(st, {**st.default_config(), "allow_short": True}, inst, rows, "1H", BacktestParams())
    assert all(t["direction"] == "LONG" for t in res["trades"])
    assert all(Decimal(p["cash"]) >= 0 for p in res["equity_curve"])
    assert res["trades"], "breakout should trade on synthetic breakout"
    t = res["trades"][0]
    assert Decimal(t["entry_ts"]) == rows[81]["ts"]   # signal at bar 80 close → filled bar 81 open
    assert execution_audit(rows, res["trades"], Decimal("5"), Decimal("0")) == []


# ---------------- credibility properties (real strategy) ----------------
def test_fees_reduce_net_return():
    rows = breakout_candles()
    inst = spot_inst(tick="0.01", lot="0.0001", min_sz="0.0001")
    st = get_strategy("breakout")
    cfg = st.default_config()
    zero = run_backtest(st, cfg, inst, rows, "1H", BacktestParams(fee_rate_taker=Decimal("0"), slippage_bps=Decimal("0")))
    withfee = run_backtest(st, cfg, inst, rows, "1H", BacktestParams(fee_rate_taker=Decimal("0.002"), slippage_bps=Decimal("0")))
    assert Decimal(withfee["final_equity"]) < Decimal(zero["final_equity"])
    m0 = compute_metrics(zero["equity_curve"], zero["trades"], Decimal("10000"), H1)
    m1 = compute_metrics(withfee["equity_curve"], withfee["trades"], Decimal("10000"), H1)
    assert m1["total_fees"] > 0 and m0["total_fees"] == 0
    assert m1["net_return_pct"] < m0["net_return_pct"]


def test_higher_slippage_worse_returns():
    rows = breakout_candles()
    inst = spot_inst(tick="0.01", lot="0.0001", min_sz="0.0001")
    st = get_strategy("breakout")
    cfg = st.default_config()
    low = run_backtest(st, cfg, inst, rows, "1H", BacktestParams(slippage_bps=Decimal("0"), fee_rate_taker=Decimal("0.0005")))
    high = run_backtest(st, cfg, inst, rows, "1H", BacktestParams(slippage_bps=Decimal("50"), fee_rate_taker=Decimal("0.0005")))
    assert Decimal(high["final_equity"]) < Decimal(low["final_equity"])
    assert Decimal(high["trades"][0]["entry_price"]) > Decimal(low["trades"][0]["entry_price"])
    assert Decimal(high["trades"][0]["slippage_cost"]) > Decimal(low["trades"][0]["slippage_cost"])


def test_backtest_is_deterministic():
    rows = breakout_candles()
    inst = spot_inst(tick="0.01", lot="0.0001", min_sz="0.0001")
    st = get_strategy("breakout")
    cfg = st.default_config()
    a = run_backtest(st, cfg, inst, rows, "1H", BacktestParams())
    b = run_backtest(st, cfg, inst, rows, "1H", BacktestParams())
    assert a["trades"] == b["trades"] and a["final_equity"] == b["final_equity"] and a["equity_curve"] == b["equity_curve"]


def test_lookahead_check_passes_on_real_strategy():
    rows = breakout_candles(base_n=80)
    inst = spot_inst()
    st = get_strategy("breakout")
    out = lookahead_check(st, st.default_config(), rows, "1H", inst, cut_points=(0.55, 0.7))
    assert out["passed"] is True and len(out["checks"]) >= 1
    for c in out["checks"]:
        assert c["identical_under_mutated_future"] and c["signal_ts_is_bar_close"]


def test_no_trades_after_data_cut_when_future_removed():
    """Removing all bars after a cut cannot create trades that reference timestamps beyond the cut."""
    rows = breakout_candles()
    inst = spot_inst(tick="0.01", lot="0.0001", min_sz="0.0001")
    st = get_strategy("breakout")
    cfg = st.default_config()
    cut = 85
    full = run_backtest(st, cfg, inst, rows, "1H", BacktestParams())
    prefix = run_backtest(st, cfg, inst, rows[:cut], "1H", BacktestParams())
    assert all(int(t["entry_ts"]) < rows[cut]["ts"] for t in prefix["trades"])
    if full["trades"] and prefix["trades"]:
        assert full["trades"][0]["entry_ts"] == prefix["trades"][0]["entry_ts"]
        assert full["trades"][0]["entry_price"] == prefix["trades"][0]["entry_price"]


def test_end_of_data_forces_close():
    rows = breakout_candles()
    inst = spot_inst(tick="0.01", lot="0.0001", min_sz="0.0001")
    st = get_strategy("trend_following")
    res = run_backtest(st, st.default_config(), inst, rows, "1H", BacktestParams())
    if res["trades"]:
        assert res["equity_curve"][-1]["position"] == 0
        assert Decimal(res["equity_curve"][-1]["equity"]) == Decimal(res["final_equity"])


def test_metrics_basic():
    rows = breakout_candles()
    inst = spot_inst(tick="0.01", lot="0.0001", min_sz="0.0001")
    st = get_strategy("breakout")
    res = run_backtest(st, st.default_config(), inst, rows, "1H", BacktestParams())
    m = compute_metrics(res["equity_curve"], res["trades"], Decimal("10000"), H1)
    for k in ("net_return_pct", "max_drawdown_pct", "win_rate_pct", "profit_factor", "trades", "sharpe", "monthly_returns_pct", "by_regime", "total_fees", "total_slippage", "exposure_pct", "buy_hold_return_pct"):
        assert k in m
    empty = compute_metrics([], [], Decimal("10000"), H1)
    assert empty["trades"] == 0
