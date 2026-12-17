"""策略参数优化器（Hyperopt 风格，纯本地研究工具）。

设计参考（仅借鉴公开产品思路，未复制任何第三方源码）：
- Freqtrade Hyperopt：按目标函数搜索策略参数空间，并保留最低交易数约束；
- Jesse Optimize / Monte Carlo：鼓励样本内/样本外切分，避免只看全样本最优。

约束：
- 只搜索策略 `optimize_space()` 给出的少量关键参数；
- 每个候选参数都必须通过策略自身的 `validate_config()`；
- 用同一份历史数据、同一套手续费/滑点/资金费假设，按单次回测生成交易；
- 按 entry_ts 把交易切为样本内（训练）与样本外，结果如实展示，不保证未来收益。
"""
from __future__ import annotations

import itertools
import math
import random
import time
from decimal import Decimal

from ..core.clock import from_ms, iso
from ..market.candles import BAR_MS
from .engine import BacktestParams, run_backtest
from .metrics import compute_metrics

OBJECTIVES = {"expectancy", "win_rate", "profit_factor", "net_return_pct"}
OBJECTIVE_LABELS = {
    "expectancy": "单笔期望值（USDT）",
    "win_rate": "胜率（%）",
    "profit_factor": "盈利因子",
    "net_return_pct": "净收益率（%）",
}


def trade_stats(trades: list[dict], initial_capital: Decimal) -> dict:
    pnls = [float(t["pnl"]) for t in trades]
    n = len(pnls)
    if n == 0:
        return {"trades": 0, "win_rate_pct": 0.0, "profit_factor": None, "profit_factor_infinite": False,
                "payoff_ratio": None, "expectancy": 0.0, "net_pnl": 0.0, "net_return_pct": 0.0,
                "avg_win": 0.0, "avg_loss": 0.0, "largest_loss": 0.0}
    wins = [p for p in pnls if p > 0]
    losses = [p for p in pnls if p <= 0]
    total_wins = sum(wins)
    total_losses = sum(losses)
    pf = (total_wins / abs(total_losses)) if total_losses < 0 else None
    pf_inf = total_losses >= 0 and total_wins > 0
    avg_win = (total_wins / len(wins)) if wins else 0.0
    avg_loss = (total_losses / len(losses)) if losses else 0.0
    payoff = (avg_win / abs(avg_loss)) if losses and avg_loss < 0 and wins else None
    init = float(initial_capital) if float(initial_capital) > 0 else 1.0
    return {
        "trades": n,
        "win_rate_pct": round(len(wins) / n * 100.0, 2),
        "profit_factor": round(pf, 4) if pf is not None else None,
        "profit_factor_infinite": pf_inf,
        "payoff_ratio": round(payoff, 4) if payoff is not None else None,
        "expectancy": round(sum(pnls) / n, 4),
        "net_pnl": round(sum(pnls), 4),
        "net_return_pct": round(sum(pnls) / init * 100.0, 4),
        "avg_win": round(avg_win, 4),
        "avg_loss": round(avg_loss, 4),
        "largest_loss": round(min(losses), 4) if losses else 0.0,
    }


def objective_value(stats: dict, objective: str) -> float:
    if not stats or not stats.get("trades"):
        return -1e18
    if objective == "win_rate":
        return float(stats.get("win_rate_pct") or 0.0)
    if objective == "profit_factor":
        if stats.get("profit_factor_infinite"):
            return 999.0
        return float(stats.get("profit_factor") or 0.0)
    if objective == "net_return_pct":
        return float(stats.get("net_return_pct") or 0.0)
    return float(stats.get("expectancy") or 0.0)


def classify_candidate(full: dict, oos: dict, objective: str, min_trades: int, min_oos_trades: int) -> tuple[bool, bool, list[str]]:
    """Classify a candidate by *profit*, not by a ratio objective.

    A 90% win-rate candidate can still lose money (small wins, rare huge losses);
    therefore qualified/robust always require positive net PnL, and warnings call
    out when the chosen objective looks positive while actual profit is negative.
    """
    warnings: list[str] = []
    full_pnl = float(full.get("net_pnl") or 0.0)
    oos_pnl = float(oos.get("net_pnl") or 0.0)
    qualified = full["trades"] >= min_trades and full_pnl > 0
    robust = bool(qualified and oos["trades"] >= min_oos_trades and oos_pnl > 0)
    if full["trades"] < min_trades:
        warnings.append(f"交易数 {full['trades']} < {min_trades}，样本不足")
    elif full_pnl <= 0:
        if objective != "expectancy" and objective_value(full, objective) > 0:
            warnings.append(f"全样本净收益为负（目标 {OBJECTIVE_LABELS.get(objective, objective)} 为正不代表实际盈利）")
        else:
            warnings.append("全样本净收益为负")
    if full["trades"] > 0 and oos["trades"] == 0:
        warnings.append("样本外无交易")
    elif 0 < oos["trades"] < min_oos_trades:
        warnings.append(f"样本外仅 {oos['trades']} 笔（建议 ≥{min_oos_trades} 笔）")
    if oos["trades"] > 0 and oos_pnl <= 0:
        if objective != "expectancy" and objective_value(oos, objective) > 0:
            warnings.append("样本外净收益为负（目标值不等于实际盈利），疑似过拟合")
        else:
            warnings.append("样本外目标值为负，疑似过拟合")
    return qualified, robust, warnings


