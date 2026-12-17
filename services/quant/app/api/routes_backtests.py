from __future__ import annotations

import csv
import html
import io
import json
from decimal import Decimal
from typing import Any

from fastapi import APIRouter, Depends, Request

from ..core.errors import NotFound, ValidationFailed
from ..core.clock import iso
from ..storage.models import BacktestMetric, BacktestRun
from .common import ok, require_token, svc

router = APIRouter(prefix="/api/v1/backtests", tags=["backtests"], dependencies=[Depends(require_token)])


def _run_dict(r: BacktestRun) -> dict:
    spec = json.loads(r.params_json or "{}")
    return {"backtest_id": r.id, "strategy_id": r.strategy_id, "strategy_version": r.strategy_version, "inst_id": r.inst_id, "inst_type": r.inst_type, "bar": r.bar,
            "start_ts": r.start_ts, "end_ts": r.end_ts, "status": r.status, "progress": r.progress, "error": r.error, "created_at": r.created_at, "finished_at": r.finished_at,
            "config": spec.get("config"), "params": spec.get("params")}


@router.post("")
async def create_backtest(request: Request, payload: dict[str, Any]):
    s = svc(request)
    try:
        res = s.backtest_runner.create_run(payload)
    except ValueError as exc:
        raise ValidationFailed(str(exc))
    with s.db.session() as ses:
        row = ses.get(BacktestRun, res["backtest_id"])
        spec = json.loads(row.params_json)
        config = spec.get("config") or {}
        if payload.get("config_override") == "save_as_version":
            pass
    s.backtest_runner.start(res["backtest_id"])
    return ok(request, res)


@router.get("")
async def list_backtests(request: Request, limit: int = 50):
    s = svc(request)
    with s.db.session() as ses:
        rows = ses.query(BacktestRun).order_by(BacktestRun.created_at.desc()).limit(min(limit, 200)).all()
        items = []
        for r in rows:
            d = _run_dict(r)
            m = ses.get(BacktestMetric, r.id)
            if m:
                rep = json.loads(m.metrics_json)
                met = rep.get("metrics") or {}
                d["summary"] = {"net_return_pct": met.get("net_return_pct"), "max_drawdown_pct": met.get("max_drawdown_pct"), "win_rate_pct": met.get("win_rate_pct"),
                                "trades": met.get("trades"), "profit_factor": met.get("profit_factor"), "passed": (rep.get("quality_gates") or {}).get("passed"),
                                "oos_net_return_pct": ((rep.get("splits") or {}).get("out_of_sample") or {}).get("net_return_pct")}
            items.append(d)
    return ok(request, {"items": items})


@router.get("/{backtest_id}")
async def get_backtest(request: Request, backtest_id: str):
    s = svc(request)
    with s.db.session() as ses:
        r = ses.get(BacktestRun, backtest_id)
        if not r:
            raise NotFound(f"回测不存在: {backtest_id}")
        d = _run_dict(r)
        m = ses.get(BacktestMetric, backtest_id)
        report = json.loads(m.metrics_json) if m else None
        return ok(request, {"run": d, "report": report})


@router.post("/{backtest_id}/cancel")
async def cancel_backtest(request: Request, backtest_id: str):
    s = svc(request)
    with s.db.session() as ses:
        if not ses.get(BacktestRun, backtest_id):
            raise NotFound(f"回测不存在: {backtest_id}")
    return ok(request, {"cancelled": s.backtest_runner.cancel(backtest_id), "backtest_id": backtest_id})


@router.get("/{backtest_id}/trades")
async def backtest_trades(request: Request, backtest_id: str):
    s = svc(request)
    with s.db.session() as ses:
        m = ses.get(BacktestMetric, backtest_id)
        if not m:
            raise NotFound(f"回测结果不存在或尚未完成: {backtest_id}")
        return ok(request, {"items": json.loads(m.trades_json or "[]")})


