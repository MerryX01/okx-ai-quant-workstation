from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, Depends, Request

from ..core.errors import NotFound, ValidationFailed
from ..market.orderbook import orderbook_imbalance
from ..storage.models import AnomalyEvent
from .common import ok, require_token, svc

router = APIRouter(prefix="/api/v1/analysis", tags=["analysis"], dependencies=[Depends(require_token)])

DETAIL_TIMEFRAMES = ["15m", "1H", "4H", "1D"]


@router.get("/market-state")
async def market_state(request: Request):
    s = svc(request)
    tickers = [t for t in s.cache.all_tickers() if t.get("derived") and t["inst_id"] in s.cache.instruments]
    movers = sorted(tickers, key=lambda t: float(t["derived"].get("change_24h_pct") or 0), reverse=True)
    refs = []
    for rid in ("BTC-USDT", "ETH-USDT", "BTC-USDT-SWAP", "ETH-USDT-SWAP"):
        t = s.cache.get_ticker(rid)
        if t:
            refs.append({"inst_id": rid, "last": t.get("last"), "change_24h_pct": (t.get("derived") or {}).get("change_24h_pct"),
                         "turnover_24h": (t.get("derived") or {}).get("turnover_24h"), "stale": s.cache.is_ticker_stale(rid), "received_at": t.get("received_at_iso")})
    with s.db.session() as ses:
        anoms = ses.query(AnomalyEvent).order_by(AnomalyEvent.id.desc()).limit(15).all()
        anom_items = [{"id": a.id, "inst_id": a.inst_id, "event_type": a.event_type, "severity": a.severity, "payload": json.loads(a.payload_json or "{}"), "created_at": a.created_at} for a in anoms]
    reports = s.ai_engine.list_reports(limit=1, report_type="market_summary")
    latest_ai = reports[0] if reports else None
    strats = s.strategy_engine.list_strategies()
    perf = s.paper_engine.performance()
    risk = s.risk_engine.status()
    scan = s.cache.scan_meta
    return ok(request, {
        "scan": scan,
        "distribution": {"up": scan.get("up", 0), "down": scan.get("down", 0), "flat": scan.get("flat", 0)},
        "references": refs,
        "candidates": s.cache.active_candidates(),
        "top_gainers": [{"inst_id": t["inst_id"], "change_24h_pct": t["derived"]["change_24h_pct"], "last": t.get("last")} for t in movers[:6]],
        "top_losers": [{"inst_id": t["inst_id"], "change_24h_pct": t["derived"]["change_24h_pct"], "last": t.get("last")} for t in movers[-6:][::-1]],
        "anomalies_recent": anom_items,
        "latest_ai_summary": {"report_id": latest_ai["report_id"], "created_at": latest_ai["created_at"], "trigger": latest_ai.get("trigger"), "provider": latest_ai.get("provider"),
                              "summary": (latest_ai.get("output") or {}).get("summary"), "confidence": (latest_ai.get("output") or {}).get("confidence")} if latest_ai else None,
        "strategies": {"running": sum(1 for x in strats if x["state"]["status"] == "running"), "paused": sum(1 for x in strats if x["state"]["status"] != "running"), "total": len(strats)},
        "paper_today_pnl": perf["summary"]["total_realized"], "paper_equity": perf["summary"]["total_equity"], "paper_unrealized": perf["summary"]["total_unrealized"],
        "risk": {"status": risk["status"], "halted": risk["halted"], "halt_reason": risk["halt_reason"]},
        "watchlist_count": len(s.cache.watchlist_ids()), "universe_count": len(s.cache.instruments),
        "ws": s.ws_manager.status(),
    })


