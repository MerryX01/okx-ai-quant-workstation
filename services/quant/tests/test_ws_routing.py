"""WS 路由回归测试：candle* 频道必须走 business 端点，tickers/books5 走 public 端点。

真实 OKX 日志曾暴露：candle1H 等频道如果在 public 端点订阅会报 60018
"wrong URL or channel"。本测试用 FakeWs 验证 WsManager 的分片路由，不访问网络。
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

from app.market.ws_manager import WsManager


class FakeWs:
    instances: list["FakeWs"] = []

    def __init__(self, url, name, on_message, on_state, heartbeat_interval, batch_size, proxy=None):
        self.url = url
        self.name = name
        self.state = "connected"
        self.reconnects = 0
        self.subscribed: list[dict] = []
        self.unsubscribed: list[dict] = []
        self.started = False
        FakeWs.instances.append(self)

    async def start(self):
        self.started = True
        self.state = "connected"

    async def stop(self):
        self.state = "disconnected"

    async def subscribe(self, args):
        self.subscribed.extend(args)

    async def unsubscribe(self, args):
        self.unsubscribed.extend(args)


class FakeQuality:
    def __init__(self):
        self.state = None

    def set_ws_state(self, s):
        self.state = s


def _make():
    FakeWs.instances = []
    settings = SimpleNamespace(
        okx_ws_public_url="wss://ws.okx.com/ws/v5/public",
        okx_ws_business_url="wss://ws.okx.com/ws/v5/business",
        ws_max_channels_per_conn=80,
        ws_subscribe_batch=20,
        ws_heartbeat_interval=20.0,
        okx_proxy="http://127.0.0.1:7897",
    )
    mgr = WsManager(settings, cache=SimpleNamespace(), quality=FakeQuality(), bus=None)
    return mgr


def test_candle_channels_route_to_business_endpoint(monkeypatch):
    monkeypatch.setattr("app.market.ws_manager.OkxPublicWs", FakeWs)
    mgr = _make()
    desired = {
        ("tickers", "BTC-USDT"),
        ("books5", "BTC-USDT"),
        ("candle1H", "BTC-USDT"),
        ("candle15m", "ETH-USDT"),
    }
    res = asyncio.run(mgr.sync_subscriptions(desired))
    assert res["subscribed"] == 4
    assert res["shards"] == 2
    public = [sh for sh in mgr.shards if sh.kind == "public"]
    business = [sh for sh in mgr.shards if sh.kind == "business"]
    assert len(public) == 1 and len(business) == 1
    assert public[0].ws.url == "wss://ws.okx.com/ws/v5/public"
    assert business[0].ws.url == "wss://ws.okx.com/ws/v5/business"
    assert public[0].channels == {("tickers", "BTC-USDT"), ("books5", "BTC-USDT")}
    assert business[0].channels == {("candle1H", "BTC-USDT"), ("candle15m", "ETH-USDT")}
    # 所有频道都必须在 public 分片上发出订阅，candle 在 business 分片
    for sh in mgr.shards:
        for arg in sh.ws.subscribed:
            if arg["channel"].startswith("candle"):
                assert sh.kind == "business"
            else:
                assert sh.kind == "public"


def test_business_shard_overflow_and_removal(monkeypatch):
    monkeypatch.setattr("app.market.ws_manager.OkxPublicWs", FakeWs)
    mgr = _make()
    mgr.max_channels = 2  # 强制 business 分片扩容
    desired = {
        ("candle1H", "BTC-USDT"),
        ("candle4H", "BTC-USDT"),
        ("candle1D", "BTC-USDT"),
        ("tickers", "BTC-USDT"),
    }
    res = asyncio.run(mgr.sync_subscriptions(desired))
    assert res["subscribed"] == 4
    business = [sh for sh in mgr.shards if sh.kind == "business"]
    assert len(business) == 2
    assert all(sh.kind == "business" for sh in mgr.shards if sh.channels and all(c.startswith("candle") for c, _ in sh.channels))
    public = [sh for sh in mgr.shards if sh.kind == "public"]
    assert len(public) == 1 and public[0].channels == {("tickers", "BTC-USDT")}

    # 移除所有 candle 后，再次同步不应残留到 business 分片
    res2 = asyncio.run(mgr.sync_subscriptions({("tickers", "BTC-USDT")}))
    assert res2["subscribed"] == 1
    assert all(len(sh.channels) == 0 for sh in mgr.shards if sh.kind == "business")
    assert sum(len(sh.ws.unsubscribed) for sh in mgr.shards) == 3