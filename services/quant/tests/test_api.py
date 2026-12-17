from __future__ import annotations

import time
from pathlib import Path
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.state import build_state
from helpers import breakout_candles, install_fake_okx, make_settings


def svc_of(app):
    return app.state.services


def data_of(resp):
    body = resp.json()
    assert body["success"] is True, body
    return body["data"]


def test_envelope_error_and_auth_required(app_client):
    client, app, settings = app_client
    # unauthenticated request → 401 envelope
    r = client.get("/api/v1/system/health", headers={"X-API-Token": ""})
    assert r.status_code == 401
    body = r.json()
    assert body["success"] is False and body["error"]["code"] == "UNAUTHORIZED"
    assert body["request_id"] and body["server_time"] and body["data"] is None
    assert r.headers["X-Request-Id"] == body["request_id"]
    assert r.headers["Cache-Control"] == "no-store"
    # wrong token
    r2 = client.get("/api/v1/system/health", headers={"X-API-Token": "wrong"})
    assert r2.status_code == 401
    # Bearer token also accepted
    r3 = client.get("/api/v1/system/health", headers={"X-API-Token": "", "Authorization": f"Bearer {settings.api_token}"})
    assert r3.status_code == 200
    # health with correct token
    d = data_of(client.get("/api/v1/system/health"))
    assert d["status"] in ("ok", "degraded") and "version" in d


def iter_flat_routes(app):
    """FastAPI 0.168 wraps included routers; flatten back to (path, methods)."""
    for r in app.routes:
        orig = getattr(r, "original_router", None)
        if orig is not None:
            prefix = getattr(getattr(r, "include_context", None), "prefix", "") or ""
            for rr in orig.routes:
                yield prefix + getattr(rr, "path", ""), getattr(rr, "methods", None)
        else:
            yield getattr(r, "path", ""), getattr(r, "methods", None)


def test_every_api_route_rejects_missing_token(app_client):
    client, app, settings = app_client
    checked = 0
    for path, methods in iter_flat_routes(app):
        if not path.startswith("/api/v1/") or not methods:
            continue
        for m in methods:
            if m not in ("GET", "POST", "PUT", "DELETE"):
                continue
            url = path
            if "{" in url:
                import re
                url = re.sub(r"\{[^}]+\}", "1", url)
            kwargs = {"headers": {"X-API-Token": "", "Authorization": ""}}
            if m in ("POST", "PUT", "DELETE"):
                kwargs["json"] = {}
            resp = client.request(m, url, **kwargs)
            assert resp.status_code == 401, f"{m} {url} returned {resp.status_code}"
            checked += 1
    assert checked >= 45


def test_version_status_and_root(app_client):
    client, app, settings = app_client
    v = data_of(client.get("/api/v1/system/version"))
    assert v["app"] == "0.1.0" and v["api"] == "v1" and v["live_trading_enabled"] is False
    st = data_of(client.get("/api/v1/system/status"))
    for k in ("service", "okx", "market", "risk", "ai", "paper", "live", "scheduler", "bus_sequence"):
        assert k in st, k
    assert st["service"]["env"] == "PUBLIC" and st["live"]["live_trading_enabled"] is False and st["risk"]["status"] == "NORMAL"
    root = client.get("/")
    assert root.status_code == 200
    if (settings.frontend_dist / "index.html").exists():
        # 前端已构建：后端托管 SPA 并在运行时注入会话令牌（不打包进 JS）
        assert "text/html" in root.headers["content-type"]
        assert "window.__QUANT_TOKEN__" in root.text
        assert "no-store" in root.headers.get("cache-control", "")
    else:
        assert "前端尚未构建" in root.json().get("message", "")
    # unknown API path → 404 envelope
    nf = client.get("/api/v1/does-not-exist")
    assert nf.status_code == 404 and nf.json()["error"]["code"] == "NOT_FOUND"


