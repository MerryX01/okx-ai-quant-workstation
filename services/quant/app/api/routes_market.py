from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, Depends, Request

import time

from ..core.clock import from_ms, iso
from ..core.decimals import D
from ..core.errors import NotFound, ValidationFailed
from ..market.orderbook import orderbook_imbalance
from ..storage.models import AnomalyEvent
from .common import ok, paginate, require_token, svc

router = APIRouter(prefix="/api/v1/market", tags=["market"], dependencies=[Depends(require_token)])


@router.post("/focus")
async def set_market_focus(request: Request, payload: dict[str, Any] | None = None):
    """Register what the current page is viewing so the backend keeps WS channels subscribed.

    TTL is short (default 45s); the frontend sends a heartbeat every ~12s. This is what makes
    the detail-page K-line/order book and visible table rows tick-by-tick instead of frozen at mount.
    """
    s = svc(request)
    p = payload or {}
    raw_id = str(p.get("client_id") or p.get("focus_id") or "").strip()
    fid = raw_id[:64] if raw_id else f"anon-{uuid.uuid4().hex[:10]}"
    if not s.cache.instruments:
        raise ValidationFailed("品种目录尚未加载，稍后重试")

    def clean_ids(key: str, max_n: int) -> list[str]:
        val = p.get(key) or []
        if isinstance(val, str):
            val = [val]
        if not isinstance(val, list):
            raise ValidationFailed(f"{key} 必须为数组")
        out: list[str] = []
        for item in val:
            iid = str(item or "").strip().upper()
            if not iid or iid in out:
                continue
            if iid not in s.cache.instruments:
                raise NotFound(f"未知品种: {iid}")
            out.append(iid)
            if len(out) >= max_n:
                break
        return out

    ticker_ids = clean_ids("ticker_inst_ids", 200)
    book_ids = clean_ids("books_inst_ids", 30)
    candle_inst = str(p.get("candle_inst_id") or "").strip().upper() or None
    bars: list[str] = []
    if candle_inst:
        if candle_inst not in s.cache.instruments:
            raise NotFound(f"未知品种: {candle_inst}")
        raw_bars = p.get("candle_bars") or ["15m", "1H", "4H", "1D"]
        if isinstance(raw_bars, str):
            raw_bars = [raw_bars]
        if not isinstance(raw_bars, list):
            raise ValidationFailed("candle_bars 必须为数组")
        if len(raw_bars) > 8:
            raise ValidationFailed("candle_bars 最多 8 个周期")
        bars = list(dict.fromkeys(s.registry.validate_bar(str(b)) for b in raw_bars if str(b or "").strip()))
    try:
        ttl = float(p.get("ttl_sec") or 45)
    except (TypeError, ValueError):
        raise ValidationFailed("ttl_sec 必须为数字")
    info = s.market_engine.set_focus(fid, tickers=ticker_ids, candle_inst_id=candle_inst, candle_bars=bars, books=book_ids, ttl_sec=ttl)
    sync = await s.market_engine.sync_subscriptions()
    return ok(request, {**info, "sync": {"subscribed": sync.get("subscribed"), "unsubscribed": sync.get("unsubscribed"), "shards": sync.get("shards")}, "focus": s.market_engine.focus_status()})


@router.delete("/focus/{focus_id}")
async def delete_market_focus(request: Request, focus_id: str):
    s = svc(request)
    removed = s.market_engine.clear_focus(focus_id)
    if removed:
        await s.market_engine.sync_subscriptions()
    return ok(request, {"removed": removed, "focus_id": focus_id})


