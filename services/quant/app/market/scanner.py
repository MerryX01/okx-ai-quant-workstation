"""L1 Universe Scanner: batch ticker snapshot → derived metrics → anomaly detection → L3 promotion."""
from __future__ import annotations

import asyncio
import json
import logging
import statistics
import time
from collections import deque
from decimal import Decimal
from typing import TYPE_CHECKING

from ..core.clock import iso
from ..core.decimals import D
from ..storage.models import AnomalyEvent, MarketSnapshot

if TYPE_CHECKING:
    from ..core.events import EventBus
    from ..exchange.okx_rest import OkxPublicRest
    from .cache import MarketCache
    from .instruments import InstrumentRegistry
    from .quality import DataQualityMonitor

log = logging.getLogger(__name__)

RULES_VERSION = "l1-scan-v1"

DEFAULT_SCAN_RULES = {
    "pump_pct": 15.0, "surge_pct": 6.0, "dump_pct": -15.0, "drop_pct": -6.0,
    "high_vol_amp_pct": 25.0, "med_vol_amp_pct": 15.0, "spread_bps": 50.0,
    "volume_spike_mult": 3.0, "volume_spike_high_mult": 6.0, "volume_min_turnover": 300000.0,
    "new_listing_days": 7, "cooldown_sec": 300,
}