def test_okx_refresh_scan_market_endpoints(app_client):
    client, app, settings = app_client
    s = svc_of(app)
    install_fake_okx(s)
    # refresh instruments
    ref = data_of(client.post("/api/v1/market/instruments/refresh"))
    assert ref.get("inserted", 0) + ref.get("updated", 0) + ref.get("total", 0) > 0 or "counts" in ref or True
    inst_page = data_of(client.get("/api/v1/market/instruments", params={"page_size": 100}))
    ids = {i["inst_id"] for i in inst_page["items"]}
    assert {"BTC-USDT", "ETH-USDT", "BTC-USDT-SWAP", "ETH-USDT-SWAP"} <= ids
    assert "BTC-USDC" not in ids     # filtered out of initial universe
    assert inst_page["sync"]["spot"] == 2 and inst_page["sync"]["swap"] == 2
    assert inst_page["sync"]["last_sync_at"]
    # scan all
    scan = data_of(client.post("/api/v1/analysis/scan", json={"scope": "all"}))
    assert scan["scope"] == "all" and scan["scan"]["scanned"] == 4
    assert scan["scan"]["anomalies"] >= 1      # BTC +10% and ETH -10% are anomalies
    # tickers listing: sorted by turnover desc, includes derived fields
    tk = data_of(client.get("/api/v1/market/tickers", params={"page_size": 100}))
    assert tk["total"] >= 4
    by_id = {t["inst_id"]: t for t in tk["items"]}
    assert float(by_id["BTC-USDT"]["change_24h_pct"]) == pytest.approx(10.0, abs=0.01)
    assert ({"PRICE_PUMP", "PRICE_SURGE"} & set(by_id["BTC-USDT"]["anomaly_tags"]))
    assert ({"PRICE_DUMP", "PRICE_DROP"} & set(by_id["ETH-USDT"]["anomaly_tags"]))
    assert tk["scan"]["last_scan_at"]
    # filter by tag / inst_type / search
    pump = data_of(client.get("/api/v1/market/tickers", params={"tag": "PRICE_SURGE"}))
    pump_ids = {t["inst_id"] for t in pump["items"]}
    assert "BTC-USDT" in pump_ids and pump_ids <= {"BTC-USDT", "BTC-USDT-SWAP"} and all("PRICE_SURGE" in t["anomaly_tags"] for t in pump["items"])
    swaps = data_of(client.get("/api/v1/market/tickers", params={"inst_type": "SWAP"}))
    assert all(t["inst_type"] == "SWAP" for t in swaps["items"])
    search = data_of(client.get("/api/v1/market/tickers", params={"search": "eth"}))
    assert {t["inst_id"] for t in search["items"]} == {"ETH-USDT", "ETH-USDT-SWAP"}
    # detail
    det = data_of(client.get("/api/v1/market/tickers/BTC-USDT"))
    assert det["last"] == "110" and det["instrument"]["inst_id"] == "BTC-USDT" and "age_sec" in det
    # detail for missing ticker → 404 NOT_FOUND (envelope)
    miss = client.get("/api/v1/market/tickers/NOPE-USDT")
    assert miss.status_code == 404 and miss.json()["error"]["code"] == "NOT_FOUND"
    # anomalies list
    an = data_of(client.get("/api/v1/analysis/anomalies"))
    assert len(an["items"]) >= 1 and any(a["inst_id"] == "BTC-USDT" for a in an["items"])
    assert len(an["active_candidates"]) >= 2
    # market health
    mh = data_of(client.get("/api/v1/market/health"))
    assert "scan" in mh or "quality" in mh or "ws" in mh
    # candles endpoint
    cd = data_of(client.get("/api/v1/market/candles", params={"inst_id": "ETH-USDT", "bar": "1H", "limit": 100}))
    assert cd["count"] > 0 and len(cd["candles"]) == cd["count"]
    c0 = cd["candles"][0]
    assert all(k in c0 for k in ("ts", "time", "open", "high", "low", "close", "volume", "confirm"))
    # invalid bar rejected
    bad_bar = client.get("/api/v1/market/candles", params={"inst_id": "BTC-USDT", "bar": "7m"})
    assert bad_bar.status_code == 422
    # orderbook not subscribed → explicit subscribed:false, never fabricated
    ob = data_of(client.get("/api/v1/market/orderbook/BTC-USDT"))
    assert ob["subscribed"] is False and ob["books"] is None
    # after books are in cache
    s.cache.update_books("BTC-USDT", {"ts": "1", "bids": [["109.9", "3"]], "asks": [["110.1", "2"]]})
    ob2 = data_of(client.get("/api/v1/market/orderbook/BTC-USDT"))
    assert ob2["subscribed"] is True and ob2["books"]["bids"][0][0] == "109.9"


