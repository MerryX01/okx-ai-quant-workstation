"""Shared helpers for tests: synthetic candles / instruments / settings."""
from __future__ import annotations

import math
import random
from pathlib import Path

from app.config import Settings

TS0 = 1_735_689_600_000  # 2025-01-01T00:00:00Z (ms)
H1 = 3_600_000


def make_settings(tmp_path: Path, **kw) -> Settings:
    data_dir = Path(kw.pop("data_dir", tmp_path / "data"))
    defaults = dict(data_dir=data_dir, port=0, api_token="test-token-123", enable_background=False, scan_interval_sec=20.0)
    defaults.update(kw)
    return Settings(**defaults)


def gen_candles(n: int, start_ts: int = TS0, bar_ms: int = H1, start: float = 100.0, drift: float = 0.0, vol: float = 0.01,
                seed: int = 1, volume: float = 1000.0) -> list[dict]:
    rng = random.Random(seed)
    rows = []
    price = start
    for i in range(n):
        o = price
        ret = drift + rng.gauss(0, vol)
        c = max(0.01, o * (1 + ret))
        h = max(o, c) * (1 + abs(rng.gauss(0, vol * 0.5)))
        l = min(o, c) * (1 - abs(rng.gauss(0, vol * 0.5)))
        v = volume * (1 + abs(rng.gauss(0, 0.3)))
        rows.append({"ts": start_ts + i * bar_ms, "open": f"{o:.6f}", "high": f"{h:.6f}", "low": f"{l:.6f}", "close": f"{c:.6f}",
                     "volume": f"{v:.4f}", "volume_ccy": f"{v * c:.4f}", "volume_quote": f"{v * c:.4f}", "confirm": 1})
        price = c
    return rows


def breakout_candles(base_n: int = 80, start_ts: int = TS0, bar_ms: int = H1) -> list[dict]:
    """Range-bound base followed by a high-volume bullish breakout bar (triggers the breakout strategy LONG)."""
    rows = []
    for i in range(base_n):
        mid = 100.0 + math.sin(i / 3.0) * 0.8
        o = mid - 0.2
        c = mid + 0.2
        h = max(o, c) + 0.35
        l = min(o, c) - 0.35
        v = 1000.0
        rows.append({"ts": start_ts + i * bar_ms, "open": f"{o:.6f}", "high": f"{h:.6f}", "low": f"{l:.6f}", "close": f"{c:.6f}", "volume": f"{v:.4f}", "volume_ccy": f"{v * c:.4f}", "volume_quote": f"{v * c:.4f}", "confirm": 1})
    i = base_n
    # breakout bar
    o, c, h, l = 101.2, 104.0, 104.5, 100.9
    v = 4000.0
    rows.append({"ts": start_ts + i * bar_ms, "open": f"{o:.6f}", "high": f"{h:.6f}", "low": f"{l:.6f}", "close": f"{c:.6f}", "volume": f"{v:.4f}", "volume_ccy": f"{v * c:.4f}", "volume_quote": f"{v * c:.4f}", "confirm": 1})
    # next bar: opens near close, rises to take profit or drifts
    for j in range(1, 30):
        o = 104.0 + j * 0.05
        c = o + 0.25
        h = c + 0.3
        l = o - 0.3
        v = 1200.0
        rows.append({"ts": start_ts + (base_n + j) * bar_ms, "open": f"{o:.6f}", "high": f"{h:.6f}", "low": f"{l:.6f}", "close": f"{c:.6f}", "volume": f"{v:.4f}", "volume_ccy": f"{v * c:.4f}", "volume_quote": f"{v * c:.4f}", "confirm": 1})
    return rows


