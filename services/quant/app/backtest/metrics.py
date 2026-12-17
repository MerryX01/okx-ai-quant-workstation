"""Backtest performance metrics. Pure functions on equity curve + trade list."""
from __future__ import annotations

import math
from collections import defaultdict
from datetime import datetime, timezone
from decimal import Decimal

MS_PER_YEAR = 365 * 86_400_000


def _f(x) -> float:
    return float(x)


def compute_metrics(equity_curve: list[dict], trades: list[dict], initial_capital: Decimal, bar_ms: int) -> dict:
    if not equity_curve:
        return {"trades": 0, "note": "无权益曲线数据"}
    init = float(initial_capital)
    eq = [float(p["equity"]) for p in equity_curve]
    final = eq[-1]
    net_return_pct = (final / init - 1.0) * 100.0 if init > 0 else 0.0
    duration_ms = max(1, int(equity_curve[-1]["ts"]) - int(equity_curve[0]["ts"]) + bar_ms)
    years = duration_ms / MS_PER_YEAR
    annualized = ((final / init) ** (1.0 / years) - 1.0) * 100.0 if years > 0.02 and final > 0 and init > 0 else None

    # drawdown
    peak = eq[0]
    max_dd = 0.0
    dd_curve = []
    for v in eq:
        peak = max(peak, v)
        dd = (v / peak - 1.0) * 100.0 if peak > 0 else 0.0
        dd_curve.append(round(dd, 4))
        max_dd = min(max_dd, dd)

    pnls = [float(t["pnl"]) for t in trades]
    wins = [p for p in pnls if p > 0]
    losses = [p for p in pnls if p <= 0]
    total_wins = sum(wins)
    total_losses = sum(losses)
    n = len(pnls)
    win_rate = (len(wins) / n * 100.0) if n else 0.0
    avg_win = (total_wins / len(wins)) if wins else 0.0
    avg_loss = (total_losses / len(losses)) if losses else 0.0
    payoff = (avg_win / abs(avg_loss)) if avg_loss < 0 and wins else None
    if total_losses < 0:
        profit_factor = total_wins / abs(total_losses)
        pf_infinite = False
    else:
        profit_factor = None
        pf_infinite = total_wins > 0
    expectancy = (sum(pnls) / n) if n else 0.0

    # sharpe / sortino on per-bar equity returns
    rets = [(eq[i] / eq[i - 1] - 1.0) for i in range(1, len(eq)) if eq[i - 1] > 0]
    bars_per_year = MS_PER_YEAR / bar_ms
    sharpe = sortino = None
    if len(rets) > 2:
        mean_r = sum(rets) / len(rets)
        var = sum((r - mean_r) ** 2 for r in rets) / (len(rets) - 1)
        std = math.sqrt(var)
        if std > 0:
            sharpe = mean_r / std * math.sqrt(bars_per_year)
        downside = [r for r in rets if r < 0]
        if downside:
            dstd = math.sqrt(sum(r * r for r in downside) / len(downside))
            if dstd > 0:
                sortino = mean_r / dstd * math.sqrt(bars_per_year)

    exposure = sum(1 for p in equity_curve if int(p.get("position", 0)) != 0) / len(equity_curve) * 100.0
    holding_bars = [int(t.get("bars_held", 0)) for t in trades]

    # monthly returns from equity curve (equity at last bar of each month vs last bar of previous month)
    monthly: dict[str, float] = {}
    last_by_month: dict[str, float] = {}
    order: list[str] = []
    for p in equity_curve:
        m = datetime.fromtimestamp(int(p["ts"]) / 1000, tz=timezone.utc).strftime("%Y-%m")
        if m not in last_by_month:
            order.append(m)
        last_by_month[m] = float(p["equity"])
    prev_eq = init
    for m in order:
        v = last_by_month[m]
        monthly[m] = round((v / prev_eq - 1.0) * 100.0, 4) if prev_eq > 0 else 0.0
        prev_eq = v

    by_regime: dict[str, dict] = {}
    grp = defaultdict(list)
    for t in trades:
        grp[t.get("entry_regime") or "UNKNOWN"].append(t)
    for reg, items in grp.items():
        p = [float(t["pnl"]) for t in items]
        w = sum(1 for x in p if x > 0)
        by_regime[reg] = {"trades": len(p), "net_pnl": round(sum(p), 4), "win_rate_pct": round(w / len(p) * 100.0, 2) if p else 0.0}

    first_close = float(equity_curve[0].get("close") or 0)
    last_close = float(equity_curve[-1].get("close") or 0)
    buy_hold = ((last_close / first_close - 1.0) * 100.0) if first_close > 0 else None

    total_fees = sum(float(t.get("fee_entry", 0)) + float(t.get("fee_exit", 0)) for t in trades)
    total_funding = sum(float(t.get("funding", 0)) for t in trades)
    total_slippage = sum(float(t.get("slippage_cost", 0)) for t in trades)

    return {
        "initial_capital": round(init, 2),
        "final_equity": round(final, 2),
        "net_return_pct": round(net_return_pct, 4),
        "annualized_return_pct": round(annualized, 4) if annualized is not None else None,
        "max_drawdown_pct": round(abs(max_dd), 4),
        "win_rate_pct": round(win_rate, 2),
        "trades": n,
        "profit_factor": round(profit_factor, 4) if profit_factor is not None else None,
        "profit_factor_infinite": pf_infinite,
        "expectancy": round(expectancy, 4),
        "avg_win": round(avg_win, 4),
        "avg_loss": round(avg_loss, 4),
        "payoff_ratio": round(payoff, 4) if payoff is not None else None,
        "largest_loss": round(min(losses), 4) if losses else 0.0,
        "largest_win": round(max(wins), 4) if wins else 0.0,
        "sharpe": round(sharpe, 4) if sharpe is not None else None,
        "sortino": round(sortino, 4) if sortino is not None else None,
        "sharpe_note": "按每根 K 线权益收益率年化（无风险利率=0）",
        "exposure_pct": round(exposure, 2),
        "avg_holding_bars": round(sum(holding_bars) / len(holding_bars), 2) if holding_bars else 0.0,
        "total_fees": round(total_fees, 4),
        "total_funding": round(total_funding, 4),
        "total_slippage": round(total_slippage, 4),
        "monthly_returns_pct": monthly,
        "by_regime": by_regime,
        "buy_hold_return_pct": round(buy_hold, 4) if buy_hold is not None else None,
        "bars": len(equity_curve),
        "period_start": equity_curve[0].get("ts"),
        "period_end": equity_curve[-1].get("ts"),
        "drawdown_curve": dd_curve,
    }


def slice_metrics(equity_curve: list[dict], trades: list[dict], initial_capital: Decimal, bar_ms: int, start_ts: int, end_ts: int) -> dict:
    seg = [p for p in equity_curve if start_ts <= int(p["ts"]) <= end_ts]
    tr = [t for t in trades if start_ts <= int(t["entry_ts"]) <= end_ts]
    if not seg:
        return {"trades": 0, "note": "该区间无数据"}
    # rebase initial capital to equity at segment start
    base = Decimal(str(seg[0]["equity"]))
    m = compute_metrics(seg, tr, base, bar_ms)
    m.pop("drawdown_curve", None)
    return m