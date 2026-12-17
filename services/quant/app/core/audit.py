from __future__ import annotations

import json

from ..core.clock import iso
from ..storage.models import AuditEvent


def write_audit(session, actor: str, action: str, target: str, before, after) -> None:
    """Write an audit event using an existing SQLAlchemy session (caller commits)."""
    session.add(AuditEvent(
        actor=actor, action=action, target=str(target)[:120],
        before_json=json.dumps(before, ensure_ascii=False, default=str) if before is not None else "null",
        after_json=json.dumps(after, ensure_ascii=False, default=str) if after is not None else "null",
        created_at=iso(),
    ))