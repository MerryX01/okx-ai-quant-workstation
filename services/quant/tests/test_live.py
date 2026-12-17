from __future__ import annotations

from decimal import Decimal

import pytest

from app.core.errors import AppError, ValidationFailed
from helpers import register_inst, seed_ticker, spot_inst, swap_inst, make_test_signal

BTC = "BTC-USDT"
SWAP = "BTC-USDT-SWAP"


def _setup(state):
    register_inst(state, spot_inst(BTC))
    register_inst(state, swap_inst(SWAP))
    seed_ticker(state, BTC, 100.0)
    seed_ticker(state, SWAP, 100.0, inst_type="SWAP")


def test_live_status_is_hard_disabled(state):
    _setup(state)
    svc = state.live_service
    st = svc.status()
    assert st["live_trading_enabled"] is False and st["live_enabled"] is False and st["authorized"] is False
    assert st["hard_switch"] == "LIVE_TRADING_ENABLED=false"
    assert st["requires_per_order_manual_confirm"] is True
    assert st["ai_can_approve"] is False and st["scheduled_tasks_can_approve"] is False
    assert "Withdraw" in st["api_permissions_forbidden"]


def test_proposal_sheet_contains_all_required_fields(state):
    _setup(state)
    svc = state.live_service
    sheet = svc.create_proposal({
        "inst_id": SWAP, "side": "BUY", "ord_type": "limit", "price": "100", "size": "100", "leverage": "2", "margin_mode": "cross",
        "stop_loss": "95", "take_profit": "110", "planned_max_risk_usdt": "50", "remaining_risk_budget_usdt": "120",
        "signal_source": "strategy", "strategy_id": "breakout", "strategy_version": "0.1.0-c1", "ai_research_summary": "test", "signal_created_at": "2026-01-01T00:00:00Z",
    })
    for k in ("environment", "environment_banner", "inst_id", "inst_type", "side", "ord_type", "price", "size", "notional_usdt", "leverage", "margin_mode",
              "stop_loss", "take_profit", "est_fee_usdt", "est_slippage_usdt", "est_funding_8h_usdt", "planned_max_risk_usdt", "remaining_risk_budget_usdt",
              "signal_source", "strategy_id", "strategy_version", "ai_research_summary", "valid_until", "warning", "proposal_id", "status"):
        assert k in sheet, k
    assert sheet["environment"] == "LIVE" and "真实资金" in sheet["environment_banner"]
    assert sheet["status"] == "PENDING"
    # swap notional = price * size * ct_val(0.01) * ct_mult(1) = 100
    assert Decimal(sheet["notional_usdt"]) == Decimal("100")
    assert Decimal(sheet["est_fee_usdt"]) == Decimal("0.05") and Decimal(sheet["est_funding_8h_usdt"]) == Decimal("0.01")
    assert svc.status()["proposals_pending"] == 1


def test_proposal_validation(state):
    _setup(state)
    svc = state.live_service
    with pytest.raises(ValidationFailed):
        svc.create_proposal({"inst_id": BTC, "side": "HOLD", "price": "1", "size": "1"})
    with pytest.raises(ValidationFailed):
        svc.create_proposal({"inst_id": BTC, "side": "BUY", "price": "0", "size": "1"})
    with pytest.raises(ValidationFailed):
        svc.create_proposal({"inst_id": BTC, "side": "SELL", "price": "1", "size": "1", "leverage": "2"})
    with pytest.raises(Exception):
        svc.create_proposal({"inst_id": "NOPE-USDT", "side": "BUY", "price": "1", "size": "1"})


def test_approve_always_denied_with_live_disabled_and_audited(state):
    _setup(state)
    svc = state.live_service
    sheet = svc.create_proposal({"inst_id": BTC, "side": "BUY", "ord_type": "limit", "price": "100", "size": "0.1"})
    pid = sheet["proposal_id"]
    with pytest.raises(AppError) as ei:
        svc.approve(pid, actor="user")
    err = ei.value
    assert err.code == "LIVE_DISABLED" and err.status_code == 403
    assert err.details["live_trading_enabled"] is False
    after = svc.get_proposal(pid)
    assert after["status"] == "PENDING"   # denied approval never mutates to approved
    from app.storage.models import AuditEvent
    with state.db.session() as s:
        rows = s.query(AuditEvent).filter_by(action="live.approve.denied").all()
        assert len(rows) == 1 and rows[0].target == pid
    # no real order / no paper order was created by the approval attempt
    assert state.paper_engine.orders() == []


def test_reject_works_and_unknown_proposal_404(state):
    _setup(state)
    svc = state.live_service
    sheet = svc.create_proposal({"inst_id": BTC, "side": "BUY", "ord_type": "limit", "price": "100", "size": "0.1"})
    out = svc.reject(sheet["proposal_id"], reason="不要了")
    assert out["status"] == "REJECTED" and out["decided_at"]
    assert state.live_service.status()["proposals_pending"] == 0
    from app.core.errors import NotFound
    with pytest.raises(NotFound):
        svc.approve("does-not-exist")
    with pytest.raises(NotFound):
        svc.get_proposal("does-not-exist")


def test_no_auto_approve_path_in_service_class():
    from app.live.approval import LiveApprovalService
    names = [n for n in dir(LiveApprovalService) if not n.startswith("_")]
    assert not any("auto" in n.lower() for n in names)
    assert "approve" in names and "reject" in names


def test_ai_hook_has_no_order_or_risk_write_capability(state):
    """AI engine only exposes read/report methods — it holds no paper/risk/live services."""
    ai = state.ai_engine
    assert not hasattr(ai, "paper_engine") and not hasattr(ai, "risk_engine") and not hasattr(ai, "live_service")
    assert not hasattr(ai, "execute_signal") and not hasattr(ai, "approve") and not hasattr(ai, "update_rules")
    assert ai.status()["ai_can_trade"] is False and ai.status()["ai_can_modify_risk"] is False