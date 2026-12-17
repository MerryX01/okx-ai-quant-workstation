"""Strategy protocol, shared Signal schema and registry."""
from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import dataclass, field, asdict
from decimal import Decimal
from pathlib import Path

from ..core.clock import from_ms, iso
from ..core.decimals import D, fmt


@dataclass
class Signal:
    signal_id: str
    strategy_id: str
    strategy_version: str
    inst_id: str
    inst_type: str
    timeframe: str
    direction: str
    signal_type: str
    created_at: str
    valid_until: str
    entry_reference: str
    stop_reference: str | None
    take_profit_reference: str | None
    evidence: dict = field(default_factory=dict)
    risk_tags: list = field(default_factory=list)
    explanation: str = ""

    def to_dict(self) -> dict:
        return asdict(self)

    @property
    def is_actionable(self) -> bool:
        return self.signal_type in ("ENTRY_CANDIDATE", "EXIT_CANDIDATE") and self.direction in ("LONG", "SHORT")


def make_no_trade(strategy_id: str, version: str, inst_id: str, inst_type: str, timeframe: str, created_ms: int, explanation: str, evidence: dict | None = None) -> Signal:
    return Signal(
        signal_id=str(uuid.uuid4()), strategy_id=strategy_id, strategy_version=version, inst_id=inst_id, inst_type=inst_type,
        timeframe=timeframe, direction="NONE", signal_type="NO_TRADE", created_at=iso(from_ms(created_ms)),
        valid_until=iso(from_ms(created_ms)), entry_reference="", stop_reference=None, take_profit_reference=None,
        evidence=evidence or {}, risk_tags=[], explanation=explanation,
    )


def make_signal(strategy_id: str, version: str, inst_id: str, inst_type: str, timeframe: str, created_ms: int, bar_ms: int,
                direction: str, signal_type: str, entry: Decimal, stop: Decimal | None, take_profit: Decimal | None,
                evidence: dict, explanation: str, risk_tags: list[str] | None = None, valid_bars: int = 2) -> Signal:
    sid = str(uuid.uuid5(uuid.NAMESPACE_URL, f"{strategy_id}:{version}:{inst_id}:{timeframe}:{created_ms}:{direction}:{signal_type}"))
    return Signal(
        signal_id=sid, strategy_id=strategy_id, strategy_version=version, inst_id=inst_id, inst_type=inst_type, timeframe=timeframe,
        direction=direction, signal_type=signal_type, created_at=iso(from_ms(created_ms)),
        valid_until=iso(from_ms(created_ms + max(1, valid_bars) * bar_ms)),
        entry_reference=fmt(entry, 8), stop_reference=(fmt(stop, 8) if stop is not None else None),
        take_profit_reference=(fmt(take_profit, 8) if take_profit is not None else None),
        evidence=evidence, risk_tags=risk_tags or [], explanation=explanation,
    )


class ConfigError(ValueError):
    pass


class BaseStrategy:
    strategy_id: str = ""
    version: str = "0.1.0"
    name: str = ""
    description: str = ""
    family: str = ""

    def default_config(self) -> dict:  # pragma: no cover - overridden
        raise NotImplementedError

    def param_schema(self) -> list[dict]:
        return []

    def validate_config(self, config: dict | None) -> dict:
        merged = dict(self.default_config())
        for k, v in (config or {}).items():
            if k not in merged:
                raise ConfigError(f"未知参数: {k}")
            if isinstance(merged[k], bool):
                if not isinstance(v, bool):
                    raise ConfigError(f"参数 {k} 必须为布尔值")
                merged[k] = v
            elif isinstance(merged[k], int):
                if isinstance(v, bool) or not isinstance(v, (int, float)) or int(v) != v:
                    raise ConfigError(f"参数 {k} 必须为整数")
                merged[k] = int(v)
            elif isinstance(merged[k], float):
                if isinstance(v, bool) or not isinstance(v, (int, float)):
                    raise ConfigError(f"参数 {k} 必须为数值")
                merged[k] = float(v)
            elif isinstance(merged[k], str):
                merged[k] = str(v)
            else:
                merged[k] = v
        for spec in self.param_schema():
            name, val = spec["name"], merged[spec["name"]]
            if "min" in spec and val < spec["min"]:
                raise ConfigError(f"参数 {name}={val} 小于下限 {spec['min']}")
            if "max" in spec and val > spec["max"]:
                raise ConfigError(f"参数 {name}={val} 大于上限 {spec['max']}")
        return merged

    def warmup_requirements(self) -> dict:
        return {"bars": 210}

    def optimize_space(self, config: dict | None = None) -> dict[str, list]:
        """返回供参数优化器使用的关键参数候选值（子类覆写；默认不优化）。"""
        return {}

    def allowed_regimes(self) -> list[str]:
        return ["ALL"]

    def blocked_regimes(self) -> list[str]:
        return ["INSUFFICIENT_DATA", "LOW_LIQUIDITY"]

    def on_market_event(self, event: dict, context: dict) -> list[Signal]:
        candles = event.get("candles") or []
        sig = self.evaluate(candles, event.get("config") or self.default_config(), event.get("inst_id", ""), context.get("inst_type", "SPOT"), context.get("timeframe", "1H"))
        return [sig]

    def evaluate(self, candles: list[dict], config: dict, inst_id: str, inst_type: str = "SPOT", timeframe: str = "1H") -> Signal:  # pragma: no cover
        raise NotImplementedError

    def get_metadata(self) -> dict:
        return {
            "strategy_id": self.strategy_id, "version": self.version, "name": self.name, "description": self.description,
            "family": self.family, "param_schema": self.param_schema(), "default_config": self.default_config(),
            "optimize_space": self.optimize_space(self.default_config()),
            "warmup": self.warmup_requirements(), "allowed_regimes": self.allowed_regimes(), "blocked_regimes": self.blocked_regimes(),
        }

    def code_hash(self) -> str:
        try:
            src = Path(__import__(self.__class__.__module__, fromlist=["x"]).__file__).read_bytes()
        except Exception:
            src = self.strategy_id.encode()
        return hashlib.sha256(src).hexdigest()[:16]


_REGISTRY: dict[str, BaseStrategy] = {}


def register(strategy: BaseStrategy) -> BaseStrategy:
    _REGISTRY[strategy.strategy_id] = strategy
    return strategy


def get_strategy(strategy_id: str) -> BaseStrategy:
    if strategy_id not in _REGISTRY:
        raise KeyError(strategy_id)
    return _REGISTRY[strategy_id]


def all_strategies() -> list[BaseStrategy]:
    return list(_REGISTRY.values())


def load_builtin_strategies() -> None:
    from . import trend_following, breakout, mean_reversion, momentum  # noqa: F401  (register on import)


def config_hash(strategy: BaseStrategy, config: dict) -> str:
    payload = json.dumps({"code": strategy.code_hash(), "config": config}, sort_keys=True)
    return hashlib.sha256(payload.encode()).hexdigest()[:16]