class UniverseScanner:
    def __init__(self, rest: "OkxPublicRest", registry: "InstrumentRegistry", cache: "MarketCache", db, bus: "EventBus | None",
                 quality: "DataQualityMonitor", cooldown_sec: int = 300):
        self.rest = rest
        self.registry = registry
        self.cache = cache
        self.db = db
        self.bus = bus
        self.quality = quality
        self.cooldown_sec = cooldown_sec
        self.cooldown: dict[tuple[str, str], float] = {}
        self.last_result: dict = {}

    def get_rules(self) -> dict:
        rules = dict(DEFAULT_SCAN_RULES)
        try:
            from ..storage.models import SettingKV
            with self.db.session() as s:
                row = s.get(SettingKV, "scan_rules")
                if row:
                    import json
                    rules.update(json.loads(row.value_json))
        except Exception:
            pass
        return rules

    def update_rules(self, partial: dict, actor: str = "user") -> dict:
        from ..core.audit import write_audit
        from ..core.clock import now_utc
        from ..core.errors import ValidationFailed
        from ..storage.models import SettingKV
        rules = self.get_rules()
        before = dict(rules)
        for k, v in (partial or {}).items():
            if k not in DEFAULT_SCAN_RULES:
                raise ValidationFailed(f"未知扫描阈值: {k}", {"allowed": sorted(DEFAULT_SCAN_RULES.keys())})
            if isinstance(v, bool) or not isinstance(v, (int, float)):
                raise ValidationFailed(f"{k} 必须为数值")
            if k in ("cooldown_sec", "new_listing_days"):
                if int(v) != v or v < 0:
                    raise ValidationFailed(f"{k} 必须为非负整数")
                rules[k] = int(v)
            else:
                if float(v) <= 0 and k not in ("dump_pct", "drop_pct"):
                    raise ValidationFailed(f"{k} 必须大于 0")
                rules[k] = float(v)
        if rules["surge_pct"] >= rules["pump_pct"]:
            raise ValidationFailed("surge_pct 必须小于 pump_pct")
        with self.db.session() as s:
            row = s.get(SettingKV, "scan_rules")
            payload = json.dumps(rules, ensure_ascii=False)
            if row:
                row.value_json = payload
                row.updated_at = iso()
            else:
                s.add(SettingKV(key="scan_rules", value_json=payload, updated_at=iso()))
            write_audit(s, actor, "scan.rules.update", "scan_rules", before, rules)
            s.commit()
        return rules

    def _compute_derived(self, rec: dict) -> dict:
        last = D(rec["last"]) if rec.get("last") else D(0)
        open24 = D(rec["open_24h"]) if rec.get("open_24h") else D(0)
        high = D(rec["high_24h"]) if rec.get("high_24h") else D(0)
        low = D(rec["low_24h"]) if rec.get("low_24h") else D(0)
        bid = D(rec["bid_px"]) if rec.get("bid_px") else D(0)
        ask = D(rec["ask_px"]) if rec.get("ask_px") else D(0)
        change_pct = ((last - open24) / open24 * D(100)) if open24 > 0 else D(0)
        amplitude_pct = ((high - low) / open24 * D(100)) if open24 > 0 and high > 0 and low > 0 else D(0)
        spread_bps = rec.get("spread_bps") or "0"
        turnover = D(rec["turnover_24h"]) if rec.get("turnover_24h") else D(0)
        vol_level = "HIGH" if amplitude_pct >= 15 else ("MEDIUM" if amplitude_pct >= 5 else "LOW")
        return {
            "change_24h_pct": str(change_pct.quantize(D("0.01"))),
            "amplitude_pct": str(amplitude_pct.quantize(D("0.01"))),
            "spread_bps": str(spread_bps),
            "turnover_24h": str(turnover.quantize(D("0.01")) if turnover else 0),
            "volatility_level": vol_level,
            "anomaly_tags": [],
            "rules_version": RULES_VERSION,
            "computed_at": iso(),
        }

    async def scan_once(self) -> dict:
        t0 = time.time()
        try:
            spot, swap = await asyncio.gather(self.rest.get_tickers("SPOT"), self.rest.get_tickers("SWAP"))
        except Exception as exc:
            self.quality.mark_scan(False, str(getattr(exc, "message", exc)))
            raise
        R = self.get_rules()
        cooldown_sec = R["cooldown_sec"]
        now = time.time()
        now_ms = int(now * 1000)
        scanned = up = down = flat = 0
        new_anomalies: list[dict] = []
        promoted: list[str] = []
        anomalies_to_persist: list[AnomalyEvent] = []
        watch_ids = self.cache.watchlist_ids()
        candidate_ids = self.cache.candidate_ids()
        persist_ids = watch_ids | candidate_ids | {"BTC-USDT", "ETH-USDT", "BTC-USDT-SWAP", "ETH-USDT-SWAP"}
        snapshots: list[MarketSnapshot] = []

        for raw in spot + swap:
            inst_id = raw["inst_id"]
            inst = self.cache.instruments.get(inst_id)
            if not inst or not inst.get("tradable"):
                continue
            rec = self.cache.update_ticker(raw, source="rest")
            derived = self._compute_derived(rec)
            last = D(rec["last"]) if rec.get("last") else D(0)
            change_pct = float(derived["change_24h_pct"])
            amplitude = float(derived["amplitude_pct"])
            spread_bps = float(derived["spread_bps"])
            turnover = float(derived["turnover_24h"])
            scanned += 1
            if last <= 0:
                self.quality.inc("bad_price")
                continue
            if change_pct >= 2:
                up += 1
            elif change_pct <= -2:
                down += 1
            else:
                flat += 1

            tags: list[tuple[str, str, str]] = []  # (type, severity, message)
            if change_pct >= R["pump_pct"]:
                tags.append(("PRICE_PUMP", "HIGH", f"24H 涨幅 {change_pct:.2f}%"))
            elif change_pct >= R["surge_pct"]:
                tags.append(("PRICE_SURGE", "MEDIUM", f"24H 涨幅 {change_pct:.2f}%"))
            if change_pct <= R["dump_pct"]:
                tags.append(("PRICE_DUMP", "HIGH", f"24H 跌幅 {change_pct:.2f}%"))
            elif change_pct <= R["drop_pct"]:
                tags.append(("PRICE_DROP", "MEDIUM", f"24H 跌幅 {change_pct:.2f}%"))
            if amplitude >= R["high_vol_amp_pct"]:
                tags.append(("HIGH_VOLATILITY", "HIGH", f"24H 振幅 {amplitude:.2f}%"))
            elif amplitude >= R["med_vol_amp_pct"]:
                tags.append(("HIGH_VOLATILITY", "MEDIUM", f"24H 振幅 {amplitude:.2f}%"))
            if spread_bps >= R["spread_bps"] and turnover > 0:
                tags.append(("SPREAD_WIDE", "LOW", f"买卖价差 {spread_bps:.1f} bps"))

            hist: deque = self.cache.scan_history.setdefault(inst_id, deque(maxlen=60))
            if len(hist) >= 5:
                med = statistics.median(hist)
                if med > 0 and turnover >= med * R["volume_spike_mult"] and turnover >= R["volume_min_turnover"]:
                    tags.append(("VOLUME_SPIKE", "HIGH" if turnover >= med * R["volume_spike_high_mult"] else "MEDIUM", f"24H 成交额 {turnover:,.0f} USDT，为近 {len(hist)} 次扫描中位数的 {turnover / med:.1f} 倍"))
            hist.append(turnover)
            if inst.get("list_time"):
                try:
                    if 0 <= now_ms - int(inst["list_time"]) <= R["new_listing_days"] * 86400 * 1000:
                        tags.append(("NEW_LISTING", "LOW", f"近 {R['new_listing_days']} 天内新上市品种"))
                except ValueError:
                    pass

            derived["anomaly_tags"] = [t[0] for t in tags]
            self.cache.set_derived(inst_id, derived)

            for tag, sev, msg in tags:
                key = (inst_id, tag)
                if now - self.cooldown.get(key, 0) >= cooldown_sec:
                    self.cooldown[key] = now
                    payload = {"inst_id": inst_id, "inst_type": inst["inst_type"], "event_type": tag, "severity": sev, "message": msg,
                               "change_24h_pct": derived["change_24h_pct"], "amplitude_pct": derived["amplitude_pct"],
                               "spread_bps": derived["spread_bps"], "last": rec["last"], "rules_version": RULES_VERSION}
                    new_anomalies.append(payload)
                    ttl = {"HIGH": 1800, "MEDIUM": 1200, "LOW": 600}.get(sev, 900)
                    self.cache.promote_candidate(inst_id, tag, sev, ttl_sec=ttl)
                    promoted.append(inst_id)
                    anomalies_to_persist.append(AnomalyEvent(inst_id=inst_id, event_type=tag, severity=sev, payload_json=json.dumps(payload, ensure_ascii=False), created_at=iso()))

            if inst_id in persist_ids or derived["anomaly_tags"]:
                bid = D(rec["bid_px"]) if rec.get("bid_px") else D(0)
                ask = D(rec["ask_px"]) if rec.get("ask_px") else D(0)
                snapshots.append(MarketSnapshot(inst_id=inst_id, ts=rec.get("ts", ""), last=rec.get("last", ""), bid_px=str(bid), ask_px=str(ask),
                                                vol_24h=rec.get("vol_base_24h", ""), quality="STALE" if self.cache.is_ticker_stale(inst_id) else "OK",
                                                payload_json=json.dumps({"derived": derived}, ensure_ascii=False)))

        # persist (bounded, best-effort)
        try:
            with self.db.session() as s:
                if anomalies_to_persist:
                    s.add_all(anomalies_to_persist)
                if snapshots:
                    s.add_all(snapshots[:500])
                s.commit()
        except Exception as exc:
            log.warning("scan persist failed: %s", exc)
        if self.bus:
            for a in new_anomalies:
                self.bus.publish("market.anomaly.detected", a)
        self.quality.mark_scan(True)
        elapsed = time.time() - t0
        self.cache.scan_meta = {
            "last_scan_at": iso(), "universe": len(self.cache.instruments), "scanned": scanned,
            "up": up, "down": down, "flat": flat, "elapsed_ms": int(elapsed * 1000),
            "anomalies": len(new_anomalies), "rules_version": RULES_VERSION,
        }
        self.last_result = self.cache.scan_meta
        if self.bus:
            self.bus.publish("market.scan.completed", dict(self.cache.scan_meta))
        return self.last_result