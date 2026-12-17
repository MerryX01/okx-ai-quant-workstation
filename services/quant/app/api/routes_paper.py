from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Request

from ..core.errors import NotFound, ValidationFailed
from .common import ok, require_token, svc

router = APIRouter(prefix="/api/v1", tags=["paper"], dependencies=[Depends(require_token)])


@router.get("/paper/accounts")
async def accounts(request: Request):
    s = svc(request)
    return ok(request, {"items": s.paper_engine.accounts(), "env": "LOCAL_PAPER", "engine": s.paper_engine.engine_status()})


@router.post("/paper/accounts")
async def create_account(request: Request, payload: dict[str, Any]):
    s = svc(request)
    try:
        acc = s.paper_engine.create_account(payload.get("name") or "", strategy_id=payload.get("strategy_id") or "manual", initial_balance=str(payload.get("initial_balance") or "10000"))
    except ValueError as exc:
        raise ValidationFailed(str(exc))
    return ok(request, acc)


@router.get("/paper/positions")
async def positions(request: Request):
    s = svc(request)
    return ok(request, {"items": s.paper_engine.positions(), "env": "LOCAL_PAPER"})


@router.get("/paper/orders")
async def orders(request: Request, limit: int = 100, account_id: int | None = None, status: str | None = None):
    s = svc(request)
    return ok(request, {"items": s.paper_engine.orders(limit=limit, account_id=account_id, status=status), "env": "LOCAL_PAPER"})


@router.get("/paper/fills")
async def fills(request: Request, limit: int = 100, account_id: int | None = None):
    s = svc(request)
    return ok(request, {"items": s.paper_engine.fills(limit=limit, account_id=account_id), "env": "LOCAL_PAPER"})


@router.post("/paper/engine/start")
async def engine_start(request: Request):
    s = svc(request)
    return ok(request, s.paper_engine.start())


@router.post("/paper/engine/pause")
async def engine_pause(request: Request):
    s = svc(request)
    return ok(request, s.paper_engine.pause())


@router.post("/paper/positions/{position_id}/close")
async def close_position(request: Request, position_id: int):
    s = svc(request)
    try:
        res = s.paper_engine.close_position(position_id, reason="MANUAL_CLOSE", actor="user")
    except (NotFound, ValidationFailed):
        raise
    return ok(request, res)


@router.get("/paper/performance")
async def performance(request: Request):
    s = svc(request)
    return ok(request, s.paper_engine.performance())


@router.post("/okx-demo/connect")
async def okx_demo_connect(request: Request, payload: dict[str, Any]):
    s = svc(request)
    try:
        res = s.okx_demo.connect(payload)
    except ValueError as exc:
        raise ValidationFailed(str(exc))
    return ok(request, res)


@router.get("/okx-demo/status")
async def okx_demo_status(request: Request):
    return ok(request, {"okx_demo": svc(request).okx_demo.status(), "local_paper": svc(request).paper_engine.engine_status()})