def _normalize_space(strategy, base_cfg: dict, space: dict) -> dict[str, list]:
    schema = {s["name"]: s for s in strategy.param_schema() if s.get("type") in ("int", "float")}
    if not isinstance(space, dict) or not space:
        raise ValueError("搜索空间为空：该策略没有可优化的数值参数")
    if len(space) > 6:
        raise ValueError("一次最多同时优化 6 个参数，避免组合爆炸与过拟合")
    out: dict[str, list] = {}
    for name, raw_vals in space.items():
        if name not in schema:
            raise ValueError(f"参数 {name} 不在可优化的数值参数列表中")
        if name not in base_cfg:
            raise ValueError(f"参数 {name} 不存在")
        if not isinstance(raw_vals, (list, tuple)) or not raw_vals:
            raise ValueError(f"参数 {name} 的候选值必须是非空数组")
        if len(raw_vals) > 12:
            raise ValueError(f"参数 {name} 的候选值最多 12 个")
        spec = schema[name]
        seen: set = set()
        vals: list = []
        for raw in raw_vals:
            if isinstance(raw, bool) or not isinstance(raw, (int, float)):
                raise ValueError(f"参数 {name} 的候选值必须是数值")
            val = int(raw) if spec["type"] == "int" else float(raw)
            if spec["type"] == "int" and float(raw) != int(raw):
                raise ValueError(f"参数 {name} 必须是整数")
            if "min" in spec and val < spec["min"]:
                raise ValueError(f"参数 {name}={val} 小于下限 {spec['min']}")
            if "max" in spec and val > spec["max"]:
                raise ValueError(f"参数 {name}={val} 大于上限 {spec['max']}")
            if val not in seen:
                seen.add(val)
                vals.append(val)
        if not vals:
            raise ValueError(f"参数 {name} 没有有效候选值")
        out[name] = vals
    return out


def _pick_combos(space: dict[str, list], max_evals: int, seed: int) -> tuple[list[dict], int]:
    names = list(space.keys())
    total = math.prod(len(space[n]) for n in names)
    if total <= max_evals:
        combos = [dict(zip(names, vals)) for vals in itertools.product(*(space[n] for n in names))]
        return combos, total
    if total <= 5000:
        all_combos = [dict(zip(names, vals)) for vals in itertools.product(*(space[n] for n in names))]
        picked = random.Random(seed).sample(range(len(all_combos)), max_evals)
        return [all_combos[i] for i in picked], total
    rng = random.Random(seed)
    seen: set[tuple] = set()
    combos = []
    attempts = 0
    while len(combos) < max_evals and attempts < max_evals * 50:
        attempts += 1
        key = tuple(rng.choice(space[n]) for n in names)
        if key in seen:
            continue
        seen.add(key)
        combos.append(dict(zip(names, key)))
    return combos, total


