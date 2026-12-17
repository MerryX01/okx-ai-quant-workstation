from __future__ import annotations

import asyncio
import logging
import secrets

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from ..core.clock import iso

log = logging.getLogger(__name__)

router = APIRouter()


@router.websocket("/api/v1/stream")
async def stream(ws: WebSocket):
    settings = ws.app.state.settings
    services = ws.app.state.services
    token = ws.query_params.get("token") or ws.headers.get("x-api-token", "")
    if not token or not secrets.compare_digest(str(token), str(settings.api_token)):
        await ws.close(code=4401)
        return
    await ws.accept()
    bus = services.bus
    q = bus.subscribe()
    try:
        await ws.send_json({"event_id": "hello", "event_type": "system.status", "occurred_at": iso(), "sequence": bus.sequence,
                            "payload": {"hello": True, "sequence": bus.sequence, "note": "已连接本地事件流；断线重连后请重新拉取最新快照，并用 sequence 识别丢失事件"}})

        async def sender():
            while True:
                event = await q.get()
                await ws.send_json(event)

        async def receiver():
            while True:
                msg = await ws.receive_text()
                if msg == "ping":
                    await ws.send_text("pong")

        send_task = asyncio.create_task(sender())
        recv_task = asyncio.create_task(receiver())
        done, pending = await asyncio.wait({send_task, recv_task}, return_when=asyncio.FIRST_COMPLETED)
        for t in pending:
            t.cancel()
    except WebSocketDisconnect:
        pass
    except Exception as exc:
        log.debug("stream closed: %s", exc)
    finally:
        bus.unsubscribe(q)