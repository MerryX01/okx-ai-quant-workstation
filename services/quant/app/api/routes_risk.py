from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Request

from ..core.errors import ValidationFailed
from .common import ok, require_token, svc

router = APIRouter(prefix="/api/v1/risk", tags=["risk"], dependencies=[Depends(require_token)])
live_router = APIRouter(prefix="/api/v1/live", tags=["live"], dependencies=[Depends(require_token)])


@router.get("/status")
async def risk_status(request: Request):
    return ok(request, svc(request).risk_engine.status())


@router.get("/rules")
async def risk_rules(request: Request):
    return ok(request, svc(request).risk_engine.get_rules())


@router.put("/rules")
async def update_rules(request: Request, payload: dict[str, Any]):
    try:
        return ok(request, svc(request).risk_engine.update_rules(payload))
    except ValueError as exc:
        raise ValidationFailed(str(exc))


@router.get("/alerts")
async def risk_alerts(request: Request, limit: int = 100):
    s = svc(request)
    return ok(request, {"items": s.risk_engine.alerts(limit=limit)})


@router.post("/halt")
async def risk_halt(request: Request, payload: dict[str, Any] | None = None):
    s = svc(request)
    reason = (payload or {}).get("reason") or "USER_HALT"
    return ok(request, s.risk_engine.halt(reason=reason))


@router.post("/resume")
async def risk_resume(request: Request):
    s = svc(request)
    return ok(request, s.risk_engine.resume())


# ---- live approval (reserved, hard-disabled) --------------------------------
@live_router.get("/status")
async def live_status(request: Request):
    return ok(request, svc(request).live_service.status())


@live_router.get("/proposals")
async def live_proposals(request: Request):
    return ok(request, {"items": svc(request).live_service.list_proposals()})


@live_router.post("/proposals")
async def live_create_proposal(request: Request, payload: dict[str, Any]):
    s = svc(request)
    try:
        return ok(request, s.live_service.create_proposal(payload))
    except ValueError as exc:
        raise ValidationFailed(str(exc))


@live_router.get("/proposals/{proposal_id}")
async def live_get_proposal(request: Request, proposal_id: str):
    return ok(request, svc(request).live_service.get_proposal(proposal_id))


@live_router.post("/proposals/{proposal_id}/approve")
async def live_approve(request: Request, proposal_id: str):
    # Always raises LIVE_DISABLED in this build; there is no order-submitting code path.
    return ok(request, svc(request).live_service.approve(proposal_id))


@live_router.post("/proposals/{proposal_id}/reject")
async def live_reject(request: Request, proposal_id: str, payload: dict[str, Any] | None = None):
    return ok(request, svc(request).live_service.reject(proposal_id, reason=(payload or {}).get("reason", "")))