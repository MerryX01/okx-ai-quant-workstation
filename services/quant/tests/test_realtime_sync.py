"""Realtime sync regression tests: live derived metrics, WS event publishing and page focus subscriptions."""
from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace

from app.core.events import EventBus
from app.market.cache import MarketCache
from app.market.engine import MarketEngine
from app.market.ws_manager import WsManager


class FakeQuality:
    def __init__(self):
        self.states = []

    def set_ws_state(self, s):
        self.states.append(s)

    def mark_ws_message(self):
        pass


def _settings():
    return SimpleNamespace(
        okx_ws_public_url="wss://ws.okx.com/ws/v5/public",
        okx_ws_business_url="wss://ws.okx.com/ws/v5/business",
        ws_max_channels_per_conn=80,
        ws_subscribe_batch=20,
        ws_heartbeat_interval=20.0,
        okx_proxy="",
    )


def test_ws_ticker_update_refreshes_derived_metrics_and_preserves_tags():
    cache = MarketCache()
    cache.instruments["BTC-USDT"] = {"inst_id": "BTC-USDT", "inst_type": "SPOT"}
    cache.update_ticker({
        "inst_id": "BTC-USDT", "inst_type": "SPOT", "last": "100", "bid_px": "99.9", "ask_px": "100.1",
        "open_24h": "100", "high_24h": "110", "low_24h": "90", "turnover_24h": "1000000", "spread_bps": "10", "ts": "1000",
    }, source="rest")
    cache.set_derived("BTC-USDT", {"change_24h_pct": "0.00", "amplitude_pct": "0.00", "anomaly_tags": ["PRICE_SURGE"], "volatility_level": "HIGH"})

    rec = cache.update_ticker({
        "inst_id": "BTC-USDT", "inst_type": "SPOT", "last": "110", "bid_px": "109.9", "ask_px": "110.1",
        "open_24h": "100", "high_24h": "112", "low_24h": "90", "turnover_24h": "1100000", "spread_bps": "18.18", "ts": "2000",
    }, source="ws")
    d = rec["derived"]
    assert rec["source"] == "ws"
    assert d["change_24h_pct"] == "10.00"
    assert d["amplitude_pct"] == "22.00"
    assert d["turnover_24h"] == "1100000.00"
    assert d["spread_bps"] == "18.18"
    assert d["anomaly_tags"] == ["PRICE_SURGE"] and d["volatility_level"] == "HIGH"


def test_ws_manager_publishes_ticker_candle_and_books_events():
    cache = MarketCache()
    cache.instruments["BTC-USDT"] = {"inst_id": "BTC-USDT", "inst_type": "SPOT"}
    cache.update_ticker({
        "inst_id": "BTC-USDT", "inst_type": "SPOT", "last": "100", "bid_px": "99.9", "ask_px": "100.1",
        "open_24h": "100", "high_24h": "110", "low_24h": "90", "turnover_24h": "1000000", "spread_bps": "10", "ts": "1000",
    }, source="rest")
    bus = EventBus()
    mgr = WsManager(_settings(), cache=cache, quality=FakeQuality(), bus=bus)
    ticker_msg = {
        "arg": {"channel": "tickers", "instId": "BTC-USDT"},
        "data": [{"instId": "BTC-USDT", "last": "110", "open24h": "100", "high24h": "112", "low24h": "90", "vol24h": "1", "volCcy24h": "100000",
                  "bidPx": "109.9", "askPx": "110.1", "ts": "2000", "lastSz": "1", "bidSz": "1", "askSz": "1"}],
    }
    asyncio.run(mgr._on_message(0, ticker_msg))
    evts = [e for e in bus.history(0, 100) if e["event_type"] == "market.ticker.updated"]
    assert len(evts) == 1
    p = evts[0]["payload"]
    assert p["inst_id"] == "BTC-USDT" and p["last"] == "110" and float(p["change_24h_pct"]) == 10.0

    # 高频重复推送：缓存立即更新，但 0.35s 内不重复发事件
    ticker_msg["data"][0]["last"] = "111"
    asyncio.run(mgr._on_message(0, ticker_msg))
    assert cache.get_ticker("BTC-USDT")["last"] == "111"
    assert len([e for e in bus.history(0, 100) if e["event_type"] == "market.ticker.updated"]) == 1

    # K 线未收盘/已收盘都会推送事件，未收盘只推 updated，收盘再推 closed
    candle_open = {"arg": {"channel": "candle1H", "instId": "BTC-USDT"}, "data": [["3000", "100", "101", "99", "100.5", "10", "10", "1000", "0"]]}
    asyncio.run(mgr._on_message(0, candle_open))
    c_evts = [e for e in bus.history(0, 200) if e["event_type"] == "market.candle.updated"]
    assert len(c_evts) == 1 and c_evts[0]["payload"]["confirm"] == 0 and c_evts[0]["payload"]["bar"] == "1H"
    assert not [e for e in bus.history(0, 200) if e["event_type"] == "market.candle.closed"]
    candle_closed = {"arg": {"channel": "candle1H", "instId": "BTC-USDT"}, "data": [["3000", "100", "102", "99", "101.5", "12", "12", "1200", "1"]]}
    asyncio.run(mgr._on_message(0, candle_closed))
    assert len([e for e in bus.history(0, 300) if e["event_type"] == "market.candle.updated"]) == 2
    closed = [e for e in bus.history(0, 300) if e["event_type"] == "market.candle.closed"]
    assert len(closed) == 1 and closed[0]["payload"]["confirm"] == 1
    assert cache.get_candles("BTC-USDT", "1H")[-1]["close"] == "101.5"

    books_msg = {"arg": {"channel": "books5", "instId": "BTC-USDT"}, "data": [{"ts": "4000", "bids": [["100", "2"]], "asks": [["101", "1"]]}]}
    asyncio.run(mgr._on_message(0, books_msg))
    b_evts = [e for e in bus.history(0, 400) if e["event_type"] == "market.books.updated"]
    assert len(b_evts) == 1 and b_evts[0]["payload"]["imbalance"]["imbalance"] == "0.3289"


