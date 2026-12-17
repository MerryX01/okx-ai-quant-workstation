"""Versioned rule-based market regime classifier. Explainable: every label carries the input values that produced it."""
from __future__ import annotations

STATE_RULES_VERSION = "ms-rules-v1"

LABELS = {
    "TREND_UP_STRONG": "强趋势上涨",
    "TREND_UP_WEAK": "弱趋势上涨",
    "TREND_DOWN_STRONG": "强趋势下跌",
    "TREND_DOWN_WEAK": "弱趋势下跌",
    "RANGE": "区间震荡",
    "HIGH_VOLATILITY": "高波动",
    "LOW_VOLATILITY": "低波动",
    "LOW_LIQUIDITY": "低流动性",
    "ABNORMAL_VOLATILITY": "异常波动",
    "INSUFFICIENT_DATA": "数据不足/无法判断",
}


def classify_regime(f: dict) -> dict:
    """f expects keys: bars, close, ema20, ema50, ema200, adx14, atr_pct, bb_width_pct, turnover_24h(optional)."""
    reasons: list[str] = []
    bars = int(f.get("bars") or 0)
    close = f.get("close")
    if bars < 30 or close is None:
        return {"state": "INSUFFICIENT_DATA", "label": LABELS["INSUFFICIENT_DATA"], "reasons": [f"K 线数量不足（{bars} < 30）"], "version": STATE_RULES_VERSION}

    adx_v = f.get("adx14")
    ema20, ema50, ema200 = f.get("ema20"), f.get("ema50"), f.get("ema200")
    atr_pct = f.get("atr_pct")
    bb_width = f.get("bb_width_pct")
    turnover = f.get("turnover_24h")

    if turnover is not None and turnover < 100_000:
        reasons.append(f"24H 成交额 {turnover:,.0f} USDT < 100,000")
        return {"state": "LOW_LIQUIDITY", "label": LABELS["LOW_LIQUIDITY"], "reasons": reasons, "version": STATE_RULES_VERSION}

    if atr_pct is not None and atr_pct >= 8.0:
        reasons.append(f"ATR% = {atr_pct:.2f}% ≥ 8%（异常波动阈值）")
        return {"state": "ABNORMAL_VOLATILITY", "label": LABELS["ABNORMAL_VOLATILITY"], "reasons": reasons, "version": STATE_RULES_VERSION}

    bullish_stack = ema20 is not None and ema50 is not None and ema200 is not None and ema20 > ema50 > ema200
    bearish_stack = ema20 is not None and ema50 is not None and ema200 is not None and ema20 < ema50 < ema200
    up_bias = ema20 is not None and ema50 is not None and ema20 > ema50
    down_bias = ema20 is not None and ema50 is not None and ema20 < ema50

    if adx_v is not None and adx_v >= 25 and (bullish_stack or bearish_stack):
        state = "TREND_UP_STRONG" if bullish_stack else "TREND_DOWN_STRONG"
        reasons.append(f"ADX = {adx_v:.1f} ≥ 25 且 EMA20/50/200 {'多头' if bullish_stack else '空头'}排列")
        return {"state": state, "label": LABELS[state], "reasons": reasons, "version": STATE_RULES_VERSION}
    if adx_v is not None and adx_v >= 25 and (up_bias or down_bias):
        state = "TREND_UP_WEAK" if up_bias else "TREND_DOWN_WEAK"
        reasons.append(f"ADX = {adx_v:.1f} ≥ 25，EMA20 {'>' if up_bias else '<'} EMA50，但长期均线未完全排列")
        return {"state": state, "label": LABELS[state], "reasons": reasons, "version": STATE_RULES_VERSION}
    if adx_v is not None and adx_v >= 18 and (up_bias or down_bias):
        state = "TREND_UP_WEAK" if up_bias else "TREND_DOWN_WEAK"
        reasons.append(f"ADX = {adx_v:.1f} ∈ [18, 25)，EMA20 {'>' if up_bias else '<'} EMA50，视为弱趋势")
        return {"state": state, "label": LABELS[state], "reasons": reasons, "version": STATE_RULES_VERSION}

    # range family
    reasons.append(f"ADX = {adx_v:.1f} < 18" if adx_v is not None else "ADX 不可用")
    if atr_pct is not None and atr_pct >= 2.5:
        reasons.append(f"ATR% = {atr_pct:.2f}% ≥ 2.5%")
        return {"state": "HIGH_VOLATILITY", "label": LABELS["HIGH_VOLATILITY"], "reasons": reasons, "version": STATE_RULES_VERSION}
    if atr_pct is not None and atr_pct <= 0.35 and (bb_width is None or bb_width <= 3.0):
        reasons.append(f"ATR% = {atr_pct:.2f}% ≤ 0.35%" + (f" 且布林带宽 {bb_width:.2f}% ≤ 3%" if bb_width is not None else ""))
        return {"state": "LOW_VOLATILITY", "label": LABELS["LOW_VOLATILITY"], "reasons": reasons, "version": STATE_RULES_VERSION}
    reasons.append("无明确趋势，波动率处于常态区间")
    return {"state": "RANGE", "label": LABELS["RANGE"], "reasons": reasons, "version": STATE_RULES_VERSION}


def regime_supports(strategy_allowed_states: list[str], regime_state: str) -> bool:
    return "ALL" in strategy_allowed_states or regime_state in strategy_allowed_states