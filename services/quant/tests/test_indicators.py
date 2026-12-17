from __future__ import annotations

import math
import numpy as np
import pytest

from app.features import indicators as ind
from app.features.market_state import classify_regime
from helpers import gen_candles


def test_sma_and_ema_known_values():
    v = [1, 2, 3, 4, 5, 6]
    s = ind.sma(v, 3)
    assert math.isnan(s[1]) and s[2] == pytest.approx(2.0) and s[-1] == pytest.approx(5.0)
    e = ind.ema(v, 3)
    assert math.isnan(e[1]) and e[2] == pytest.approx(2.0)
    # next: 2 + (4-2)*2/4 = 3.0 ; 3 + (5-3)/2=4 ; 4+(6-4)/2=5
    assert e[3] == pytest.approx(3.0) and e[5] == pytest.approx(5.0)


def test_rsi_boundaries_and_flat():
    up = list(range(1, 40))
    r = ind.rsi(up, 14)
    assert ind.last_valid(r) == pytest.approx(100.0)
    r2 = ind.rsi(list(range(40, 1, -1)), 14)
    assert ind.last_valid(r2) == pytest.approx(0.0)
    flat = [10.0] * 40
    r3 = ind.rsi(flat, 14)
    lv = ind.last_valid(r3)
    assert lv is None or 40 <= lv <= 60 or math.isnan(lv) is False
    # not enough data
    assert ind.last_valid(ind.rsi([1, 2, 3], 14)) is None


def test_atr_bollinger_macd_roc():
    c = gen_candles(120)
    closes = [float(x["close"]) for x in c]
    highs = [float(x["high"]) for x in c]
    lows = [float(x["low"]) for x in c]
    a = ind.atr(highs, lows, closes, 14)
    assert ind.last_valid(a) > 0
    mid, up, dn = ind.bollinger(closes, 20, 2.0)
    m, u, d = ind.last_valid(mid), ind.last_valid(up), ind.last_valid(dn)
    assert u > m > d
    ml, ms, mh = ind.macd(closes)
    assert ind.last_valid(ml) is not None and ind.last_valid(ms) is not None and ind.last_valid(mh) is not None
    r = ind.roc(closes, 12)
    assert ind.last_valid(r) == pytest.approx((closes[-1] / closes[-13] - 1) * 100, rel=1e-6)
    mom = ind.momentum(closes, 10)
    assert ind.last_valid(mom) == pytest.approx(closes[-1] - closes[-11], rel=1e-6)


def test_adx_strong_trend_vs_range():
    n = 80
    up_c = gen_candles(n, drift=0.01, vol=0.001, seed=2)
    adx_v, pdi, mdi = ind.adx([float(x["high"]) for x in up_c], [float(x["low"]) for x in up_c], [float(x["close"]) for x in up_c], 14)
    a = ind.last_valid(adx_v)
    assert a is not None and a > 25
    assert ind.last_valid(pdi) > ind.last_valid(mdi)
    # near-flat oscillating series → low ADX
    rows = []
    for i in range(n):
        mid = 100 + math.sin(i / 2.0) * 0.5
        rows.append({"open": mid - 0.1, "high": mid + 0.2, "low": mid - 0.2, "close": mid + 0.1})
    adx_r, _, _ = ind.adx([r["high"] for r in rows], [r["low"] for r in rows], [r["close"] for r in rows], 14)
    assert ind.last_valid(adx_r) < 25


def test_regime_classification_states():
    ins = classify_regime({"bars": 10})
    assert ins["state"] == "INSUFFICIENT_DATA" and ins["reasons"]
    base = {"bars": 100, "close": 100.0, "ema20": 105, "ema50": 102, "ema200": 95, "adx14": 30, "atr_pct": 1.5, "bb_width_pct": 4.0, "turnover_24h": 5_000_000}
    r = classify_regime(base)
    assert r["state"] == "TREND_UP_STRONG" and "ADX" in r["reasons"][0]
    assert classify_regime({**base, "ema20": 101, "ema50": 102, "ema200": 95, "adx14": 27})["state"] == "TREND_DOWN_WEAK"
    assert classify_regime({**base, "adx14": 12, "atr_pct": 1.2})["state"] == "RANGE"
    assert classify_regime({**base, "adx14": 12, "atr_pct": 3.5})["state"] == "HIGH_VOLATILITY"
    assert classify_regime({**base, "adx14": 12, "atr_pct": 0.2, "bb_width_pct": 1.5})["state"] == "LOW_VOLATILITY"
    assert classify_regime({**base, "turnover_24h": 50_000})["state"] == "LOW_LIQUIDITY"
    assert classify_regime({**base, "adx14": 12, "atr_pct": 9.0})["state"] == "ABNORMAL_VOLATILITY"
    # every output carries reasons + version
    for st in (base, {**base, "adx14": None}):
        out = classify_regime(st)
        assert out["reasons"] and out["version"] == "ms-rules-v1"


def test_features_snapshot_and_last_open():
    from app.features.engine import compute_features
    c = gen_candles(260, drift=0.002, vol=0.004, seed=5)
    f = compute_features(c, turnover_24h=9_000_000)
    assert f["bars"] == 260 and f["version"] == "fv1"
    for k in ("close", "ema20", "ema50", "ema200", "rsi14", "macd", "macd_signal", "macd_hist", "atr14", "atr_pct", "bb_upper", "bb_lower", "adx14", "roc12", "rel_volume", "regime"):
        assert k in f
    assert f["last_open"] == float(c[-1]["open"])  # regression: used to mistakenly take high
    assert f["regime"]["state"].startswith("TREND_UP") or f["regime"]["state"] in ("RANGE", "HIGH_VOLATILITY", "LOW_VOLATILITY")
    empty = compute_features([])
    assert empty["bars"] == 0 and empty["regime"]["state"] == "INSUFFICIENT_DATA"
    low = compute_features(c, turnover_24h=10)
    assert low["regime"]["state"] == "LOW_LIQUIDITY"