@router.get("/instruments")
async def instruments(request: Request, inst_type: str | None = None, state: str | None = None, tradable: bool | None = None,
                      search: str | None = None, page: int = 1, page_size: int = 50):
    s = svc(request)
    items = s.registry.list(inst_type=inst_type, state=state, tradable=tradable, search=search)
    page_items, meta = paginate(items, page, page_size)
    return ok(request, {"items": page_items, **meta, "sync": {"last_sync_at": s.registry.last_sync_at, "last_sync_error": s.registry.last_sync_error, "sync_count": s.registry.sync_count,
                                                                "spot": sum(1 for i in items if i["inst_type"] == "SPOT"), "swap": sum(1 for i in items if i["inst_type"] == "SWAP")}})


@router.post("/instruments/refresh")
async def refresh_instruments(request: Request):
    s = svc(request)
    res = await s.registry.sync()
    return ok(request, res)


@router.get("/tickers")
async def tickers(request: Request, page: int = 1, page_size: int = 100, inst_type: str | None = None, search: str | None = None,
                  sort_by: str = "turnover", sort_dir: str = "desc", tag: str | None = None, watchlist_only: bool = False):
    s = svc(request)
    watch_ids = s.cache.watchlist_ids()
    rows = []
    for t in s.cache.all_tickers():
        inst = s.cache.instruments.get(t["inst_id"])
        if not inst:
            continue
        if inst_type and inst["inst_type"] != inst_type.upper():
            continue
        if search:
            q = search.upper()
            if q not in t["inst_id"].upper() and q not in (inst.get("base_ccy") or "").upper():
                continue
        derived = t.get("derived") or {}
        if tag and tag not in (derived.get("anomaly_tags") or []):
            continue
        if watchlist_only and t["inst_id"] not in watch_ids:
            continue
        age = s.cache.ticker_age(t["inst_id"])
        rows.append({
            "inst_id": t["inst_id"], "inst_type": inst["inst_type"], "base_ccy": inst.get("base_ccy"), "last": t.get("last"),
            "bid_px": t.get("bid_px"), "ask_px": t.get("ask_px"), "spread_bps": derived.get("spread_bps", t.get("spread_bps")),
            "change_24h_pct": derived.get("change_24h_pct"), "amplitude_pct": derived.get("amplitude_pct"), "turnover_24h": derived.get("turnover_24h") or t.get("turnover_24h"),
            "vol_base_24h": t.get("vol_base_24h"), "volatility_level": derived.get("volatility_level"), "anomaly_tags": derived.get("anomaly_tags") or [],
            "state": inst.get("state"), "tradable": bool(inst.get("tradable")), "watchlist": t["inst_id"] in watch_ids,
            "stale": age is None or age > s.cache.stale_after_sec, "source": t.get("source"), "exchange_ts": t.get("exchange_ts"), "received_at": t.get("received_at_iso"),
            "age_sec": round(age, 1) if age is not None else None,
        })
    reverse = (sort_dir or "desc").lower() != "asc"

    def key(r):
        v = {"change": r["change_24h_pct"], "turnover": r["turnover_24h"], "last": r["last"], "spread": r["spread_bps"], "inst_id": r["inst_id"], "amplitude": r["amplitude_pct"]}.get(sort_by, r["turnover_24h"])
        try:
            return (0, float(v))
        except (TypeError, ValueError):
            return (1, str(v or ""))

    rows.sort(key=key, reverse=reverse)
    page_items, meta = paginate(rows, page, page_size)
    return ok(request, {"items": page_items, **meta, "scan": s.cache.scan_meta, "as_of": iso()})


@router.get("/tickers/{inst_id}")
async def ticker_detail(request: Request, inst_id: str):
    s = svc(request)
    inst = s.registry.get(inst_id)
    t = s.cache.get_ticker(inst_id)
    if not t:
        raise NotFound(f"暂无 {inst_id} 的行情快照（可能尚未完成首次扫描）", {"inst_id": inst_id})
    age = s.cache.ticker_age(inst_id)
    d = {k: v for k, v in t.items() if k != "raw"}
    d["instrument"] = inst
    d["watchlist"] = inst_id in s.cache.watchlist_ids()
    d["stale"] = age is None or age > s.cache.stale_after_sec
    d["age_sec"] = round(age, 2) if age is not None else None
    return ok(request, d)


