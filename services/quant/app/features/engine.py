"""Feature Engine: compute indicator + regime snapshots from closed candles."""
from __future__ import annotations

import json
import logging
from decimal import Decimal

from ..core.clock import from_ms, iso
from . import indicators as ind
from .market_state import classify_regime

log = logging.getLogger(__name__)

FEATURE_VERSION = "fv1"
DEFAULT_TIMEFRAMES = ["1m", "5m", "15m", "1H", "4H", "1D"]


def compute_features(candles: list[dict], books: dict | None = None, turnover_24h: float | None = None, version: str = FEATURE_VERSION) -> dict:
    """candles: ascending list of dicts with open/high/low/close/volume (strings). Uses only provided (already closed) bars."""
    n = len(candles)
    base = {"version": version, "bars": n, "as_of_ts": (int(candles[-1]["ts"]) if n else None), "as_of": iso(from_ms(int(candles[-1]["ts"]))) if n else None}
    if n == 0:
        base.update({"close": None, "regime": classify_regime({"bars": 0})})
        return base
    closes = [float(c["close"]) for c in candles]
    highs = [float(c["high"]) for c in candles]
    lows = [float(c["low"]) for c in candles]
    vols = [float(c.get("volume") or 0) for c in candles]

    ema20, ema50, ema200 = ind.ema(closes, 20), ind.ema(closes, 50), ind.ema(closes, 200)
    rsi14 = ind.rsi(closes, 14)
    macd_line, macd_sig, macd_hist = ind.macd(closes)
    atr14 = ind.atr(highs, lows, closes, 14)
    bb_mid, bb_up, bb_dn = ind.bollinger(closes, 20, 2.0)
    vol_mean20 = ind.sma(vols, 20)
    roc12 = ind.roc(closes, 12)
    mom10 = ind.momentum(closes, 10)
    adx14, pdi, mdi = ind.adx(highs, lows, closes, 14)

    close = closes[-1]
    atr_v = ind.last_valid(atr14)
    atr_pct = (atr_v / close * 100.0) if atr_v and close else None
    bm, bu, bd = ind.last_valid(bb_mid), ind.last_valid(bb_up), ind.last_valid(bb_dn)
    bb_width = ((bu - bd) / bm * 100.0) if (bu is not None and bd is not None and bm) else None
    bb_percent_b = ((close - bd) / (bu - bd)) if (bu is not None and bd is not None and bu != bd) else None
    vol_mean = ind.last_valid(vol_mean20)
    rel_vol = (vols[-1] / vol_mean) if vol_mean and vol_mean > 0 else None
    prev_vol_mean = None
    if n >= 21:
        prev_vol_mean = float(sum(vols[-21:-1]) / 20)
    rel_vol_prev = (vols[-2] / prev_vol_mean) if (prev_vol_mean and prev_vol_mean > 0 and n >= 2) else None
    chg1 = ((closes[-1] - closes[-2]) / closes[-2] * 100.0) if n >= 2 and closes[-2] else None
    chg5 = ((closes[-1] - closes[-6]) / closes[-6] * 100.0) if n >= 6 and closes[-6] else None

    f = {
        "close": ind.rnd(close),
        "ema20": ind.rnd(ind.last_valid(ema20)),
        "ema50": ind.rnd(ind.last_valid(ema50)),
        "ema200": ind.rnd(ind.last_valid(ema200)),
        "rsi14": ind.rnd(ind.last_valid(rsi14), 3),
        "macd": ind.rnd(ind.last_valid(macd_line)),
        "macd_signal": ind.rnd(ind.last_valid(macd_sig)),
        "macd_hist": ind.rnd(ind.last_valid(macd_hist)),
        "atr14": ind.rnd(atr_v),
        "atr_pct": ind.rnd(atr_pct, 4),
        "bb_upper": ind.rnd(bu),
        "bb_mid": ind.rnd(bm),
        "bb_lower": ind.rnd(bd),
        "bb_width_pct": ind.rnd(bb_width, 4),
        "bb_percent_b": ind.rnd(bb_percent_b, 4),
        "vol_mean20": ind.rnd(vol_mean),
        "rel_volume": ind.rnd(rel_vol, 4),
        "rel_vol_prev": ind.rnd(rel_vol_prev, 4),
        "roc12": ind.rnd(ind.last_valid(roc12), 4),
        "momentum10": ind.rnd(ind.last_valid(mom10)),
        "change_pct_1": ind.rnd(chg1, 4),
        "change_pct_5": ind.rnd(chg5, 4),
        "adx14": ind.rnd(ind.last_valid(adx14), 3),
        "plus_di": ind.rnd(ind.last_valid(pdi), 3),
        "minus_di": ind.rnd(ind.last_valid(mdi), 3),
        "turnover_24h": turnover_24h,
    }
    # latest OHLC for strategy execution reference
    f["last_open"] = float(candles[-1]["open"])
    f["last_high"] = highs[-1]
    f["last_low"] = lows[-1]
    f["_arrays"] = {"closes": closes, "highs": highs, "lows": lows, "vols": vols, "adx14": adx14, "ema20": ema20, "ema50": ema50, "ema200": ema200}
    if books:
        from ..market.orderbook import orderbook_imbalance
        ob = orderbook_imbalance(books)
        if ob:
            f["orderbook"] = ob
    f.pop("_arrays")
    f["regime"] = classify_regime({**f, "bars": n})
    base.update(f)
    return base