def mean_reversion_candles(base_n: int = 80, start_ts: int = TS0, bar_ms: int = H1) -> list[dict]:
    """Sideways range then a sharp dip below the lower Bollinger band with low RSI (triggers mean_reversion LONG)."""
    rows = []
    for i in range(base_n):
        mid = 100.0 + math.sin(i / 4.0) * 0.5
        o, c = mid - 0.1, mid + 0.1
        h, l = max(o, c) + 0.25, min(o, c) - 0.25
        v = 1000.0
        rows.append({"ts": start_ts + i * bar_ms, "open": f"{o:.6f}", "high": f"{h:.6f}", "low": f"{l:.6f}", "close": f"{c:.6f}", "volume": f"{v:.4f}", "volume_ccy": f"{v * c:.4f}", "volume_quote": f"{v * c:.4f}", "confirm": 1})
    # 4 down bars
    px = 100.0
    for j in range(4):
        o = px
        c = px - 1.2
        h, l = o + 0.1, c - 0.2
        v = 1500.0
        rows.append({"ts": start_ts + (base_n + j) * bar_ms, "open": f"{o:.6f}", "high": f"{h:.6f}", "low": f"{l:.6f}", "close": f"{c:.6f}", "volume": f"{v:.4f}", "volume_ccy": f"{v * c:.4f}", "volume_quote": f"{v * c:.4f}", "confirm": 1})
        px = c
    return rows


def spot_inst(inst_id: str = "BTC-USDT", tick="0.01", lot="0.000001", min_sz="0.00001") -> dict:
    return {"inst_id": inst_id, "inst_type": "SPOT", "base_ccy": "BTC", "quote_ccy": "USDT", "settle_ccy": "", "state": "live", "tick_sz": tick, "lot_sz": lot,
            "min_sz": min_sz, "ct_val": "", "ct_mult": "1", "ct_val_ccy": "", "list_time": "1600000000000", "tradable": True, "raw": {"instId": inst_id, "instType": "SPOT", "state": "live"}}


def swap_inst(inst_id: str = "BTC-USDT-SWAP", tick="0.1", lot="1", min_sz="1", ct_val="0.01", ct_mult="1") -> dict:
    return {"inst_id": inst_id, "inst_type": "SWAP", "base_ccy": "BTC", "quote_ccy": "", "settle_ccy": "USDT", "state": "live", "tick_sz": tick, "lot_sz": lot,
            "min_sz": min_sz, "ct_val": ct_val, "ct_mult": ct_mult, "ct_val_ccy": "BTC", "list_time": "1600000000000", "tradable": True, "raw": {"instId": inst_id, "instType": "SWAP", "state": "live"}}


def register_inst(state, inst: dict) -> None:
    state.cache.instruments[inst["inst_id"]] = inst


def seed_ticker(state, inst_id: str, last: float, inst_type: str = "SPOT", turnover: float = 5_000_000.0, spread_bps: float = 1.0) -> dict:
    t = {"inst_id": inst_id, "inst_type": inst_type, "last": str(last), "last_sz": "1", "bid_px": f"{last * (1 - 0.00005):.8f}", "ask_px": f"{last * (1 + 0.00005):.8f}",
         "bid_sz": "10", "ask_sz": "10", "open_24h": str(last * 0.97), "high_24h": str(last * 1.03), "low_24h": str(last * 0.96), "vol_24h": "1000",
         "vol_ccy_24h": "1000", "vol_base_24h": "1000", "turnover_24h": str(turnover), "spread": "0", "spread_bps": str(spread_bps), "ts": str(TS0), "raw": {}}
    return state.cache.update_ticker(t, source="test")


