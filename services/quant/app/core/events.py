from __future__ import annotations

import asyncio
import json
import uuid
from collections import deque
from typing import Any

from .clock import iso


class EventBus:
    """In-process pub/sub with monotonic sequence numbers. Bounded queues drop oldest to protect memory."""

    def __init__(self, history_size: int = 300, queue_size: int = 500):
        self._seq = 0
        self._history: deque[dict] = deque(maxlen=history_size)
        self._subscribers: set[asyncio.Queue] = set()
        self._queue_size = queue_size
        self._listeners: dict[str, list] = {}

    def add_listener(self, event_type: str, callback) -> None:
        """In-process hook invoked synchronously on publish (callback should schedule async work itself)."""
        self._listeners.setdefault(event_type, []).append(callback)

    @property
    def sequence(self) -> int:
        return self._seq

    def publish(self, event_type: str, payload: dict[str, Any]) -> dict:
        self._seq += 1
        event = {
            "event_id": str(uuid.uuid4()),
            "event_type": event_type,
            "occurred_at": iso(),
            "sequence": self._seq,
            "payload": payload,
        }
        self._history.append(event)
        for cb in self._listeners.get(event_type, []) + self._listeners.get("*", []):
            try:
                cb(event)
            except Exception:  # pragma: no cover - listeners must never break publishers
                pass
        dead = []
        for q in self._subscribers:
            try:
                q.put_nowait(event)
            except asyncio.QueueFull:
                try:
                    q.get_nowait()
                    q.put_nowait(event)
                except Exception:  # pragma: no cover
                    dead.append(q)
        for q in dead:
            self._subscribers.discard(q)
        return event

    def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=self._queue_size)
        self._subscribers.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        self._subscribers.discard(q)

    def history(self, after_sequence: int = 0, limit: int = 200) -> list[dict]:
        items = [e for e in self._history if e["sequence"] > after_sequence]
        return items[-limit:]

    @property
    def subscriber_count(self) -> int:
        return len(self._subscribers)

    def snapshot_json(self) -> str:
        return json.dumps({"sequence": self._seq})