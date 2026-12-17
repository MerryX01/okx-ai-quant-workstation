"""OKX V5 public REST adapter: single place for URLs, rate limiting, retries and error mapping."""
from __future__ import annotations

import asyncio
import logging
import time
from collections import deque

import httpx

from ..core.errors import OkxError, ValidationFailed
from .okx_models import normalize_books, normalize_candle, normalize_instrument, normalize_ticker

log = logging.getLogger(__name__)

# OKX documented rate limits (requests per 2s window) per endpoint family
RATE_LIMITS = {
    "instruments": (20, 2.0),
    "tickers": (20, 2.0),
    "candles": (40, 2.0),
    "history-candles": (20, 2.0),
    "books": (40, 2.0),
    "time": (10, 2.0),
}


class SlidingWindowLimiter:
    def __init__(self, limits: dict[str, tuple[int, float]]):
        self._limits = limits
        self._calls: dict[str, deque[float]] = {k: deque() for k in limits}
        self._locks: dict[str, asyncio.Lock] = {k: asyncio.Lock() for k in limits}

    async def acquire(self, bucket: str) -> None:
        limit, window = self._limits.get(bucket, (10, 2.0))
        q = self._calls.setdefault(bucket, deque())
        lock = self._locks.setdefault(bucket, asyncio.Lock())
        async with lock:
            now = time.monotonic()
            while q and now - q[0] > window:
                q.popleft()
            if len(q) >= limit:
                wait = window - (now - q[0]) + 0.01
                await asyncio.sleep(max(wait, 0))
                now = time.monotonic()
                while q and now - q[0] > window:
                    q.popleft()
            q.append(time.monotonic())


class OkxPublicRest:
    def __init__(self, base_url: str, timeout: float = 10.0, max_retries: int = 3, transport: httpx.AsyncBaseTransport | None = None, proxy: str | None = None):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.max_retries = max_retries
        self._limiter = SlidingWindowLimiter(RATE_LIMITS)
        self._client = httpx.AsyncClient(base_url=self.base_url, timeout=httpx.Timeout(timeout), transport=transport, proxy=(proxy or None), headers={"User-Agent": "okx-quant-workstation/0.1"})
        self.last_error: str = ""
        self.last_ok_at: float = 0.0
        self.request_count = 0

    async def close(self) -> None:
        await self._client.aclose()

    async def _get(self, path: str, bucket: str, params: dict | None = None) -> list[dict]:
        params = {k: v for k, v in (params or {}).items() if v is not None}
        last_exc: Exception | None = None
        for attempt in range(self.max_retries + 1):
            await self._limiter.acquire(bucket)
            try:
                resp = await self._client.get(path, params=params)
                self.request_count += 1
                if resp.status_code == 429:
                    wait = float(resp.headers.get("Retry-After", "1") or 1)
                    last_exc = OkxError("OKX 请求被限速", code="RATE_LIMITED", status_code=429, details={"path": path})
                    await asyncio.sleep(min(wait, 5.0))
                    continue
                if resp.status_code >= 500:
                    last_exc = OkxError(f"OKX 服务端错误 HTTP {resp.status_code}", code="OKX_HTTP_ERROR", details={"path": path})
                    await asyncio.sleep(0.4 * (2 ** attempt))
                    continue
                if resp.status_code >= 400:
                    raise OkxError(f"OKX 请求失败 HTTP {resp.status_code}", code="OKX_HTTP_ERROR", status_code=502, details={"path": path, "body": resp.text[:300]})
                body = resp.json()
                code = str(body.get("code", ""))
                if code != "0":
                    detail = {"okx_code": code, "okx_msg": body.get("msg", ""), "path": path, "params": params}
                    if code in ("50011", "50013", "50004"):
                        last_exc = OkxError(f"OKX 限速或网关错误: {body.get('msg')}", code="RATE_LIMITED", status_code=429, details=detail)
                        await asyncio.sleep(1.0 + attempt)
                        continue
                    raise OkxError(f"OKX 接口错误 {code}: {body.get('msg', '')}", details=detail)
                data = body.get("data")
                if data is None:
                    raise OkxError("OKX 返回缺少 data 字段", details={"path": path})
                self.last_ok_at = time.time()
                self.last_error = ""
                return data
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                last_exc = OkxError(f"OKX 网络异常: {type(exc).__name__}", code="OKX_NETWORK_ERROR", details={"path": path})
                await asyncio.sleep(0.4 * (2 ** attempt))
        assert last_exc is not None
        self.last_error = last_exc.message
        raise last_exc

    # ---- endpoints --------------------------------------------------------
    async def get_server_time(self) -> int:
        data = await self._get("/api/v5/public/time", "time")
        return int(data[0]["ts"])

    async def get_instruments(self, inst_type: str) -> list[dict]:
        if inst_type not in ("SPOT", "SWAP"):
            raise ValidationFailed(f"不支持的 instType: {inst_type}")
        data = await self._get("/api/v5/public/instruments", "instruments", {"instType": inst_type})
        return [normalize_instrument(r) for r in data]

    async def get_tickers(self, inst_type: str) -> list[dict]:
        if inst_type not in ("SPOT", "SWAP"):
            raise ValidationFailed(f"不支持的 instType: {inst_type}")
        data = await self._get("/api/v5/market/tickers", "tickers", {"instType": inst_type})
        return [normalize_ticker(r, inst_type) for r in data]

    async def get_candles(self, inst_id: str, bar: str = "1H", after: str | None = None, before: str | None = None, limit: int = 300) -> list[dict]:
        data = await self._get("/api/v5/market/candles", "candles", {"instId": inst_id, "bar": bar, "after": after, "before": before, "limit": limit})
        return [normalize_candle(r) for r in data]

    async def get_history_candles(self, inst_id: str, bar: str = "1H", after: str | None = None, before: str | None = None, limit: int = 100) -> list[dict]:
        data = await self._get("/api/v5/market/history-candles", "history-candles", {"instId": inst_id, "bar": bar, "after": after, "before": before, "limit": limit})
        return [normalize_candle(r) for r in data]

    async def get_books(self, inst_id: str, sz: int = 20) -> dict:
        data = await self._get("/api/v5/market/books", "books", {"instId": inst_id, "sz": sz})
        if not data:
            raise OkxError("OKX 返回空盘口", details={"inst_id": inst_id})
        return normalize_books(data[0])