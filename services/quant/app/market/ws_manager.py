"""Public WebSocket manager: sharded connections, subscription diffing, message dispatch."""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Awaitable, Callable

from ..core.clock import from_ms, iso
from ..exchange.okx_models import normalize_books, normalize_candle, normalize_ticker
from ..exchange.okx_ws import OkxPublicWs
from .orderbook import orderbook_imbalance

if TYPE_CHECKING:
    from ..core.events import EventBus
    from .cache import MarketCache
    from .quality import DataQualityMonitor

log = logging.getLogger(__name__)

CANDLE_CHANNELS = {f"candle{b}" for b in ("1m", "3m", "5m", "15m", "30m", "1H", "2H", "4H", "6H", "12H", "1D")}


@dataclass
class Shard:
    index: int
    ws: OkxPublicWs
    kind: str = "public"  # "public": tickers/books5 等公共频道；"business": candle* K 线频道（OKX 要求 business 端点）
    channels: set[tuple[str, str]] = field(default_factory=set)


class WsManager:
    def __init__(self, settings, cache: "MarketCache", quality: "DataQualityMonitor", bus: "EventBus | None" = None,
                 on_candle_closed: Callable[[str, str, dict], Awaitable[None]] | None = None):
        self.settings = settings
        self.cache = cache
        self.quality = quality
        self.bus = bus
        self.on_candle_closed = on_candle_closed
        self.shards: list[Shard] = []
        self.max_shards = 12
        self.max_channels = settings.ws_max_channels_per_conn
        self.started = False
        self.total_messages = 0
        # 对高频 WS 推送做轻量节流：缓存每次都更新，但发往前端事件流最多每 0.35s 一条，
        # 避免关注列表/候选同时推送时把浏览器事件流打满。
        self._pub_last: dict[tuple, float] = {}

    def _should_publish(self, key: tuple, min_interval: float) -> bool:
        now = time.monotonic()
        last = self._pub_last.get(key, 0.0)
        if now - last < min_interval:
            return False
        self._pub_last[key] = now
        return True

    async def start(self) -> None:
        self.started = True
        for sh in self.shards:
            await sh.ws.start()

    async def stop(self) -> None:
        self.started = False
        for sh in self.shards:
            await sh.ws.stop()

    def _new_shard(self, kind: str = "public") -> Shard:
        idx = len(self.shards)
        url = self.settings.okx_ws_business_url if kind == "business" else self.settings.okx_ws_public_url
        ws = OkxPublicWs(
            url=url, name=f"shard-{kind}-{idx}", on_message=lambda m, i=idx: self._on_message(i, m),
            on_state=self._on_state, heartbeat_interval=self.settings.ws_heartbeat_interval,
            batch_size=self.settings.ws_subscribe_batch,
            proxy=(getattr(self.settings, "okx_proxy", "") or None),
        )
        sh = Shard(index=idx, ws=ws, kind=kind)
        self.shards.append(sh)
        return sh

    def _on_state(self, state: str) -> None:
        states = [sh.ws.state for sh in self.shards]
        agg = "connected" if states and all(s == "connected" for s in states) else ("connecting" if any(s in ("connected", "connecting") for s in states) else "disconnected")
        self.quality.set_ws_state(agg)

    async def sync_subscriptions(self, desired: set[tuple[str, str]]) -> dict:
        """desired: set of (channel, instId). Diffs against live shards."""
        desired = {(c, i) for (c, i) in desired if i}
        current: set[tuple[str, str]] = set()
        for sh in self.shards:
            current |= sh.channels
        to_remove = current - desired
        to_add = desired - current
        if to_remove:
            by_shard: dict[int, list[dict]] = {}
            for sh in self.shards:
                rem = sh.channels & to_remove
                if rem:
                    by_shard[sh.index] = [{"channel": c, "instId": i} for c, i in rem]
                    sh.channels -= rem
            for idx, args in by_shard.items():
                await self.shards[idx].ws.unsubscribe(args)
        if to_add:
            by_shard_add: dict[int, list[tuple[str, str]]] = {}
            remaining = sorted(to_add)
            for item in remaining:
                kind = "business" if item[0].startswith("candle") else "public"
                target = next(
                    (sh for sh in self.shards if sh.kind == kind and len(sh.channels) + len(by_shard_add.get(sh.index, [])) < self.max_channels),
                    None,
                )
                if target is None:
                    if len(self.shards) >= self.max_shards:
                        log.warning("ws shard capacity reached; %s not subscribed", item)
                        continue
                    target = self._new_shard(kind)
                    if self.started:
                        await target.ws.start()
                by_shard_add.setdefault(target.index, []).append(item)
            for idx, items in by_shard_add.items():
                sh = self.shards[idx]
                args = [{"channel": c, "instId": i} for c, i in items]
                sh.channels |= set(items)
                await sh.ws.subscribe(args)
        self.quality.set_ws_state("connected" if self.shards and all(sh.ws.state == "connected" for sh in self.shards) else ("connecting" if self.shards else "disconnected"))
        return {"desired": len(desired), "subscribed": len(desired & {(c, i) for sh in self.shards for (c, i) in sh.channels}), "shards": len(self.shards)}

    def status(self) -> dict:
        return {
            "started": self.started,
            "shard_count": len(self.shards),
            "shards": [
                {"index": sh.index, "kind": sh.kind, "url": sh.ws.url, "state": sh.ws.state, "channels": len(sh.channels), "reconnects": sh.ws.reconnects,
                 "last_message_at": sh.ws.last_message_at, "subscribe_errors": sh.ws.subscribe_errors[-5:]}
                for sh in self.shards
            ],
        }

    async def _on_message(self, shard_idx: int, msg: dict) -> None:
        self.total_messages += 1
        self.quality.mark_ws_message()
        arg = msg.get("arg", {})
        channel = arg.get("channel", "")
        inst_id = arg.get("instId", "")
        data = msg.get("data", [])
        if channel == "tickers":
            for raw in data:
                inst = self.cache.instruments.get(inst_id)
                inst_type = inst["inst_type"] if inst else ("SWAP" if inst_id.endswith("-SWAP") else "SPOT")
                ticker = normalize_ticker(raw, inst_type)
                rec = self.cache.update_ticker(ticker, source="ws")
                if self.bus and len(data) <= 5 and self._should_publish(("ticker", inst_id), 0.35):
                    d = rec.get("derived") or {}
                    change_pct = d.get("change_24h_pct")
                    amplitude_pct = d.get("amplitude_pct")
                    try:
                        last_f, open_f = float(rec.get("last") or 0), float(rec.get("open_24h") or 0)
                        if change_pct is None and open_f > 0:
                            change_pct = round((last_f - open_f) / open_f * 100, 2)
                        hi_f, lo_f = float(rec.get("high_24h") or 0), float(rec.get("low_24h") or 0)
                        if amplitude_pct is None and open_f > 0 and hi_f > 0 and lo_f > 0:
                            amplitude_pct = round((hi_f - lo_f) / open_f * 100, 2)
                    except (TypeError, ValueError):
                        pass
                    self.bus.publish("market.ticker.updated", {
                        "inst_id": inst_id, "inst_type": inst_type, "last": rec.get("last"),
                        "bid_px": rec.get("bid_px"), "ask_px": rec.get("ask_px"),
                        "open_24h": rec.get("open_24h"), "high_24h": rec.get("high_24h"), "low_24h": rec.get("low_24h"),
                        "turnover_24h": d.get("turnover_24h", rec.get("turnover_24h")),
                        "change_24h_pct": change_pct, "amplitude_pct": amplitude_pct,
                        "spread_bps": d.get("spread_bps", rec.get("spread_bps")),
                        "ts": rec.get("ts"), "source": "ws", "received_at": rec.get("received_at_iso"),
                    })
        elif channel in CANDLE_CHANNELS:
            bar = channel[len("candle"):]
            for raw in data:
                row = normalize_candle(raw)
                if len(raw) >= 9 and raw[8] == "":
                    row["confirm"] = 0
                closed = self.cache.apply_ws_candle(inst_id, bar, row)
                if self.bus and (closed or self._should_publish(("candle", inst_id, bar, str(row["ts"])), 0.2)):
                    self.bus.publish("market.candle.updated", {
                        "inst_id": inst_id, "bar": bar, "ts": int(row["ts"]), "time": iso(from_ms(int(row["ts"]))),
                        "open": row["open"], "high": row["high"], "low": row["low"], "close": row["close"],
                        "volume": row.get("volume", ""), "volume_ccy": row.get("volume_ccy", ""),
                        "volume_quote": row.get("volume_quote", ""), "confirm": int(row.get("confirm", 0)),
                    })
                if closed:
                    if self.bus:
                        self.bus.publish("market.candle.closed", {"inst_id": inst_id, "bar": bar, "ts": row["ts"], "close": row["close"], "confirm": 1,
                                                                  "time": iso(from_ms(int(row["ts"]))), "open": row["open"], "high": row["high"], "low": row["low"],
                                                                  "volume": row.get("volume", ""), "volume_ccy": row.get("volume_ccy", ""), "volume_quote": row.get("volume_quote", "")})
                    if self.on_candle_closed:
                        await self.on_candle_closed(inst_id, bar, row)
        elif channel in ("books5", "books"):
            for raw in data:
                self.cache.update_books(inst_id, normalize_books(raw))
                if self.bus and self._should_publish(("books", inst_id), 0.3):
                    books = self.cache.get_books(inst_id) or {}
                    self.bus.publish("market.books.updated", {
                        "inst_id": inst_id, "ts": books.get("ts"), "bids": books.get("bids") or [], "asks": books.get("asks") or [],
                        "imbalance": orderbook_imbalance(books), "received_at": books.get("received_at_iso"),
                    })