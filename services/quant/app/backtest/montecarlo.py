"""Monte Carlo trade-sequence stress test (inspired by Jesse's Monte Carlo analysis).

只对已发生的逐笔净盈亏做重排/重采样，不重新计算仓位与手续费，因此用于观察
“同样一组交易，换一个发生顺序/抽样”时收益与回撤的分布，而不是收益预测。
"""
from __future__ import annotations

import random
import statistics
from decimal import Decimal

METHODS = {"shuffle", "bootstrap"}


def _percentile(sorted_vals: list[float], p: float) -> float:
    if not sorted_vals:
        return 0.0
    if len(sorted_vals) == 1:
        return sorted_vals[0]
    k = (len(sorted_vals) - 1) * p
    lo = int(k)
    hi = min(lo + 1, len(sorted_vals) - 1)
    frac = k - lo
    return sorted_vals[lo] * (1 - frac) + sorted_vals[hi] * frac


def _simulate(pnls: list[float], initial: float) -> tuple[float, float, float]:
    """Return (final_return_pct, max_drawdown_pct, min_equity)."""
    eq = initial
    peak = initial
    max_dd = 0.0
    for pnl in pnls:
        eq += pnl
        if eq > peak:
            peak = eq
        dd = (peak - eq) / peak * 100.0 if peak > 0 else 0.0
        if dd > max_dd:
            max_dd = dd
    return ((eq / initial - 1.0) * 100.0 if initial > 0 else 0.0), max_dd, eq


def run_monte_carlo(trades: list[dict], initial_capital: Decimal, simulations: int = 1000,
                    method: str = "bootstrap", seed: int = 42, ruin_dd_pct: float = 20.0) -> dict:
    method = (method or "bootstrap").lower()
    if method not in METHODS:
        raise ValueError(f"未知 Monte Carlo 方法: {method}（可选 shuffle / bootstrap）")
    simulations = max(100, min(int(simulations), 5000))
    ruin_dd_pct = max(1.0, min(float(ruin_dd_pct), 99.0))
    pnls = [float(t.get("pnl") or 0.0) for t in trades]
    n = len(pnls)
    initial = float(initial_capital)
    if n == 0 or initial <= 0:
        return {"trades": 0, "simulations": 0, "method": method, "note": "没有可用的已平仓交易，无法做 Monte Carlo 模拟"}

    actual_return, actual_dd, _ = _simulate(pnls, initial)
    rng = random.Random(int(seed))
    returns: list[float] = []
    max_dds: list[float] = []
    final_eqs: list[float] = []
    base = list(pnls)
    for _ in range(simulations):
        if method == "shuffle":
            seq = list(base)
            rng.shuffle(seq)
        else:
            seq = [base[rng.randrange(n)] for _ in range(n)]
        ret, dd, final_eq = _simulate(seq, initial)
        returns.append(ret)
        max_dds.append(dd)
        final_eqs.append(final_eq)

    returns_sorted = sorted(returns)
    dd_sorted = sorted(max_dds)
    eq_sorted = sorted(final_eqs)
    prob_profit = sum(1 for r in returns if r > 0) / simulations * 100.0
    prob_ruin = sum(1 for d in max_dds if d >= ruin_dd_pct) / simulations * 100.0

    # 简单直方图（前端用小条形展示）
    bins = 12
    lo, hi = returns_sorted[0], returns_sorted[-1]
    if hi <= lo:
        hist = [{"from": round(lo, 2), "to": round(hi, 2), "count": simulations}]
    else:
        width = (hi - lo) / bins
        counts = [0] * bins
        for r in returns:
            idx = min(bins - 1, max(0, int((r - lo) / width)))
            counts[idx] += 1
        hist = [{"from": round(lo + i * width, 3), "to": round(lo + (i + 1) * width, 3), "count": counts[i]} for i in range(bins)]

    return {
        "trades": n,
        "simulations": simulations,
        "method": method,
        "seed": int(seed),
        "ruin_dd_pct": ruin_dd_pct,
        "actual": {"final_return_pct": round(actual_return, 4), "max_drawdown_pct": round(actual_dd, 4)},
        "prob_profit_pct": round(prob_profit, 2),
        "prob_ruin_pct": round(prob_ruin, 2),
        "final_return_pct": {
            "p5": round(_percentile(returns_sorted, 0.05), 4),
            "p25": round(_percentile(returns_sorted, 0.25), 4),
            "p50": round(_percentile(returns_sorted, 0.50), 4),
            "mean": round(statistics.fmean(returns), 4),
            "p75": round(_percentile(returns_sorted, 0.75), 4),
            "p95": round(_percentile(returns_sorted, 0.95), 4),
            "min": round(returns_sorted[0], 4),
            "max": round(returns_sorted[-1], 4),
        },
        "max_drawdown_pct": {
            "p50": round(_percentile(dd_sorted, 0.50), 4),
            "p95": round(_percentile(dd_sorted, 0.95), 4),
            "worst": round(dd_sorted[-1], 4),
        },
        "final_equity": {
            "p5": round(_percentile(eq_sorted, 0.05), 2),
            "p50": round(_percentile(eq_sorted, 0.50), 2),
            "p95": round(_percentile(eq_sorted, 0.95), 2),
        },
        "histogram": hist,
        "note": "对历史逐笔净盈亏做重排/重采样，不重算仓位与手续费；仅用于压力测试，不代表未来收益。",
    }