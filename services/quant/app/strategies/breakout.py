from __future__ import annotations

from decimal import Decimal

import numpy as np

from ..features import indicators as ind
from ..market.candles import BAR_MS
from .base import BaseStrategy, Signal, make_no_trade, make_signal, register


class Breakout(BaseStrategy):
    strategy_id = "breakout"
    version = "0.1.0"
    name = "区间突破"
    family = "breakout"
    description = "收盘价突破前 N 根 K 线高点（带缓冲），成交量相对前 20 根基准放大确认，且收盘位于当根 K 线强势区，过滤假突破。"

    def default_config(self) -> dict:
        return {
            "lookback": 20, "buffer_pct": 0.1, "volume_ma": 20, "volume_mult": 1.5, "close_strength_min": 0.6,
            "atr_period": 14, "atr_stop_mult": 2.0, "reward_risk": 2.0, "signal_valid_bars": 2, "allow_short": True,
        }

    def param_schema(self) -> list[dict]:
        return [
            {"name": "lookback", "type": "int", "min": 5, "max": 120, "label": "突破回看根数"}, {"name": "buffer_pct", "type": "float", "min": 0, "max": 3, "label": "突破缓冲(%)"},
            {"name": "volume_ma", "type": "int", "min": 5, "max": 60, "label": "成交量均线"}, {"name": "volume_mult", "type": "float", "min": 0.5, "max": 5, "label": "放量倍数"},
            {"name": "close_strength_min", "type": "float", "min": 0, "max": 1, "label": "收盘强度下限"}, {"name": "atr_period", "type": "int", "min": 5, "max": 30, "label": "ATR 周期"},
            {"name": "atr_stop_mult", "type": "float", "min": 0.5, "max": 6, "label": "ATR 止损倍数"}, {"name": "reward_risk", "type": "float", "min": 0.5, "max": 6, "label": "止盈 R 倍数"},
            {"name": "signal_valid_bars", "type": "int", "min": 1, "max": 10, "label": "信号有效 K 线数"}, {"name": "allow_short", "type": "bool", "label": "永续允许做空"},
        ]

    def warmup_requirements(self) -> dict:
        return {"bars": 60}

    def optimize_space(self, config: dict | None = None) -> dict[str, list]:
        return {
            "lookback": [10, 20, 30],
            "volume_mult": [1.5, 2.0, 2.5],
            "atr_stop_mult": [2.0, 2.5, 3.0],
            "reward_risk": [0.5, 1.0, 1.5, 2.0],
        }

    def allowed_regimes(self) -> list[str]:
        return ["ALL"]

    def blocked_regimes(self) -> list[str]:
        return ["INSUFFICIENT_DATA", "LOW_LIQUIDITY"]

    def evaluate(self, candles: list[dict], config: dict, inst_id: str, inst_type: str = "SPOT", timeframe: str = "1H") -> Signal:
        cfg = config
        need = max(cfg["lookback"], cfg["volume_ma"], cfg["atr_period"]) + 2
        bars = len(candles)
        bar_ms = BAR_MS.get(timeframe, 3_600_000)
        created_ms = (int(candles[-1]["ts"]) + bar_ms) if bars else 0
        no = lambda msg, ev=None: make_no_trade(self.strategy_id, self.version, inst_id, inst_type, timeframe, created_ms, msg, ev)
        if bars < need:
            return no(f"数据不足：需要至少 {need} 根已收盘 K 线，当前 {bars} 根")
        closes = np.array([float(c["close"]) for c in candles])
        highs = np.array([float(c["high"]) for c in candles])
        lows = np.array([float(c["low"]) for c in candles])
        vols = np.array([float(c.get("volume") or 0) for c in candles])
        lb = cfg["lookback"]
        prior_high = float(np.max(highs[-lb - 1:-1]))
        prior_low = float(np.min(lows[-lb - 1:-1]))
        vol_base = float(np.mean(vols[-cfg["volume_ma"] - 1:-1]))
        rel_vol = float(vols[-1] / vol_base) if vol_base > 0 else 0.0
        atr_a = ind.atr(highs, lows, closes, cfg["atr_period"])
        atr_v = ind.last_valid(atr_a)
        close, high, low, open_ = float(closes[-1]), float(highs[-1]), float(lows[-1]), float(candles[-1]["open"])
        rng = high - low
        close_strength = ((close - low) / rng) if rng > 0 else 0.5
        ev = {"close": close, "prior_high": prior_high, "prior_low": prior_low, "buffer_pct": cfg["buffer_pct"], "rel_volume": round(rel_vol, 3),
              "close_strength": round(close_strength, 3), "atr": round(atr_v, 8) if atr_v else None, "lookback": lb}
        if atr_v is None:
            return no("ATR 预热不足", ev)

        long_ok = close > prior_high * (1 + cfg["buffer_pct"] / 100.0) and rel_vol >= cfg["volume_mult"] and close_strength >= cfg["close_strength_min"] and close > open_
        if long_ok:
            stop = Decimal(str(close - atr_v * cfg["atr_stop_mult"]))
            if stop >= Decimal(str(close)):
                stop = Decimal(str(prior_high))
            if stop <= 0 or stop >= Decimal(str(close)):
                stop = Decimal(str(close * 0.97))
            risk = Decimal(str(close)) - stop
            tp = Decimal(str(close)) + risk * Decimal(str(cfg["reward_risk"]))
            expl = (f"收盘价 {close:.6g} 突破前 {lb} 根最高价 {prior_high:.6g}（缓冲 {cfg['buffer_pct']}%），成交量 {rel_vol:.2f}× 于前 {cfg['volume_ma']} 根均量"
                    f"（阈值 {cfg['volume_mult']}×），收盘强度 {close_strength:.2f}≥{cfg['close_strength_min']}，确认为有效向上突破。")
            return make_signal(self.strategy_id, self.version, inst_id, inst_type, timeframe, created_ms, bar_ms, "LONG", "ENTRY_CANDIDATE",
                               Decimal(str(close)), stop, tp, ev, expl, ["BREAKOUT", "VOLUME_CONFIRMED"], cfg["signal_valid_bars"])

        short_ok = (inst_type == "SWAP" and cfg.get("allow_short", True) and close < prior_low * (1 - cfg["buffer_pct"] / 100.0)
                    and rel_vol >= cfg["volume_mult"] and (1 - close_strength) >= cfg["close_strength_min"] and close < open_)
        if short_ok:
            stop = Decimal(str(close + atr_v * cfg["atr_stop_mult"]))
            risk = stop - Decimal(str(close))
            tp = Decimal(str(close)) - risk * Decimal(str(cfg["reward_risk"]))
            if tp <= 0:
                return no("做空止盈价为非正数，放弃信号", ev)
            expl = (f"收盘价 {close:.6g} 跌破前 {lb} 根最低价 {prior_low:.6g}，成交量 {rel_vol:.2f}× 基准，收盘位于当根 K 线下沿，确认为有效向下突破（仅永续）。")
            return make_signal(self.strategy_id, self.version, inst_id, inst_type, timeframe, created_ms, bar_ms, "SHORT", "ENTRY_CANDIDATE",
                               Decimal(str(close)), stop, tp, ev, expl, ["BREAKOUT", "VOLUME_CONFIRMED"], cfg["signal_valid_bars"])

        reasons = []
        if not (close > prior_high * (1 + cfg["buffer_pct"] / 100.0) or close < prior_low * (1 - cfg["buffer_pct"] / 100.0)):
            reasons.append(f"收盘价未突破区间 [{prior_low:.6g}, {prior_high:.6g}] 加缓冲")
        if rel_vol < cfg["volume_mult"]:
            reasons.append(f"相对成交量 {rel_vol:.2f}× 低于阈值 {cfg['volume_mult']}×")
        if close_strength < cfg["close_strength_min"]:
            reasons.append(f"收盘强度 {close_strength:.2f} 偏低")
        return no("NO_TRADE：" + "；".join(reasons), ev)


register(Breakout())