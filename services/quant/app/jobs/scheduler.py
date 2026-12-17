"""Background scheduler: bounded asyncio loops for scanning, realtime subscriptions, paper ticks, risk evaluation, AI schedule."""
from __future__ import annotations

import asyncio
import logging
import time

from ..core.clock import iso

log = logging.getLogger(__name__)


class Scheduler:
    def __init__(self, state):
        self.state = state
        self.tasks: list[asyncio.Task] = []
        self.started = False
        self.last_runs: dict[str, str] = {}
        self.last_errors: dict[str, str] = {}
        self._stop = asyncio.Event()

    def start(self) -> None:
        if self.started:
            return
        self.started = True
        self._stop = asyncio.Event()
        self.tasks = [
            asyncio.create_task(self._scan_loop(), name="job-scan"),
            asyncio.create_task(self._realtime_loop(), name="job-realtime"),
            asyncio.create_task(self._paper_loop(), name="job-paper"),
            asyncio.create_task(self._risk_loop(), name="job-risk"),
            asyncio.create_task(self._ai_loop(), name="job-ai"),
        ]

    async def stop(self) -> None:
        self._stop.set()
        for t in self.tasks:
            t.cancel()
        for t in self.tasks:
            try:
                await t
            except (asyncio.CancelledError, Exception):
                pass
        self.tasks = []
        self.started = False

    def status(self) -> dict:
        return {"running": self.started, "jobs": [t.get_name() for t in self.tasks if not t.done()], "last_runs": self.last_runs, "last_errors": self.last_errors}

    async def _sleep(self, seconds: float) -> None:
        try:
            await asyncio.wait_for(self._stop.wait(), timeout=seconds)
        except asyncio.TimeoutError:
            pass

    def _rec(self, job: str, err: Exception | None = None) -> None:
        self.last_runs[job] = iso()
        if err is not None:
            self.last_errors[job] = f"{iso()} {type(err).__name__}: {str(getattr(err, 'message', err))[:200]}"

    async def _scan_loop(self) -> None:
        st = self.state
        # wait a little for bootstrap to finish
        await self._sleep(2.0)
        while not self._stop.is_set():
            try:
                await st.market_engine.scan_once()
                self._rec("scan")
            except Exception as exc:
                self._rec("scan", exc)
            await self._sleep(st.settings.scan_interval_sec)

    async def _realtime_loop(self) -> None:
        st = self.state
        await self._sleep(1.0)
        while not self._stop.is_set():
            try:
                st.watchlist_service.refresh_cache()
                await st.market_engine.sync_subscriptions()
                st.strategy_engine.expire_signals()
                self._rec("realtime")
            except Exception as exc:
                self._rec("realtime", exc)
            await self._sleep(3.0)

    async def _paper_loop(self) -> None:
        st = self.state
        await self._sleep(3.0)
        while not self._stop.is_set():
            try:
                await asyncio.to_thread(st.paper_engine.tick)
                self._rec("paper")
            except Exception as exc:
                self._rec("paper", exc)
            await self._sleep(st.settings.paper_tick_sec)

    async def _risk_loop(self) -> None:
        st = self.state
        await self._sleep(4.0)
        while not self._stop.is_set():
            try:
                await asyncio.to_thread(st.risk_engine.status, True)
                self._rec("risk")
            except Exception as exc:
                self._rec("risk", exc)
            await self._sleep(10.0)

    async def _ai_loop(self) -> None:
        st = self.state
        await self._sleep(10.0)
        interval = 1800.0
        while not self._stop.is_set():
            try:
                if st.settings.ai_enabled and st.market_engine.bootstrap_done:
                    await st.ai_engine.run("market_summary", trigger="scheduled")
                self._rec("ai")
            except Exception as exc:
                self._rec("ai", exc)
            await self._sleep(interval)