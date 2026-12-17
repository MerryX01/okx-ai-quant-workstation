"""Live approval service — RESERVED interface, hard-disabled in this build.
There is no code path that sends a real order. Approve always returns LIVE_DISABLED in the first release."""
from __future__ import annotations

import json
import uuid
from datetime import timedelta
from decimal import Decimal
from typing import TYPE_CHECKING

from ..config import LIVE_TRADING_ENABLED_HARD
from ..core.audit import write_audit
from ..core.clock import iso, now_utc, parse_iso
from ..core.decimals import D, fmt
from ..core.errors import AppError, NotFound, ValidationFailed
from ..storage.models import LiveProposal

if TYPE_CHECKING:
    from ..market.cache import MarketCache
    from ..market.instruments import InstrumentRegistry

# Hard switch: first-phase build. Not overridable by env/config/API/AI.
LIVE_TRADING_ENABLED = LIVE_TRADING_ENABLED_HARD

if LIVE_TRADING_ENABLED:  # pragma: no cover - defensive: must never be true in this release
    raise RuntimeError("First-release build must keep LIVE_TRADING_ENABLED=false")


class LiveApprovalService:
    def __init__(self, db, bus, cache: "MarketCache", registry: "InstrumentRegistry"):
        self.db = db
        self.bus = bus
        self.cache = cache
        self.registry = registry

    def status(self) -> dict:
        return {
            "live_trading_enabled": False,
            "live_enabled": False,
            "authorized": False,
            "hard_switch": "LIVE_TRADING_ENABLED=false",
            "reason": "首期构建硬关闭实盘交易：不加载实盘凭证、不存在实盘下单客户端、审批接口固定返回 LIVE_DISABLED",
            "requires_per_order_manual_confirm": True,
            "ai_can_approve": False,
            "scheduled_tasks_can_approve": False,
            "withdraw_supported": False,
            "api_permissions_required_when_enabled": ["Read", "Trade"],
            "api_permissions_forbidden": ["Withdraw"],
            "proposals_pending": len(self._list("PENDING")),
        }

    def _list(self, status: str | None = None) -> list[dict]:
        with self.db.session() as s:
            q = s.query(LiveProposal)
            if status:
                q = q.filter_by(status=status)
            return [self._dict(r) for r in q.order_by(LiveProposal.created_at.desc()).limit(100).all()]

    @staticmethod
    def _dict(r: LiveProposal) -> dict:
        d = json.loads(r.sheet_json or "{}")
        d.update({"proposal_id": r.id, "status": r.status, "created_at": r.created_at, "expires_at": r.expires_at, "decided_at": r.decided_at})
        return d

    def list_proposals(self) -> list[dict]:
        return self._list()

    def create_proposal(self, payload: dict, actor: str = "user") -> dict:
        """Creates a read-only order confirmation sheet. Never sends an order."""
        inst_id = payload.get("inst_id", "")
        inst = self.registry.get(inst_id)
        side = payload.get("side")
        if side not in ("BUY", "SELL"):
            raise ValidationFailed("side 必须为 BUY 或 SELL")
        ord_type = payload.get("ord_type", "limit")
        if ord_type not in ("limit", "market"):
            raise ValidationFailed("ord_type 必须为 limit 或 market")
        price = D(payload.get("price") or "0")
        size = D(payload.get("size") or "0")
        if price <= 0 or size <= 0:
            raise ValidationFailed("price 与 size 必须为正数")
        if inst["inst_type"] == "SPOT" and side == "SELL" and payload.get("leverage"):
            raise ValidationFailed("现货不支持杠杆")
        ticker = self.cache.get_ticker(inst_id) or {}
        last = D(ticker["last"]) if ticker.get("last") else None
        notional = price * size if inst["inst_type"] == "SPOT" else price * size * D(inst.get("ct_val") or "1") * D(inst.get("ct_mult") or "1")
        fee_rate = D("0.0005")
        est_fee = notional * fee_rate
        leverage = D(str(payload.get("leverage") or "1"))
        margin_mode = payload.get("margin_mode") or ("cross" if inst["inst_type"] == "SWAP" else "n/a")
        slippage_est = notional * D("0.0005")
        funding_est = notional * D("0.0001") if inst["inst_type"] == "SWAP" else Decimal(0)
        now = now_utc()
        expires = now + timedelta(seconds=int(payload.get("ttl_sec", 120)))
        sheet = {
            "environment": "LIVE", "environment_banner": "LIVE / 真实资金（首期未开放，仅确认单预览）",
            "inst_id": inst_id, "inst_type": inst["inst_type"], "side": side, "ord_type": ord_type,
            "price": fmt(price, 10), "size": fmt(size, 10), "contracts": fmt(size, 10) if inst["inst_type"] == "SWAP" else None,
            "notional_usdt": fmt(notional, 4), "leverage": fmt(leverage, 2) if inst["inst_type"] == "SWAP" else "1", "margin_mode": margin_mode,
            "stop_loss": payload.get("stop_loss"), "take_profit": payload.get("take_profit"),
            "est_fee_usdt": fmt(est_fee, 6), "est_slippage_usdt": fmt(slippage_est, 6), "est_funding_8h_usdt": fmt(funding_est, 6) if inst["inst_type"] == "SWAP" else "0",
            "planned_max_risk_usdt": payload.get("planned_max_risk_usdt"),
            "remaining_risk_budget_usdt": payload.get("remaining_risk_budget_usdt"),
            "signal_source": payload.get("signal_source") or "manual", "strategy_id": payload.get("strategy_id"), "strategy_version": payload.get("strategy_version"),
            "ai_research_summary": payload.get("ai_research_summary"), "signal_created_at": payload.get("signal_created_at"),
            "current_price": ticker.get("last"), "valid_until": iso(expires),
            "warning": "AI 无法确认订单；定时任务不能确认订单；自动重试不会产生第二笔订单。首期实盘硬关闭，不会发送任何订单。",
        }
        pid = uuid.uuid4().hex[:16]
        with self.db.session() as s:
            s.add(LiveProposal(id=pid, strategy_id=payload.get("strategy_id") or "", inst_id=inst_id, inst_type=inst["inst_type"], side=side, ord_type=ord_type,
                               price=fmt(price, 10), size=fmt(size, 10), sheet_json=json.dumps(sheet, ensure_ascii=False), status="PENDING", created_at=iso(now), expires_at=iso(expires)))
            write_audit(s, actor, "live.proposal.create", pid, None, {"inst_id": inst_id, "side": side, "draft_only": True, "live_trading_enabled": False})
            s.commit()
        d = dict(sheet)
        d.update({"proposal_id": pid, "status": "PENDING", "created_at": iso(now), "expires_at": iso(expires), "decided_at": ""})
        return d

    def get_proposal(self, proposal_id: str) -> dict:
        with self.db.session() as s:
            r = s.get(LiveProposal, proposal_id)
            if not r:
                raise NotFound(f"订单草案不存在: {proposal_id}")
            return self._dict(r)

    def approve(self, proposal_id: str, actor: str = "user") -> dict:
        """User manual approval endpoint — always rejected in first release."""
        with self.db.session() as s:
            r = s.get(LiveProposal, proposal_id)
            if not r:
                raise NotFound(f"订单草案不存在: {proposal_id}")
            if r.status == "PENDING" and parse_iso(r.expires_at) < now_utc():
                r.status = "EXPIRED"
                s.commit()
            write_audit(s, actor, "live.approve.denied", proposal_id, {"status": r.status}, {"denied": True, "code": "LIVE_DISABLED", "live_trading_enabled": False})
            s.commit()
        raise AppError("LIVE_DISABLED", "实盘交易在首期构建中硬关闭（LIVE_TRADING_ENABLED=false），未发送任何订单", 403,
                       {"proposal_id": proposal_id, "live_trading_enabled": False, "hard_switch": "LIVE_TRADING_ENABLED=false"})

    def reject(self, proposal_id: str, actor: str = "user", reason: str = "") -> dict:
        with self.db.session() as s:
            r = s.get(LiveProposal, proposal_id)
            if not r:
                raise NotFound(f"订单草案不存在: {proposal_id}")
            before = r.status
            r.status = "REJECTED"
            r.decided_at = iso()
            write_audit(s, actor, "live.proposal.reject", proposal_id, {"status": before}, {"status": "REJECTED", "reason": reason[:200]})
            s.commit()
            return self._dict(r)