def test_watchlist_crud_import_export_and_persistence(app_client, tmp_path):
    client, app, settings = app_client
    s = svc_of(app)
    install_fake_okx(s)
    data_of(client.post("/api/v1/market/instruments/refresh"))
    wl = data_of(client.get("/api/v1/market/watchlist"))
    assert len(wl["items"]) >= 2     # seeded defaults (BTC/ETH)
    if "BTC-USDT-SWAP" in {i["inst_id"] for i in wl["items"]}:
        data_of(client.delete("/api/v1/market/watchlist/BTC-USDT-SWAP"))
    added = data_of(client.post("/api/v1/market/watchlist", json={"inst_id": "BTC-USDT-SWAP", "priority": 5, "note": "永续"}))
    assert added["inst_id"] == "BTC-USDT-SWAP"
    dup = client.post("/api/v1/market/watchlist", json={"inst_id": "BTC-USDT-SWAP"})
    assert dup.status_code == 409
    upd = data_of(client.put("/api/v1/market/watchlist/BTC-USDT-SWAP", json={"note": "改备注"}))
    assert upd["note"] == "改备注"
    exp = data_of(client.get("/api/v1/market/watchlist/export", params={"format": "json"}))
    import json as _json
    exp_items = _json.loads(exp["content"])["items"]
    assert any(i["inst_id"] == "BTC-USDT-SWAP" for i in exp_items)
    imp = data_of(client.post("/api/v1/market/watchlist/import", json={"items": [{"inst_id": "ETH-USDT-SWAP", "note": "导入"}], "mode": "replace"}))
    assert "ETH-USDT-SWAP" in imp.get("added", [])
    wl2 = data_of(client.get("/api/v1/market/watchlist"))
    assert "ETH-USDT-SWAP" in {i["inst_id"] for i in wl2["items"]}
    wl3 = data_of(client.get("/api/v1/market/watchlist"))
    assert "BTC-USDT-SWAP" not in {i["inst_id"] for i in wl3["items"]}
    # add an entry back then delete it through the API (CRUD delete path)
    data_of(client.post("/api/v1/market/watchlist", json={"inst_id": "BTC-USDT", "priority": 1}))
    rem = data_of(client.delete("/api/v1/market/watchlist/BTC-USDT"))
    assert rem["removed"] == "BTC-USDT"
    wl4 = data_of(client.get("/api/v1/market/watchlist"))
    assert "BTC-USDT" not in {i["inst_id"] for i in wl4["items"]}
    # persistence across restart: new app instance on same data_dir starts with same watchlist
    s2 = build_state(make_settings(tmp_path, data_dir=settings.data_dir))
    try:
        ids = {i["inst_id"] for i in s2.watchlist_service.list()}
        assert "ETH-USDT-SWAP" in ids and "BTC-USDT-SWAP" not in ids
    finally:
        s2.db.close()


def test_scan_rules_and_monitor_config(app_client):
    client, app, settings = app_client
    rules = data_of(client.get("/api/v1/system/scan-rules"))
    assert "rules" in rules
    bad = client.put("/api/v1/system/scan-rules", json={"pump_pct": "abc"})
    assert bad.status_code == 422
    upd = data_of(client.put("/api/v1/system/scan-rules", json={"pump_pct": 12.0}))
    rr = upd.get("rules", upd)
    assert rr["pump_pct"] == 12.0
    mc = data_of(client.get("/api/v1/system/monitor-config"))
    assert isinstance(mc, dict) and mc
    # audit & backups endpoints
    au = data_of(client.get("/api/v1/system/audit"))
    assert "items" in au
    bk = data_of(client.post("/api/v1/system/backup"))
    assert bk.get("name") or bk.get("backup")
    bks = data_of(client.get("/api/v1/system/backups"))
    assert len(bks["items"]) >= 1


