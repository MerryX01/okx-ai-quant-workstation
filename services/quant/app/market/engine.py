"""Market engine: bootstrap sync, periodic L1 scan, realtime subscription planning (L2 watchlist / L3 candidates)."""
from __future__ import annotations

import logging
import time

from ..core.clock import iso

log = logging.getLogger(__name__)

DEFAULT_WATCH_TIMEFRAMES = ["1m", "5m", "15m", "1H", "4H", "1D"]
DEFAULT_CANDIDATE_TIMEFRAMES = ["15m", "1H"]
MAX_CANDIDATE_SUBSCRIPTIONS = 30
FOCUS_TTL_SEC = 45.0
MAX_FOCUS_TICKERS = 200
MAX_FOCUS_BOOKS = 30
DETAIL_BARS = ["15m", "1H", "4H", "1D"]


class MarketEngine:
    def __init__(self, settings, rest, registry, cache, candles, ws_manager, scanner, quality):
        self.settings = settings
        self.rest = rest
        self.registry = registry
        self.cache = cache
        self.candles = candles
        self.ws_manager = ws_manager
        self.scanner = scanner
        self.quality = quality
        self.watch_timeframes = list(DEFAULT_WATCH_TIMEFRAMES)
        self.candidate_timeframes = list(DEFAULT_CANDIDATE_TIMEFRAMES)
        self.bootstrap_done = False
        self.bootstrap_at: str | None = None
        self.bootstrap_error: str = ""
        self.last_scan_result: dict = {}
        self.last_sync_summary: dict = {}
        # 前端当前正在查看的品种/周期（按页面注册，带 TTL）。只对用户当前可见的数据、
        # 自选与候选建立 WS 实时订阅，其余全市场由 L1 REST 扫描快照覆盖。
        self._focus: dict[str, dict] = {}

    def _prune_focus(self, now_ts: float | None = None) -> None:
        now_ts = time.time() if now_ts is None else now_ts
        for fid in [k for k, v in self._focus.items() if v["expires_at"] <= now_ts]:
            self._focus.pop(fid, None)

    def set_focus(self, focus_id: str, tickers: list[str] | None = None, candle_inst_id: str | None = None,
                  candle_bars: list[str] | None = None, books: list[str] | None = None, ttl_sec: float = FOCUS_TTL_SEC) -> dict:
        now_ts = time.time()
        self._prune_focus(now_ts)
        ttl = max(10.0, min(120.0, float(ttl_sec or FOCUS_TTL_SEC)))
        ticker_ids = list(dict.fromkeys([*(tickers or [])]))[:MAX_FOCUS_TICKERS]
        book_ids = list(dict.fromkeys([*(books or [])]))[:MAX_FOCUS_BOOKS]
        candle_id = candle_inst_id or None
        bars = list(dict.fromkeys([*(candle_bars or [])])) if candle_id else []
        if candle_id and not bars:
            bars = list(DETAIL_BARS)
        if candle_id and candle_id not in ticker_ids:
            ticker_ids.append(candle_id)
        self._focus[focus_id] = {
            "expires_at": now_ts + ttl, "tickers": ticker_ids, "candle_inst_id": candle_id,
            "candle_bars": bars, "books": book_ids, "ttl_sec": ttl, "updated_at": iso(),
        }
        return {"focus_id": focus_id, "expires_in_sec": ttl, "tickers": len(ticker_ids), "candles": len(bars) if candle_id else 0, "books": len(book_ids)}

    def clear_focus(self, focus_id: str) -> bool:
        return self._focus.pop(focus_id, None) is not None

    def focus_status(self) -> dict:
        self._prune_focus()
        return {"active_count": len(self._focus), "focus_ids": list(self._focus.keys())[:20],
                "tickers": sum(len(f["tickers"]) for f in self._focus.values()),
                "candle_channels": sum(len(f["candle_bars"]) for f in self._focus.values() if f["candle_inst_id"]),
                "book_channels": sum(len(f["books"]) for f in self._focus.values())}

    async def bootstrap(self) -> None:
        """Initial: load cached instruments → sync from OKX → first L1 scan. Failures are recorded, not hidden."""
        try:
            self.registry.load_from_db()
        except Exception as exc:
            log.warning("load instruments from db failed: %s", exc)
        try:
            self.last_sync_summary = await self.registry.sync()
        except Exception as exc:
            self.bootstrap_error = f"{iso()} 品种目录同步失败: {getattr(exc, 'message', str(exc))}"
            self.quality.last_scan_error = self.bootstrap_error
            log.warning(self.bootstrap_error)
        try:
            self.last_scan_result = await self.scanner.scan_once()
        except Exception as exc:
            self.bootstrap_error = f"{iso()} 首次全市场扫描失败: {getattr(exc, 'message', str(exc))}"
            log.warning(self.bootstrap_error)
        self.bootstrap_done = True
        self.bootstrap_at = iso()

    async def scan_once(self) -> dict:
        res = await self.scanner.scan_once()
        self.last_scan_result = res
        return res

    def desired_subscriptions(self) -> set[tuple[str, str]]:
        subs: set[tuple[str, str]] = set()
        watch_ids = self.cache.watchlist_ids()
        for inst_id in watch_ids:
            subs.add(("tickers", inst_id))
            for tf in self.watch_timeframes:
                subs.add((f"candle{tf}", inst_id))
        # 候选（异动晋级）按分数取前 N 个，避免新币集体异动时把上千个频道塞进 WS（订阅预算有上限）
        candidates = sorted(self.cache.active_candidates(), key=lambda c: (-int(c.get("score") or 0), c["inst_id"]))[:MAX_CANDIDATE_SUBSCRIPTIONS]
        for cand in candidates:
            inst_id = cand["inst_id"]
            if inst_id not in watch_ids:
                subs.add(("tickers", inst_id))
                for tf in self.candidate_timeframes:
                    subs.add((f"candle{tf}", inst_id))
            subs.add(("books5", inst_id))
        # 前端当前页面显式注册的实时关注集合（详情页 K 线/盘口、行情页当前可见行）
        self._prune_focus()
        for f in self._focus.values():
            for inst_id in f["tickers"]:
                subs.add(("tickers", inst_id))
            if f["candle_inst_id"]:
                subs.add(("tickers", f["candle_inst_id"]))
                for tf in f["candle_bars"]:
                    subs.add((f"candle{tf}", f["candle_inst_id"]))
            for inst_id in f["books"]:
                subs.add(("books5", inst_id))
        return subs

    async def sync_subscriptions(self) -> dict:
        return await self.ws_manager.sync_subscriptions(self.desired_subscriptions())

    def status(self) -> dict:
        return {
            "bootstrap_done": self.bootstrap_done,
            "bootstrap_at": self.bootstrap_at,
            "bootstrap_error": self.bootstrap_error,
            "last_sync_summary": {k: v for k, v in self.last_sync_summary.items() if k != "changes"},
            "last_sync_changes": len(self.last_sync_summary.get("changes", [])),
            "scan": self.cache.scan_meta,
            "ws": self.ws_manager.status(),
            "quality": self.quality.health(),
            "rest_last_ok_at": self.rest.last_ok_at,
            "rest_last_error": self.rest.last_error,
            "rest_request_count": self.rest.request_count,
            "watch_timeframes": self.watch_timeframes,
            "candidate_timeframes": self.candidate_timeframes,
            "focus": self.focus_status(),
            "candidates": self.cache.active_candidates(),
        }