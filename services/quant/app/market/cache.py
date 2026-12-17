from __future__ import annotations

import threading
import time
from collections import deque
from datetime import datetime, timezone
from typing import Any

from ..core.clock import iso, now_utc
from ..core.decimals import D


class MarketCache:
    """In-memory latest market state. Thread-safe via a re-entrant lock."""

    def __init__(self, stale_after_sec: float = 60.0):
        self._lock = threading.RLock()
        self.stale_after_sec = stale_after_sec
        self.instruments: dict[str, dict] = {}
        self.tickers: dict[str, dict] = {}
        self.candles: dict[tuple[str, str], list[dict]] = {}
        self.books: dict[str, dict] = {}
        self.features: dict[tuple[str, str], dict] = {}
        self.candidates: dict[str, dict] = {}
        self.watchlist: dict[str, dict] = {}
        self.scan_history: dict[str, deque] = {}
        self.anomaly_cooldown: dict[tuple[str, str], float] = {}
        self.scan_meta: dict[str, Any] = {"last_scan_at": None, "universe": 0, "scanned": 0}
        self.market_state: dict[str, Any] = {}

    # ---- tickers ----------------------------------------------------------
    @staticmethod
    def _refresh_derived(rec: dict, prev_derived: dict) -> dict:
        """Keep 24h change/amplitude/turnover in sync on every WS ticker push.

        The full L1 scanner refreshes these every scan_interval, but a WS ticker update
        only carries price/24h fields; without recomputing here the table would show a
        live price with a stale 24h percentage until the next scan.
        """
        try:
            last = D(rec.get("last") or 0)
            open24 = D(rec.get("open_24h") or 0)
            high = D(rec.get("high_24h") or 0)
            low = D(rec.get("low_24h") or 0)
            bid = D(rec.get("bid_px") or 0)
            ask = D(rec.get("ask_px") or 0)
            turnover = D(rec.get("turnover_24h") or 0)
            d = dict(prev_derived)
            if open24 > 0:
                d["change_24h_pct"] = str(((last - open24) / open24 * D(100)).quantize(D("0.01")))
                if high > 0 and low > 0:
                    d["amplitude_pct"] = str(((high - low) / open24 * D(100)).quantize(D("0.01")))
            spread_bps = rec.get("spread_bps")
            if not spread_bps and bid > 0 and ask >= bid:
                sp = (ask - bid) / ((ask + bid) / 2) * D(10000)
                spread_bps = str(sp.quantize(D("0.001"))) if sp > 0 else "0"
            if spread_bps is not None:
                d["spread_bps"] = str(spread_bps)
            if turnover > 0:
                d["turnover_24h"] = str(turnover.quantize(D("0.01")))
            d["computed_at"] = iso()
            return d
        except Exception:
            return dict(prev_derived)

    def update_ticker(self, ticker: dict, source: str = "rest") -> dict:
        with self._lock:
            rec = dict(ticker)
            rec["source"] = source
            rec["received_at"] = time.time()
            rec["received_at_iso"] = iso()
            try:
                rec["exchange_ts"] = int(ticker.get("ts") or 0)
            except (TypeError, ValueError):
                rec["exchange_ts"] = 0
            prev = self.tickers.get(ticker["inst_id"])
            if prev and prev.get("derived"):
                rec["derived"] = self._refresh_derived(rec, prev["derived"])
            self.tickers[ticker["inst_id"]] = rec
            return rec

    def get_ticker(self, inst_id: str) -> dict | None:
        with self._lock:
            return self.tickers.get(inst_id)

    def set_derived(self, inst_id: str, derived: dict) -> None:
        with self._lock:
            if inst_id in self.tickers:
                self.tickers[inst_id]["derived"] = derived

    def ticker_age(self, inst_id: str) -> float | None:
        with self._lock:
            t = self.tickers.get(inst_id)
            return None if not t else time.time() - t["received_at"]

    def is_ticker_stale(self, inst_id: str, max_age: float | None = None) -> bool:
        age = self.ticker_age(inst_id)
        return age is None or age > (max_age if max_age is not None else self.stale_after_sec)

    def all_tickers(self) -> list[dict]:
        with self._lock:
            return list(self.tickers.values())

    # ---- candles ----------------------------------------------------------
    def set_candles(self, inst_id: str, bar: str, rows: list[dict]) -> None:
        ordered = sorted(rows, key=lambda r: int(r["ts"]))
        with self._lock:
            self.candles[(inst_id, bar)] = ordered

    def get_candles(self, inst_id: str, bar: str) -> list[dict]:
        with self._lock:
            return list(self.candles.get((inst_id, bar), []))

    def apply_ws_candle(self, inst_id: str, bar: str, row: dict) -> bool:
        """Returns True when this update closed a candle."""
        with self._lock:
            key = (inst_id, bar)
            series = self.candles.setdefault(key, [])
            ts = int(row["ts"])
            if series and int(series[-1]["ts"]) == ts:
                series[-1] = row
                return row.get("confirm") == 1
            if series and ts < int(series[-1]["ts"]):
                # late/out-of-order candle for an older slot: replace if exists else ignore
                for i in range(len(series) - 1, -1, -1):
                    if int(series[i]["ts"]) == ts:
                        series[i] = row
                        break
                return False
            series.append(row)
            if len(series) > 3000:
                del series[: len(series) - 3000]
            return row.get("confirm") == 1

    # ---- books ------------------------------------------------------------
    def update_books(self, inst_id: str, books: dict) -> None:
        with self._lock:
            b = dict(books)
            b["received_at"] = time.time()
            b["received_at_iso"] = iso()
            self.books[inst_id] = b

    def get_books(self, inst_id: str) -> dict | None:
        with self._lock:
            return self.books.get(inst_id)

    # ---- features ---------------------------------------------------------
    def set_features(self, inst_id: str, timeframe: str, snapshot: dict) -> None:
        with self._lock:
            self.features[(inst_id, timeframe)] = snapshot

    def get_features(self, inst_id: str, timeframe: str) -> dict | None:
        with self._lock:
            return self.features.get((inst_id, timeframe))

    # ---- candidates (L3) --------------------------------------------------
    def promote_candidate(self, inst_id: str, reason: str, severity: str = "MEDIUM", ttl_sec: int = 900) -> dict:
        with self._lock:
            now = time.time()
            cand = self.candidates.get(inst_id) or {"inst_id": inst_id, "reasons": [], "promoted_at": iso(now_utc()), "score": 0}
            if reason not in cand["reasons"]:
                cand["reasons"].append(reason)
            cand["reasons"] = cand["reasons"][-6:]
            cand["severity"] = severity
            cand["expires_at"] = now + ttl_sec
            cand["expires_at_iso"] = iso(datetime.fromtimestamp(now + ttl_sec, tz=timezone.utc))
            cand["score"] = cand.get("score", 0) + {"LOW": 1, "MEDIUM": 2, "HIGH": 3, "CRITICAL": 4}.get(severity, 1)
            self.candidates[inst_id] = cand
            return cand

    def active_candidates(self) -> list[dict]:
        now = time.time()
        with self._lock:
            expired = [k for k, v in self.candidates.items() if v.get("expires_at", 0) <= now]
            for k in expired:
                self.candidates.pop(k, None)
            return list(self.candidates.values())

    def candidate_ids(self) -> set[str]:
        return {c["inst_id"] for c in self.active_candidates()}

    # ---- watchlist --------------------------------------------------------
    def set_watchlist(self, items: list[dict]) -> None:
        with self._lock:
            self.watchlist = {it["inst_id"]: it for it in items if it.get("inst_id")}

    def watchlist_ids(self) -> set[str]:
        with self._lock:
            return set(self.watchlist.keys())