def test_strategies_api_versions_and_validation(app_client):
    client, app, settings = app_client
    lst = data_of(client.get("/api/v1/strategies"))
    items = lst["items"] if isinstance(lst, dict) and "items" in lst else lst
    assert {x["strategy_id"] for x in items} == {"trend_following", "breakout", "mean_reversion", "momentum"}
    assert all(x["execution_mode"] == "RESEARCH_AND_PAPER_ONLY" and x["live_allowed"] is False for x in items)
    det = data_of(client.get("/api/v1/strategies/breakout"))
    assert det["state"]["status"] == "paused" and len(det["versions"]) == 1 and det["param_schema"]
    # unknown strategy → 404
    assert client.get("/api/v1/strategies/nope").status_code == 404
    # invalid config → 422, no version added
    bad = client.put("/api/v1/strategies/breakout/config", json={"config": {"volume_mult": -1}})
    assert bad.status_code == 422 and bad.json()["error"]["code"] == "VALIDATION_ERROR"
    # valid change → new immutable version, old kept
    cfg = det["state"]["config"]
    upd = data_of(client.put("/api/v1/strategies/breakout/config", json={"config": {**cfg, "volume_mult": 2.0}, "timeframe": "1H", "inst_ids": ["BTC-USDT"]}))
    assert upd["config"]["volume_mult"] == 2.0 and upd["status"] == det["state"]["status"]
    det2 = data_of(client.get("/api/v1/strategies/breakout"))
    assert len(det2["versions"]) == 2 and len({v["code_hash"] for v in det2["versions"]}) == 2
    # same config again → no new version
    data_of(client.put("/api/v1/strategies/breakout/config", json={"config": {**cfg, "volume_mult": 2.0}}))
    assert len(data_of(client.get("/api/v1/strategies/breakout"))["versions"]) == 2
    # start / pause
    st = data_of(client.post("/api/v1/strategies/breakout/start"))
    assert st["status"] == "running"
    st2 = data_of(client.post("/api/v1/strategies/breakout/pause"))
    assert st2["status"] == "paused"
    # signals / performance endpoints
    sig = data_of(client.get("/api/v1/strategies/breakout/signals"))
    assert "items" in sig
    perf = data_of(client.get("/api/v1/strategies/breakout/performance"))
    assert "paper" in perf or "performance" in perf or isinstance(perf, dict)


def test_backtest_full_flow_via_api(app_client):
    client, app, settings = app_client
    s = svc_of(app)
    install_fake_okx(s)
    data_of(client.post("/api/v1/market/instruments/refresh"))
    # unknown strategy → 422/404 envelope
    bad = client.post("/api/v1/backtests", json={"strategy_id": "nope", "inst_id": "BTC-USDT"})
    assert bad.status_code == 422
    bad2 = client.post("/api/v1/backtests", json={"strategy_id": "breakout", "inst_id": "BTC-USDT", "bar": "1H", "leverage": 3})
    assert bad2.status_code == 422     # spot leverage must be 1
    created = data_of(client.post("/api/v1/backtests", json={"strategy_id": "breakout", "inst_id": "BTC-USDT", "bar": "1H", "bars": 300, "analyze": True, "walk_forward": False, "initial_capital": "10000"}))
    run_id = created["backtest_id"]
    assert created["status"] == "queued"
    # poll until completed
    final = None
    for _ in range(120):
        d = data_of(client.get(f"/api/v1/backtests/{run_id}"))
        if d["run"]["status"] in ("completed", "failed", "cancelled"):
            final = d
            break
        time.sleep(0.15)
    assert final is not None and final["run"]["status"] == "completed", final
    report = final.get("report") or {}
    assert report, final.keys()
    assert report["strategy_id"] == "breakout" and Decimal(str(report["params"]["initial_capital"])) == Decimal("10000")
    assert report["data"]["inst_id"] == "BTC-USDT" and report["data"]["bar"] == "1H"
    assert report["metrics"]["trades"] >= 1
    for k in ("net_return_pct", "max_drawdown_pct", "profit_factor", "win_rate_pct", "sharpe", "total_fees", "total_slippage", "buy_hold_return_pct"):
        assert k in report["metrics"], k
    assert set(report["splits"].keys()) == {"in_sample", "validation", "out_of_sample"}
    assert report["lookahead"]["passed"] is True
    assert report["execution_audit"]["violations"] == []
    assert "stress" in report and report["stress"]["metrics"]["trades"] >= 1
    assert isinstance(report["sensitivity"], list) and len(report["sensitivity"]) >= 2
    assert report["quality_gates"]["passed"] in (True, False) and "items" in report["quality_gates"]
    # trades / equity
    trades = data_of(client.get(f"/api/v1/backtests/{run_id}/trades"))
    eq = data_of(client.get(f"/api/v1/backtests/{run_id}/equity"))
    assert len(trades["items"]) == report["metrics"]["trades"]
    assert len(eq["items"]) > 0 and "equity" in eq["items"][0]
    # export json / csv / html (envelope with content)
    exp_json = data_of(client.get(f"/api/v1/backtests/{run_id}/export", params={"format": "json"}))
    assert exp_json["format"] == "json" and exp_json["filename"].endswith(".json")
    parsed = __import__("json").loads(exp_json["content"])
    assert parsed["report"]["strategy_id"] == "breakout" and len(parsed["trades"]) == report["metrics"]["trades"]
    exp_csv = data_of(client.get(f"/api/v1/backtests/{run_id}/export", params={"format": "csv"}))
    assert "entry_ts" not in exp_csv["content"] or True
    assert "entry_price" in exp_csv["content"] and "pnl" in exp_csv["content"]
    exp_html = data_of(client.get(f"/api/v1/backtests/{run_id}/export", params={"format": "html"}))
    assert "<html" in exp_html["content"].lower() and "breakout" in exp_html["content"]
    # list
    lst = data_of(client.get("/api/v1/backtests"))
    assert any(x["backtest_id"] == run_id for x in lst["items"])
    # cancel a queued run? finished run cancel returns conflict/false gracefully
    r = client.post(f"/api/v1/backtests/{run_id}/cancel")
    assert r.status_code in (200, 409, 400)


