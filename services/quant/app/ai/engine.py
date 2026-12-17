"""AI Research Engine: Market Analyst / Strategy Researcher / Trade Reviewer.
- Input is always a system-built data snapshot (real cache / DB data), never free-form chat context.
- Output is validated structured JSON with as_of, evidence, risk factors, invalidation conditions and model identity.
- AI can never place orders, change risk limits, flip live mode or modify active strategies (no such code paths exist here).
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import time
import uuid
from datetime import timedelta
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, Field, ValidationError

from ..core.clock import iso, parse_iso, now_utc
from ..core.errors import AppError, NotFound, ValidationFailed
from ..storage.models import AiReport, AnomalyEvent, BacktestMetric, BacktestRun, PaperFill, PaperOrder, StrategySignal
from .provider import AIProvider, OpenAICompatibleProvider, RuleBasedProvider

log = logging.getLogger(__name__)

REPORT_TYPES = {
    "market_summary": ("market_analyst", "全市场摘要"),
    "instrument_analysis": ("market_analyst", "单币种分析"),
    "strategy_review": ("strategy_researcher", "策略复盘"),
    "trade_review": ("trade_reviewer", "交易复盘"),
    "daily": ("trade_reviewer", "日报"),
    "weekly": ("trade_reviewer", "周报"),
}


class AIReportOutput(BaseModel):
    role: str = "market_analyst"
    as_of: str
    summary: str = Field(min_length=5)
    conclusions: list[str] = Field(min_length=1)
    evidence: dict = Field(default_factory=dict)
    risk_factors: list[str] = Field(default_factory=list)
    invalidation_conditions: list[str] = Field(default_factory=list)
    confidence: Literal["low", "medium", "high"] = "low"
    confidence_note: str = "主观置信度标签，不代表统计胜率或真实概率"
    model: str = ""
    referenced_features: list[str] = Field(default_factory=list)


SCHEMA_PROMPT = """你是 OKX 个人量化工作站的只读研究分析角色。只能基于用户提供的 JSON 数据快照分析，不得虚构价格、成交量、盘口或账户数据；不得给出任何下单指令或承诺收益；confidence 只能是 low/medium/high 的主观标签，不代表胜率。
只输出一个 JSON 对象，字段：
{"role": "...", "as_of": "快照时间", "summary": "简述", "conclusions": ["结论"], "evidence": {"引用的数据字段": "值"}, "risk_factors": ["风险"], "invalidation_conditions": ["失效条件"], "confidence": "low|medium|high", "referenced_features": ["引用的特征名"]}"""


class AIEngine:
    def __init__(self, settings, db, bus, cache, registry):
        self.settings = settings
        self.db = db
        self.bus = bus
        self.cache = cache
        self.registry = registry
        self.app = None  # late-bound AppState
        self.providers: dict[str, AIProvider] = {"rule-based": RuleBasedProvider(settings.ai_model if settings.ai_model.startswith("rule-based") else "rule-based-v1")}
        api_key = os.environ.get("QUANT_AI_API_KEY", "")
        if settings.ai_base_url and api_key:
            self.providers["openai-compatible"] = OpenAICompatibleProvider(
                base_url=settings.ai_base_url, api_key=api_key, model=settings.ai_model, timeout=settings.ai_timeout,
                max_output_tokens=settings.ai_max_output_tokens,
                price_in_per_1m=Decimal(os.environ.get("QUANT_AI_PRICE_IN_PER_1M", "0")), price_out_per_1m=Decimal(os.environ.get("QUANT_AI_PRICE_OUT_PER_1M", "0")),
            )
        self.default_provider = "openai-compatible" if "openai-compatible" in self.providers else "rule-based"
        self._cache: dict[str, tuple[float, dict]] = {}
        self._last_auto_at = 0.0
        self._inst_cooldown: dict[str, float] = {}
        self._tasks: set[asyncio.Task] = set()

    def bind(self, app) -> None:
        self.app = app

    # ---- status / budget ---------------------------------------------------
    def _today_usage(self) -> tuple[int, Decimal]:
        """今日外部 LLM（计费）调用次数与费用。

        离线规则分析师 rule-based-v1 不调用任何外部服务、成本为 0，不计入 LLM 配额；
        否则后台自动生成的规则报告会很快耗尽每日上限，导致用户手动“生成报告”被 429 拒绝。
        """
        day_start = now_utc().replace(hour=0, minute=0, second=0, microsecond=0)
        with self.db.session() as s:
            rows = (
                s.query(AiReport)
                .filter(AiReport.created_at >= iso(day_start), AiReport.provider != "rule-based")
                .all()
            )
            return len(rows), sum((Decimal(r.cost_usd or "0") for r in rows), Decimal(0))

    def status(self) -> dict:
        calls, cost = self._today_usage()
        with self.db.session() as s:
            last = s.query(AiReport).order_by(AiReport.created_at.desc()).first()
        return {
            "enabled": bool(self.settings.ai_enabled),
            "provider": self.default_provider,
            "model": self.providers[self.default_provider].model,
            "available_providers": sorted(self.providers.keys()),
            "llm_configured": "openai-compatible" in self.providers,
            "mode_note": "rule-based 为离线规则分析师（非大模型）；配置 QUANT_AI_BASE_URL / QUANT_AI_MODEL / QUANT_AI_API_KEY 后启用 OpenAI 兼容模型" if self.default_provider == "rule-based" else "已配置 OpenAI 兼容模型",
            "daily_max_calls": self.settings.ai_daily_max_calls,
            "calls_today": calls,
            "cost_today_usd": str(cost.quantize(Decimal("0.0001"))),
            "daily_budget_usd": self.settings.ai_daily_budget_usd,
            "last_report_at": last.created_at if last else None,
            "ai_can_trade": False,
            "ai_can_modify_risk": False,
        }

    def _budget_guard(self) -> None:
        if not self.settings.ai_enabled:
            raise AppError("AI_DISABLED", "AI 分析功能已关闭", 403)
        calls, cost = self._today_usage()
        if calls >= self.settings.ai_daily_max_calls:
            raise AppError("AI_BUDGET_EXCEEDED", f"今日 AI 调用次数已达上限 {self.settings.ai_daily_max_calls}", 429, {"calls_today": calls})
        if cost >= Decimal(str(self.settings.ai_daily_budget_usd)):
            raise AppError("AI_BUDGET_EXCEEDED", "今日 AI 费用预算已用尽", 429, {"cost_today_usd": str(cost)})

    # ---- context building --------------------------------------------------
    async def _build_context(self, report_type: str, inst_id: str | None, strategy_id: str | None) -> dict:
        role = REPORT_TYPES[report_type][0]
        data: dict = {}
        if report_type == "market_summary":
            tickers = self.cache.all_tickers()
            scanned = [t for t in tickers if t.get("derived")]
            movers = sorted([t for t in scanned if t.get("derived")], key=lambda t: float(t["derived"].get("change_24h_pct") or 0), reverse=True)
            refs = {}
            for rid in ("BTC-USDT", "ETH-USDT", "BTC-USDT-SWAP", "ETH-USDT-SWAP"):
                t = self.cache.get_ticker(rid)
                if t:
                    refs[rid] = {"last": t["last"], "change_24h_pct": (t.get("derived") or {}).get("change_24h_pct"), "turnover_24h": (t.get("derived") or {}).get("turnover_24h")}
            with self.db.session() as s:
                anoms = s.query(AnomalyEvent).order_by(AnomalyEvent.id.desc()).limit(15).all()
                anoms_list = [{"inst_id": a.inst_id, "event_type": a.event_type, "severity": a.severity, "created_at": a.created_at} for a in anoms]
            risk = self.app.risk_engine.status() if self.app and getattr(self.app, "risk_engine", None) else {}
            strats = self.app.strategy_engine.list_strategies() if self.app and getattr(self.app, "strategy_engine", None) else []
            data = {
                "scan": self.cache.scan_meta,
                "references": refs,
                "top_gainers": [{"inst_id": t["inst_id"], "change_24h_pct": t["derived"]["change_24h_pct"], "turnover_24h": t["derived"]["turnover_24h"], "tags": t["derived"].get("anomaly_tags")} for t in movers[:8]],
                "top_losers": [{"inst_id": t["inst_id"], "change_24h_pct": t["derived"]["change_24h_pct"], "turnover_24h": t["derived"]["turnover_24h"], "tags": t["derived"].get("anomaly_tags")} for t in movers[-8:]],
                "candidates": [{"inst_id": c["inst_id"], "reasons": c["reasons"], "severity": c.get("severity")} for c in self.cache.active_candidates()[:20]],
                "recent_anomalies": anoms_list,
                "risk": {k: risk.get(k) for k in ("halted", "status", "halt_reason") if k in risk},
                "strategies": {"running": [x["strategy_id"] for x in strats if x["state"]["status"] == "running"], "paused": [x["strategy_id"] for x in strats if x["state"]["status"] != "running"]},
                "rules_version": "l1-scan-v1",
            }
        elif report_type == "instrument_analysis":
            if not inst_id:
                raise ValidationFailed("instrument_analysis 需要 inst_id")
            inst = self.cache.instruments.get(inst_id)
            if not inst:
                raise NotFound(f"品种不在首期范围内: {inst_id}")
            multi = {}
            fe = getattr(self.app, "feature_engine", None) or getattr(self.app, "features", None)
            if self.app and fe is not None:
                multi = await fe.multi_timeframe(inst_id, ["15m", "1H", "4H", "1D"])
            t = self.cache.get_ticker(inst_id) or {}
            books = self.cache.get_books(inst_id)
            ob = None
            if books:
                from ..market.orderbook import orderbook_imbalance
                ob = orderbook_imbalance(books)
            with self.db.session() as s:
                anoms = s.query(AnomalyEvent).filter_by(inst_id=inst_id).order_by(AnomalyEvent.id.desc()).limit(8).all()
                sigs = s.query(StrategySignal).filter_by(inst_id=inst_id).order_by(StrategySignal.created_at.desc()).limit(8).all()
            tf_summary = {}
            for tf, snap in (multi.get("timeframes") or {}).items():
                if "error" in snap:
                    tf_summary[tf] = {"error": snap["error"]}
                    continue
                tf_summary[tf] = {"as_of": snap.get("as_of"), "close": snap.get("close"), "regime": (snap.get("regime") or {}), "rsi14": snap.get("rsi14"), "adx14": snap.get("adx14"),
                                  "atr_pct": snap.get("atr_pct"), "rel_volume": snap.get("rel_volume"), "ema20": snap.get("ema20"), "ema50": snap.get("ema50"), "ema200": snap.get("ema200"),
                                  "macd_hist": snap.get("macd_hist"), "bb_upper": snap.get("bb_upper"), "bb_lower": snap.get("bb_lower"), "roc12": snap.get("roc12"), "bars": snap.get("bars"), "version": snap.get("version")}
            data = {
                "instrument": {k: inst.get(k) for k in ("inst_id", "inst_type", "base_ccy", "quote_ccy", "state", "tradable", "tick_sz", "lot_sz", "min_sz", "ct_val", "ct_val_ccy")},
                "ticker": {k: t.get(k) for k in ("last", "bid_px", "ask_px", "spread_bps", "turnover_24h", "vol_base_24h", "received_at_iso", "source")} if t else None,
                "derived": t.get("derived") if t else None,
                "multi_timeframe": {"summary": multi.get("summary"), "timeframes": tf_summary},
                "orderbook": ob,
                "recent_anomalies": [{"event_type": a.event_type, "severity": a.severity, "created_at": a.created_at} for a in anoms],
                "recent_signals": [{"strategy_id": x.strategy_id, "direction": x.direction, "created_at": x.created_at, "status": x.status, "valid_until": x.valid_until} for x in sigs],
            }
        elif report_type == "strategy_review":
            if not strategy_id:
                raise ValidationFailed("strategy_review 需要 strategy_id")
            detail = self.app.strategy_engine.get_detail(strategy_id)
            with self.db.session() as s:
                bt = s.query(BacktestRun).filter_by(strategy_id=strategy_id, status="completed").order_by(BacktestRun.created_at.desc()).first()
                bt_report = None
                if bt:
                    m = s.get(BacktestMetric, bt.id)
                    if m:
                        full = json.loads(m.metrics_json)
                        bt_report = {"backtest_id": bt.id, "inst_id": bt.inst_id, "bar": bt.bar, "created_at": bt.created_at, "metrics": full.get("metrics"), "splits": full.get("splits"),
                                     "quality_gates": full.get("quality_gates"), "stress": full.get("stress"), "walk_forward": (full.get("walk_forward") or {}).get("summary")}
                sigs = s.query(StrategySignal).filter_by(strategy_id=strategy_id).order_by(StrategySignal.created_at.desc()).limit(20).all()
                sig_items = [{"inst_id": x.inst_id, "direction": x.direction, "status": x.status, "created_at": x.created_at} for x in sigs]
            paper = self.app.paper_engine.performance() if self.app and getattr(self.app, "paper_engine", None) else {}
            data = {"strategy": {"strategy_id": strategy_id, "version": detail.get("version"), "name": detail.get("name"), "state": detail.get("state"), "description": detail.get("description")},
                    "latest_backtest": bt_report, "recent_signals": sig_items, "paper_performance": paper.get("strategies", {}).get(strategy_id)}
        elif report_type in ("trade_review", "daily", "weekly"):
            hours = 24 if report_type in ("trade_review", "daily") else 168
            since = iso(now_utc() - timedelta(hours=hours))
            with self.db.session() as s:
                fills = s.query(PaperFill).filter(PaperFill.ts >= since).order_by(PaperFill.id.desc()).limit(200).all()
                closed = [f for f in fills if f.realized_pnl not in ("", None) and Decimal(f.realized_pnl) != 0]
                wins = [f for f in closed if Decimal(f.realized_pnl) > 0]
                realized = sum((Decimal(f.realized_pnl) for f in closed), Decimal(0))
                fees = sum((Decimal(f.fee or "0") for f in fills), Decimal(0))
                orders = s.query(PaperOrder).filter(PaperOrder.created_at >= since).count()
            paper = self.app.paper_engine.performance() if self.app and getattr(self.app, "paper_engine", None) else {}
            risk = self.app.risk_engine.status() if self.app and getattr(self.app, "risk_engine", None) else {}
            data = {"window_hours": hours, "paper_orders": orders, "closed_trades": len(closed), "wins": len(wins), "realized_pnl": str(realized.quantize(Decimal("0.0001"))), "fees": str(fees.quantize(Decimal("0.0001"))),
                    "paper_summary": paper.get("summary"), "accounts": paper.get("accounts"), "risk": {k: risk.get(k) for k in ("status", "halted", "halt_reason", "day_pnl_pct", "max_drawdown_pct", "consecutive_losses") if k in risk}}
        else:  # pragma: no cover
            raise ValidationFailed(f"未知报告类型: {report_type}")

        snapshot_json = json.dumps({"report_type": report_type, "inst_id": inst_id, "strategy_id": strategy_id, "data": data}, ensure_ascii=False, sort_keys=True, default=str)
        snapshot_id = hashlib.sha256(snapshot_json.encode()).hexdigest()[:16]
        return {"report_type": report_type, "role": role, "as_of": iso(), "data": data, "snapshot_id": snapshot_id}

    # ---- rule-based output -------------------------------------------------
    def _rule_based_output(self, report_type: str, ctx: dict) -> dict:
        role, title = REPORT_TYPES[report_type]
        data = ctx["data"]
        as_of = ctx["as_of"]
        if report_type == "instrument_analysis":
            inst = data["instrument"]
            mtf = data["multi_timeframe"]["timeframes"]
            summary = data["multi_timeframe"]["summary"] or {}
            conclusions, risks, invalidation, refs = [], [], [], []
            for tf in ("15m", "1H", "4H", "1D"):
                snap = mtf.get(tf)
                if not snap or "error" in snap:
                    continue
                reg = snap.get("regime") or {}
                conclusions.append(f"{tf}: {reg.get('label', reg.get('state'))}（{reg.get('state')}），收盘 {snap.get('close')}，RSI {snap.get('rsi14')}，ADX {snap.get('adx14')}，ATR% {snap.get('atr_pct')}，相对成交量 {snap.get('rel_volume')}。依据：{'; '.join(reg.get('reasons') or [])}")
                refs += [f"{tf}.regime", f"{tf}.rsi14", f"{tf}.adx14", f"{tf}.atr_pct", f"{tf}.ema20", f"{tf}.ema50", f"{tf}.ema200"]
                atr_pct = snap.get("atr_pct")
                if atr_pct is not None and atr_pct >= 2.5:
                    risks.append(f"{tf} ATR% = {atr_pct}%，波动偏高，止损距离可能被放大。")
                h1 = mtf.get("1H") or {}
                if tf == "1H" and reg.get("state", "").startswith("TREND_UP"):
                    invalidation.append(f"若 1H 收盘跌破 EMA50（{h1.get('ema50')}），多头结构判断失效。")
                if tf == "1H" and reg.get("state", "").startswith("TREND_DOWN"):
                    invalidation.append(f"若 1H 收盘站上 EMA50（{h1.get('ema50')}），空头结构判断失效。")
            alignment = summary.get("alignment", "MIXED")
            conclusions.insert(0, f"多周期共振：{alignment}（看多 {summary.get('bullish', 0)} / 看空 {summary.get('bearish', 0)} / 共 {summary.get('total', 0)} 个周期）。")
            tk = data.get("ticker") or {}
            if tk.get("spread_bps") is not None and float(tk["spread_bps"] or 0) > 20:
                risks.append(f"价差 {tk['spread_bps']} bps 偏宽，短线成交成本上升。")
            for a in data.get("recent_anomalies", [])[:3]:
                risks.append(f"近期异动：{a['event_type']}（{a['severity']}，{a['created_at']}）。")
            if data.get("orderbook"):
                ob = data["orderbook"]
                conclusions.append(f"盘口（已订阅）：前几档不平衡度 {ob['imbalance']}，买卖价差 {ob['spread_bps']} bps。")
            if not invalidation:
                invalidation.append("若后续 1H K 线突破当前区间并伴随 ADX 升破 25，则当前震荡判断失效，应重新评估。")
            if not risks:
                risks.append("样本仅基于截至 as_of 的已收盘 K 线与快照，突发消息面不在模型输入内。")
            confidence = "medium" if alignment in ("BULLISH", "BEARISH") and (summary.get("total") or 0) >= 3 else "low"
            summary_text = f"{inst['inst_id']}（{inst['inst_type']}）截至 {as_of}：整体多周期方向 {alignment}，最新价 {(tk or {}).get('last', 'N/A')}。以上结论来自本地指标与状态规则版本 fv1 / ms-rules-v1。"
            evidence = {"instrument": inst["inst_id"], "ticker": tk, "derived": data.get("derived"), "timeframes": {tf: {k: v for k, v in (mtf.get(tf) or {}).items() if k in ("as_of", "close", "rsi14", "adx14", "atr_pct", "rel_volume", "regime")} for tf in mtf}}
        elif report_type == "market_summary":
            scan = data.get("scan") or {}
            refs_d = data.get("references") or {}
            gains = data.get("top_gainers") or []
            loses = data.get("top_losers") or []
            conclusions = [f"L1 扫描：覆盖 {scan.get('scanned', 0)} 个品种（规则 {scan.get('rules_version')}），上涨 {scan.get('up', 0)} / 下跌 {scan.get('down', 0)} / 震荡 {scan.get('flat', 0)}；扫描耗时 {scan.get('elapsed_ms', 'N/A')} ms，时间 {scan.get('last_scan_at')}。"]
            if refs_d:
                conclusions.append("参考行情：" + "；".join(f"{k} 最新 {v.get('last')}（24H {v.get('change_24h_pct')}%）" for k, v in refs_d.items()) + "。")
            if gains:
                conclusions.append("24H 涨幅居前：" + "，".join(f"{g['inst_id']} {g['change_24h_pct']}%" for g in gains[:5]) + "。")
            if loses:
                conclusions.append("24H 跌幅居前：" + "，".join(f"{l['inst_id']} {l['change_24h_pct']}%" for l in loses[:5]) + "。")
            cands = data.get("candidates") or []
            if cands:
                conclusions.append(f"当前 L3 异动候选 {len(cands)} 个：" + "，".join(f"{c['inst_id']}({'/'.join(c['reasons'])})" for c in cands[:6]) + "。")
            strategies = data.get("strategies") or {}
            conclusions.append(f"策略运行中：{', '.join(strategies.get('running') or []) or '无'}；已暂停：{', '.join(strategies.get('paused') or []) or '无'}。")
            risk = data.get("risk") or {}
            if risk.get("halted"):
                conclusions.append(f"风控状态：已熔断（{risk.get('halt_reason')}），禁止新的模拟开仓。")
            risks = []
            if not scan or not scan.get("last_scan_at"):
                risks.append("尚无有效 L1 扫描数据，摘要可信度低。")
            if len(cands) >= 15:
                risks.append(f"异动候选数量较多（{len(cands)}），市场波动可能放大，追高需谨慎。")
            if risk.get("halted"):
                risks.append("风控处于 RISK_HALTED 状态，任何新开仓均被拒绝。")
            if not risks:
                risks.append("全市场扫描为 24H 快照口径，不包含盘口深度与突发消息。")
            invalidation = ["市场状态每轮 L1 扫描刷新；若行情数据超过 60 秒未更新，本摘要立即失效。"]
            confidence = "medium" if scan.get("last_scan_at") and not risk.get("halted") else "low"
            summary_text = f"截至 {as_of}：全市场 {scan.get('scanned', 0)} 个 USDT 品种，涨/跌/震荡 = {scan.get('up', 0)}/{scan.get('down', 0)}/{scan.get('flat', 0)}，异动候选 {len(cands)} 个。"
            evidence = {"scan": scan, "references": refs_d, "top_gainers": gains[:5], "top_losers": loses[-5:], "candidates": cands[:10], "risk": risk}
            refs = ["scan.scanned", "scan.up", "scan.down", "scan.flat", "derived.change_24h_pct", "derived.anomaly_tags"]
        elif report_type == "strategy_review":
            st = data["strategy"]
            bt = data.get("latest_backtest")
            conclusions, risks, invalidation = [], [], []
            if bt:
                m = bt.get("metrics") or {}
                gates = (bt.get("quality_gates") or {})
                oos = (bt.get("splits") or {}).get("out_of_sample") or {}
                conclusions.append(f"最近回测（{bt['inst_id']} {bt['bar']}，{bt['created_at']}）：净收益 {m.get('net_return_pct')}%，最大回撤 {m.get('max_drawdown_pct')}%，胜率 {m.get('win_rate_pct')}%，盈利因子 {m.get('profit_factor')}，交易 {m.get('trades')} 笔。")
                conclusions.append(f"样本外（最后 20%）：净收益 {oos.get('net_return_pct')}%，交易 {oos.get('trades')} 笔，盈利因子 {oos.get('profit_factor')}，胜率 {oos.get('win_rate_pct')}%。")
                conclusions.append(f"质量门槛：{'通过观察门槛' if gates.get('passed') else '未通过观察门槛'}（{', '.join(k for k, v in (gates.get('items') or {}).items() if v is False) or '无未通过项'}）。通过仅为研究筛选结果，不代表未来盈利。")
                if gates.get("items", {}).get("oos_trades_at_least_100") is False:
                    risks.append(f"样本外交易仅 {oos.get('trades')} 笔（<100），统计显著性不足。")
                if (bt.get("stress") or {}).get("metrics", {}).get("net_return_pct", 0) <= 0:
                    risks.append("压力情景（手续费/滑点×2）下净收益不为正，策略对成本敏感。")
                wf = bt.get("walk_forward") or {}
                if wf:
                    conclusions.append(f"Walk-forward：{wf.get('windows')} 个窗口，样本外合计 {wf.get('oos_trades')} 笔，平均窗口收益 {wf.get('oos_avg_return_pct')}%。")
                if not (gates.get("items", {}).get("lookahead_passed")):
                    risks.append("前视偏差检查未通过。")
                invalidation.append("若后续回测样本外净收益转负、最大回撤超过 15%，或实盘模拟偏离回测假设（滑点/成交频率），暂停该策略模拟并重新研究。")
            else:
                conclusions.append("该策略尚无已完成的回测，无法给出量化验证结论，仅可作为研究假设。")
                risks.append("缺少回测证据，不应直接投入模拟或实盘。")
                invalidation.append("完成至少一段样本外回测后再评估。")
            paper = data.get("paper_performance") or {}
            if paper:
                conclusions.append(f"模拟盘：账户权益 {paper.get('equity')} USDT，模拟成交 {paper.get('fills', 0)} 笔，已实现盈亏 {paper.get('realized_pnl', '0')} USDT。")
            if (st.get("state") or {}).get("status") == "running":
                risks.append("策略正在模拟运行，但模拟成交不等于真实成交。")
            if not risks:
                risks.append("参数敏感性与样本外结果仅反映历史数据，不构成收益保证。")
            confidence = "medium" if bt and (bt.get("quality_gates") or {}).get("passed") else "low"
            summary_text = f"策略 {st['name']}（{st['strategy_id']} {st.get('version')}，当前状态 {(st.get('state') or {}).get('status')}）：{'已有回测证据' if bt else '尚无回测'}，{'通过' if bt and (bt.get('quality_gates') or {}).get('passed') else '未通过/缺少'}观察门槛。"
            evidence = {"strategy_id": st["strategy_id"], "state": st.get("state"), "latest_backtest": bt, "paper_performance": paper}
            refs = ["backtest.metrics", "backtest.splits", "backtest.quality_gates", "strategy.signals"]
        else:  # trade_review / daily / weekly
            hours = data.get("window_hours")
            closed, wins = data.get("closed_trades", 0), data.get("wins", 0)
            conclusions = [f"统计窗口：最近 {hours} 小时。模拟订单 {data.get('paper_orders', 0)} 笔，已平仓交易 {closed} 笔，盈利 {wins} 笔，已实现盈亏 {data.get('realized_pnl')} USDT，手续费 {data.get('fees')} USDT。"]
            if closed:
                conclusions.append(f"窗口内胜率 {wins / closed * 100:.1f}%（交易样本仅 {closed} 笔，不具统计显著性）。")
            summary_p = data.get("paper_summary") or {}
            if summary_p:
                conclusions.append(f"全部模拟账户：总权益 {summary_p.get('total_equity')} USDT，已实现盈亏 {summary_p.get('total_realized')} USDT，未实现盈亏 {summary_p.get('total_unrealized')} USDT，持仓 {summary_p.get('open_positions')} 个。")
            risk = data.get("risk") or {}
            if risk:
                conclusions.append(f"风控：{risk.get('status')}，当日盈亏 {risk.get('day_pnl_pct')}%，回撤 {risk.get('max_drawdown_pct')}%，连续亏损 {risk.get('consecutive_losses')} 次{'，原因：' + str(risk.get('halt_reason')) if risk.get('halt_reason') else ''}。")
            risks = ["模拟成交由本地撮合近似，不含真实盘口冲击与部分成交。"]
            if closed and closed < 20:
                risks.append(f"交易样本过少（{closed} 笔），业绩数字仅作记录，不构成统计结论。")
            if risk.get("halted"):
                risks.append("风控已熔断，新的模拟开仓被禁止，需人工检查后恢复。")
            invalidation = ["复盘仅对窗口内已有记录负责；出现数据缺失或断线期间不计入统计。"]
            confidence = "medium" if closed >= 20 else "low"
            summary_text = f"{title}（截至 {as_of}）：窗口 {hours} 小时内已平仓 {closed} 笔，盈亏 {data.get('realized_pnl')} USDT，风控状态 {risk.get('status', 'N/A')}。"
            evidence = {k: data.get(k) for k in ("window_hours", "paper_orders", "closed_trades", "wins", "realized_pnl", "fees", "paper_summary", "risk")}
            refs = ["paper.fills", "paper.performance", "risk.status"]
        return {
            "role": role, "as_of": as_of, "summary": summary_text, "conclusions": conclusions, "evidence": evidence,
            "risk_factors": risks, "invalidation_conditions": invalidation, "confidence": confidence,
            "confidence_note": "主观置信度标签，不代表统计胜率或真实概率", "model": self.providers["rule-based"].model, "referenced_features": refs,
            "title": title,
        }

    # ---- main entry ---------------------------------------------------------
    async def run(self, report_type: str, inst_id: str | None = None, strategy_id: str | None = None, trigger: str = "manual",
                  provider_name: str | None = None, force: bool = False) -> dict:
        if report_type not in REPORT_TYPES:
            raise ValidationFailed(f"不支持的报告类型: {report_type}", {"supported": list(REPORT_TYPES.keys())})
        if not self.settings.ai_enabled:
            raise AppError("AI_DISABLED", "AI 分析功能已关闭", 403)
        pname = provider_name or self.default_provider
        if pname not in self.providers:
            raise ValidationFailed(f"未知 AI Provider: {pname}", {"available": sorted(self.providers.keys())})
        provider = self.providers[pname]
        ctx = await self._build_context(report_type, inst_id, strategy_id)
        cache_key = f"{report_type}:{inst_id or strategy_id or ''}:{ctx['snapshot_id']}:{pname}"
        now = time.time()
        if not force and cache_key in self._cache and now - self._cache[cache_key][0] < 300:
            cached = dict(self._cache[cache_key][1])
            cached["cached"] = True
            return cached
        # 预算/调用上限只约束会花钱的外部 LLM；离线规则分析师不计费、不限次
        if not isinstance(provider, RuleBasedProvider):
            self._budget_guard()
        t0 = time.time()
        usage = {"prompt_tokens": 0, "completion_tokens": 0}
        cost = "0"
        if isinstance(provider, RuleBasedProvider):
            raw = self._rule_based_output(report_type, ctx)
            model = provider.model
        else:
            user_prompt = f"报告类型：{report_type}；角色：{ctx['role']}；as_of：{ctx['as_of']}\n" + json.dumps(ctx["data"], ensure_ascii=False, default=str)
            last_err = None
            raw = None
            for _attempt in range(2):
                try:
                    res = await provider.generate(SCHEMA_PROMPT, user_prompt, self.settings.ai_max_output_tokens)
                    usage = res.get("usage", usage)
                    cost = res.get("cost_usd", cost)
                    model = res.get("model", provider.model)
                    parsed = json.loads(res["text"])
                    parsed.setdefault("role", ctx["role"])
                    parsed.setdefault("as_of", ctx["as_of"])
                    parsed["model"] = model
                    raw = parsed
                    break
                except AppError:
                    raise
                except Exception as exc:
                    last_err = exc
            if raw is None:
                raise AppError("AI_OUTPUT_INVALID", f"AI 输出无法解析为 JSON: {type(last_err).__name__}", 502)
        try:
            validated = AIReportOutput.model_validate(raw).model_dump()
        except ValidationError as exc:
            raise AppError("AI_OUTPUT_INVALID", "AI 输出未通过结构化校验", 502, {"errors": exc.errors()[:5]})
        validated["title"] = REPORT_TYPES[report_type][1]
        report_id = uuid.uuid4().hex[:16]
        created_at = iso()
        report = {
            "report_id": report_id, "report_type": report_type, "title": REPORT_TYPES[report_type][1], "role": ctx["role"],
            "inst_id": inst_id, "strategy_id": strategy_id, "trigger": trigger, "provider": pname, "model": model,
            "input_snapshot_id": ctx["snapshot_id"], "as_of": ctx["as_of"], "created_at": created_at,
            "output": validated, "cost_usd": cost, "latency_ms": int((time.time() - t0) * 1000), "cached": False,
            "is_llm": pname != "rule-based",
        }
        with self.db.session() as s:
            s.add(AiReport(id=report_id, provider=pname, model=model, report_type=report_type, inst_id=inst_id or "", trigger=trigger,
                           input_snapshot_id=ctx["snapshot_id"], output_json=json.dumps(report, ensure_ascii=False), cost_usd=str(cost), created_at=created_at))
            s.commit()
        self._cache[cache_key] = (now, report)
        if self.bus:
            self.bus.publish("analysis.ai.completed", {"report_id": report_id, "report_type": report_type, "inst_id": inst_id, "provider": pname, "trigger": trigger})
        return report

    def list_reports(self, limit: int = 50, report_type: str | None = None, inst_id: str | None = None) -> list[dict]:
        with self.db.session() as s:
            q = s.query(AiReport)
            if report_type:
                q = q.filter_by(report_type=report_type)
            if inst_id:
                q = q.filter_by(inst_id=inst_id)
            rows = q.order_by(AiReport.created_at.desc()).limit(min(limit, 200)).all()
            out = []
            for r in rows:
                d = json.loads(r.output_json)
                d["report_id"] = r.id
                d["cached"] = False
                out.append(d)
            return out

    def get_report(self, report_id: str) -> dict:
        with self.db.session() as s:
            r = s.get(AiReport, report_id)
            if not r:
                raise NotFound(f"AI 报告不存在: {report_id}")
            d = json.loads(r.output_json)
            d["report_id"] = r.id
            return d

    # ---- event triggers (never block market / risk main loop) --------------
    def trigger_async(self, report_type: str, inst_id: str | None = None, strategy_id: str | None = None, trigger: str = "anomaly") -> None:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        task = loop.create_task(self.run(report_type, inst_id=inst_id, strategy_id=strategy_id, trigger=trigger))
        self._tasks.add(task)
        task.add_done_callback(lambda t: (self._tasks.discard(t), log.warning("auto AI report failed: %s", t.exception()) if t.exception() else None))

    def on_anomaly_event(self, event: dict) -> None:
        if not self.settings.ai_enabled:
            return
        payload = event.get("payload") or {}
        inst_id = payload.get("inst_id")
        if not inst_id:
            return
        now = time.time()
        if now - self._last_auto_at < 60 or now - self._inst_cooldown.get(inst_id, 0) < 600:
            return
        self._last_auto_at = now
        self._inst_cooldown[inst_id] = now
        self.trigger_async("instrument_analysis", inst_id=inst_id, trigger="anomaly")

    def on_signal_event(self, signal, config: dict | None = None) -> None:
        if not self.settings.ai_enabled:
            return
        now = time.time()
        if now - self._last_auto_at < 60 or now - self._inst_cooldown.get(signal.inst_id, 0) < 300:
            return
        self._last_auto_at = now
        self._inst_cooldown[signal.inst_id] = now
        self.trigger_async("instrument_analysis", inst_id=signal.inst_id, trigger="signal")