def test_market_focus_subscriptions_and_ttl():
    cache = MarketCache()
    cache.instruments["BTC-USDT"] = {"inst_id": "BTC-USDT", "inst_type": "SPOT"}
    cache.instruments["ETH-USDT"] = {"inst_id": "ETH-USDT", "inst_type": "SPOT"}
    engine = MarketEngine(_settings(), None, None, cache, None, None, None, None)
    info = engine.set_focus("page-1", tickers=["ETH-USDT"], candle_inst_id="BTC-USDT", candle_bars=["15m", "1H"], books=["BTC-USDT"], ttl_sec=45)
    assert info["tickers"] == 2 and info["candles"] == 2 and info["books"] == 1
    subs = engine.desired_subscriptions()
    assert ("tickers", "ETH-USDT") in subs
    assert ("tickers", "BTC-USDT") in subs
    assert ("candle15m", "BTC-USDT") in subs and ("candle1H", "BTC-USDT") in subs
    assert ("books5", "BTC-USDT") in subs

    engine.clear_focus("page-1")
    assert engine.desired_subscriptions() == set()
    engine.set_focus("page-2", tickers=["ETH-USDT"], ttl_sec=45)
    engine._focus["page-2"]["expires_at"] = time.time() - 1
    assert engine.desired_subscriptions() == set()
    assert engine.focus_status()["active_count"] == 0


def test_focus_api_registers_and_releases(app_client, monkeypatch):
    client, app, _settings_obj = app_client
    st = app.state.services
    st.cache.instruments["BTC-USDT"] = {"inst_id": "BTC-USDT", "inst_type": "SPOT", "state": "live", "tradable": True}
    st.cache.watchlist = {}
    st.cache.candidates = {}
    calls = []

    async def fake_sync():
        calls.append(1)
        return {"desired": 3, "subscribed": 1, "unsubscribed": 0, "shards": 1}

    monkeypatch.setattr(st.market_engine, "sync_subscriptions", fake_sync)
    resp = client.post("/api/v1/market/focus", json={
        "client_id": "web-test", "ticker_inst_ids": ["BTC-USDT"], "candle_inst_id": "BTC-USDT",
        "candle_bars": ["15m", "1H", "4H", "1D"], "books_inst_ids": ["BTC-USDT"], "ttl_sec": 45,
    })
    body = resp.json()
    assert body["success"] is True, body
    data = body["data"]
    assert data["focus_id"] == "web-test" and data["candles"] == 4 and data["books"] == 1
    assert data["sync"]["shards"] == 1 and calls
    subs = st.market_engine.desired_subscriptions()
    assert ("candle1D", "BTC-USDT") in subs and ("books5", "BTC-USDT") in subs and ("tickers", "BTC-USDT") in subs

    bad = client.post("/api/v1/market/focus", json={"client_id": "web-bad", "candle_inst_id": "BTC-USDT", "candle_bars": ["7m"]})
    assert bad.status_code == 422 and bad.json()["error"]["code"] == "VALIDATION_ERROR"

    resp2 = client.delete("/api/v1/market/focus/web-test")
    assert resp2.json()["data"]["removed"] is True
    assert st.market_engine.desired_subscriptions() == set()