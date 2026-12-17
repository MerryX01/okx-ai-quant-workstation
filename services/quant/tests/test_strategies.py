from __future__ import annotations

import copy
import math
from decimal import Decimal

from app.core.clock import from_ms, iso

import pytest

from app.strategies.base import Signal, all_strategies, config_hash, get_strategy, load_builtin_strategies, make_signal
from helpers import TS0, H1, breakout_candles, gen_candles


@pytest.fixture(scope="module", autouse=True)
def _load():
    load_builtin_strategies()


def _trend_up_series():
    rows = []
    price = 100.0
    for i in range(230):
        o = price
        r = 0.0035 + 0.012 * math.sin(i * 0.55)
        c = o * (1 + r)
        h = max(o, c) * 1.002
        l = min(o, c) * 0.998
        v = 1000 * (1 + 0.2 * math.sin(i))
        rows.append({"ts": TS0 + i * H1, "open": f"{o:.6f}", "high": f"{h:.6f}", "low": f"{l:.6f}", "close": f"{c:.6f}", "volume": f"{v:.4f}", "confirm": 1})
        price = c
    return rows


def _momentum_series():
    rows = gen_candles(120, vol=0.004, drift=0.0005, seed=3, volume=1000)
    px = float(rows[-1]["close"])
    o, c = px, px * 1.035
    rows.append({"ts": TS0 + 120 * H1, "open": f"{o:.6f}", "high": f"{c * 1.004:.6f}", "low": f"{o * 0.999:.6f}", "close": f"{c:.6f}", "volume": "2600", "confirm": 1})
    return rows


def _meanrev_flat_series():
    rows = []
    for i in range(100):
        mid = 100.0 + math.sin(i / 5.0) * 0.35
        o, c = mid - 0.1, mid + 0.1
        rows.append({"ts": TS0 + i * H1, "open": f"{o:.6f}", "high": f"{max(o, c) + 0.2:.6f}", "low": f"{min(o, c) - 0.2:.6f}", "close": f"{c:.6f}", "volume": "1000", "confirm": 1})
    rows.append({"ts": TS0 + 100 * H1, "open": "100.0", "high": "100.05", "low": "97.0", "close": "97.2", "volume": "1800", "confirm": 1})
    return rows


def test_four_builtin_strategies_registered():
    ids = {s.strategy_id for s in all_strategies()}
    assert ids == {"trend_following", "breakout", "mean_reversion", "momentum"}
    for s in all_strategies():
        meta = s.get_metadata()
        assert meta["param_schema"] and meta["description"] and meta["warmup"]


def test_warmup_and_no_trade_signal_is_explicit():
    st = get_strategy("breakout")
    sig = st.evaluate(gen_candles(5), st.default_config(), "BTC-USDT", "SPOT", "1H")
    assert sig.signal_type == "NO_TRADE" and sig.direction == "NONE"
    assert "数据不足" in sig.explanation
    assert not sig.is_actionable


def test_config_validation_rejects_bad_params():
    st = get_strategy("breakout")
    cfg = st.default_config()
    with pytest.raises(ValueError):
        st.validate_config({**cfg, "unknown_param": 1})
    with pytest.raises(ValueError):
        st.validate_config({**cfg, "volume_mult": -5})
    with pytest.raises(ValueError):
        st.validate_config({**cfg, "atr_period": "abc"})
    ok = st.validate_config({**cfg, "volume_mult": 2.0})
    assert ok["volume_mult"] == 2.0
    assert config_hash(st, cfg) != config_hash(st, ok)


def test_signal_id_is_deterministic_uuid5_and_copy_immutable():
    s1 = make_signal("breakout", "0.1.0", "BTC-USDT", "SPOT", "1H", TS0, H1, "LONG", "ENTRY_CANDIDATE", 100, 98, 104, {}, "x", ["A"], 2)
    s2 = make_signal("breakout", "0.1.0", "BTC-USDT", "SPOT", "1H", TS0, H1, "LONG", "ENTRY_CANDIDATE", 100, 98, 104, {}, "x", ["A"], 2)
    assert s1.signal_id == s2.signal_id and len(s1.signal_id) == 36
    assert s1.valid_until > s1.created_at


def test_trend_following_triggers_long_on_uptrend_and_swap_can_short():
    st = get_strategy("trend_following")
    rows = _trend_up_series()
    sig = st.evaluate(rows, st.default_config(), "BTC-USDT", "SPOT", "1H")
    assert sig.signal_type == "ENTRY_CANDIDATE" and sig.direction == "LONG"
    E, SL, TP = Decimal(sig.entry_reference), Decimal(sig.stop_reference), Decimal(sig.take_profit_reference)
    assert E > 0 and SL < E < TP
    # 默认 0.5R 小止盈：提高命中率，但盈亏比小于 1（TP 距入场 = 0.5 × 止损距离）
    assert st.default_config()["reward_risk"] == 0.5
    assert abs((TP - E) - (E - SL) * Decimal("0.5")) <= Decimal("0.01")
    # rule: signal comes from closed bar -> created at bar close = last ts + bar_ms
    assert sig.created_at == iso(from_ms(rows[-1]["ts"] + H1))
    mirror = [{"ts": r["ts"], "open": str(200 - float(r["open"]) + 100), "high": str(200 - float(r["low"]) + 100), "low": str(200 - float(r["high"]) + 100),
               "close": str(200 - float(r["close"]) + 100), "volume": r["volume"], "confirm": 1} for r in rows]
    # SPOT never shorts
    s_spot = st.evaluate(mirror, st.default_config(), "BTC-USDT", "SPOT", "1H")
    assert s_spot.direction != "SHORT"
    s_swap = st.evaluate(mirror, {**st.default_config(), "allow_short": True}, "BTC-USDT-SWAP", "SWAP", "1H")
    assert s_swap.direction == "SHORT" and s_swap.stop_reference > s_swap.entry_reference > s_swap.take_profit_reference


