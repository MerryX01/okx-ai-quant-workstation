"""Application state container: constructs and wires all services (single-process modular monolith)."""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field

from .ai.engine import AIEngine
from .backtest.runner import BacktestRunner
from .core.clock import iso
from .core.events import EventBus
from .exchange.okx_rest import OkxPublicRest
from .features.engine import FeatureEngine
from .jobs.scheduler import Scheduler
from .live.approval import LiveApprovalService
from .market.cache import MarketCache
from .market.candles import CandleService
from .market.engine import MarketEngine
from .market.instruments import InstrumentRegistry
from .market.quality import DataQualityMonitor
from .market.scanner import UniverseScanner
from .market.watchlist import WatchlistService
from .market.ws_manager import WsManager
from .paper.engine import PaperEngine
from .paper.okx_demo import OkxDemoService
from .risk.engine import RiskEngine
from .storage.db import Database
from .storage.parquet_store import ParquetStore
from .strategies.engine import StrategyEngine

log = logging.getLogger(__name__)

APP_VERSION = "0.1.0"


@dataclass
class AppState:
    settings: object
    db: Database
    bus: EventBus
    cache: MarketCache
    quality: DataQualityMonitor
    parquet_store: ParquetStore
    rest: OkxPublicRest
    registry: InstrumentRegistry
    watchlist_service: WatchlistService
    candle_service: CandleService
    feature_engine: FeatureEngine
    scanner: UniverseScanner
    ws_manager: WsManager
    market_engine: MarketEngine
    strategy_engine: StrategyEngine
    backtest_runner: BacktestRunner
    risk_engine: RiskEngine
    paper_engine: PaperEngine
    okx_demo: OkxDemoService
    live_service: LiveApprovalService
    ai_engine: AIEngine
    scheduler: Scheduler
    started_at: str = field(default_factory=iso)
    started_at_ts: float = field(default_factory=__import__("time").time)
    boot_task: asyncio.Task | None = None
    boot_error: str = ""

    async def handle_strategy_signal(self, signal, config: dict) -> None:
        try:
            await asyncio.to_thread(self.paper_engine.on_strategy_signal, signal, config)
        except Exception as exc:
            log.exception("paper execution failed: %s", exc)
        try:
            self.ai_engine.on_signal_event(signal, config)
        except Exception as exc:  # pragma: no cover
            log.warning("ai signal trigger failed: %s", exc)

    async def boot(self) -> None:
        try:
            await self.market_engine.bootstrap()
            await self.ws_manager.start()
            await self.market_engine.sync_subscriptions()
            self.scheduler.start()
        except Exception as exc:
            self.boot_error = f"{iso()} {type(exc).__name__}: {exc}"
            log.exception("background boot failed: %s", exc)

    async def shutdown(self) -> None:
        try:
            await self.scheduler.stop()
        except Exception:
            pass
        try:
            await self.ws_manager.stop()
        except Exception:
            pass
        try:
            await self.rest.close()
        except Exception:
            pass
        try:
            self.db.close()
        except Exception:
            pass


def build_state(settings) -> AppState:
    bus = EventBus()
    db = Database(settings.data_dir)
    cache = MarketCache(stale_after_sec=max(30.0, settings.scan_interval_sec * 2.5))
    quality = DataQualityMonitor()
    parquet_store = ParquetStore(settings.data_dir)
    rest = OkxPublicRest(settings.okx_base_url, timeout=settings.request_timeout, proxy=settings.okx_proxy or None)
    registry = InstrumentRegistry(db, rest, cache, bus)
    watchlist_service = WatchlistService(db, cache, registry, bus)
    candle_service = CandleService(rest, cache, parquet_store)
    feature_engine = FeatureEngine(cache, candle_service, db, bus)
    scanner = UniverseScanner(rest, registry, cache, db, bus, quality, cooldown_sec=settings.anomaly_cooldown_sec)
    ws_manager = WsManager(settings, cache, quality, bus)
    market_engine = MarketEngine(settings, rest, registry, cache, candle_service, ws_manager, scanner, quality)
    strategy_engine = StrategyEngine(db, bus, cache, candle_service, feature_engine)
    backtest_runner = BacktestRunner(db, bus, candle_service, registry, strategy_engine)
    risk_engine = RiskEngine(db, bus, cache, registry)
    paper_engine = PaperEngine(db, bus, cache, registry, risk_engine, settings)
    risk_engine.paper_engine = paper_engine
    okx_demo = OkxDemoService(settings)
    live_service = LiveApprovalService(db, bus, cache, registry)
    ai_engine = AIEngine(settings, db, bus, cache, registry)
    state = AppState(
        settings=settings, db=db, bus=bus, cache=cache, quality=quality, parquet_store=parquet_store, rest=rest, registry=registry,
        watchlist_service=watchlist_service, candle_service=candle_service, feature_engine=feature_engine, scanner=scanner, ws_manager=ws_manager,
        market_engine=market_engine, strategy_engine=strategy_engine, backtest_runner=backtest_runner, risk_engine=risk_engine, paper_engine=paper_engine,
        okx_demo=okx_demo, live_service=live_service, ai_engine=ai_engine, scheduler=Scheduler({}),
    )
    state.scheduler = Scheduler(state)
    ai_engine.bind(state)
    ws_manager.on_candle_closed = strategy_engine.on_candle_closed
    strategy_engine.on_signal = state.handle_strategy_signal
    bus.add_listener("market.anomaly.detected", ai_engine.on_anomaly_event)
    return state