class FeatureEngine:
    def __init__(self, cache, candles, db=None, bus=None):
        self.cache = cache
        self.candles = candles
        self.db = db
        self.bus = bus

    async def analyze(self, inst_id: str, timeframe: str = "1H", limit: int = 260, persist: bool = False, include_unclosed_books: bool = True) -> dict:
        raw = await self.candles.get_series(inst_id, timeframe, limit=limit + 5, closed_only=True)
        series = raw[-limit:]
        ticker = self.cache.get_ticker(inst_id)
        turnover = None
        if ticker:
            try:
                turnover = float(ticker.get("turnover_24h") or 0) or None
            except ValueError:
                turnover = None
        books = self.cache.get_books(inst_id) if include_unclosed_books else None
        snap = compute_features(series, books=books, turnover_24h=turnover)
        snap["inst_id"] = inst_id
        snap["timeframe"] = timeframe
        snap["computed_at"] = iso()
        self.cache.set_features(inst_id, timeframe, snap)
        if persist and self.db is not None and snap.get("as_of_ts"):
            self._persist(inst_id, timeframe, snap)
        return snap

    def _persist(self, inst_id: str, timeframe: str, snap: dict) -> None:
        from ..storage.models import FeatureSnapshot
        try:
            rows = self.db.session()
            with rows as s:
                exists = s.query(FeatureSnapshot).filter_by(inst_id=inst_id, timeframe=timeframe, ts=snap["as_of"]).first()
                if not exists:
                    clean = {k: v for k, v in snap.items() if k not in ("inst_id", "timeframe", "computed_at")}
                    s.add(FeatureSnapshot(inst_id=inst_id, timeframe=timeframe, ts=snap["as_of"], features_json=json.dumps(clean, ensure_ascii=False), version=FEATURE_VERSION))
                    s.commit()
        except Exception as exc:
            log.warning("feature persist failed: %s", exc)

    async def multi_timeframe(self, inst_id: str, timeframes: list[str] | None = None) -> dict:
        timeframes = timeframes or ["15m", "1H", "4H", "1D"]
        results = {}
        for tf in timeframes:
            try:
                results[tf] = await self.analyze(inst_id, tf)
            except Exception as exc:
                results[tf] = {"inst_id": inst_id, "timeframe": tf, "error": str(getattr(exc, "message", exc))}
        bull = bear = 0
        for tf, r in results.items():
            st = (r.get("regime") or {}).get("state", "")
            if st in ("TREND_UP_STRONG", "TREND_UP_WEAK"):
                bull += 1
            elif st in ("TREND_DOWN_STRONG", "TREND_DOWN_WEAK"):
                bear += 1
        n = len([r for r in results.values() if "error" not in r])
        alignment = "BULLISH" if bull > bear and bull >= 2 else ("BEARISH" if bear > bull and bear >= 2 else "MIXED")
        return {"inst_id": inst_id, "timeframes": results, "summary": {"bullish": bull, "bearish": bear, "total": n, "alignment": alignment}}