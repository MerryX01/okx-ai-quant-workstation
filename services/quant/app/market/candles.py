"""Candle service: REST history fetching, Parquet archive, in-memory series and WS incremental updates."""
from __future__ import annotations

import asyncio
import logging
import time
from typing import TYPE_CHECKING

from ..core.clock import from_ms, iso
from ..exchange.okx_models import normalize_candle

if TYPE_CHECKING:
    from ..exchange.okx_rest import OkxPublicRest
    from .cache import MarketCache
    from ..storage.parquet_store import ParquetStore

log = logging.getLogger(__name__)

BAR_MS = {
    "1m": 60_000, "3m": 180_000, "5m": 300_000, "15m": 900_000, "30m": 1_800_000,
    "1H": 3_600_000, "2H": 7_200_000, "4H": 14_400_000, "6H": 21_600_000, "12H": 43_200_000, "1D": 86_400_000,
}


class CandleService:
    def __init__(self, rest: "OkxPublicRest", cache: "MarketCache", store: "ParquetStore"):
        self.rest = rest
        self.cache = cache
        self.store = store
        self._locks: dict[tuple[str, str], asyncio.Lock] = {}
        # 每个 (inst_id, bar) 最近一次历史同步时间（monotonic 秒），避免 WS 只推送 1 根新 K 线时
        # 把缓存误判为“已有完整历史”而只返回 1 根。
        self._synced_at: dict[tuple[str, str], float] = {}

    def _lock(self, inst_id: str, bar: str) -> asyncio.Lock:
        key = (inst_id, bar)
        if key not in self._locks:
            self._locks[key] = asyncio.Lock()
        return self._locks[key]

    def archive_rows(self, inst_id: str, bar: str, rows: list[dict]) -> None:
        if rows:
            self.store.save_candles(inst_id, bar, rows)
        self.cache.set_candles(inst_id, bar, rows)

    async def sync_latest(self, inst_id: str, bar: str, limit: int = 300) -> list[dict]:
        rows = await self.rest.get_candles(inst_id, bar, limit=min(limit, 300))
        rows = sorted(rows, key=lambda r: r["ts"])
        if rows:
            self.archive_rows(inst_id, bar, rows)
        return rows

    async def fetch_older(self, inst_id: str, bar: str, oldest_ts: int | None, pages: int = 1) -> list[dict]:
        fetched: list[dict] = []
        cursor = oldest_ts
        for _ in range(pages):
            rows = await self.rest.get_history_candles(inst_id, bar, after=str(cursor) if cursor else None, limit=100)
            rows = sorted(rows, key=lambda r: r["ts"])
            if rows and rows[-1]["ts"] >= cursor if cursor else False:
                break
            rows = [r for r in rows if not cursor or r["ts"] < cursor]
            if not rows:
                break
            fetched = rows + fetched
            cursor = rows[0]["ts"]
            if len(rows) < 100:
                break
        return fetched

    async def ensure_history(self, inst_id: str, bar: str, target: int = 300, max_pages: int = 12) -> list[dict]:
        async with self._lock(inst_id, bar):
            archived = self.store.load_candles(inst_id, bar)
            latest = await self.sync_latest(inst_id, bar, 300)
            merged = {int(r["ts"]): r for r in archived.to_dict("records")} if not archived.empty else {}
            for r in latest:
                merged[int(r["ts"])] = {k: r[k] for k in ("ts", "open", "high", "low", "close", "volume", "volume_ccy", "volume_quote", "confirm")}
            if len(merged) < target:
                cursor = min(merged.keys()) if merged else None
                for _ in range(max_pages):
                    older = await self.fetch_older(inst_id, bar, cursor, pages=3)
                    if not older:
                        break
                    for r in older:
                        merged[int(r["ts"])] = r
                    cursor = min(int(r["ts"]) for r in older)
                    if len(merged) >= target:
                        break
            series = [merged[k] for k in sorted(merged.keys())]
            self.archive_rows(inst_id, bar, series)
            self._synced_at[(inst_id, bar)] = time.monotonic()
            return series

    async def get_series(self, inst_id: str, bar: str, limit: int = 300, closed_only: bool = False) -> list[dict]:
        series = self.cache.get_candles(inst_id, bar)
        want = min(limit, 300)
        # 注意：不能只看“最后一根 K 线是否新鲜”。WS 订阅 candle 频道后缓存可能只有最新 1 根，
        # 必须按需补全历史（archive + REST），并用最近同步时间节流，避免每个请求都打 OKX。
        if len(series) < want:
            ttl = max(15.0, BAR_MS.get(bar, 3_600_000) / 1000.0)
            last_sync = self._synced_at.get((inst_id, bar), 0.0)
            if time.monotonic() - last_sync > ttl:
                try:
                    series = await self.ensure_history(inst_id, bar, target=max(want, 300), max_pages=8)
                except Exception as exc:
                    log.warning("candle fetch failed %s %s: %s", inst_id, bar, exc)
                    series = self.cache.get_candles(inst_id, bar)
        if closed_only:
            closed = [c for c in series if int(c.get("confirm", 1)) == 1]
            return closed[-limit:]
        return series[-limit:]

    def _fresh(self, inst_id: str, bar: str) -> bool:
        series = self.cache.get_candles(inst_id, bar)
        if not series:
            return False
        return int(time.time() * 1000) - int(series[-1]["ts"]) < BAR_MS.get(bar, 3_600_000) * 2

    async def load_range(self, inst_id: str, bar: str, start_ms: int, end_ms: int, max_pages: int = 60, progress=None) -> list[dict]:
        """Load [start_ms, end_ms] ascending. Reuses Parquet, downloads older pages backwards as needed."""
        async with self._lock(inst_id, bar):
            df = self.store.load_candles(inst_id, bar)
            merged: dict[int, dict] = {}
            if not df.empty:
                for r in df.to_dict("records"):
                    merged[int(r["ts"])] = r
            need_early = not merged or min(merged.keys()) > start_ms
            cursor = min(merged.keys()) if merged else end_ms + 1
            if not merged:
                cursor = None
            pages = 0
            while need_early and pages < max_pages:
                rows = await self.rest.get_history_candles(inst_id, bar, after=str(cursor) if cursor else None, limit=100)
                rows = [normalize_candle(r) if isinstance(r, list) else r for r in rows]
                if not rows:
                    break
                rows = [r for r in rows if cursor is None or r["ts"] < cursor]
                if not rows:
                    break
                for r in rows:
                    merged[int(r["ts"])] = r
                cursor = min(r["ts"] for r in rows)
                pages += 1
                if progress:
                    progress(min(0.9, pages / max_pages))
                if cursor <= start_ms or len(rows) < 100:
                    break
            selected = [merged[k] for k in sorted(merged.keys()) if start_ms <= k <= end_ms]
            if selected:
                self.store.save_candles(inst_id, bar, selected)
            return selected

    def latest_price(self, inst_id: str) -> float | None:
        t = self.cache.get_ticker(inst_id)
        if t and t.get("last"):
            try:
                v = float(t["last"])
                if v > 0:
                    return v
            except ValueError:
                pass
        for (iid, bar), series in self.cache.candles.items():
            if iid == inst_id and series:
                return float(series[-1]["close"])
        return None

    @staticmethod
    def to_iso_series(series: list[dict]) -> list[dict]:
        return [{**c, "time": iso(from_ms(int(c["ts"])))} for c in series]