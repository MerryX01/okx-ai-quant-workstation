from __future__ import annotations

import asyncio
import time
from typing import Any

from fastapi import APIRouter, Depends, Request

from ..core.errors import NotFound, ValidationFailed
from ..storage.models import StrategySignal
from .common import ok, require_token, svc

router = APIRouter(prefix="/api/v1/strategies", tags=["strategies"], dependencies=[Depends(require_token)])


@router.get("")
async def list_strategies(request: Request):
    s = svc(request)
    return ok(request, {"items": s.strategy_engine.list_strategies(), "execution_mode": "RESEARCH_AND_PAPER_ONLY", "live_allowed": False})


@router.get("/{strategy_id}")
async def get_strategy(request: Request, strategy_id: str):
    s = svc(request)
    try:
        return ok(request, s.strategy_engine.get_detail(strategy_id))
    except KeyError:
        raise NotFound(f"策略不存在: {strategy_id}")


@router.post("")
async def create_strategy(request: Request, payload: dict[str, Any]):
    """首期策略为内置研究策略：POST 用于为内置策略创建/更新配置版本。"""
    s = svc(request)
    sid = payload.get("strategy_id")
    if not sid:
        raise ValidationFailed("需要 strategy_id")
    try:
        state = s.strategy_engine.update_config(sid, config=payload.get("config"), timeframe=payload.get("timeframe"), inst_ids=payload.get("inst_ids"))
    except KeyError:
        raise NotFound(f"策略不存在: {sid}")
    except ValueError as exc:
        raise ValidationFailed(str(exc))
    return ok(request, state)


@router.put("/{strategy_id}/config")
async def update_config(request: Request, strategy_id: str, payload: dict[str, Any]):
    s = svc(request)
    try:
        state = s.strategy_engine.update_config(strategy_id, config=payload.get("config"), timeframe=payload.get("timeframe"), inst_ids=payload.get("inst_ids"))
    except KeyError:
        raise NotFound(f"策略不存在: {strategy_id}")
    except ValueError as exc:
        raise ValidationFailed(str(exc))
    return ok(request, state)


@router.post("/{strategy_id}/start")
async def start_strategy(request: Request, strategy_id: str):
    s = svc(request)
    try:
        state = s.strategy_engine.start(strategy_id)
    except KeyError:
        raise NotFound(f"策略不存在: {strategy_id}")
    s.paper_engine.ensure_account(strategy_id)
    return ok(request, {**state, "execution_mode": "RESEARCH_AND_PAPER_ONLY", "note": "仅启动研究与本地模拟运行，不会向任何交易所发送订单"})


@router.post("/{strategy_id}/pause")
async def pause_strategy(request: Request, strategy_id: str):
    s = svc(request)
    try:
        state = s.strategy_engine.pause(strategy_id)
    except KeyError:
        raise NotFound(f"策略不存在: {strategy_id}")
    return ok(request, state)


@router.get("/{strategy_id}/signals")
async def strategy_signals(request: Request, strategy_id: str, limit: int = 100, status: str | None = None):
    s = svc(request)
    try:
        s.strategy_engine.get_state(strategy_id)
    except KeyError:
        raise NotFound(f"策略不存在: {strategy_id}")
    return ok(request, {"items": s.strategy_engine.signals(strategy_id, limit=limit, status=status)})


@router.get("/{strategy_id}/performance")
async def strategy_performance(request: Request, strategy_id: str):
    s = svc(request)
    try:
        state = s.strategy_engine.get_state(strategy_id)
    except KeyError:
        raise NotFound(f"策略不存在: {strategy_id}")
    from datetime import timedelta
    from ..core.clock import iso, now_utc
    since = iso(now_utc() - timedelta(hours=24))
    with s.db.session() as ses:
        sigs = ses.query(StrategySignal).filter_by(strategy_id=strategy_id).all()
        total = len(sigs)
        active = sum(1 for x in sigs if x.status == "ACTIVE")
        expired = sum(1 for x in sigs if x.status == "EXPIRED")
        last24 = sum(1 for x in sigs if x.created_at >= since)
        longs = sum(1 for x in sigs if x.direction == "LONG")
        shorts = sum(1 for x in sigs if x.direction == "SHORT")
    perf = s.paper_engine.performance()
    return ok(request, {"strategy_id": strategy_id, "state": state, "signals": {"total": total, "active": active, "expired": expired, "last_24h": last24, "long": longs, "short": shorts},
                        "paper": perf["strategies"].get(strategy_id), "note": "信号统计来自真实策略评估记录；模拟绩效来自该策略独立虚拟子账户。"})


@router.post("/{strategy_id}/evaluate")
async def evaluate_strategy(request: Request, strategy_id: str, payload: dict[str, Any]):
    s = svc(request)
    inst_id = payload.get("inst_id")
    if not inst_id:
        raise ValidationFailed("需要 inst_id")
    s.registry.get(inst_id)
    try:
        res = await s.strategy_engine.evaluate(strategy_id, inst_id, timeframe=payload.get("timeframe"), persist=bool(payload.get("persist", False)))
    except KeyError:
        raise NotFound(f"策略不存在: {strategy_id}")
    return ok(request, res)


