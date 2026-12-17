"""Watchlist service: authoritative in-app watchlist stored in SQLite, with groups, priority, notes, CSV/JSON import/export."""
from __future__ import annotations

import csv
import io
import json
from typing import TYPE_CHECKING

from ..core.audit import write_audit
from ..core.clock import iso
from ..core.errors import Conflict, NotFound, ValidationFailed
from ..storage.models import Watchlist, WatchlistItem

if TYPE_CHECKING:
    from ..market.cache import MarketCache
    from ..market.instruments import InstrumentRegistry

MAX_ITEMS = 60


class WatchlistService:
    def __init__(self, db, cache: "MarketCache", registry: "InstrumentRegistry", bus=None):
        self.db = db
        self.cache = cache
        self.registry = registry
        self.bus = bus
        self._ensure_default()

    def _ensure_default(self, seed: bool = True) -> None:
        with self.db.session() as s:
            wl = s.query(Watchlist).filter_by(name="default").first()
            if wl is None:
                wl = Watchlist(name="default", created_at=iso())
                s.add(wl)
                s.flush()
                if seed and s.query(WatchlistItem).count() == 0:
                    for i, (inst_id, prio) in enumerate([("BTC-USDT", 10), ("ETH-USDT", 9), ("BTC-USDT-SWAP", 8), ("ETH-USDT-SWAP", 7)]):
                        s.add(WatchlistItem(watchlist_id=wl.id, inst_id=inst_id, priority=prio, note="初始预置自选", created_at=iso()))
                s.commit()
        self.refresh_cache()

    def refresh_cache(self) -> list[dict]:
        items = self.list()
        self.cache.set_watchlist(items)
        return items

    def list(self) -> list[dict]:
        with self.db.session() as s:
            wl = s.query(Watchlist).filter_by(name="default").first()
            rows = s.query(WatchlistItem).filter_by(watchlist_id=wl.id).order_by(WatchlistItem.priority.desc(), WatchlistItem.id).all() if wl else []
            out = []
            for r in rows:
                inst = self.cache.instruments.get(r.inst_id)
                t = self.cache.get_ticker(r.inst_id)
                out.append({
                    "id": r.id, "watchlist_id": r.watchlist_id, "inst_id": r.inst_id, "priority": r.priority, "note": r.note, "created_at": r.created_at,
                    "group": (inst or {}).get("inst_type", "SWAP" if r.inst_id.endswith("-SWAP") else "SPOT"),
                    "tradable": bool(inst and inst.get("tradable")), "state": (inst or {}).get("state", "unknown"),
                    "validated_at": iso(), "last": (t or {}).get("last"), "change_24h_pct": ((t or {}).get("derived") or {}).get("change_24h_pct"),
                    "turnover_24h": ((t or {}).get("derived") or {}).get("turnover_24h"), "stale": self.cache.is_ticker_stale(r.inst_id),
                })
            return out

    def add(self, inst_id: str, priority: int = 0, note: str = "", actor: str = "user", add_default_group: str | None = None) -> dict:
        inst_id = (inst_id or "").strip().upper()
        if not inst_id:
            raise ValidationFailed("inst_id 不能为空")
        inst = self.cache.instruments.get(inst_id)
        if not inst:
            raise ValidationFailed(f"品种不在首期范围（SPOT/USDT 或 USDT 永续）: {inst_id}")
        if not inst.get("tradable"):
            raise ValidationFailed(f"品种当前不可交易（state={inst.get('state')}），不能加入自选: {inst_id}")
        with self.db.session() as s:
            wl = s.query(Watchlist).filter_by(name="default").first()
            if s.query(WatchlistItem).filter_by(watchlist_id=wl.id).count() >= MAX_ITEMS:
                raise ValidationFailed(f"自选数量已达上限 {MAX_ITEMS}")
            if s.query(WatchlistItem).filter_by(watchlist_id=wl.id, inst_id=inst_id).first():
                raise Conflict(f"{inst_id} 已在自选中")
            item = WatchlistItem(watchlist_id=wl.id, inst_id=inst_id, priority=int(priority), note=note[:500], created_at=iso())
            s.add(item)
            s.flush()
            write_audit(s, actor, "watchlist.add", inst_id, None, {"priority": priority, "note": note[:100]})
            s.commit()
        self.refresh_cache()
        if self.bus:
            self.bus.publish("system.status", {"watchlist_changed": "add", "inst_id": inst_id})
        return next(i for i in self.list() if i["inst_id"] == inst_id)

    def update(self, inst_id: str, priority: int | None = None, note: str | None = None, actor: str = "user") -> dict:
        with self.db.session() as s:
            item = s.query(WatchlistItem).filter_by(inst_id=inst_id).first()
            if not item:
                raise NotFound(f"自选不存在: {inst_id}")
            before = {"priority": item.priority, "note": item.note}
            if priority is not None:
                item.priority = int(priority)
            if note is not None:
                item.note = note[:500]
            after = {"priority": item.priority, "note": item.note}
            write_audit(s, actor, "watchlist.update", inst_id, before, after)
            s.commit()
        self.refresh_cache()
        return next((i for i in self.list() if i["inst_id"] == inst_id), {})

    def remove(self, inst_id: str, actor: str = "user") -> dict:
        with self.db.session() as s:
            item = s.query(WatchlistItem).filter_by(inst_id=inst_id).first()
            if not item:
                raise NotFound(f"自选不存在: {inst_id}")
            s.delete(item)
            write_audit(s, actor, "watchlist.remove", inst_id, {"inst_id": inst_id}, None)
            s.commit()
        self.refresh_cache()
        if self.bus:
            self.bus.publish("system.status", {"watchlist_changed": "remove", "inst_id": inst_id})
        return {"removed": inst_id}

    def export(self, fmt: str = "json") -> dict:
        items = self.list()
        rows = [{"inst_id": i["inst_id"], "priority": i["priority"], "note": i["note"], "group": i["group"]} for i in items]
        if fmt == "csv":
            buf = io.StringIO()
            w = csv.DictWriter(buf, fieldnames=["inst_id", "priority", "note", "group"])
            w.writeheader()
            for r in rows:
                w.writerow(r)
            return {"format": "csv", "content": buf.getvalue(), "count": len(rows)}
        return {"format": "json", "content": json.dumps({"items": rows}, ensure_ascii=False, indent=2), "count": len(rows)}

    def import_items(self, payload: dict, actor: str = "user") -> dict:
        raw = payload.get("items")
        fmt = payload.get("format", "json")
        if raw is None and payload.get("content"):
            text = payload["content"]
            if fmt == "csv" or (fmt == "auto" and "," in text.splitlines()[0]):
                raw = list(csv.DictReader(io.StringIO(text)))
            else:
                raw = json.loads(text).get("items", [])
        if isinstance(raw, str):
            raw = json.loads(raw).get("items", [])
        if not isinstance(raw, list):
            raise ValidationFailed("导入内容必须为列表或含 items 的 JSON/CSV")
        mode = payload.get("mode", "merge")  # merge | replace
        added, skipped, invalid = [], [], []
        with self.db.session() as s:
            wl = s.query(Watchlist).filter_by(name="default").first()
            if mode == "replace":
                s.query(WatchlistItem).filter_by(watchlist_id=wl.id).delete()
                s.commit()
        # replace 模式已清空原列表：existing 必须同步清空，否则会把自己刚删掉的品种全部判为 skipped
        existing = set() if mode == "replace" else {i["inst_id"] for i in self.list()}
        for row in raw[:MAX_ITEMS]:
            if isinstance(row, str):
                row = {"inst_id": row}
            inst_id = str(row.get("inst_id") or row.get("instId") or "").strip().upper()
            if not inst_id:
                continue
            inst = self.cache.instruments.get(inst_id)
            if not inst or not inst.get("tradable"):
                invalid.append({"inst_id": inst_id, "reason": "不在首期范围或当前不可交易"})
                continue
            if inst_id in existing:
                skipped.append(inst_id)
                continue
            try:
                prio = int(float(row.get("priority") or 0))
            except Exception:
                prio = 0
            with self.db.session() as s:
                wl = s.query(Watchlist).filter_by(name="default").first()
                s.add(WatchlistItem(watchlist_id=wl.id, inst_id=inst_id, priority=prio, note=str(row.get("note") or "")[:500], created_at=iso()))
                s.commit()
            existing.add(inst_id)
            added.append(inst_id)
        with self.db.session() as s:
            write_audit(s, actor, "watchlist.import", "default", None, {"mode": mode, "added": added, "skipped": skipped, "invalid": invalid})
            s.commit()
        self.refresh_cache()
        return {"added": added, "skipped": skipped, "invalid": invalid, "total": len(self.list())}