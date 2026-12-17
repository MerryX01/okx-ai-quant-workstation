"""OKX public WebSocket connection with ping/pong heartbeat, resubscribe and reconnect backoff."""
from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Awaitable, Callable

import websockets

log = logging.getLogger(__name__)

OnMessage = Callable[[dict], Awaitable[None]]
OnState = Callable[[str], None]


class OkxPublicWs:
    def __init__(self, url: str, name: str, on_message: OnMessage, on_state: OnState | None = None,
                 heartbeat_interval: float = 20.0, batch_size: int = 20, connect_fn=None, proxy: str | None = None):
        self.url = url
        self.name = name
        self.on_message = on_message
        self.on_state = on_state
        self.heartbeat_interval = heartbeat_interval
        self.batch_size = batch_size
        self.proxy = proxy or None
        self._connect_fn = connect_fn or self._default_connect
        self.subscriptions: dict[str, dict] = {}  # key = f"{channel}:{instId}"
        self.state = "disconnected"
        self.last_message_at: float = 0.0
        self.last_pong_at: float = 0.0
        self.reconnects = 0
        self.subscribe_errors: list[dict] = []
        self._ws = None
        self._task: asyncio.Task | None = None
        self._stopping = False
        self._send_lock = asyncio.Lock()

    def _default_connect(self, url: str, **kwargs):
        # websockets >= 15 supports explicit proxy= (http://host:port); None keeps default behaviour
        if self.proxy:
            kwargs["proxy"] = self.proxy
        return websockets.connect(url, **kwargs)

    def _set_state(self, s: str) -> None:
        self.state = s
        if self.on_state:
            self.on_state(s)

    @staticmethod
    def _key(arg: dict) -> str:
        return f"{arg['channel']}:{arg.get('instId', '')}"

    async def start(self) -> None:
        if self._task and not self._task.done():
            return
        self._stopping = False
        self._task = asyncio.create_task(self._run(), name=f"okx-ws-{self.name}")

    async def stop(self) -> None:
        self._stopping = True
        if self._ws is not None:
            try:
                await self._ws.close()
            except Exception:
                pass
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):
                pass
        self._set_state("disconnected")

    async def subscribe(self, args: list[dict]) -> None:
        for a in args:
            self.subscriptions[self._key(a)] = {"channel": a["channel"], "instId": a.get("instId", "")}
        if self.state == "connected":
            await self._send_subscribe([self.subscriptions[self._key(a)] for a in args], "subscribe")

    async def unsubscribe(self, args: list[dict]) -> None:
        removed = []
        for a in args:
            if self.subscriptions.pop(self._key(a), None) is not None:
                removed.append({"channel": a["channel"], "instId": a.get("instId", "")})
        if self.state == "connected" and removed:
            await self._send_subscribe(removed, "unsubscribe")

    async def _send(self, payload: dict) -> None:
        if self._ws is None:
            return
        async with self._send_lock:
            await self._ws.send(json.dumps(payload))

    async def _send_subscribe(self, args: list[dict], op: str) -> None:
        for i in range(0, len(args), self.batch_size):
            batch = [a for a in args[i:i + self.batch_size] if a.get("instId") or a["channel"] in ("tickers",)]
            if not batch:
                continue
            try:
                await self._send({"op": op, "args": batch})
            except Exception as exc:
                log.warning("ws %s %s send failed: %s", self.name, op, exc)
            await asyncio.sleep(0.05)

    async def _run(self) -> None:
        backoff = 1.0
        while not self._stopping:
            try:
                self._set_state("connecting")
                async with self._connect_fn(self.url, ping_interval=None, close_timeout=3, open_timeout=10, max_size=2 ** 22) as ws:
                    self._ws = ws
                    self._set_state("connected")
                    self.last_message_at = time.monotonic()
                    backoff = 1.0
                    if self.subscriptions:
                        await self._send_subscribe(list(self.subscriptions.values()), "subscribe")
                    hb = asyncio.create_task(self._heartbeat_loop())
                    try:
                        async for raw in ws:
                            self.last_message_at = time.monotonic()
                            await self._handle_raw(raw)
                    finally:
                        hb.cancel()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.warning("ws %s disconnected: %s", self.name, exc)
            finally:
                self._ws = None
            if self._stopping:
                break
            self._set_state("reconnecting")
            self.reconnects += 1
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, 30.0)

    async def _heartbeat_loop(self) -> None:
        while True:
            await asyncio.sleep(self.heartbeat_interval)
            try:
                await self._send("ping")
            except Exception:
                return
            await asyncio.sleep(min(5.0, self.heartbeat_interval))
            if self.last_message_at and time.monotonic() - self.last_message_at > self.heartbeat_interval + 10:
                log.warning("ws %s heartbeat timeout, closing for reconnect", self.name)
                try:
                    await self._ws.close()
                except Exception:
                    pass
                return

    async def _handle_raw(self, raw) -> None:
        if raw == "pong":
            self.last_pong_at = time.monotonic()
            return
        try:
            msg = json.loads(raw)
        except Exception:
            return
        if "event" in msg:
            if msg["event"] == "error":
                err = {"code": msg.get("code"), "msg": msg.get("msg"), "args": msg.get("arg") or msg.get("args")}
                self.subscribe_errors.append(err)
                self.subscribe_errors = self.subscribe_errors[-50:]
                log.warning("ws %s error event: %s", self.name, err)
            elif msg["event"] == "subscribe":
                pass
            return
        if "data" in msg and "arg" in msg:
            try:
                await self.on_message(msg)
            except Exception as exc:  # never kill the reader loop on handler bugs
                log.exception("ws %s handler error: %s", self.name, exc)