@router.get("/candles")
async def candles(request: Request, inst_id: str, bar: str = "1H", limit: int = 300, closed_only: bool = False):
    s = svc(request)
    s.registry.validate_bar(bar)
    s.registry.get(inst_id)
    series = await s.candle_service.get_series(inst_id, bar, limit=min(max(int(limit), 1), 1000), closed_only=closed_only)
    out = [{"ts": int(c["ts"]), "time": iso(from_ms(int(c["ts"]))),
            "open": c["open"], "high": c["high"], "low": c["low"], "close": c["close"], "volume": c.get("volume", ""), "volume_ccy": c.get("volume_ccy", ""),
            "volume_quote": c.get("volume_quote", ""), "confirm": int(c.get("confirm", 1))} for c in series]
    return ok(request, {"inst_id": inst_id, "bar": bar, "count": len(out), "candles": out})


@router.get("/orderbook/{inst_id}")
async def orderbook(request: Request, inst_id: str):
    s = svc(request)
    s.registry.get(inst_id)
    books = s.cache.get_books(inst_id)
    if not books:
        return ok(request, {"inst_id": inst_id, "subscribed": False, "books": None, "imbalance": None,
                            "message": "该品种当前未订阅盘口频道（仅 L3 异动候选自动订阅 books5）；不展示任何虚构盘口。"})
    age = time.time() - books.get("received_at", 0)
    return ok(request, {"inst_id": inst_id, "subscribed": True, "books": {"ts": books.get("ts"), "bids": books.get("bids"), "asks": books.get("asks"), "received_at": books.get("received_at_iso")},
                        "imbalance": orderbook_imbalance(books), "stale": age > 15, "age_sec": round(age, 2)})


@router.get("/health")
async def market_health(request: Request):
    s = svc(request)
    return ok(request, s.market_engine.status())


# ---- watchlist --------------------------------------------------------------
@router.get("/watchlist")
async def watchlist(request: Request):
    s = svc(request)
    return ok(request, {"items": s.watchlist_service.list()})


@router.post("/watchlist")
async def watchlist_add(request: Request, payload: dict[str, Any]):
    s = svc(request)
    item = s.watchlist_service.add(payload.get("inst_id", ""), priority=int(payload.get("priority") or 0), note=str(payload.get("note") or ""))
    return ok(request, item)


@router.post("/watchlist/import")
async def watchlist_import(request: Request, payload: dict[str, Any]):
    s = svc(request)
    return ok(request, s.watchlist_service.import_items(payload))


@router.get("/watchlist/export")
async def watchlist_export(request: Request, format: str = "json"):
    s = svc(request)
    return ok(request, s.watchlist_service.export("csv" if format == "csv" else "json"))


@router.put("/watchlist/{inst_id}")
async def watchlist_update(request: Request, inst_id: str, payload: dict[str, Any]):
    s = svc(request)
    item = s.watchlist_service.update(inst_id, priority=payload.get("priority"), note=payload.get("note"))
    return ok(request, item)


@router.delete("/watchlist/{inst_id}")
async def watchlist_remove(request: Request, inst_id: str):
    s = svc(request)
    return ok(request, s.watchlist_service.remove(inst_id))


@router.get("/anomalies")
async def anomalies(request: Request, inst_id: str | None = None, limit: int = 50):
    s = svc(request)
    with s.db.session() as ses:
        q = ses.query(AnomalyEvent)
        if inst_id:
            q = q.filter_by(inst_id=inst_id)
        rows = q.order_by(AnomalyEvent.id.desc()).limit(min(limit, 300)).all()
        import json
        items = [{"id": r.id, "inst_id": r.inst_id, "event_type": r.event_type, "severity": r.severity, "payload": json.loads(r.payload_json or "{}"), "created_at": r.created_at} for r in rows]
    return ok(request, {"items": items})