from __future__ import annotations

import secrets
import uuid

from fastapi import Request

from ..core.clock import iso
from ..core.errors import AppError


def ok(request: Request, data=None) -> dict:
    rid = getattr(request.state, "request_id", None) or str(uuid.uuid4())
    return {"success": True, "data": data, "error": None, "request_id": rid, "server_time": iso()}


def svc(request: Request):
    return request.app.state.services


def require_token(request: Request) -> None:
    settings = request.app.state.settings
    token = request.headers.get("x-api-token", "")
    if not token:
        auth = request.headers.get("authorization", "")
        if auth.lower().startswith("bearer "):
            token = auth[7:].strip()
    if not token or not secrets.compare_digest(str(token), str(settings.api_token)):
        raise AppError("UNAUTHORIZED", "缺少或无效的本地会话令牌（X-API-Token）", 401)


def paginate(items: list, page: int, page_size: int) -> tuple[list, dict]:
    page = max(1, int(page or 1))
    page_size = max(1, min(int(page_size or 50), 500))
    total = len(items)
    start = (page - 1) * page_size
    return items[start:start + page_size], {"total": total, "page": page, "page_size": page_size, "pages": (total + page_size - 1) // page_size}