def run_optimization(strategy, base_cfg: dict, inst: dict, candles: list[dict], bar: str, bt_params: BacktestParams,
                     space: dict, objective: str = "expectancy", max_evals: int = 16, min_trades: int = 5,
                     train_ratio: float = 0.7, seed: int = 42, min_oos_trades: int = 3, top_n: int = 20) -> dict:
    """Run deterministic parameter search over `space` using the real backtest engine."""
    t0 = time.time()
    if objective not in OBJECTIVES:
        raise ValueError(f"未知优化目标: {objective}（可选 {', '.join(sorted(OBJECTIVES))}）")
    max_evals = max(1, min(int(max_evals), 60))
    min_trades = max(1, min(int(min_trades), 200))
    min_oos_trades = max(0, min(int(min_oos_trades), 50))
    train_ratio = max(0.5, min(float(train_ratio), 0.85))
    n = len(candles)
    if n < 60:
        raise ValueError("K 线数据过少，无法优化")
    split_idx = max(1, min(n - 1, int(n * train_ratio)))
    split_ts = int(candles[split_idx]["ts"])
    bar_ms = BAR_MS.get(bar, 3_600_000)
    norm_space = _normalize_space(strategy, base_cfg, space)
    combos, total_combinations = _pick_combos(norm_space, max_evals, int(seed))
    base_cfg = strategy.validate_config(base_cfg)
    inst_for_bt = dict(inst)
    inst_for_bt["_allow_short"] = bool(base_cfg.get("allow_short", True))

    def evaluate(cfg: dict) -> dict:
        res = run_backtest(strategy, cfg, inst_for_bt, candles, bar, bt_params)
        trades = res["trades"]
        full_m = compute_metrics(res["equity_curve"], trades, bt_params.initial_capital, bar_ms)
        full = trade_stats(trades, bt_params.initial_capital)
        full["net_return_pct"] = round(float(full_m.get("net_return_pct") or 0.0), 4)
        full["max_drawdown_pct"] = round(float(full_m.get("max_drawdown_pct") or 0.0), 4)
        full["sharpe"] = full_m.get("sharpe")
        train_tr = [t for t in trades if int(t.get("entry_ts", 0)) < split_ts]
        oos_tr = [t for t in trades if int(t.get("entry_ts", 0)) >= split_ts]
        train = trade_stats(train_tr, bt_params.initial_capital)
        oos = trade_stats(oos_tr, bt_params.initial_capital)
        return {"full": full, "train": train, "oos": oos, "total_score": round(objective_value(full, objective), 4)}

    baseline = evaluate(base_cfg)
    baseline["config"] = dict(base_cfg)
    baseline["score"] = baseline["total_score"]

    results: list[dict] = []
    seen_cfgs: set[tuple] = set()
    for combo in combos:
        cfg = dict(base_cfg)
        cfg.update(combo)
        try:
            cfg = strategy.validate_config(cfg)
        except Exception:
            continue
        key = tuple(cfg[k] for k in sorted(cfg.keys()))
        if key in seen_cfgs:
            continue
        seen_cfgs.add(key)
        try:
            ev = evaluate(cfg)
        except Exception:
            continue
        full, train, oos = ev["full"], ev["train"], ev["oos"]
        qualified, robust, warnings = classify_candidate(full, oos, objective, min_trades, min_oos_trades)
        changed = {k: cfg[k] for k in norm_space if cfg.get(k) != base_cfg.get(k)}
        results.append({
            "config": cfg, "changed": changed, "score": ev["total_score"], "total_score": ev["total_score"],
            "qualified": qualified, "robust": robust, "warnings": warnings,
            "full": full, "train": train, "oos": oos,
        })

    results.sort(key=lambda r: (1 if r["qualified"] else 0, 1 if r["robust"] else 0, float(r["score"]), float(r["oos"]["net_return_pct"] or 0)), reverse=True)
    for i, r in enumerate(results[:top_n], start=1):
        r["rank"] = i
    top = results[:top_n]
    best_qualified = next((r for r in top if r["qualified"]), None)
    qualified_count = sum(1 for r in results if r["qualified"])
    return {
        "strategy_id": strategy.strategy_id, "strategy_version": strategy.version,
        "inst_id": inst.get("inst_id"), "inst_type": inst.get("inst_type"), "bar": bar,
        "objective": objective, "objective_label": OBJECTIVE_LABELS[objective],
        "data": {"bars": n, "start": iso(from_ms(int(candles[0]["ts"]))), "end": iso(from_ms(int(candles[-1]["ts"])))},
        "split": {"train_ratio": round(train_ratio, 2), "split_ts": split_ts, "split_time": iso(from_ms(split_ts)),
                  "train_bars": split_idx, "oos_bars": n - split_idx},
        "space": norm_space, "total_combinations": int(total_combinations), "evaluated": len(results), "qualified": qualified_count,
        "max_evals": max_evals, "min_trades": min_trades, "min_oos_trades": min_oos_trades, "seed": int(seed),
        "qualified_rule": f"全样本交易数 ≥{min_trades} 且全样本净收益 > 0；robust 另需样本外 ≥{min_oos_trades} 笔且净收益 > 0",
        "elapsed_ms": int((time.time() - t0) * 1000),
        "baseline": baseline, "best": best_qualified, "results": top,
        "note": "参数搜索只基于所选历史区间与固定成本假设；达标与样本外提示均以净收益为准（高胜率不等于赚钱），不代表未来收益，也不会自动修改策略配置。",
    }


