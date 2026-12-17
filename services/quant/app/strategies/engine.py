"""Strategy Engine: immutable versions, start/pause state, live (paper) signal generation with dedupe & expiry."""
from __future__ import annotations

import json
import logging
from typing import Awaitable, Callable

from ..core.audit import write_audit
from ..core.clock import iso, now_utc, parse_iso
from ..storage.models import StrategyDefinition, StrategySignal, StrategyState, StrategyVersion
from .base import BaseStrategy, Signal, all_strategies, config_hash, get_strategy, load_builtin_strategies

log = logging.getLogger(__name__)

OnSignal = Callable[[Signal, dict], Awaitable[None]]


class StrategyEngine:
    def __init__(self, db, bus, cache, candle_service, feature_engine=None):
        self.db = db
        self.bus = bus
        self.cache = cache
        self.candles = candle_service
        self.features = feature_engine
        self.on_signal: OnSignal | None = None
        load_builtin_strategies()
        self._bootstrap()

    # ---- bootstrap --------------------------------------------------------
    def _bootstrap(self) -> None:
        now = iso()
        with self.db.session() as s:
            for st in all_strategies():
                d = s.get(StrategyDefinition, st.strategy_id)
                if d is None:
                    s.add(StrategyDefinition(strategy_id=st.strategy_id, name=st.name, description=st.description, enabled=True, created_at=now))
                state = s.get(StrategyState, st.strategy_id)
                if state is None:
                    cfg = st.default_config()
                    ver = self._ensure_version_row(s, st, cfg, now)
                    s.add(StrategyState(strategy_id=st.strategy_id, status="paused", active_version_id=ver.id, timeframe="1H", inst_ids_json="[]", updated_at=now))
            s.commit()

    @staticmethod
    def _ensure_version_row(s, st: BaseStrategy, config: dict, now: str) -> StrategyVersion:
        h = config_hash(st, config)
        existing = s.query(StrategyVersion).filter_by(strategy_id=st.strategy_id, code_hash=h).order_by(StrategyVersion.id.desc()).first()
        if existing:
            return existing
        count = s.query(StrategyVersion).filter_by(strategy_id=st.strategy_id).count()
        v = StrategyVersion(strategy_id=st.strategy_id, version=f"{st.version}-c{count + 1}", config_json=json.dumps(config, ensure_ascii=False, sort_keys=True), code_hash=h, created_at=now)
        s.add(v)
        s.flush()
        return v

    # ---- helpers ----------------------------------------------------------
    def _state(self, s, strategy_id: str) -> StrategyState:
        st = s.get(StrategyState, strategy_id)
        if st is None:
            raise KeyError(strategy_id)
        return st

    def _version(self, s, version_id: int) -> StrategyVersion | None:
        return s.get(StrategyVersion, version_id)

    def get_active_config(self, strategy_id: str) -> dict:
        with self.db.session() as s:
            st = self._state(s, strategy_id)
            v = self._version(s, st.active_version_id)
            if v is None:
                return get_strategy(strategy_id).default_config()
            return json.loads(v.config_json)

    def get_state(self, strategy_id: str) -> dict:
        with self.db.session() as s:
            st = self._state(s, strategy_id)
            v = self._version(s, st.active_version_id)
            return {"strategy_id": strategy_id, "status": st.status, "timeframe": st.timeframe, "inst_ids": json.loads(st.inst_ids_json),
                    "active_version_id": st.active_version_id, "active_version": v.version if v else None,
                    "config": json.loads(v.config_json) if v else {}, "code_hash": v.code_hash if v else "", "updated_at": st.updated_at}

    # ---- catalog / detail --------------------------------------------------
    def list_strategies(self) -> list[dict]:
        out = []
        with self.db.session() as s:
            for st in all_strategies():
                state = self.get_state(st.strategy_id)
                ver_count = s.query(StrategyVersion).filter_by(strategy_id=st.strategy_id).count()
                sig_count = s.query(StrategySignal).filter_by(strategy_id=st.strategy_id).count()
                last_sig = s.query(StrategySignal).filter_by(strategy_id=st.strategy_id).order_by(StrategySignal.created_at.desc()).first()
                meta = st.get_metadata()
                meta.update({"state": state, "version_count": ver_count, "signal_count": sig_count,
                             "last_signal_at": last_sig.created_at if last_sig else None,
                             "execution_mode": "RESEARCH_AND_PAPER_ONLY", "live_allowed": False})
                out.append(meta)
        return out

    def get_detail(self, strategy_id: str) -> dict:
        st = get_strategy(strategy_id)
        meta = st.get_metadata()
        meta["state"] = self.get_state(strategy_id)
        meta["execution_mode"] = "RESEARCH_AND_PAPER_ONLY"
        meta["live_allowed"] = False
        with self.db.session() as s:
            versions = s.query(StrategyVersion).filter_by(strategy_id=strategy_id).order_by(StrategyVersion.id.desc()).limit(30).all()
            meta["versions"] = [{"id": v.id, "version": v.version, "config": json.loads(v.config_json), "code_hash": v.code_hash, "created_at": v.created_at} for v in versions]
        return meta

    # ---- mutations (audited) ----------------------------------------------
    def update_config(self, strategy_id: str, config: dict | None = None, timeframe: str | None = None, inst_ids: list[str] | None = None, actor: str = "user") -> dict:
        st = get_strategy(strategy_id)
        with self.db.session() as s:
            state = self._state(s, strategy_id)
            before = self.get_state(strategy_id)
            new_cfg = st.validate_config(config if config is not None else before["config"])
            new_tf = timeframe or state.timeframe
            from ..market.instruments import SUPPORTED_BARS
            if new_tf not in SUPPORTED_BARS:
                raise ValueError(f"不支持的周期: {new_tf}")
            new_inst = list(inst_ids) if inst_ids is not None else before["inst_ids"]
            now = iso()
            if json.dumps(new_cfg, sort_keys=True) != json.dumps(before["config"], sort_keys=True):
                # 已用于回测/模拟交易的版本不可覆盖：参数变更产生新版本
                ver = self._ensure_version_row(s, st, new_cfg, now)
                state.active_version_id = ver.id
            state.timeframe = new_tf
            state.inst_ids_json = json.dumps(new_inst)
            state.updated_at = now
            s.commit()
            after = self.get_state(strategy_id)
            write_audit(s, actor, "strategy.config.update", strategy_id, before, after)
            s.commit()
        return after

    def start(self, strategy_id: str, actor: str = "user") -> dict:
        get_strategy(strategy_id)
        with self.db.session() as s:
            state = self._state(s, strategy_id)
            before = {"status": state.status}
            state.status = "running"
            state.updated_at = iso()
            write_audit(s, actor, "strategy.start", strategy_id, before, {"status": "running", "mode": "RESEARCH_AND_PAPER_ONLY"})
            s.commit()
        if self.bus:
            self.bus.publish("strategy.status.changed", {"strategy_id": strategy_id, "status": "running"})
        return self.get_state(strategy_id)

    def pause(self, strategy_id: str, actor: str = "user") -> dict:
        get_strategy(strategy_id)
        with self.db.session() as s:
            state = self._state(s, strategy_id)
            before = {"status": state.status}
            state.status = "paused"
            state.updated_at = iso()
            write_audit(s, actor, "strategy.pause", strategy_id, before, {"status": "paused"})
            s.commit()
        if self.bus:
            self.bus.publish("strategy.status.changed", {"strategy_id": strategy_id, "status": "paused"})
        return self.get_state(strategy_id)

    # ---- signals -----------------------------------------------------------
    def signals(self, strategy_id: str | None = None, limit: int = 100, status: str | None = None, inst_id: str | None = None) -> list[dict]:
        with self.db.session() as s:
            q = s.query(StrategySignal)
            if strategy_id:
                q = q.filter_by(strategy_id=strategy_id)
            if status:
                q = q.filter_by(status=status)
            if inst_id:
                q = q.filter(StrategySignal.inst_id == inst_id)
            rows = q.order_by(StrategySignal.created_at.desc()).limit(min(limit, 500)).all()
            return [self._signal_row(r) for r in rows]

    @staticmethod
    def _signal_row(r: StrategySignal) -> dict:
        d = json.loads(r.signal_json)
        d.update({"status": r.status, "stored_at": r.created_at})
        return d

    def _window_for(self, st: BaseStrategy) -> int:
        return int(st.warmup_requirements().get("bars", 210)) + 40

    async def evaluate(self, strategy_id: str, inst_id: str, timeframe: str | None = None, persist: bool = False, inst_type: str | None = None) -> dict:
        st = get_strategy(strategy_id)
        state = self.get_state(strategy_id)
        tf = timeframe or state["timeframe"]
        inst = None
        from ..market.candles import BAR_MS
        if inst_type is None:
            inst = self.cache.instruments.get(inst_id)
            inst_type = inst["inst_type"] if inst else ("SWAP" if inst_id.endswith("-SWAP") else "SPOT")
        window = self._window_for(st)
        series = await self.candles.get_series(inst_id, tf, limit=window, closed_only=True)
        sig = st.evaluate(series[-window:], state["config"], inst_id, inst_type, tf)
        d = sig.to_dict()
        if persist and sig.is_actionable:
            await self._store_signal(sig, state["active_version_id"], status="ACTIVE")
            d["persisted"] = True
        return d

    async def _store_signal(self, sig: Signal, version_id: int, status: str = "ACTIVE") -> bool:
        with self.db.session() as s:
            if s.get(StrategySignal, sig.signal_id):
                return False
            # duplicate guard: same strategy/inst/direction still ACTIVE
            dup = s.query(StrategySignal).filter_by(strategy_id=sig.strategy_id, inst_id=sig.inst_id, direction=sig.direction, status="ACTIVE").first()
            if dup:
                return False
            s.add(StrategySignal(
                signal_id=sig.signal_id, strategy_id=sig.strategy_id, strategy_version=sig.strategy_version, strategy_version_id=version_id,
                inst_id=sig.inst_id, inst_type=sig.inst_type, timeframe=sig.timeframe, direction=sig.direction, signal_type=sig.signal_type,
                signal_json=json.dumps(sig.to_dict(), ensure_ascii=False), status=status, created_at=sig.created_at, valid_until=sig.valid_until,
            ))
            s.commit()
        if self.bus:
            self.bus.publish("strategy.signal.created", {"signal_id": sig.signal_id, "strategy_id": sig.strategy_id, "inst_id": sig.inst_id, "direction": sig.direction, "timeframe": sig.timeframe, "created_at": sig.created_at})
        return True

    async def on_candle_closed(self, inst_id: str, bar: str, row: dict) -> list[dict]:
        """Called by WsManager on confirmed candle close. Evaluates all running strategies bound to this timeframe."""
        produced = []
        states = []
        with self.db.session() as s:
            for st_row in s.query(StrategyState).filter_by(status="running").all():
                if st_row.timeframe == bar:
                    states.append(self.get_state(st_row.strategy_id))
        if not states:
            return produced
        for state in states:
            sid = state["strategy_id"]
            targets = state["inst_ids"] or sorted(self.cache.watchlist_ids())
            if inst_id not in targets:
                continue
            st = get_strategy(sid)
            window = self._window_for(st)
            series = self.cache.get_candles(inst_id, bar)
            closed = [c for c in series if int(c.get("confirm", 1)) == 1]
            if len(closed) < window - 40:
                # try REST ensure (cold cache after restart)
                try:
                    closed = await self.candles.get_series(inst_id, bar, limit=window, closed_only=True)
                except Exception:
                    continue
            inst = self.cache.instruments.get(inst_id) or {}
            sig = st.evaluate(closed[-window:], state["config"], inst_id, inst.get("inst_type", "SPOT"), bar)
            # update feature snapshot on close
            if self.features is not None:
                try:
                    await self.features.analyze(inst_id, bar, persist=True)
                except Exception as exc:
                    log.warning("feature analyze failed on close %s %s: %s", inst_id, bar, exc)
            if sig.is_actionable:
                stored = await self._store_signal(sig, state["active_version_id"])
                if stored:
                    produced.append(sig.to_dict())
                    if self.on_signal:
                        try:
                            await self.on_signal(sig, state["config"])
                        except Exception as exc:
                            log.exception("on_signal hook failed: %s", exc)
        return produced

    def expire_signals(self) -> int:
        now = now_utc()
        expired = 0
        with self.db.session() as s:
            rows = s.query(StrategySignal).filter_by(status="ACTIVE").all()
            for r in rows:
                try:
                    if parse_iso(r.valid_until) < now:
                        r.status = "EXPIRED"
                        expired += 1
                except Exception:
                    continue
            if expired:
                s.commit()
        return expired

    def recent_conflicts(self, inst_id: str) -> dict:
        """Signals for one instrument in last 24h grouped by direction to expose agreement/conflict."""
        from datetime import timedelta
        since = iso(now_utc() - timedelta(hours=24))
        with self.db.session() as s:
            rows = s.query(StrategySignal).filter(StrategySignal.inst_id == inst_id, StrategySignal.created_at >= since).order_by(StrategySignal.created_at.desc()).limit(50).all()
            items = [self._signal_row(r) for r in rows]
        longs = [i for i in items if i.get("direction") == "LONG"]
        shorts = [i for i in items if i.get("direction") == "SHORT"]
        if longs and shorts:
            verdict = "CONFLICT"
            note = "同一品种 24H 内同时出现多头与空头信号；各策略共享 EMA/RSI/ATR 等指标，不按简单多数投票，需人工或市场状态判定。"
        elif longs or shorts:
            verdict = "ALIGNED"
            note = "24H 内信号方向一致；但仍可能共享指标而高度相关，不构成独立证据叠加。"
        else:
            verdict = "NONE"
            note = "24H 内该品种暂无策略信号，允许 NO_TRADE。"
        return {"inst_id": inst_id, "verdict": verdict, "note": note, "long_count": len(longs), "short_count": len(shorts), "signals": items}