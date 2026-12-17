"""Instrument Registry: dynamically sync OKX SPOT/USDT and USDT-SWAP instruments into SQLite + memory."""
from __future__ import annotations

import json
import logging
from typing import TYPE_CHECKING

from ..core.clock import iso
from ..core.errors import NotFound, ValidationFailed
from ..exchange.okx_models import is_in_initial_universe
from ..storage.models import Instrument

if TYPE_CHECKING:
    from ..core.events import EventBus

log = logging.getLogger(__name__)

SUPPORTED_BARS = ["1m", "3m", "5m", "15m", "30m", "1H", "2H", "4H", "6H", "12H", "1D"]


class InstrumentRegistry:
    def __init__(self, db, rest, cache, bus: "EventBus | None" = None):
        self.db = db
        self.rest = rest
        self.cache = cache
        self.bus = bus
        self.last_sync_at: str | None = None
        self.last_sync_error: str = ""
        self.sync_count = 0

    def load_from_db(self) -> int:
        with self.db.session() as s:
            rows = s.query(Instrument).filter(Instrument.in_universe.is_(True)).all()
            data = [self._row_dict(r) for r in rows]
        with self.cache._lock:
            self.cache.instruments = {d["inst_id"]: d for d in data}
        return len(data)

    @staticmethod
    def _row_dict(r: Instrument) -> dict:
        return {
            "inst_id": r.inst_id, "inst_type": r.inst_type, "base_ccy": r.base_ccy, "quote_ccy": r.quote_ccy,
            "settle_ccy": r.settle_ccy, "state": r.state, "tick_sz": r.tick_sz, "lot_sz": r.lot_sz,
            "min_sz": r.min_sz, "ct_val": r.ct_val, "ct_mult": r.ct_mult, "ct_val_ccy": r.ct_val_ccy,
            "list_time": r.list_time, "tradable": bool(r.tradable and r.state == "live"),
            "last_sync_at": r.last_sync_at, "updated_at": r.updated_at,
        }

    async def sync(self) -> dict:
        try:
            import asyncio
            spot_raw, swap_raw = await asyncio.gather(self.rest.get_instruments("SPOT"), self.rest.get_instruments("SWAP"))
        except Exception as exc:
            self.last_sync_error = str(getattr(exc, "message", exc))
            raise
        now = iso()
        incoming: dict[str, dict] = {}
        for inst in spot_raw + swap_raw:
            inst["in_universe"] = is_in_initial_universe(inst)
            incoming[inst["inst_id"]] = inst
        changes: list[dict] = []
        with self.db.session() as s:
            existing = {r.inst_id: r for r in s.query(Instrument).all()}
            for inst_id, inst in incoming.items():
                if not inst["in_universe"] and inst_id not in existing:
                    # out-of-scope instrument (e.g. BTC-USDC spot, delivery futures): do not store
                    continue
                row = existing.get(inst_id)
                if row is None:
                    row = Instrument(
                        inst_id=inst_id, inst_type=inst["inst_type"], base_ccy=inst["base_ccy"], quote_ccy=inst["quote_ccy"],
                        settle_ccy=inst["settle_ccy"], state=inst["state"], tick_sz=inst["tick_sz"], lot_sz=inst["lot_sz"],
                        min_sz=inst["min_sz"], ct_val=inst["ct_val"], ct_mult=inst["ct_mult"], ct_val_ccy=inst["ct_val_ccy"],
                        list_time=inst["list_time"], tradable=inst["in_universe"] and inst["state"] == "live",
                        in_universe=inst["in_universe"], meta_json=json.dumps(inst["raw"], ensure_ascii=False),
                        last_sync_at=now, updated_at=now,
                    )
                    s.add(row)
                    if inst["in_universe"]:
                        changes.append({"inst_id": inst_id, "change": "LISTED", "state": inst["state"]})
                else:
                    diff = {}
                    for f, src in (("state", "state"), ("tick_sz", "tick_sz"), ("lot_sz", "lot_sz"), ("min_sz", "min_sz"), ("ct_val", "ct_val"), ("list_time", "list_time")):
                        if getattr(row, f) != inst[src]:
                            diff[f] = [getattr(row, f), inst[src]]
                            setattr(row, f, inst[src])
                    new_tradable = inst["in_universe"] and inst["state"] == "live"
                    if row.in_universe != inst["in_universe"]:
                        diff["in_universe"] = [row.in_universe, inst["in_universe"]]
                        row.in_universe = inst["in_universe"]
                    if row.tradable != new_tradable:
                        diff["tradable"] = [row.tradable, new_tradable]
                        row.tradable = new_tradable
                    row.last_sync_at = now
                    if diff:
                        row.updated_at = now
                        changes.append({"inst_id": inst_id, "change": "UPDATED", "diff": diff})
            # instruments previously in universe but missing from OKX now → delisted
            for inst_id, row in existing.items():
                if row.in_universe and inst_id not in incoming:
                    row.in_universe = False
                    row.tradable = False
                    row.state = "delisted"
                    row.updated_at = now
                    changes.append({"inst_id": inst_id, "change": "DELISTED"})
            # refresh memory with universe rows
            s.flush()
            uni = [self._row_dict(r) for r in s.query(Instrument).filter(Instrument.in_universe.is_(True)).all()]
        with self.cache._lock:
            self.cache.instruments = {d["inst_id"]: d for d in uni}
        self.last_sync_at = now
        self.last_sync_error = ""
        self.sync_count += 1
        spot_n = sum(1 for d in uni if d["inst_type"] == "SPOT")
        swap_n = sum(1 for d in uni if d["inst_type"] == "SWAP")
        result = {"spot_count": spot_n, "swap_count": swap_n, "total": len(uni), "changes": changes, "synced_at": now}
        if self.bus and changes:
            limited = changes[:50]
            self.bus.publish("market.instrument.updated", {"changes": limited, "total": len(uni), "synced_at": now})
        return result

    def get(self, inst_id: str) -> dict:
        inst = self.cache.instruments.get(inst_id)
        if not inst:
            raise NotFound(f"品种不存在或不在首期范围内: {inst_id}", {"inst_id": inst_id})
        return inst

    def is_tradable(self, inst_id: str) -> bool:
        inst = self.cache.instruments.get(inst_id)
        return bool(inst and inst.get("tradable") and inst.get("state") == "live")

    def list(self, inst_type: str | None = None, state: str | None = None, tradable: bool | None = None, search: str | None = None) -> list[dict]:
        items = list(self.cache.instruments.values())
        if inst_type:
            items = [i for i in items if i["inst_type"] == inst_type.upper()]
        if state:
            items = [i for i in items if i["state"] == state]
        if tradable is not None:
            items = [i for i in items if bool(i["tradable"]) == tradable]
        if search:
            q = search.upper()
            items = [i for i in items if q in i["inst_id"].upper() or q in i["base_ccy"].upper()]
        return sorted(items, key=lambda i: (i["inst_type"], i["inst_id"]))

    @staticmethod
    def validate_bar(bar: str) -> str:
        if bar not in SUPPORTED_BARS:
            raise ValidationFailed(f"不支持的 K 线周期: {bar}", {"supported": SUPPORTED_BARS})
        return bar