from __future__ import annotations

from decimal import Decimal

from ..features import indicators as ind
from ..market.candles import BAR_MS
from .base import BaseStrategy, Signal, make_no_trade, make_signal, register


class Momentum(BaseStrategy):
    strategy_id = "momentum"
    version = "0.1.0"
    name = "动量突破"
    family = "momentum"
    description = "ROC 动量上穿阈值 + 相对成交量放大 + 价格位于 EMA 趋势线上方，捕捉加速行情；RSI 过热时放弃追入。"

    def default_config(self) -> dict:
        return {
            "roc_period": 12, "roc_threshold": 1.5, "volume_ma": 20, "volume_mult": 1.3, "ema_filter": 50, "rsi_period": 14,
            "rsi_max": 80.0, "atr_period": 14, "atr_stop_mult": 2.0, "reward_risk": 2.0, "signal_valid_bars": 2, "allow_short": True,
        }

    def param_schema(self) -> list[dict]:
        return [
            {"name": "roc_period", "type": "int", "min": 3, "max": 60, "label": "ROC 周期"}, {"name": "roc_threshold", "type": "float", "min": 0.1, "max": 20, "label": "ROC 阈值(%)"},
            {"name": "volume_ma", "type": "int", "min": 5, "max": 60, "label": "成交量均线"}, {"name": "volume_mult", "type": "float", "min": 0.5, "max": 5, "label": "放量倍数"},
            {"name": "ema_filter", "type": "int", "min": 10, "max": 200, "label": "趋势 EMA 过滤"}, {"name": "rsi_period", "type": "int", "min": 5, "max": 30, "label": "RSI 周期"},
            {"name": "rsi_max", "type": "float", "min": 50, "max": 100, "label": "RSI 上限"}, {"name": "atr_period", "type": "int", "min": 5, "max": 30, "label": "ATR 周期"},
            {"name": "atr_stop_mult", "type": "float", "min": 0.5, "max": 6, "label": "ATR 止损倍数"}, {"name": "reward_risk", "type": "float", "min": 0.5, "max": 6, "label": "止盈 R 倍数"},
            {"name": "signal_valid_bars", "type": "int", "min": 1, "max": 10, "label": "信号有效 K 线数"}, {"name": "allow_short", "type": "bool", "label": "永续允许做空"},
        ]

    def warmup_requirements(self) -> dict:
        return {"bars": 80}

    def optimize_space(self, config: dict | None = None) -> dict[str, list]:
        return {
            "roc_threshold": [1.5, 2.5, 3.5],
            "volume_mult": [1.3, 1.8, 2.3],
            "atr_stop_mult": [2.0, 2.5, 3.0, 4.0],
            "reward_risk": [0.5, 1.0, 1.5, 2.0],
        }

    def allowed_regimes(self) -> list[str]:
        return ["ALL"]

    def blocked_regimes(self) -> list[str]:
        return ["INSUFFICIENT_DATA", "LOW_LIQUIDITY"]

    def evaluate(self, candles: list[dict], config: dict, inst_id: str, inst_type: str = "SPOT", timeframe: str = "1H") -> Signal:
        cfg = config
        need = max(cfg["roc_period"], cfg["volume_ma"], cfg["ema_filter"], cfg["rsi_period"], cfg["atr_period"]) + 3
        bars = len(candles)
        bar_ms = BAR_MS.get(timeframe, 3_600_000)
        created_ms = (int(candles[-1]["ts"]) + bar_ms) if bars else 0
        no = lambda msg, ev=None: make_no_trade(self.strategy_id, self.version, inst_id, inst_type, timeframe, created_ms, msg, ev)
        if bars < need:
            return no(f"数据不足：需要至少 {need} 根已收盘 K 线，当前 {bars} 根")
        closes = [float(c["close"]) for c in candles]
        highs = [float(c["high"]) for c in candles]
        lows = [float(c["low"]) for c in candles]
        vols = [float(c.get("volume") or 0) for c in candles]
        roc_a = ind.roc(closes, cfg["roc_period"])
        ema_a = ind.ema(closes, cfg["ema_filter"])
        rsi_a = ind.rsi(closes, cfg["rsi_period"])
        atr_a = ind.atr(highs, lows, closes, cfg["atr_period"])
        roc_v, roc_prev, ema_v, rsi_v, atr_v = ind.last_valid(roc_a), ind.last_valid(roc_a, 2), ind.last_valid(ema_a), ind.last_valid(rsi_a), ind.last_valid(atr_a)
        vol_base = sum(vols[-cfg["volume_ma"] - 1:-1]) / cfg["volume_ma"]
        rel_vol = (vols[-1] / vol_base) if vol_base > 0 else 0.0
        close = closes[-1]
        if any(v is None for v in (roc_v, roc_prev, ema_v, rsi_v, atr_v)):
            return no("指标预热不足")
        ev = {"close": close, "roc": round(roc_v, 3), "roc_prev": round(roc_prev, 3), "rel_volume": round(rel_vol, 3), "ema_filter": round(ema_v, 8), "rsi": round(rsi_v, 2), "atr": round(atr_v, 8), "thresholds": {"roc": cfg["roc_threshold"], "vol": cfg["volume_mult"]}}

        long_ok = roc_v >= cfg["roc_threshold"] and roc_prev < cfg["roc_threshold"] and rel_vol >= cfg["volume_mult"] and close > ema_v and rsi_v <= cfg["rsi_max"]
        if long_ok:
            stop = Decimal(str(close - atr_v * cfg["atr_stop_mult"]))
            if stop <= 0:
                stop = Decimal(str(close * 0.95))
            risk = Decimal(str(close)) - stop
            tp = Decimal(str(close)) + risk * Decimal(str(cfg["reward_risk"]))
            expl = (f"ROC({cfg['roc_period']}) 由 {roc_prev:.2f}% 上穿阈值至 {roc_v:.2f}%（≥{cfg['roc_threshold']}%），相对成交量 {rel_vol:.2f}×≥{cfg['volume_mult']}×，"
                    f"收盘 {close:.6g} 位于 EMA{cfg['ema_filter']}({ema_v:.6g}) 上方，RSI={rsi_v:.1f}≤{cfg['rsi_max']} 未过热。")
            return make_signal(self.strategy_id, self.version, inst_id, inst_type, timeframe, created_ms, bar_ms, "LONG", "ENTRY_CANDIDATE",
                               Decimal(str(close)), stop, tp, ev, expl, ["MOMENTUM", "VOLUME_CONFIRMED"], cfg["signal_valid_bars"])

        short_ok = (inst_type == "SWAP" and cfg.get("allow_short", True) and roc_v <= -cfg["roc_threshold"] and roc_prev > -cfg["roc_threshold"]
                    and rel_vol >= cfg["volume_mult"] and close < ema_v and rsi_v >= 100 - cfg["rsi_max"])
        if short_ok:
            stop = Decimal(str(close + atr_v * cfg["atr_stop_mult"]))
            risk = stop - Decimal(str(close))
            tp = Decimal(str(close)) - risk * Decimal(str(cfg["reward_risk"]))
            if tp <= 0:
                return no("做空止盈价为非正数", ev)
            expl = f"ROC({cfg['roc_period']}) 由 {roc_prev:.2f}% 下穿至 {roc_v:.2f}%，相对成交量 {rel_vol:.2f}×，价格跌破 EMA{cfg['ema_filter']}，动量转空（仅永续）。"
            return make_signal(self.strategy_id, self.version, inst_id, inst_type, timeframe, created_ms, bar_ms, "SHORT", "ENTRY_CANDIDATE",
                               Decimal(str(close)), stop, tp, ev, expl, ["MOMENTUM", "VOLUME_CONFIRMED"], cfg["signal_valid_bars"])

        reasons = []
        if not (roc_v >= cfg["roc_threshold"] and roc_prev < cfg["roc_threshold"]):
            reasons.append(f"ROC={roc_v:.2f}%（前值 {roc_prev:.2f}%）未形成向上穿越 {cfg['roc_threshold']}%")
        if rel_vol < cfg["volume_mult"]:
            reasons.append(f"相对成交量 {rel_vol:.2f}× < {cfg['volume_mult']}×")
        if close <= ema_v:
            reasons.append(f"价格未站上 EMA{cfg['ema_filter']}")
        if rsi_v > cfg["rsi_max"]:
            reasons.append(f"RSI={rsi_v:.1f} 过热")
        return no("NO_TRADE：" + "；".join(reasons), ev)


register(Momentum())