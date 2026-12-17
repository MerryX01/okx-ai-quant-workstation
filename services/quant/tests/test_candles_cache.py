"""K 线缓存回归测试：WS 只推送了 1 根新 K 线时，GET /market/candles 不能被“新鲜度”误导只返回 1 根。

真实 OKX 冒烟曾出现：candle 订阅改走 business 端点后，缓存里先出现 1 根 WS K 线，
旧逻辑 `_fresh()` 判定缓存新鲜而跳过历史补全，导致 BTC-USDT 1H 只返回 1 根。
"""
from __future__ import annotations

import asyncio
import time

import pandas as pd

from app.market.candles import BAR_MS, CandleService

HOUR = BAR_MS["1H"]


class FakeStore:
    def __init__(self):
        self.saved = []

    def save_candles(self, inst_id, bar, rows):
        self.saved.append((inst_id, bar, len(rows)))

    def load_candles(self, inst_id, bar):
        return pd.DataFrame()


class FakeCache:
    def __init__(self, seed):
        self.candles = {("BTC-USDT", "1H"): list(seed)}

    def get_candles(self, inst_id, bar):
        return list(self.candles.get((inst_id, bar), []))

    def set_candles(self, inst_id, bar, rows):
        self.candles[(inst_id, bar)] = list(rows)


class FakeRest:
    def __init__(self, rows):
        self.rows = rows
        self.calls = 0

    async def get_candles(self, inst_id, bar, limit=300):
        self.calls += 1
        return list(self.rows)

    async def get_history_candles(self, inst_id, bar, after=None, limit=100):
        return []


def _row(ts, close):
    return {"ts": ts, "open": close, "high": close, "low": close, "close": close, "volume": "1",
            "volume_ccy": "1", "volume_quote": "1", "confirm": 1}


def test_ws_single_candle_does_not_block_history_backfill():
    now_hour = (int(time.time() * 1000) // HOUR) * HOUR
    ws_only = [_row(now_hour, "44000")]
    rest_rows = [_row(now_hour - HOUR, "43900"), _row(now_hour, "44000")]
    cache = FakeCache(ws_only)
    rest = FakeRest(rest_rows)
    store = FakeStore()
    svc = CandleService(rest=rest, cache=cache, store=store)

    series = asyncio.run(svc.get_series("BTC-USDT", "1H", limit=120))
    assert len(series) == 2, "缓存只有 1 根 WS K 线时必须补全历史"
    assert rest.calls == 1

    # 冷启动节流：同一 (inst, bar) 短时间内再次请求不重复打 OKX（即便总根数仍不足 300）
    series2 = asyncio.run(svc.get_series("BTC-USDT", "1H", limit=120))
    assert len(series2) == 2
    assert rest.calls == 1