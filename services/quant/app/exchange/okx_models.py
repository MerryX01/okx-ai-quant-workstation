"""Normalizers that map raw OKX V5 payloads to internal shapes while keeping raw fields."""
from __future__ import annotations

from ..core.decimals import D


def _s(v, default="") -> str:
    return "" if v is None else str(v)


def normalize_instrument(raw: dict) -> dict:
    inst_type = raw.get("instType", "")
    return {
        "inst_id": raw["instId"],
        "inst_type": inst_type,
        "base_ccy": raw.get("baseCcy", "") or raw.get("ctValCcy", ""),
        "quote_ccy": raw.get("quoteCcy", ""),
        "settle_ccy": raw.get("settleCcy", ""),
        "state": raw.get("state", ""),
        "tick_sz": _s(raw.get("tickSz")),
        "lot_sz": _s(raw.get("lotSz")),
        "min_sz": _s(raw.get("minSz")),
        "ct_val": _s(raw.get("ctVal"), ""),
        "ct_mult": _s(raw.get("ctMult"), "1") or "1",
        "ct_val_ccy": raw.get("ctValCcy", ""),
        "list_time": _s(raw.get("listTime")),
        "raw": raw,
    }


def is_in_initial_universe(inst: dict) -> bool:
    """Brief §2.1: SPOT live quoteCcy=USDT, SWAP live settleCcy=USDT. Delivery/option/leverage excluded."""
    if inst.get("state") != "live":
        return False
    if inst.get("inst_type") == "SPOT":
        return inst.get("quote_ccy") == "USDT"
    if inst.get("inst_type") == "SWAP":
        return inst.get("settle_ccy") == "USDT"
    return False


def normalize_ticker(raw: dict, inst_type: str) -> dict:
    """SPOT: vol24h = base volume, volCcy24h = quote (USDT) turnover.
    SWAP: vol24h = contracts, volCcy24h = base currency volume; turnover approximated as volCcy24h * last."""
    last = D(raw["last"]) if raw.get("last") not in (None, "") else D(0)
    bid = D(raw["bidPx"]) if raw.get("bidPx") not in (None, "") else D(0)
    ask = D(raw["askPx"]) if raw.get("askPx") not in (None, "") else D(0)
    vol = D(raw["vol24h"]) if raw.get("vol24h") not in (None, "") else D(0)
    vol_ccy = D(raw["volCcy24h"]) if raw.get("volCcy24h") not in (None, "") else D(0)
    if inst_type == "SPOT":
        vol_base, turnover = vol, vol_ccy
    else:
        vol_base, turnover = vol_ccy, vol_ccy * last
    spread = (ask - bid) if bid > 0 and ask > 0 and ask >= bid else D(0)
    spread_bps = (spread / ((ask + bid) / 2) * D(10000)) if spread > 0 else D(0)
    return {
        "inst_id": raw["instId"],
        "inst_type": inst_type,
        "last": str(last),
        "last_sz": _s(raw.get("lastSz")),
        "bid_px": str(bid),
        "ask_px": str(ask),
        "bid_sz": _s(raw.get("bidPx") and raw.get("bidSz") or raw.get("bidSz")),
        "ask_sz": _s(raw.get("askSz")),
        "open_24h": _s(raw.get("open24h")),
        "high_24h": _s(raw.get("high24h")),
        "low_24h": _s(raw.get("low24h")),
        "vol_24h": _s(raw.get("vol24h")),
        "vol_ccy_24h": _s(raw.get("volCcy24h")),
        "vol_base_24h": str(vol_base),
        "turnover_24h": str(turnover),
        "spread": str(spread),
        "spread_bps": str(spread_bps.quantize(D("0.001")) if spread_bps else D(0)),
        "ts": _s(raw.get("ts")),
        "raw": raw,
    }


def normalize_candle(row: list) -> dict:
    """OKX candle row: [ts, o, h, l, c, vol, volCcy, volCcyQuote, confirm] (newest first from REST)."""
    def at(i):
        return row[i] if len(row) > i and row[i] is not None else ""

    return {
        "ts": int(row[0]),
        "open": str(at(1)),
        "high": str(at(2)),
        "low": str(at(3)),
        "close": str(at(4)),
        "volume": str(at(5)),
        "volume_ccy": str(at(6)),
        "volume_quote": str(at(7)),
        "confirm": int(at(8)) if at(8) not in ("", None) else 1,
    }


def normalize_books(raw: dict) -> dict:
    bids = [[str(p), str(s)] for p, s, *_ in raw.get("bids", [])]
    asks = [[str(p), str(s)] for p, s, *_ in raw.get("asks", [])]
    return {"ts": _s(raw.get("ts")), "bids": bids, "asks": asks}