def make_test_signal(strategy_id: str, inst_id: str, inst_type: str, direction: str, entry: float, stop: float | None, tp: float | None,
                     valid_ms: int = 4 * H1, created_offset_ms: int = 0) -> dict:
    """Build a realistic actionable Signal dict valid from now+offset."""
    import time
    from app.strategies.base import make_signal
    now_ms = int(time.time() * 1000) + created_offset_ms
    sig = make_signal(strategy_id, "0.1.0-test", inst_id, inst_type, "1H", now_ms, H1, direction, "ENTRY_CANDIDATE",
                      __import__("decimal").Decimal(str(entry)), __import__("decimal").Decimal(str(stop)) if stop is not None else None,
                      __import__("decimal").Decimal(str(tp)) if tp is not None else None, {"regime": "RANGE"}, "test signal", ["TEST"], valid_ms // H1)
    return sig.to_dict()


def install_fake_okx(state, candles_1h: list[dict] | None = None):
    """Replace the public OKX REST methods on state.rest with deterministic in-memory fakes (no network)."""
    import time
    from app.exchange.okx_models import normalize_ticker
    from app.market.candles import BAR_MS

    now_ms = int(time.time() * 1000)
    spot_insts = [spot_inst("BTC-USDT", tick="0.01", lot="0.0001", min_sz="0.0001"), spot_inst("ETH-USDT", tick="0.01", lot="0.0001", min_sz="0.0001"),
                  {**spot_inst("BTC-USDC", tick="0.01"), "quote_ccy": "USDC", "base_ccy": "BTC"}]
    swap_insts = [swap_inst("BTC-USDT-SWAP", tick="0.1", lot="1", min_sz="1", ct_val="0.01"), swap_inst("ETH-USDT-SWAP", tick="0.01", lot="1", min_sz="1", ct_val="0.1")]
    # ticker ts is recent so "fresh" checks in API responses work
    def raw(inst_id, last, open24, high, low, vol_ccy, vol, bid, ask):
        return {"instId": inst_id, "last": str(last), "lastSz": "1", "askPx": str(ask), "askSz": "10", "bidPx": str(bid), "bidSz": "10", "open24h": str(open24),
                "high24h": str(high), "low24h": str(low), "vol24h": str(vol), "volCcy24h": str(vol_ccy), "ts": str(now_ms)}
    spot_tickers_raw = [raw("BTC-USDT", 110, 100, 115, 98, 9_000_000, 90000, 109.99, 110.01), raw("ETH-USDT", 90, 100, 101, 88, 8_000_000, 80000, 89.99, 90.01)]
    swap_tickers_raw = [raw("BTC-USDT-SWAP", 110.2, 100.5, 116, 98.2, 5000, 5000, 110.1, 110.3), raw("ETH-USDT-SWAP", 90.1, 100.2, 101, 88, 6000, 6000, 90.0, 90.2)]

    async def fake_get_instruments(inst_type):
        if inst_type == "SPOT":
            return [dict(i) for i in spot_insts]
        if inst_type == "SWAP":
            return [dict(i) for i in swap_insts]
        raise ValueError(inst_type)

    async def fake_get_tickers(inst_type):
        if inst_type == "SPOT":
            return [normalize_ticker(r, "SPOT") for r in spot_tickers_raw]
        if inst_type == "SWAP":
            return [normalize_ticker(r, "SWAP") for r in swap_tickers_raw]
        raise ValueError(inst_type)

    def _series(inst_id, bar, limit):
        bar_ms = BAR_MS[bar]
        now_ms = int(time.time() * 1000)
        if inst_id == "BTC-USDT" and bar == "1H":
            base = breakout_candles(80)
        else:
            base = gen_candles(300, bar_ms=bar_ms, start=100.0, drift=0.0005, vol=0.006, seed=11)
        shift = (now_ms - bar_ms) - base[-1]["ts"]   # anchor so the last closed bar ends ~now (needed by backtest date windows)
        base = [{**r, "ts": int(r["ts"]) + shift} for r in base]
        return base[-limit:]

    async def fake_get_candles(inst_id, bar="1H", after=None, before=None, limit=300):
        return _series(inst_id, bar, min(limit, 300))

    async def fake_get_history_candles(inst_id, bar="1H", after=None, before=None, limit=100):
        rows = _series(inst_id, bar, 300)
        if after:
            rows = [r for r in rows if int(r["ts"]) < int(after)]
        return rows[-limit:]

    async def fake_get_books(inst_id, sz=20):
        return {"ts": str(now_ms), "bids": [["100", "5"], ["99.9", "3"]], "asks": [["100.1", "4"], ["100.2", "2"]]}

    async def fake_get_server_time():
        return now_ms

    state.rest.get_instruments = fake_get_instruments
    state.rest.get_tickers = fake_get_tickers
    state.rest.get_candles = fake_get_candles
    state.rest.get_history_candles = fake_get_history_candles
    state.rest.get_books = fake_get_books
    state.rest.get_server_time = fake_get_server_time
    return {"spot_insts": spot_insts, "swap_insts": swap_insts}
