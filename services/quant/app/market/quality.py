from __future__ import annotations

import threading
import time

from ..core.clock import iso


class DataQualityMonitor:
    def __init__(self):
        self._lock = threading.Lock()
        self.last_ws_message_at: float = 0.0
        self.last_scan_at: float = 0.0
        self.last_scan_error: str = ""
        self.ws_state: str = "disconnected"
        self.counters = {"stale_tickers": 0, "bad_price": 0, "out_of_order": 0, "ws_messages": 0, "ws_errors": 0, "scan_ok": 0, "scan_failed": 0}

    def inc(self, key: str, n: int = 1) -> None:
        with self._lock:
            self.counters[key] = self.counters.get(key, 0) + n

    def mark_ws_message(self) -> None:
        with self._lock:
            self.last_ws_message_at = time.time()
            self.counters["ws_messages"] += 1

    def mark_scan(self, ok: bool, error: str = "") -> None:
        with self._lock:
            self.last_scan_at = time.time()
            if ok:
                self.counters["scan_ok"] += 1
                self.last_scan_error = ""
            else:
                self.counters["scan_failed"] += 1
                self.last_scan_error = error

    def set_ws_state(self, state: str) -> None:
        with self._lock:
            self.ws_state = state

    def health(self, stale_ticker_count: int = 0) -> dict:
        with self._lock:
            return {
                "ws_state": self.ws_state,
                "last_ws_message_at": iso_from_ts(self.last_ws_message_at),
                "last_scan_at": iso_from_ts(self.last_scan_at),
                "last_scan_error": self.last_scan_error,
                "stale_tickers": stale_ticker_count,
                "counters": dict(self.counters),
                "checked_at": iso(),
            }


def iso_from_ts(ts: float) -> str | None:
    if not ts:
        return None
    from datetime import datetime, timezone
    return iso(datetime.fromtimestamp(ts, tz=timezone.utc))