@router.get("/{backtest_id}/equity")
async def backtest_equity(request: Request, backtest_id: str, max_points: int = 2000):
    s = svc(request)
    with s.db.session() as ses:
        m = ses.get(BacktestMetric, backtest_id)
        if not m:
            raise NotFound(f"回测结果不存在或尚未完成: {backtest_id}")
        eq = json.loads(m.equity_json or "[]")
        if len(eq) > max_points:
            step = max(1, len(eq) // max_points)
            eq = eq[::step]
        return ok(request, {"items": eq})


@router.get("/{backtest_id}/monte-carlo")
async def backtest_monte_carlo(request: Request, backtest_id: str, simulations: int = 1000, method: str = "bootstrap",
                               seed: int = 42, ruin_dd_pct: float = 20.0):
    """Monte Carlo 交易序列压力测试（参考 Jesse Monte Carlo，本地纯函数实现）。"""
    from ..backtest.montecarlo import run_monte_carlo

    s = svc(request)
    with s.db.session() as ses:
        r = ses.get(BacktestRun, backtest_id)
        m = ses.get(BacktestMetric, backtest_id)
        if not r or not m:
            raise NotFound(f"回测结果不存在或尚未完成: {backtest_id}")
        trades = json.loads(m.trades_json or "[]")
        spec = json.loads(r.params_json or "{}")
        init = Decimal(str((spec.get("params") or {}).get("initial_capital", "10000")))
    try:
        res = run_monte_carlo(trades, init, simulations=simulations, method=method, seed=seed, ruin_dd_pct=ruin_dd_pct)
    except ValueError as exc:
        raise ValidationFailed(str(exc))
    res["backtest_id"] = backtest_id
    return ok(request, res)


@router.get("/{backtest_id}/export")
async def export_backtest(request: Request, backtest_id: str, format: str = "json"):
    s = svc(request)
    with s.db.session() as ses:
        r = ses.get(BacktestRun, backtest_id)
        m = ses.get(BacktestMetric, backtest_id)
        if not r or not m:
            raise NotFound(f"回测结果不存在或尚未完成: {backtest_id}")
        report = json.loads(m.metrics_json)
        trades = json.loads(m.trades_json or "[]")
        equity = json.loads(m.equity_json or "[]")
    if format == "csv":
        buf = io.StringIO()
        fields = ["trade_id", "direction", "entry_time", "entry_price", "exit_time", "exit_price", "qty", "notional_entry", "fee_entry", "fee_exit", "funding", "slippage_cost", "pnl", "pnl_pct", "exit_reason", "bars_held", "entry_regime"]
        w = csv.DictWriter(buf, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        for t in trades:
            w.writerow(t)
        return ok(request, {"format": "csv", "filename": f"backtest_{backtest_id}_trades.csv", "content": buf.getvalue()})
    if format == "html":
        met = report.get("metrics") or {}
        rows = "".join(
            f"<tr><td>{html.escape(str(t.get('trade_id')))}</td><td>{html.escape(str(t.get('direction')))}</td><td>{html.escape(str(t.get('entry_time')))}</td><td>{html.escape(str(t.get('entry_price')))}</td>"
            f"<td>{html.escape(str(t.get('exit_time')))}</td><td>{html.escape(str(t.get('exit_price')))}</td><td>{html.escape(str(t.get('pnl')))}</td><td>{html.escape(str(t.get('exit_reason')))}</td></tr>" for t in trades)
        gates = report.get("quality_gates") or {}
        metric_rows = "".join(f"<tr><td>{html.escape(str(k))}</td><td>{html.escape(str(v))}</td></tr>" for k, v in met.items() if not isinstance(v, (dict, list)))
        content = f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><title>回测报告 {html.escape(backtest_id)}</title>
<style>body{{font-family:system-ui,'Microsoft YaHei',sans-serif;margin:32px;color:#1c2430;background:#f7f8fa}}h1{{font-size:22px}}table{{border-collapse:collapse;width:100%;margin:12px 0 28px;background:#fff}}td,th{{border:1px solid #d9dee6;padding:6px 10px;font-size:13px;text-align:left}}th{{background:#eef1f5}}.warn{{background:#fff4e5;border-left:4px solid #d97706;padding:10px 14px;margin:12px 0}}</style></head><body>
<h1>OKX 量化工作站 · 回测报告</h1>
<p>回测 ID：{html.escape(backtest_id)} ｜ 策略：{html.escape(str(report.get('strategy_id')))} {html.escape(str(report.get('strategy_version')))} ｜ 品种：{html.escape(str((report.get('data') or {}).get('inst_id')))} ｜ 周期：{html.escape(str((report.get('data') or {}).get('bar')))} ｜ 生成时间：{html.escape(iso())}</p>
<div class="warn">观察门槛：{'通过' if gates.get('passed') else '未通过'}。历史回测不代表未来表现，模拟成交不等于真实成交；本报告不承诺任何收益。数据区间 {html.escape(str((report.get('data') or {}).get('start')))} ~ {html.escape(str((report.get('data') or {}).get('end')))}，共 {html.escape(str((report.get('data') or {}).get('bars')))} 根 K 线。</div>
<h2>核心指标</h2><table><tr><th>指标</th><th>值</th></tr>{metric_rows}</table>
<h2>样本外 / Walk-forward</h2><pre style="background:#fff;padding:12px;border:1px solid #d9dee6;overflow:auto">{html.escape(json.dumps({'splits': report.get('splits'), 'walk_forward': (report.get('walk_forward') or {}).get('summary'), 'stress': report.get('stress')}, ensure_ascii=False, indent=2))}</pre>
<h2>逐笔交易（{len(trades)} 笔）</h2><table><tr><th>#</th><th>方向</th><th>入场时间</th><th>入场价</th><th>出场时间</th><th>出场价</th><th>净盈亏</th><th>原因</th></tr>{rows}</table>
</body></html>"""
        return ok(request, {"format": "html", "filename": f"backtest_{backtest_id}_report.html", "content": content})
    return ok(request, {"format": "json", "filename": f"backtest_{backtest_id}_report.json", "content": json.dumps({"report": report, "trades": trades, "equity": equity}, ensure_ascii=False, indent=2)})