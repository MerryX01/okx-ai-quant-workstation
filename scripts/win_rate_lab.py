#!/usr/bin/env python
r"""本地 K 线归档上的策略胜率实验室（横向比较用，不构成收益承诺）。

用法（在项目根目录）：
    .\services\quant\.venv\Scripts\python.exe scripts\win_rate_lab.py
    .\services\quant\.venv\Scripts\python.exe scripts\win_rate_lab.py --strategy trend_following --bars 1H 4H

说明：
- 直接读取 data/candles 下的 Parquet 归档，调用与正式回测相同的 run_backtest()。
- 使用统一的近似合约元数据，只用于公平比较不同策略/参数配置的胜率、盈利因子与期望值；
  正式收益数字请以回测中心（含真实 tick/lot/合约面值与样本切分）为准。
- 覆盖全部有足够已收盘 K 线的品种与 1H/4H 周期，避免只看单一品种过拟合。
"""
from __future__ import annotations

import argparse
import glob
import sys
import warnings
from pathlib import Path

warnings.filterwarnings("ignore")

import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
QUANT = ROOT / "services" / "quant"
sys.path.insert(0, str(QUANT))

from app.backtest.engine import BacktestParams, run_backtest  # noqa: E402
from app.backtest.metrics import compute_metrics  # noqa: E402
from app.market.candles import BAR_MS  # noqa: E402
from app.strategies.base import all_strategies, get_strategy, load_builtin_strategies  # noqa: E402

# 理论最优对照：仅用于展示“小止盈拉高胜率”的代价，不是可交易配置。
LEGACY_OVERRIDES = {
    "trend_following": {"reward_risk": 2.0},
    "mean_reversion": {"reward_risk": 6.0},  # 6R 远大于中轨距离，等价于旧版“固定等中轨”
}


def inst_meta(inst_id: str) -> dict:
    return {
        "inst_id": inst_id,
        "inst_type": "SWAP" if inst_id.endswith("-SWAP") else "SPOT",
        "tick_sz": "0.00000001",
        "lot_sz": "0.00000001",
        "min_sz": "0.00000001",
        "ct_val": "1",
        "ct_mult": "1",
        "_allow_short": True,
    }


def load_datasets(candle_root: Path, bars: tuple[str, ...]) -> list[tuple[str, str, list[dict]]]:
    out: list[tuple[str, str, list[dict]]] = []
    pattern = str(candle_root / "inst_id=*" / "bar=*" / "data.parquet")
    for p in sorted(glob.glob(pattern)):
        parts = p.replace("\\", "/").split("/")
        inst = parts[-3].split("=")[1]
        bar = parts[-2].split("=")[1]
        if bar not in bars:
            continue
        df = pd.read_parquet(p)
        if len(df) < 60:
            continue
        cols = ["ts", "open", "high", "low", "close", "volume"]
        out.append((inst, bar, df[cols].to_dict("records")))
    return out


def evaluate(strategy, cfg: dict, datasets: list[tuple[str, str, list[dict]]], params: BacktestParams) -> dict:
    trades: list[dict] = []
    returns: list[float] = []
    warm = max(int(strategy.warmup_requirements().get("bars", 210)) + 40, 120)
    used = 0
    for inst, bar, candles in datasets:
        if len(candles) < warm:
            continue
        res = run_backtest(strategy, strategy.validate_config(cfg), inst_meta(inst), candles, bar, params)
        trades += res["trades"]
        m = compute_metrics(res["equity_curve"], res["trades"], params.initial_capital, BAR_MS[bar])
        returns.append(float(m["net_return_pct"] or 0))
        used += 1
    pnls = [float(t["pnl"]) for t in trades]
    wins = [x for x in pnls if x > 0]
    losses = [x for x in pnls if x <= 0]
    gross_win, gross_loss = sum(wins), sum(losses)
    pf = (gross_win / abs(gross_loss)) if gross_loss < 0 and gross_win > 0 else None
    return {
        "datasets": used,
        "trades": len(pnls),
        "win_rate": (len(wins) / len(pnls) * 100.0) if pnls else 0.0,
        "profit_factor": pf,
        "expectancy": (sum(pnls) / len(pnls)) if pnls else 0.0,
        "avg_return": (sum(returns) / len(returns)) if returns else 0.0,
        "tp": sum(1 for t in trades if t["exit_reason"] == "TAKE_PROFIT"),
        "sl": sum(1 for t in trades if t["exit_reason"] == "STOP_LOSS"),
    }


def fmt_row(label: str, r: dict) -> str:
    pf = f"{r['profit_factor']:.2f}" if r["profit_factor"] is not None else "  — "
    return (
        f"{label:30s} sets={r['datasets']:2d} trades={r['trades']:3d} "
        f"win={r['win_rate']:5.1f}% PF={pf} exp={r['expectancy']:7.2f} avg_ret={r['avg_return']:6.2f}% TP/SL={r['tp']}/{r['sl']}"
    )


def main() -> None:
    ap = argparse.ArgumentParser(description="本地归档策略胜率实验室")
    ap.add_argument("--root", default=str(ROOT / "data" / "candles"), help="Parquet 归档目录")
    ap.add_argument("--bars", nargs="+", default=["1H", "4H"], choices=["1H", "4H"])
    ap.add_argument("--strategy", action="append", help="只跑指定 strategy_id（可重复）")
    ap.add_argument("--legacy", action="store_true", help="同时输出旧默认参数对照")
    args = ap.parse_args()

    load_builtin_strategies()
    datasets = load_datasets(Path(args.root), tuple(args.bars))
    params = BacktestParams()
    strategies = [get_strategy(s) for s in args.strategy] if args.strategy else all_strategies()
    print(f"归档数据集: {len(datasets)} 个（bars={','.join(args.bars)}）")
    print("-" * 110)
    for st in strategies:
        cfg = st.default_config()
        if args.legacy and st.strategy_id in LEGACY_OVERRIDES:
            old = st.validate_config({**cfg, **LEGACY_OVERRIDES[st.strategy_id]})
            print(fmt_row(f"[old] {st.strategy_id}", evaluate(st, old, datasets, params)))
        print(fmt_row(f"[new] {st.strategy_id}", evaluate(st, cfg, datasets, params)))


if __name__ == "__main__":
    main()