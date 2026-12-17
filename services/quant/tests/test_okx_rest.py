from __future__ import annotations

import asyncio
import json

import httpx
import pytest

from app.core.errors import OkxError
from app.exchange.okx_rest import OkxPublicRest


def _mock_transport(handler):
    return httpx.MockTransport(handler)


async def test_rest_success_and_params():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        return httpx.Response(200, json={"code": "0", "msg": "", "data": [{"instId": "BTC-USDT", "instType": "SPOT", "state": "live", "tickSz": "0.1", "lotSz": "0.0001", "minSz": "0.001", "quoteCcy": "USDT", "baseCcy": "BTC"}]})

    rest = OkxPublicRest("https://www.okx.com", transport=_mock_transport(handler))
    try:
        insts = await rest.get_instruments("SPOT")
        assert len(insts) == 1 and insts[0]["inst_id"] == "BTC-USDT"
        assert "instType=SPOT" in seen["url"]
    finally:
        await rest.close()


async def test_rest_okx_error_not_disguised_as_empty():
    def handler(request):
        return httpx.Response(200, json={"code": "51001", "msg": "Instrument ID does not exist", "data": []})

    rest = OkxPublicRest("https://www.okx.com", transport=_mock_transport(handler))
    try:
        with pytest.raises(OkxError) as ei:
            await rest.get_candles("NOPE-USDT", "1H")
        assert ei.value.code == "OKX_ERROR"
        assert ei.value.details.get("okx_code") == "51001"
    finally:
        await rest.close()


async def test_rest_retry_on_429_and_5xx():
    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(429, headers={"Retry-After": "0.01"}, json={"code": "50011", "msg": "Rate limit"})
        if calls["n"] == 2:
            return httpx.Response(502, text="bad gateway")
        return httpx.Response(200, json={"code": "0", "msg": "", "data": [{"instId": "BTC-USDT", "last": "1"}]})

    rest = OkxPublicRest("https://www.okx.com", transport=_mock_transport(handler), max_retries=3)
    try:
        data = await rest._get("/api/v5/market/tickers", "tickers", {"instType": "SPOT"})
        assert data[0]["instId"] == "BTC-USDT"
        assert calls["n"] == 3
    finally:
        await rest.close()


async def test_rest_timeout_raises_clear_error():
    def handler(request):
        raise httpx.ConnectTimeout("timeout", request=request)

    rest = OkxPublicRest("https://www.okx.com", transport=_mock_transport(handler), max_retries=1)
    try:
        with pytest.raises(OkxError) as ei:
            await rest.get_server_time()
        assert ei.value.code == "OKX_NETWORK_ERROR"
        assert rest.last_error != ""
    finally:
        await rest.close()


async def test_rest_tickers_and_books_normalization():
    def handler(request):
        path = request.url.path
        if path.endswith("/market/tickers"):
            return httpx.Response(200, json={"code": "0", "data": [{"instId": "BTC-USDT-SWAP", "last": "10", "open24h": "9", "vol24h": "100", "volCcy24h": "1000", "bidPx": "9.9", "askPx": "10.1", "ts": "1"}]})
        if path.endswith("/market/books"):
            return httpx.Response(200, json={"code": "0", "data": [{"ts": "5", "bids": [["9.9", "2", "0", "1"]], "asks": [["10.1", "3", "0", "1"]]}]})
        if path.endswith("/public/time"):
            return httpx.Response(200, json={"code": "0", "data": [{"ts": "1735689600000"}]})
        return httpx.Response(404)

    rest = OkxPublicRest("https://www.okx.com", transport=_mock_transport(handler))
    try:
        t = await rest.get_tickers("SWAP")
        assert t[0]["inst_type"] == "SWAP" and float(t[0]["turnover_24h"]) == 10000.0
        b = await rest.get_books("BTC-USDT-SWAP")
        assert b["bids"] == [["9.9", "2"]]
        assert await rest.get_server_time() == 1735689600000
    finally:
        await rest.close()


async def test_rest_rejects_bad_inst_type():
    rest = OkxPublicRest("https://www.okx.com", transport=_mock_transport(lambda r: httpx.Response(200, json={"code": "0", "data": []})))
    try:
        with pytest.raises(Exception):
            await rest.get_instruments("FUTURES")
    finally:
        await rest.close()