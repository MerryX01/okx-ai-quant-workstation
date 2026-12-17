from __future__ import annotations

from decimal import Decimal

from ..core.decimals import D


def orderbook_imbalance(books: dict, depth: int = 10) -> dict | None:
    """Notional bid/ask imbalance over top N levels. Returns None when no reliable book is present."""
    if not books:
        return None
    bids = books.get("bids") or []
    asks = books.get("asks") or []
    if not bids or not asks:
        return None
    bid_notional = Decimal(0)
    ask_notional = Decimal(0)
    for p, s, *_ in bids[:depth]:
        bid_notional += D(p) * D(s)
    for p, s, *_ in asks[:depth]:
        ask_notional += D(p) * D(s)
    total = bid_notional + ask_notional
    if total <= 0:
        return None
    imbalance = (bid_notional - ask_notional) / total
    best_bid, best_ask = D(bids[0][0]), D(asks[0][0])
    spread = best_ask - best_bid
    spread_bps = spread / ((best_ask + best_bid) / 2) * Decimal(10000) if best_ask > 0 and best_bid > 0 else Decimal(0)
    return {
        "bid_notional_top": str(bid_notional.quantize(Decimal("0.01"))),
        "ask_notional_top": str(ask_notional.quantize(Decimal("0.01"))),
        "imbalance": str(imbalance.quantize(Decimal("0.0001"))),
        "best_bid": str(best_bid),
        "best_ask": str(best_ask),
        "spread": str(spread),
        "spread_bps": str(spread_bps.quantize(Decimal("0.001"))),
        "levels_bid": len(bids),
        "levels_ask": len(asks),
        "ts": books.get("ts", ""),
        "received_at": books.get("received_at_iso", ""),
    }