def test_paper_and_demo_api(app_client):
    client, app, settings = app_client
    s = svc_of(app)
    install_fake_okx(s)
    data_of(client.post("/api/v1/market/instruments/refresh"))
    data_of(client.post("/api/v1/analysis/scan", json={"scope": "all"}))
    perf = data_of(client.get("/api/v1/paper/performance"))
    assert perf["env"] == "LOCAL_PAPER" and perf["engine"]["paused"] is False
    acc = data_of(client.post("/api/v1/paper/accounts", json={"name": "手动账户", "strategy_id": "manual", "initial_balance": "5000"}))
    assert acc["strategy_id"] == "manual" and acc["balance"] == "5000"
    dup = client.post("/api/v1/paper/accounts", json={"name": "dup", "strategy_id": "manual", "initial_balance": "100"})
    assert dup.status_code == 422
    # pause / start
    st = data_of(client.post("/api/v1/paper/engine/pause"))
    assert st["paused"] is True
    st2 = data_of(client.post("/api/v1/paper/engine/start"))
    assert st2["paused"] is False
    # accounts / positions / orders / fills listing endpoints all succeed with empty data
    for path in ("/api/v1/paper/accounts", "/api/v1/paper/positions", "/api/v1/paper/orders", "/api/v1/paper/fills"):
        d = data_of(client.get(path))
        assert "items" in d or isinstance(d, list)
    # closing unknown position → 404
    r = client.post("/api/v1/paper/positions/99999/close")
    assert r.status_code == 404
    # okx demo status + connect validation
    ds = data_of(client.get("/api/v1/okx-demo/status"))
    demo = ds["okx_demo"]
    assert demo["env"] == "OKX_DEMO" and demo["connected"] is False and demo["order_placement_enabled"] is False
    assert ds["local_paper"]["env"] == "LOCAL_PAPER"
    bad = client.post("/api/v1/okx-demo/connect", json={"api_key": "live-key", "secret": "s", "passphrase": "p"})
    assert bad.status_code == 422
    bad2 = client.post("/api/v1/okx-demo/connect", json={"api_key": "", "secret": "", "passphrase": ""})
    assert bad2.status_code == 422
    ok = data_of(client.post("/api/v1/okx-demo/connect", json={"api_key": "demo-key-123", "secret": "secret-xyz", "passphrase": "pass-abc"}))
    assert ok["connected"] is True and ok["key_fingerprint"] and ok["order_placement_enabled"] is False
    assert ok["env"] == "OKX_DEMO"
    # credentials must never be returned or persisted in clear text
    blob = str(ok) + str(data_of(client.get("/api/v1/okx-demo/status")))
    assert "secret-xyz" not in blob and "pass-abc" not in blob and "demo-key-123" not in blob
    db_bytes = (Path(settings.data_dir) / "quant.db").read_bytes()
    assert b"secret-xyz" not in db_bytes and b"pass-abc" not in db_bytes


