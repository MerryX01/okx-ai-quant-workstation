from __future__ import annotations

import json
import os
import platform
import time
from typing import Any

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel
from sqlalchemy import text

from ..core.audit import write_audit
from ..core.clock import iso
from ..core.errors import AppError, ValidationFailed
from ..state import APP_VERSION
from .common import ok, require_token, svc

router = APIRouter(prefix="/api/v1/system", tags=["system"], dependencies=[Depends(require_token)])


@router.get("/health")
async def health(request: Request):
    s = svc(request)
    db_ok = True
    try:
        with s.db.session() as ses:
            ses.execute(text("SELECT 1"))
    except Exception:
        db_ok = False
    return ok(request, {"status": "ok" if db_ok else "degraded", "db": "ok" if db_ok else "error", "service": "okx-quant-service", "version": APP_VERSION,
                        "uptime_sec": int(time.time() - s.started_at_ts), "server_time": iso()})


@router.get("/status")
async def status(request: Request):
    s = svc(request)
    me = s.market_engine.status()
    risk = s.risk_engine.status()
    ai = s.ai_engine.status()
    paper = s.paper_engine.engine_status()
    live = s.live_service.status()
    rest_last_ok = None
    if s.rest.last_ok_at:
        from datetime import datetime, timezone
        rest_last_ok = iso(datetime.fromtimestamp(s.rest.last_ok_at, tz=timezone.utc))
    ws_state = me["ws"]["shards"][0]["state"] if me["ws"]["shards"] else "disconnected"
    return ok(request, {
        "service": {"status": "running", "version": APP_VERSION, "started_at": s.started_at, "pid": os.getpid(), "platform": platform.system(), "env": "PUBLIC"},
        "okx": {"rest_last_ok_at": rest_last_ok, "rest_last_error": me["rest_last_error"], "request_count": me["rest_request_count"],
                "ws_state": ws_state, "ws_shards": me["ws"]["shard_count"], "connected": bool(s.rest.last_ok_at and not s.rest.last_error) or ws_state == "connected"},
        "market": {"last_update_at": me["scan"].get("last_scan_at"), "last_ws_message_at": me["quality"].get("last_ws_message_at"), "scan": me["scan"],
                   "bootstrap_done": me["bootstrap_done"], "bootstrap_error": me["bootstrap_error"], "quality": me["quality"], "candidates": len(me["candidates"]),
                   "focus": me.get("focus")},
        "risk": {"status": risk["status"], "halted": risk["halted"], "halt_reason": risk["halt_reason"], "day_pnl_pct": risk["day_pnl_pct"], "max_drawdown_pct": risk["max_drawdown_pct"]},
        "ai": {"provider": ai["provider"], "model": ai["model"], "enabled": ai["enabled"], "llm_configured": ai["llm_configured"], "calls_today": ai["calls_today"]},
        "paper": paper,
        "live": {"live_trading_enabled": live["live_trading_enabled"], "reason": live["reason"]},
        "scheduler": s.scheduler.status(),
        "bus_sequence": s.bus.sequence,
        "subscribers": s.bus.subscriber_count,
    })


@router.get("/version")
async def version(request: Request):
    s = svc(request)
    return ok(request, {"app": APP_VERSION, "api": "v1", "python": platform.python_version(), "live_trading_enabled": False,
                        "frontend_dist_present": bool((s.settings.frontend_dist / "index.html").exists()), "data_dir": str(s.settings.data_dir)})


@router.post("/shutdown")
async def shutdown(request: Request):
    s = svc(request)
    with s.db.session() as ses:
        write_audit(ses, "desktop_shell", "system.shutdown", "service", None, {"pid": os.getpid()})
        ses.commit()
    server = getattr(request.app.state, "server_ref", None)
    if server is not None:
        server.should_exit = True
    return ok(request, {"shutting_down": True})


@router.get("/audit")
async def audit(request: Request, limit: int = 100):
    s = svc(request)
    from ..storage.models import AuditEvent
    with s.db.session() as ses:
        rows = ses.query(AuditEvent).order_by(AuditEvent.id.desc()).limit(min(limit, 300)).all()
        items = [{"id": r.id, "actor": r.actor, "action": r.action, "target": r.target,
                  "before": json.loads(r.before_json or "null"), "after": json.loads(r.after_json or "null"), "created_at": r.created_at} for r in rows]
    return ok(request, {"items": items})


@router.get("/backups")
async def backups(request: Request):
    s = svc(request)
    return ok(request, {"items": s.db.list_backups(), "data_dir": str(s.settings.data_dir), "db_path": str(s.db.path)})


@router.post("/backup")
async def create_backup(request: Request):
    s = svc(request)
    p = s.db.backup("manual")
    with s.db.session() as ses:
        write_audit(ses, "user", "system.backup", p.name, None, {"size": p.stat().st_size})
        ses.commit()
    return ok(request, {"name": p.name, "size": p.stat().st_size, "items": s.db.list_backups()})


@router.get("/scan-rules")
async def get_scan_rules(request: Request):
    return ok(request, {"rules": svc(request).scanner.get_rules()})


@router.put("/scan-rules")
async def put_scan_rules(request: Request, payload: dict[str, Any]):
    rules = svc(request).scanner.update_rules(payload)
    return ok(request, {"rules": rules})


@router.get("/monitor-config")
async def get_monitor_config(request: Request):
    s = svc(request)
    return ok(request, {"watch_timeframes": s.market_engine.watch_timeframes, "candidate_timeframes": s.market_engine.candidate_timeframes,
                        "supported_bars": ["1m", "3m", "5m", "15m", "30m", "1H", "2H", "4H", "6H", "12H", "1D"], "scan_interval_sec": s.settings.scan_interval_sec})


@router.put("/monitor-config")
async def put_monitor_config(request: Request, payload: dict[str, Any]):
    s = svc(request)
    from ..market.instruments import SUPPORTED_BARS
    before = {"watch_timeframes": s.market_engine.watch_timeframes, "candidate_timeframes": s.market_engine.candidate_timeframes}
    for key in ("watch_timeframes", "candidate_timeframes"):
        if key in payload:
            vals = payload[key]
            if not isinstance(vals, list) or not vals or any(v not in SUPPORTED_BARS for v in vals):
                raise ValidationFailed(f"{key} 必须为非空的受支持周期列表", {"supported": SUPPORTED_BARS})
            setattr(s.market_engine, key, list(dict.fromkeys(vals)))
    after = {"watch_timeframes": s.market_engine.watch_timeframes, "candidate_timeframes": s.market_engine.candidate_timeframes}
    with s.db.session() as ses:
        write_audit(ses, "user", "monitor.config.update", "monitor", before, after)
        ses.commit()
    await s.market_engine.sync_subscriptions()
    return ok(request, after)