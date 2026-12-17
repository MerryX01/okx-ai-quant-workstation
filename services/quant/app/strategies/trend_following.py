from __future__ import annotations

from decimal import Decimal

from ..features import indicators as ind
from ..features.market_state import classify_regime
from ..market.candles import BAR_MS
from .base import BaseStrategy, Signal, make_no_trade, make_signal, register


class TrendFollowing(BaseStrategy):
    strategy_id = "trend_following"
    version = "0.2.0"
    name = "趋势跟踪"
    family = "trend"
    description = "EMA(fast/slow/trend) 排列确认趋势方向，ADX 过滤无趋势行情，RSI 区间避免追高/追空，ATR 止损 + 固定 0.5R 小止盈（提高命中率；单笔盈利小于单笔亏损，盈亏比<1）。"

    def default_config(self) -> dict:
        return {
            "ema_fast": 20, "ema_slow": 50, "ema_trend": 200, "adx_period": 14, "adx_threshold": 25.0,
            "rsi_period": 14, "rsi_long_min": 45.0, "rsi_long_max": 75.0, "rsi_short_min": 25.0, "rsi_short_max": 55.0,
            "atr_period": 14, "atr_stop_mult": 2.5, "reward_risk": 0.5, "signal_valid_bars": 2, "allow_short": True,
        }

    def param_schema(self) -> list[dict]:
        return [
            {"name": "ema_fast", "type": "int", "min": 5, "max": 60, "label": "快线 EMA"}, {"name": "ema_slow", "type": "int", "min": 10, "max": 120, "label": "慢线 EMA"},
            {"name": "ema_trend", "type": "int", "min": 50, "max": 240, "label": "趋势 EMA"}, {"name": "adx_period", "type": "int", "min": 5, "max": 30, "label": "ADX 周期"},
            {"name": "adx_threshold", "type": "float", "min": 10, "max": 50, "label": "ADX 阈值"}, {"name": "rsi_period", "type": "int", "min": 5, "max": 30, "label": "RSI 周期"},
            {"name": "rsi_long_min", "type": "float", "min": 0, "max": 100, "label": "做多 RSI 下限"}, {"name": "rsi_long_max", "type": "float", "min": 0, "max": 100, "label": "做多 RSI 上限"},
            {"name": "atr_period", "type": "int", "min": 5, "max": 30, "label": "ATR 周期"}, {"name": "atr_stop_mult", "type": "float", "min": 0.5, "max": 6, "label": "ATR 止损倍数"},
            {"name": "reward_risk", "type": "float", "min": 0.5, "max": 6, "label": "止盈 R 倍数"}, {"name": "signal_valid_bars", "type": "int", "min": 1, "max": 10, "label": "信号有效 K 线数"},
            {"name": "allow_short", "type": "bool", "label": "永续允许做空"},
        ]

    def warmup_requirements(self) -> dict:
        return {"bars": 210}

    def optimize_space(self, config: dict | None = None) -> dict[str, list]:
        return {
            "adx_threshold": [20.0, 25.0, 30.0],
            "atr_stop_mult": [1.5, 2.0, 2.5],
            "reward_risk": [0.5, 1.0, 1.5, 2.0],
        }

    def allowed_regimes(self) -> list[str]:
        return ["TREND_UP_STRONG", "TREND_UP_WEAK", "TREND_DOWN_STRONG", "TREND_DOWN_WEAK"]

    def evaluate(self, candles: list[dict], config: dict, inst_id: str, inst_type: str = "SPOT", timeframe: str = "1H") -> Signal:
        cfg = config
        need = max(cfg["ema_trend"], cfg["ema_fast"], cfg["ema_slow"], cfg["adx_period"] * 2 + 2, cfg["rsi_period"] + 2, cfg["atr_period"] + 2) + 2
        bars = len(candles)
        bar_ms = BAR_MS.get(timeframe, 3_600_000)
        created_ms = (int(candles[-1]["ts"]) + bar_ms) if bars else 0
        no = lambda msg, ev=None: make_no_trade(self.strategy_id, self.version, inst_id, inst_type, timeframe, created_ms, msg, ev)
        if bars < need:
            return no(f"数据不足：需要至少 {need} 根已收盘 K 线，当前 {bars} 根")
        closes = [float(c["close"]) for c in candles]
        highs = [float(c["high"]) for c in candles]
        lows = [float(c["low"]) for c in candles]
        ef, es, et = ind.ema(closes, cfg["ema_fast"]), ind.ema(closes, cfg["ema_slow"]), ind.ema(closes, cfg["ema_trend"])
        adx_a, pdi, mdi = ind.adx(highs, lows, closes, cfg["adx_period"])
        rsi_a = ind.rsi(closes, cfg["rsi_period"])
        atr_a = ind.atr(highs, lows, closes, cfg["atr_period"])
        vals = {"ema_fast": ind.last_valid(ef), "ema_slow": ind.last_valid(es), "ema_trend": ind.last_valid(et), "adx": ind.last_valid(adx_a),
                "plus_di": ind.last_valid(pdi), "minus_di": ind.last_valid(mdi), "rsi": ind.last_valid(rsi_a), "atr": ind.last_valid(atr_a)}
        if any(v is None for v in vals.values()):
            return no("指标预热不足，存在未就绪指标", {k: v for k, v in vals.items()})
        close = closes[-1]
        regime = classify_regime({"bars": bars, "close": close, "ema20": vals["ema_fast"], "ema50": vals["ema_slow"], "ema200": vals["ema_trend"],
                                  "adx14": vals["adx"], "atr_pct": vals["atr"] / close * 100, "bb_width_pct": None})
        ev = {"close": close, "regime": regime["state"], **{k: round(v, 6) for k, v in vals.items()}, "thresholds": {"adx": cfg["adx_threshold"], "rsi_long": [cfg["rsi_long_min"], cfg["rsi_long_max"]]}}

        long_ok = (vals["ema_fast"] > vals["ema_slow"] > vals["ema_trend"] and vals["adx"] >= cfg["adx_threshold"]
                   and cfg["rsi_long_min"] <= vals["rsi"] <= cfg["rsi_long_max"] and vals["plus_di"] > vals["minus_di"])
        if long_ok:
            stop = Decimal(str(close - vals["atr"] * cfg["atr_stop_mult"]))
            if stop <= 0:
                stop = Decimal(str(close * 0.95))
            risk = Decimal(str(close)) - stop
            tp = Decimal(str(close)) + risk * Decimal(str(cfg["reward_risk"]))
            expl = (f"EMA{cfg['ema_fast']}({vals['ema_fast']:.4g}) > EMA{cfg['ema_slow']}({vals['ema_slow']:.4g}) > EMA{cfg['ema_trend']}({vals['ema_trend']:.4g})，"
                    f"ADX={vals['adx']:.1f}≥{cfg['adx_threshold']} 且 +DI>-DI，RSI={vals['rsi']:.1f} 位于 [{cfg['rsi_long_min']},{cfg['rsi_long_max']}]，判定为可控的多头趋势跟随入场。")
            return make_signal(self.strategy_id, self.version, inst_id, inst_type, timeframe, created_ms, bar_ms, "LONG", "ENTRY_CANDIDATE",
                               Decimal(str(close)), stop, tp, ev, expl, ["TREND_FOLLOWING", regime["state"]], cfg["signal_valid_bars"])

        short_ok = (inst_type == "SWAP" and cfg.get("allow_short", True) and vals["ema_fast"] < vals["ema_slow"] < vals["ema_trend"]
                    and vals["adx"] >= cfg["adx_threshold"] and cfg["rsi_short_min"] <= vals["rsi"] <= cfg["rsi_short_max"] and vals["minus_di"] > vals["plus_di"])
        if short_ok:
            stop = Decimal(str(close + vals["atr"] * cfg["atr_stop_mult"]))
            risk = stop - Decimal(str(close))
            tp = Decimal(str(close)) - risk * Decimal(str(cfg["reward_risk"]))
            if tp <= 0:
                return no("做空止盈价计算为非正数，放弃信号", ev)
            expl = (f"EMA{cfg['ema_fast']}({vals['ema_fast']:.4g}) < EMA{cfg['ema_slow']}({vals['ema_slow']:.4g}) < EMA{cfg['ema_trend']}({vals['ema_trend']:.4g})，"
                    f"ADX={vals['adx']:.1f}≥{cfg['adx_threshold']} 且 -DI>-DI，RSI={vals['rsi']:.1f}，判定为空头趋势跟随入场（仅永续）。")
            return make_signal(self.strategy_id, self.version, inst_id, inst_type, timeframe, created_ms, bar_ms, "SHORT", "ENTRY_CANDIDATE",
                               Decimal(str(close)), stop, tp, ev, expl, ["TREND_FOLLOWING", regime["state"]], cfg["signal_valid_bars"])

        reasons = []
        if not (vals["adx"] >= cfg["adx_threshold"]):
            reasons.append(f"ADX={vals['adx']:.1f} 低于阈值 {cfg['adx_threshold']}")
        if not (vals["ema_fast"] > vals["ema_slow"] > vals["ema_trend"] or vals["ema_fast"] < vals["ema_slow"] < vals["ema_trend"]):
            reasons.append("EMA 未形成完整的多/空排列")
        if not (cfg["rsi_long_min"] <= vals["rsi"] <= cfg["rsi_long_max"] or cfg["rsi_short_min"] <= vals["rsi"] <= cfg["rsi_short_max"]):
            reasons.append(f"RSI={vals['rsi']:.1f} 不在允许区间")
        return no("NO_TRADE：" + ("；".join(reasons) if reasons else "趋势条件未同时满足"), ev)


register(TrendFollowing())