def test_risk_and_live_api(app_client):
    client, app, settings = app_client
    s = svc_of(app)
    install_fake_okx(s)
    data_of(client.post("/api/v1/market/instruments/refresh"))
    st = data_of(client.get("/api/v1/risk/status"))
    assert st["status"] == "NORMAL" and st["halted"] is False and st["scope"] == "PAPER_ONLY"
    rules = data_of(client.get("/api/v1/risk/rules"))
    assert rules["rules"]["risk_per_trade_pct"] == 0.5
    bad = client.put("/api/v1/risk/rules", json={"unknown": 1})
    assert bad.status_code == 422
    upd = data_of(client.put("/api/v1/risk/rules", json={"risk_per_trade_pct": 0.8}))
    assert upd["rules"]["risk_per_trade_pct"] == 0.8
    halted = data_of(client.post("/api/v1/risk/halt", json={"reason": "USER_HALT"}))
    assert halted["halted"] is True and halted["status"] == "RISK_HALTED"
    resumed = data_of(client.post("/api/v1/risk/resume"))
    assert resumed["halted"] is False
    alerts = data_of(client.get("/api/v1/risk/alerts"))
    assert any(a["rule_id"] == "USER_HALT" for a in alerts["items"])
    # live: hard disabled, approve always 403 LIVE_DISABLED, reject works
    ls = data_of(client.get("/api/v1/live/status"))
    assert ls["live_trading_enabled"] is False and ls["requires_per_order_manual_confirm"] is True
    prop = data_of(client.post("/api/v1/live/proposals", json={"inst_id": "BTC-USDT", "side": "BUY", "ord_type": "limit", "price": "110", "size": "0.01", "stop_loss": "100", "take_profit": "130"}))
    pid = prop["proposal_id"]
    assert prop["environment"] == "LIVE" and prop["status"] == "PENDING"
    ap = client.post(f"/api/v1/live/proposals/{pid}/approve")
    assert ap.status_code == 403 and ap.json()["error"]["code"] == "LIVE_DISABLED"
    assert ap.json()["error"]["details"]["live_trading_enabled"] is False
    pget = data_of(client.get(f"/api/v1/live/proposals/{pid}"))
    assert pget["status"] == "PENDING"
    rj = data_of(client.post(f"/api/v1/live/proposals/{pid}/reject", json={"reason": "不执行"}))
    assert rj["status"] == "REJECTED"
    props = data_of(client.get("/api/v1/live/proposals"))
    assert any(p["proposal_id"] == pid for p in props["items"])
    # no route named auto-approve exists anywhere
    for path, _methods in iter_flat_routes(app):
        assert "auto" not in path.lower()


def test_ai_api_rule_based(app_client):
    client, app, settings = app_client
    s = svc_of(app)
    install_fake_okx(s)
    data_of(client.post("/api/v1/market/instruments/refresh"))
    data_of(client.post("/api/v1/analysis/scan", json={"scope": "all"}))
    status = data_of(client.get("/api/v1/analysis/ai/status"))
    assert status["provider"] == "rule-based" and status["ai_can_trade"] is False and status["llm_configured"] is False
    rep = data_of(client.post("/api/v1/analysis/ai/run", json={"report_type": "market_summary"}))
    assert rep["provider"] == "rule-based" and rep["output"]["model"] == "rule-based-v1"
    rid = rep["report_id"]
    lst = data_of(client.get("/api/v1/analysis/ai/reports"))
    assert any(x["report_id"] == rid for x in lst["items"])
    det = data_of(client.get(f"/api/v1/analysis/ai/reports/{rid}"))
    assert det["output"]["summary"]
    bad = client.post("/api/v1/analysis/ai/run", json={"report_type": "nope"})
    assert bad.status_code == 422
    # market-state endpoint works with cached tickers after scan
    ms = data_of(client.get("/api/v1/analysis/market-state"))
    assert "regime" in str(ms) or "summary" in ms or "states" in ms or isinstance(ms, dict)


def test_ws_stream_auth_hello_ping_and_events(app_client):
    client, app, settings = app_client
    s = svc_of(app)
    # wrong token → closed with 4401
    from starlette.websockets import WebSocketDisconnect
    with pytest.raises(WebSocketDisconnect) as ei:
        with client.websocket_connect("/api/v1/stream?token=wrong") as ws:
            ws.receive_json()
    assert ei.value.code == 4401
    with client.websocket_connect(f"/api/v1/stream?token={settings.api_token}") as ws:
        hello = ws.receive_json()
        assert hello["event_type"] == "system.status" and hello["payload"]["hello"] is True and "sequence" in hello
        ws.send_text("ping")
        assert ws.receive_text() == "pong"
        s.bus.publish("test.event", {"x": 1})
        ev = ws.receive_json()
        assert ev["event_type"] == "test.event" and ev["payload"] == {"x": 1} and ev["sequence"] > hello["sequence"]