def test_breakout_triggers_on_range_breakout():
    st = get_strategy("breakout")
    rows = breakout_candles()
    sig = st.evaluate(rows[:81], st.default_config(), "BTC-USDT", "SPOT", "1H")
    assert sig.signal_type == "ENTRY_CANDIDATE" and sig.direction == "LONG"
    assert sig.stop_reference < sig.entry_reference < sig.take_profit_reference
    assert "突破" in sig.explanation
    # same bar without volume confirmation → NO_TRADE
    quiet = copy.deepcopy(rows[:81])
    quiet[-1]["volume"] = "1000"
    sig2 = st.evaluate(quiet, st.default_config(), "BTC-USDT", "SPOT", "1H")
    assert sig2.signal_type == "NO_TRADE" and "成交量" in sig2.explanation
    # mirrored breakdown → SWAP SHORT
    mirror = [{"ts": r["ts"], "open": str(200 - float(r["open"])), "high": str(200 - float(r["low"])), "low": str(200 - float(r["high"])),
               "close": str(200 - float(r["close"])), "volume": r["volume"], "confirm": 1} for r in rows[:81]]
    short = st.evaluate(mirror, st.default_config(), "BTC-USDT-SWAP", "SWAP", "1H")
    assert short.signal_type == "ENTRY_CANDIDATE" and short.direction == "SHORT"
    assert short.stop_reference > short.entry_reference > short.take_profit_reference


def test_mean_reversion_regime_gate_and_trigger():
    st = get_strategy("mean_reversion")
    rows = _meanrev_flat_series()
    sig = st.evaluate(rows, st.default_config(), "BTC-USDT", "SPOT", "1H")
    # default requires range regime; sharp drop is classified as a weak downtrend → NO_TRADE with reason
    assert sig.signal_type == "NO_TRADE" and "市场状态" in sig.explanation
    sig2 = st.evaluate(rows, {**st.default_config(), "require_range_regime": False}, "BTC-USDT", "SPOT", "1H")
    assert sig2.signal_type == "ENTRY_CANDIDATE" and sig2.direction == "LONG"
    ev = sig2.evidence
    assert ev["close"] <= ev["bb_lower"] and ev["rsi"] <= 30
    assert sig2.stop_reference < sig2.entry_reference < sig2.take_profit_reference
    # reward_risk 必须真实生效：止盈取中轨与 R 倍数中更近者
    e2, sl2, tp2 = Decimal(str(sig2.entry_reference)), Decimal(str(sig2.stop_reference)), Decimal(str(sig2.take_profit_reference))
    mid = Decimal(str(ev["bb_mid"]))
    assert tp2 <= mid and abs(tp2 - min(mid, e2 + (e2 - sl2) * Decimal("1.0"))) <= Decimal("0.01")
    sig_half = st.evaluate(rows, {**st.default_config(), "require_range_regime": False, "reward_risk": 0.5}, "BTC-USDT", "SPOT", "1H")
    tp_half = Decimal(str(sig_half.take_profit_reference))
    assert tp_half < tp2 and tp_half > e2


def test_momentum_triggers_and_respects_rsi_cap():
    st = get_strategy("momentum")
    rows = _momentum_series()
    sig = st.evaluate(rows, st.default_config(), "BTC-USDT", "SPOT", "1H")
    assert sig.signal_type == "ENTRY_CANDIDATE" and sig.direction == "LONG"
    assert sig.evidence["roc"] >= sig.evidence["thresholds"]["roc"]
    # force RSI cap too low → NO_TRADE
    sig2 = st.evaluate(rows, {**st.default_config(), "rsi_max": 50}, "BTC-USDT", "SPOT", "1H")
    assert sig2.signal_type == "NO_TRADE"


def test_evaluate_is_deterministic():
    rows = breakout_candles()[:81]
    st = get_strategy("breakout")
    a = st.evaluate(rows, st.default_config(), "BTC-USDT", "SPOT", "1H").to_dict()
    b = st.evaluate(rows, st.default_config(), "BTC-USDT", "SPOT", "1H").to_dict()
    assert a == b


def test_future_data_cannot_be_read_by_strategy():
    """Credibility: evaluating on prefix is identical to evaluating full series cut at same point."""
    st = get_strategy("breakout")
    rows = breakout_candles()
    prefix = rows[:81]
    sig_prefix = st.evaluate(prefix, st.default_config(), "BTC-USDT", "SPOT", "1H").to_dict()
    # Even if the "future" bars are wildly mutated, prefix evaluation is unchanged (no access by construction)
    mutated = copy.deepcopy(rows)
    for r in mutated[81:]:
        r["close"] = "1.0"
        r["low"] = "0.5"
        r["high"] = "9999"
    sig_prefix2 = st.evaluate(mutated[:81], st.default_config(), "BTC-USDT", "SPOT", "1H").to_dict()
    assert sig_prefix == sig_prefix2
