from __future__ import annotations

from decimal import Decimal

from ..features import indicators as ind
from ..features.market_state import classify_regime
from ..market.candles import BAR_MS
from .base import BaseStrategy, Signal, make_no_trade, make_signal, register


class MeanReversion(BaseStrategy):
    strategy_id = "mean_reversion"
    version = "0.2.0"
    name = "均值回归"
    family = "mean_reversion"
    description = "仅在区间/低波动状态下生效：价格触及布林带下轨且 RSI 超卖时逆向做多；止盈取中轨与 R 倍数中较近者，ATR 止损。永续可对称做空。"

    def default_config(self) -> dict:
        return {
            "rsi_period": 14, "rsi_oversold": 30.0, "bb_period": 20, "bb_mult": 2.0, "atr_period": 14, "atr_stop_mult": 1.5,
            "reward_risk": 1.0, "require_range_regime": True, "signal_valid_bars": 2, "allow_short": True,
        }

    def param_schema(self) -> list[dict]:
        return [
            {"name": "rsi_period", "type": "int", "min": 5, "max": 30, "label": "RSI 周期"}, {"name": "rsi_oversold", "type": "float", "min": 5, "max": 45, "label": "RSI 超卖阈值"},
            {"name": "bb_period", "type": "int", "min": 10, "max": 60, "label": "布林周期"}, {"name": "bb_mult", "type": "float", "min": 1, "max": 4, "label": "布林倍数"},
            {"name": "atr_period", "type": "int", "min": 5, "max": 30, "label": "ATR 周期"}, {"name": "atr_stop_mult", "type": "float", "min": 0.5, "max": 6, "label": "ATR 止损倍数"},
            {"name": "reward_risk", "type": "float", "min": 0.5, "max": 6, "label": "止盈 R 倍数（不超过中轨）"}, {"name": "require_range_regime", "type": "bool", "label": "仅区间状态生效"},
            {"name": "signal_valid_bars", "type": "int", "min": 1, "max": 10, "label": "信号有效 K 线数"}, {"name": "allow_short", "type": "bool", "label": "永续允许做空"},
        ]

    def warmup_requirements(self) -> dict:
        return {"bars": 60}

    def optimize_space(self, config: dict | None = None) -> dict[str, list]:
        return {
            "rsi_oversold": [25.0, 30.0, 35.0],
            "bb_mult": [1.8, 2.0, 2.2],
            "atr_stop_mult": [1.5, 2.0],
            "reward_risk": [0.75, 1.0, 1.5],
        }

    def allowed_regimes(self) -> list[str]:
        return ["RANGE", "LOW_VOLATILITY", "HIGH_VOLATILITY"]

    def evaluate(self, candles: list[dict], config: dict, inst_id: str, inst_type: str = "SPOT", timeframe: str = "1H") -> Signal:
        cfg = config
        need = max(cfg["bb_period"], cfg["rsi_period"], cfg["atr_period"]) + 2
        bars = len(candles)
        bar_ms = BAR_MS.get(timeframe, 3_600_000)
        created_ms = (int(candles[-1]["ts"]) + bar_ms) if bars else 0
        no = lambda msg, ev=None: make_no_trade(self.strategy_id, self.version, inst_id, inst_type, timeframe, created_ms, msg, ev)
        if bars < need:
            return no(f"数据不足：需要至少 {need} 根已收盘 K 线，当前 {bars} 根")
        closes = [float(c["close"]) for c in candles]
        highs = [float(c["high"]) for c in candles]
        lows = [float(c["low"]) for c in candles]
        rsi_a = ind.rsi(closes, cfg["rsi_period"])
        mid, up, dn = ind.bollinger(closes, cfg["bb_period"], cfg["bb_mult"])
        atr_a = ind.atr(highs, lows, closes, cfg["atr_period"])
        ema20, ema50 = ind.ema(closes, 20), ind.ema(closes, 50)
        rsi_v, atr_v, mid_v, up_v, dn_v = ind.last_valid(rsi_a), ind.last_valid(atr_a), ind.last_valid(mid), ind.last_valid(up), ind.last_valid(dn)
        close = closes[-1]
        if any(v is None for v in (rsi_v, atr_v, mid_v, up_v, dn_v)):
            return no("指标预热不足")
        regime = classify_regime({"bars": bars, "close": close, "ema20": ind.last_valid(ema20), "ema50": ind.last_valid(ema50), "ema200": ind.last_valid(ind.ema(closes, 200)),
                                  "adx14": ind.last_valid(ind.adx(highs, lows, closes, 14)[0]), "atr_pct": atr_v / close * 100, "bb_width_pct": (up_v - dn_v) / mid_v * 100 if mid_v else None})
        ev = {"close": close, "rsi": round(rsi_v, 2), "bb_upper": round(up_v, 8), "bb_mid": round(mid_v, 8), "bb_lower": round(dn_v, 8), "atr": round(atr_v, 8), "regime": regime["state"]}
        if cfg["require_range_regime"] and regime["state"] not in self.allowed_regimes():
            return no(f"NO_TRADE：当前市场状态为 {regime['label']}，均值回归仅在区间/低波动/高波动区间适用", ev)

        if close <= dn_v and rsi_v <= cfg["rsi_oversold"]:
            stop = close - atr_v * cfg["atr_stop_mult"]
            if stop <= 0:
                stop = close * 0.95
            risk = Decimal(str(close)) - Decimal(str(stop))
            tp_mid = Decimal(str(mid_v))
            tp_rr = Decimal(str(close)) + risk * Decimal(str(cfg["reward_risk"]))
            # 取“中轨”与“R 倍数目标”中更近的一个：参数 reward_risk 真正生效，避免固定等到中轨导致胜率偏低
            tp = min(tp_mid, tp_rr) if tp_mid > Decimal(str(close)) else max(tp_mid, tp_rr)
            if tp <= Decimal(str(close)):
                tp = max(tp_mid, tp_rr)
            expl = (f"价格 {close:.6g} 触及/跌破布林下轨 {dn_v:.6g} 且 RSI={rsi_v:.1f}≤{cfg['rsi_oversold']}，市场状态 {regime['label']}，"
                    f"止盈 {tp:.6g} 取中轨 {mid_v:.6g} 与 {cfg['reward_risk']}R 目标中较近者；止损 {stop:.6g}（{cfg['atr_stop_mult']}×ATR）。")
            return make_signal(self.strategy_id, self.version, inst_id, inst_type, timeframe, created_ms, bar_ms, "LONG", "ENTRY_CANDIDATE",
                               Decimal(str(close)), Decimal(str(stop)), tp, ev, expl, ["MEAN_REVERSION", regime["state"]], cfg["signal_valid_bars"])

        if inst_type == "SWAP" and cfg.get("allow_short", True) and close >= up_v and rsi_v >= 100 - cfg["rsi_oversold"]:
            stop = close + atr_v * cfg["atr_stop_mult"]
            risk = Decimal(str(stop)) - Decimal(str(close))
            tp_mid = Decimal(str(mid_v))
            tp_rr = Decimal(str(close)) - risk * Decimal(str(cfg["reward_risk"]))
            tp = max(tp_mid, tp_rr) if tp_mid < Decimal(str(close)) else min(tp_mid, tp_rr)
            if tp <= 0 or tp >= Decimal(str(close)):
                tp = max(tp_mid, tp_rr) if tp_mid < Decimal(str(close)) else tp_mid
            if tp <= 0:
                return no("做空目标价为非正数", ev)
            expl = f"价格 {close:.6g} 触及/升破布林上轨 {up_v:.6g} 且 RSI={rsi_v:.1f}≥{100 - cfg['rsi_oversold']:.0f}，状态 {regime['label']}，止盈 {tp:.6g} 取中轨与 {cfg['reward_risk']}R 中较近者（仅永续）。"
            return make_signal(self.strategy_id, self.version, inst_id, inst_type, timeframe, created_ms, bar_ms, "SHORT", "ENTRY_CANDIDATE",
                               Decimal(str(close)), Decimal(str(stop)), tp, ev, expl, ["MEAN_REVERSION", regime["state"]], cfg["signal_valid_bars"])

        return no(f"NO_TRADE：收盘 {close:.6g} 未跌破下轨 {dn_v:.6g} 或 RSI={rsi_v:.1f} 未达超卖 {cfg['rsi_oversold']}", ev)


register(MeanReversion())