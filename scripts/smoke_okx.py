"""Real OKX public-data smoke test against a running local quant service.

Usage:  python scripts/smoke_okx.py [data_dir]
Reads runtime.json from the data dir (default D:\\M\\okx_AI\\data) for port + API token.
Only touches public OKX endpoints via the backend; never places orders.
"""
from __future__ import annotations

import asyncio
import json
import sys
import time
from pathlib import Path

import httpx

DATA_DIR = Path(sys.argv[1] if len(sys.argv) > 1 else r"D:\M\okx_AI\data")
rt = json.loads((DATA_DIR / "runtime.json").read_text(encoding="utf-8"))
BASE = rt["base_url"]
H = {"X-API-Token": rt["token"]}
results: list[tuple[str, bool, str]] = []


def check(name: str, cond: bool, detail: str = ""):
    results.append((name, bool(cond), detail))
    print(f"[{'PASS' if cond else 'FAIL'}] {name} {detail}")


def data(r: httpx.Response):
    j = r.json()
    if not j.get("success"):
        raise RuntimeError(f"{r.status_code} {j.get('error')}")
    return j["data"]


async def main():
    async with httpx.AsyncClient(base_url=BASE, headers=H, timeout=120) as c:
        # 1. system
        ver = data(await c.get("/api/v1/system/version"))
        check("version live_trading_enabled=false", ver["live_trading_enabled"] is False, str(ver))
        st = data(await c.get("/api/v1/system/status"))
        check("status PUBLIC env", st["service"]["env"] == "PUBLIC" and st["live"]["live_trading_enabled"] is False)

        # 2. real OKX instruments refresh
        t0 = time.time()
        ref = data(await c.post("/api/v1/market/instruments/refresh"))
        check("OKX instruments refresh (real)", ref.get("total", 0) > 500, f"total={ref.get('total')} spot={ref.get('spot_count')} swap={ref.get('swap_count')} {time.time()-t0:.1f}s")
        page = data(await c.get("/api/v1/market/instruments", params={"page_size": 50, "search": "BTC"}))
        check("instruments filtered to SPOT/USDT & USDT SWAP", all(("USDT" in i["inst_id"]) for i in page["items"]) and page["total"] > 0,
              f"BTC-like total={page['total']}")

        # 3. tickers / candles / orderbook
        tk = data(await c.get("/api/v1/market/tickers", params={"page_size": 20}))
        real_px = any(float(t["last"] or 0) > 0 for t in tk["items"])
        check("real tickers present", tk["total"] > 100 and real_px, f"total={tk['total']} sample={[(t['inst_id'], t['last']) for t in tk['items'][:3]]}")
        cd = data(await c.get("/api/v1/market/candles", params={"inst_id": "BTC-USDT", "bar": "1H", "limit": 120}))
        check("real candles BTC-USDT 1H", cd["count"] >= 100, f"count={cd['count']} last_close={cd['candles'][-1]['close']}")

        # 4. scan
        scan = data(await c.post("/api/v1/analysis/scan", json={"scope": "all"}))
        s = scan["scan"]
        check("full market scan", s["scanned"] > 100 and s["up"] + s["down"] + s["flat"] == s["scanned"],
              f"scanned={s['scanned']} up={s['up']} down={s['down']} anomalies={s['anomalies']} {s['elapsed_ms']}ms")

        # 5. strategy evaluate + AI rule-based report
        ev = data(await c.post("/api/v1/strategies/breakout/evaluate", json={"inst_id": "BTC-USDT", "timeframe": "1H", "persist": True}))
        check("strategy evaluate on real candles", "signal_id" in ev and "direction" in ev, f"direction={ev.get('direction')} type={ev.get('signal_type')} conf={ev.get('confidence')}")
        ai = data(await c.post("/api/v1/analysis/ai/run", json={"report_type": "instrument_analysis", "inst_id": "BTC-USDT"}))
        out = ai["output"]
        check("AI rule-based report", ai["provider"] in ("rule-based", "rule-based-v1") or ai.get("is_llm") is False,
              f"provider={ai.get('provider')} model={ai.get('model')} keys={sorted(out.keys())[:6]}")
        check("AI report structure complete", all(k in out for k in ("role", "summary", "conclusions", "risk_factors", "confidence")))

        # 6. backtest on REAL history (SWAP 1H 500 bars)
        created = data(await c.post("/api/v1/backtests", json={"strategy_id": "breakout", "inst_id": "BTC-USDT-SWAP", "bar": "1H", "bars": 500,
                                                               "analyze": True, "walk_forward": False, "initial_capital": "10000"}))
        rid = created["backtest_id"]
        final = None
        for _ in range(240):
            d = data(await c.get(f"/api/v1/backtests/{rid}"))
            if d["run"]["status"] in ("completed", "failed", "cancelled"):
                final = d
                break
            await asyncio.sleep(0.5)
        ok_run = bool(final and final["run"]["status"] == "completed" and final.get("report"))
        if ok_run:
            rep = final["report"]; m = rep["metrics"]
            check("real-history backtest completed", True,
                  f"bars={rep['data']['bars']} trades={m['trades']} net={m['net_return_pct']}% dd={m['max_drawdown_pct']}% gates_passed={rep['quality_gates']['passed']} {rep['elapsed_ms']}ms")
        else:
            check("real-history backtest completed", False, str(final)[:300])

        # 7. paper + risk + live hard-off
        acc = data(await c.post("/api/v1/paper/accounts", json={"name": "smoke", "strategy_id": f"smoke_{int(time.time())}", "initial_balance": "10000"}))
        check("paper account create", "balance" in acc and acc.get("env", "LOCAL_PAPER") in ("LOCAL_PAPER", None), f"id={acc.get('id')} balance={acc.get('balance')}")
        perf = data(await c.get("/api/v1/paper/performance"))
        check("paper performance", "summary" in perf)
        rs = data(await c.get("/api/v1/risk/status"))
        check("risk status", "halted" in rs or "status" in rs)
        prop = data(await c.post("/api/v1/live/proposals", json={"strategy_id": "breakout", "inst_id": "BTC-USDT", "side": "BUY", "ord_type": "limit", "price": "40000", "size": "0.001", "reason": "smoke"}))
        pid = prop.get("proposal_id") or prop.get("id")
        ap = await c.post(f"/api/v1/live/proposals/{pid}/approve")
        check("live approve hard-disabled (403 LIVE_DISABLED)", ap.status_code == 403 and ap.json()["error"]["code"] == "LIVE_DISABLED", f"status={ap.status_code}")
        rj = data(await c.post(f"/api/v1/live/proposals/{pid}/reject", json={"reason": "smoke"}))
        check("live reject allowed", rj is not None)

        # 8. WebSocket stream
        import websockets
        ws_url = BASE.replace("http://", "ws://") + f"/api/v1/stream?token={rt['token']}"
        try:
            async with websockets.connect(ws_url) as ws:
                hello = json.loads(await asyncio.wait_for(ws.recv(), 5))
                await ws.send("ping")
                pong = await asyncio.wait_for(ws.recv(), 5)
                check("WS hello + ping/pong", hello.get("event_type") == "system.status" and pong == "pong", f"hello_seq={hello.get('sequence')}")
        except Exception as exc:
            check("WS hello + ping/pong", False, repr(exc))

    failed = [r for r in results if not r[1]]
    print(f"\n=== SMOKE SUMMARY: {len(results)-len(failed)}/{len(results)} passed ===")
    (DATA_DIR / "smoke_report.json").write_text(json.dumps([{"name": n, "passed": p, "detail": d} for n, p, d in results], ensure_ascii=False, indent=2), encoding="utf-8")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))