@router.get("/instruments/{inst_id}")
async def instrument_analysis(request: Request, inst_id: str, tf: str | None = None):
    s = svc(request)
    inst = s.registry.get(inst_id)
    ticker = s.cache.get_ticker(inst_id)
    tfs = [tf] if tf else DETAIL_TIMEFRAMES
    for t in tfs:
        s.registry.validate_bar(t)
    features = {}
    for t in tfs:
        try:
            features[t] = await s.feature_engine.analyze(inst_id, t, persist=False)
        except Exception as exc:
            features[t] = {"inst_id": inst_id, "timeframe": t, "error": str(getattr(exc, "message", exc))}
    summary = None
    if len(tfs) > 1:
        bull = sum(1 for r in features.values() if (r.get("regime") or {}).get("state", "").startswith("TREND_UP"))
        bear = sum(1 for r in features.values() if (r.get("regime") or {}).get("state", "").startswith("TREND_DOWN"))
        summary = {"bullish": bull, "bearish": bear, "total": len([r for r in features.values() if "error" not in r]),
                   "alignment": "BULLISH" if bull > bear and bull >= 2 else ("BEARISH" if bear > bull and bear >= 2 else "MIXED")}
    books = s.cache.get_books(inst_id)
    with s.db.session() as ses:
        anoms = ses.query(AnomalyEvent).filter_by(inst_id=inst_id).order_by(AnomalyEvent.id.desc()).limit(20).all()
        anom_items = [{"id": a.id, "event_type": a.event_type, "severity": a.severity, "payload": json.loads(a.payload_json or "{}"), "created_at": a.created_at} for a in anoms]
    pos = [p for p in s.paper_engine.positions() if p["inst_id"] == inst_id]
    return ok(request, {
        "inst_id": inst_id, "instrument": inst, "ticker": ({k: v for k, v in ticker.items() if k != "raw"} if ticker else None),
        "stale": s.cache.is_ticker_stale(inst_id),
        "features": features, "multi_timeframe_summary": summary,
        "orderbook": {"subscribed": bool(books), "books": {"ts": books.get("ts"), "bids": (books.get("bids") or [])[:12], "asks": (books.get("asks") or [])[:12], "received_at": books.get("received_at_iso")} if books else None,
                      "imbalance": orderbook_imbalance(books) if books else None},
        "anomalies": anom_items,
        "signals_conflict": s.strategy_engine.recent_conflicts(inst_id),
        "paper_positions": pos,
        "candidate": next((c for c in s.cache.active_candidates() if c["inst_id"] == inst_id), None),
    })


@router.get("/anomalies")
async def anomalies(request: Request, inst_id: str | None = None, event_type: str | None = None, severity: str | None = None, limit: int = 100):
    s = svc(request)
    with s.db.session() as ses:
        q = ses.query(AnomalyEvent)
        if inst_id:
            q = q.filter_by(inst_id=inst_id)
        if event_type:
            q = q.filter_by(event_type=event_type)
        if severity:
            q = q.filter_by(severity=severity)
        rows = q.order_by(AnomalyEvent.id.desc()).limit(min(limit, 500)).all()
        items = [{"id": r.id, "inst_id": r.inst_id, "event_type": r.event_type, "severity": r.severity, "payload": json.loads(r.payload_json or "{}"), "created_at": r.created_at} for r in rows]
    return ok(request, {"items": items, "active_candidates": s.cache.active_candidates()})


@router.post("/scan")
async def trigger_scan(request: Request, payload: dict[str, Any] | None = None):
    s = svc(request)
    payload = payload or {}
    scope = payload.get("scope") or "all"
    timeframes = payload.get("timeframes") or ["15m", "1H", "4H", "1D"]
    for t in timeframes:
        s.registry.validate_bar(t)
    if scope == "all":
        res = await s.market_engine.scan_once()
        return ok(request, {"scope": "all", "scan": res})
    if scope == "watchlist":
        ids = sorted(s.cache.watchlist_ids())
    elif scope == "candidates":
        ids = sorted(s.cache.candidate_ids())
    elif scope == "instrument":
        inst_id = payload.get("inst_id")
        if not inst_id:
            raise ValidationFailed("scope=instrument 需要 inst_id")
        s.registry.get(inst_id)
        ids = [inst_id]
    else:
        raise ValidationFailed("scope 仅支持 all / watchlist / candidates / instrument")
    done, errors = [], []
    for iid in ids:
        for tf in (timeframes if scope != "instrument" else (payload.get("timeframes") or [payload.get("tf") or "1H"])):
            try:
                snap = await s.feature_engine.analyze(iid, tf, persist=True)
                done.append({"inst_id": iid, "timeframe": tf, "regime": (snap.get("regime") or {}).get("state"), "as_of": snap.get("as_of")})
            except Exception as exc:
                errors.append({"inst_id": iid, "timeframe": tf, "error": str(getattr(exc, "message", exc))})
    return ok(request, {"scope": scope, "evaluated": len(done), "items": done, "errors": errors[:10]})


@router.post("/ai/run")
async def ai_run(request: Request, payload: dict[str, Any]):
    s = svc(request)
    report = await s.ai_engine.run(payload.get("report_type", "market_summary"), inst_id=payload.get("inst_id"), strategy_id=payload.get("strategy_id"),
                                   trigger="manual", provider_name=payload.get("provider"), force=bool(payload.get("force", False)))
    return ok(request, report)


@router.get("/ai/reports")
async def ai_reports(request: Request, limit: int = 50, report_type: str | None = None, inst_id: str | None = None):
    s = svc(request)
    return ok(request, {"items": s.ai_engine.list_reports(limit=limit, report_type=report_type, inst_id=inst_id), "status": s.ai_engine.status()})


@router.get("/ai/status")
async def ai_status(request: Request):
    return ok(request, svc(request).ai_engine.status())


@router.get("/ai/reports/{report_id}")
async def ai_report_detail(request: Request, report_id: str):
    s = svc(request)
    return ok(request, s.ai_engine.get_report(report_id))