@router.post("/{strategy_id}/optimize")
async def optimize_strategy(request: Request, strategy_id: str, payload: dict[str, Any]):
    """策略参数优化（类似 Freqtrade Hyperopt / Jesse Optimize）：只搜索候选参数，不改动当前配置。"""
    from ..backtest.engine import BacktestParams
    from ..backtest.optimizer import run_optimization
    from ..core.audit import write_audit
    from ..core.decimals import D
    from ..market.candles import BAR_MS
    from ..strategies.base import get_strategy

    s = svc(request)
    try:
        strategy = get_strategy(strategy_id)
    except KeyError:
        raise NotFound(f"策略不存在: {strategy_id}")
    inst_id = str(payload.get("inst_id") or "").strip().upper()
    if not inst_id:
        raise ValidationFailed("需要 inst_id")
    try:
        inst = dict(s.registry.get(inst_id))
    except KeyError:
        raise ValidationFailed(f"未知品种: {inst_id}")
    state = s.strategy_engine.get_state(strategy_id)
    try:
        bar = s.registry.validate_bar(payload.get("bar") or state.get("timeframe") or "1H")
    except ValueError as exc:
        raise ValidationFailed(str(exc))
    try:
        bars = max(120, min(int(payload.get("bars") or 500), 2000))
        initial_capital = D(payload.get("initial_capital", "10000"))
        fee_rate = D(payload.get("fee_rate_taker", "0.0005"))
        slippage_bps = D(payload.get("slippage_bps", "5"))
        spread_bps = D(payload.get("spread_bps", "0"))
        position_pct = D(payload.get("position_pct", "1.0"))
        leverage = D(payload.get("leverage", "1"))
        funding_rate = D(payload.get("funding_rate_8h", "0.0001"))
    except Exception as exc:
        raise ValidationFailed(f"回测参数无效: {exc}")
    if fee_rate < 0 or slippage_bps < 0 or spread_bps < 0 or funding_rate < 0:
        raise ValidationFailed("费率/滑点/资金费不能为负")
    if position_pct <= 0 or position_pct > 1:
        raise ValidationFailed("position_pct 必须在 (0, 1] 区间")
    if leverage < 1 or leverage > 5:
        raise ValidationFailed("leverage 必须在 [1, 5] 区间（首期保守限制）")
    if inst["inst_type"] == "SPOT" and leverage != 1:
        raise ValidationFailed("现货回测杠杆只能为 1")

    bar_ms = BAR_MS[bar]
    end_ms = int(time.time() * 1000)
    start_ms = end_ms - bars * bar_ms
    try:
        await s.candle_service.sync_latest(inst_id, bar, 300)
        rows = await s.candle_service.load_range(inst_id, bar, max(0, start_ms - 5 * bar_ms), end_ms)
    except Exception as exc:
        raise ValidationFailed(f"历史 K 线加载失败: {exc}")
    now_ms = int(time.time() * 1000)
    candles = [c for c in rows if int(c.get("confirm", 1)) == 1 and int(c["ts"]) + bar_ms <= now_ms]
    warm = int(strategy.warmup_requirements().get("bars", 210))
    if len(candles) < warm + 40:
        raise ValidationFailed(f"历史数据不足：仅取得 {len(candles)} 根已收盘 {bar} K 线，优化至少需要 {warm + 40} 根")

    cfg = s.strategy_engine.get_active_config(strategy_id)
    inst_for_bt = dict(inst)
    inst_for_bt["_allow_short"] = bool(cfg.get("allow_short", True))
    bt_params = BacktestParams(initial_capital=initial_capital, fee_rate_taker=fee_rate, slippage_bps=slippage_bps,
                               spread_bps=spread_bps, position_pct=position_pct, leverage=leverage, funding_rate_8h=funding_rate)
    space = payload.get("space") or strategy.optimize_space(cfg)
    try:
        res = await asyncio.to_thread(
            run_optimization, strategy, cfg, inst_for_bt, candles, bar, bt_params, space,
            objective=str(payload.get("objective") or "expectancy"),
            max_evals=int(payload.get("max_evals") or 16),
            min_trades=int(payload.get("min_trades") or 5),
            train_ratio=float(payload.get("train_ratio") or 0.7),
            seed=int(payload.get("seed") or 42),
            min_oos_trades=int(payload.get("min_oos_trades") or 3),
        )
    except ValueError as exc:
        raise ValidationFailed(str(exc))
    with s.db.session() as ses:
        write_audit(ses, "user", "strategy.optimize", strategy_id, None, {
            "inst_id": inst_id, "bar": bar, "bars": len(candles), "objective": res["objective"],
            "evaluated": res["evaluated"], "qualified": res["qualified"],
            "best_changed": (res.get("best") or {}).get("changed"),
        })
        ses.commit()
    return ok(request, res)