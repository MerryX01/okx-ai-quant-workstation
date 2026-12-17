"""Local Paper Trading Engine (tag: LOCAL_PAPER). Never sends orders to OKX.
Each strategy owns an isolated virtual sub-account. All amounts are Decimal strings."""
from __future__ import annotations

import json
import logging
import uuid
from decimal import Decimal, ROUND_DOWN, ROUND_UP
from typing import TYPE_CHECKING

from ..core.audit import write_audit
from ..core.clock import iso, from_ms, now_utc
from ..core.decimals import D, ZERO, fmt
from ..core.errors import NotFound, ValidationFailed
from ..storage.models import PaperAccount, PaperFill, PaperOrder, PaperPosition, SettingKV

if TYPE_CHECKING:
    from ..core.events import EventBus
    from ..market.cache import MarketCache
    from ..market.instruments import InstrumentRegistry
    from ..risk.engine import RiskEngine

log = logging.getLogger(__name__)

FUNDING_INTERVAL_MS = 8 * 3_600_000
CLOSE_NOTES = ("CLOSE", "STOP_LOSS", "TAKE_PROFIT", "MANUAL_CLOSE")


class PaperEngine:
    ENV_TAG = "LOCAL_PAPER"

    def __init__(self, db, bus: "EventBus | None", cache: "MarketCache", registry: "InstrumentRegistry", risk_engine: "RiskEngine", settings):
        self.db = db
        self.bus = bus
        self.cache = cache
        self.registry = registry
        self.risk = risk_engine
        self.settings = settings
        self.ai_hook = None

    # ---- engine pause state -----------------------------------------------
    def _get_state(self) -> dict:
        with self.db.session() as s:
            row = s.get(SettingKV, "paper_state")
            return json.loads(row.value_json) if row else {"paused": False}

    def _set_state(self, state: dict) -> None:
        with self.db.session() as s:
            row = s.get(SettingKV, "paper_state")
            if row:
                row.value_json = json.dumps(state)
                row.updated_at = iso()
            else:
                s.add(SettingKV(key="paper_state", value_json=json.dumps(state), updated_at=iso()))
            s.commit()

    def is_paused(self) -> bool:
        return bool(self._get_state().get("paused", False))

    def start(self, actor: str = "user") -> dict:
        before = self._get_state()
        self._set_state({"paused": False})
        with self.db.session() as s:
            write_audit(s, actor, "paper.engine.start", "paper_engine", before, {"paused": False})
            s.commit()
        return self.engine_status()

    def pause(self, actor: str = "user") -> dict:
        before = self._get_state()
        self._set_state({"paused": True})
        with self.db.session() as s:
            write_audit(s, actor, "paper.engine.pause", "paper_engine", before, {"paused": True})
            s.commit()
        return self.engine_status()

    def engine_status(self) -> dict:
        return {"env": self.ENV_TAG, "env_label": "LOCAL_PAPER（本地模拟撮合）", "paused": self.is_paused(), "okx_demo_connected": False,
                "note": "本地模拟成交与 OKX Demo 完全分开标识；本地模拟不发送任何交易所订单。"}

    # ---- accounts ----------------------------------------------------------
    def ensure_account(self, strategy_id: str, initial_balance: str = "10000") -> PaperAccount:
        with self.db.session() as s:
            acc = s.query(PaperAccount).filter_by(strategy_id=strategy_id).first()
            if acc:
                return acc
            acc = PaperAccount(name=f"{strategy_id} 模拟子账户", strategy_id=strategy_id, initial_balance=str(D(initial_balance)), currency="USDT", created_at=iso())
            s.add(acc)
            s.commit()
            s.refresh(acc)
            return acc

    def create_account(self, name: str, strategy_id: str = "manual", initial_balance: str = "10000", actor: str = "user") -> dict:
        if D(initial_balance) <= 0:
            raise ValidationFailed("初始资金必须大于 0")
        with self.db.session() as s:
            if s.query(PaperAccount).filter_by(strategy_id=strategy_id).first():
                raise ValidationFailed(f"策略 {strategy_id} 已存在虚拟子账户（每个策略独立账本）")
            acc = PaperAccount(name=name or f"{strategy_id} 模拟子账户", strategy_id=strategy_id, initial_balance=str(D(initial_balance)), currency="USDT", created_at=iso())
            s.add(acc)
            s.flush()
            write_audit(s, actor, "paper.account.create", str(acc.id), None, {"name": acc.name, "strategy_id": strategy_id, "initial_balance": acc.initial_balance})
            s.commit()
            return self._account_dict(s, acc)

    def _balance(self, s, acc: PaperAccount) -> Decimal:
        fills = s.query(PaperFill).filter_by(account_id=acc.id).all()
        return D(acc.initial_balance) + sum((D(f.cash_delta or "0") for f in fills), ZERO())

    def _account_dict(self, s, acc: PaperAccount) -> dict:
        bal = self._balance(s, acc)
        pos_rows = s.query(PaperPosition).filter_by(account_id=acc.id).all()
        positions = [self._position_dict(p) for p in pos_rows]
        unreal = ZERO()
        for p in pos_rows:
            px = self._mark_price(p.inst_id)
            qty = D(p.size)
            entry = D(p.entry_price)
            if px is None:
                continue
            unreal += (px - entry) * qty if p.side == "LONG" else (entry - px) * qty
        init = D(acc.initial_balance)
        equity = bal + unreal
        return {"id": acc.id, "name": acc.name, "strategy_id": acc.strategy_id, "initial_balance": fmt(init, 4), "balance": fmt(bal, 4), "equity": fmt(equity, 4),
                "unrealized_pnl": fmt(unreal, 4), "return_pct": fmt((equity - init) / init * Decimal(100) if init > 0 else ZERO(), 4), "currency": acc.currency, "created_at": acc.created_at, "positions": positions}

    # ---- helpers -----------------------------------------------------------
    def _mark_price(self, inst_id: str) -> Decimal | None:
        t = self.cache.get_ticker(inst_id)
        if not t or not t.get("last"):
            return None
        try:
            v = D(t["last"])
            return v if v > 0 else None
        except Exception:
            return None

    @staticmethod
    def _position_dict(p: PaperPosition) -> dict:
        meta = json.loads(p.meta_json or "{}")
        return {"id": p.id, "account_id": p.account_id, "inst_id": p.inst_id, "inst_type": p.inst_type, "side": p.side, "size": p.size, "entry_price": p.entry_price,
                "leverage": p.leverage, "margin": p.margin, "stop_loss": p.stop_loss, "take_profit": p.take_profit, "opened_at": p.opened_at, "updated_at": p.updated_at,
                "contracts": meta.get("contracts"), "env": "LOCAL_PAPER"}

    def _price_with_slippage(self, ref: Decimal, side: str, tick: Decimal) -> Decimal:
        slip = D(str(self.risk.get_rules()["rules"]["paper_slippage_bps"])) / Decimal(10000)
        raw = ref * (Decimal(1) + slip) if side == "BUY" else ref * (Decimal(1) - slip)
        if tick > 0:
            raw = (raw / tick).to_integral_value(rounding=ROUND_UP) * tick if side == "BUY" else (raw / tick).to_integral_value(rounding=ROUND_DOWN) * tick
        return raw

    def _publish(self, event_type: str, payload: dict) -> None:
        if self.bus:
            self.bus.publish(event_type, payload)

    # ---- signal execution --------------------------------------------------
    def on_strategy_signal(self, signal, config: dict | None = None) -> dict:
        return self.execute_signal(signal.to_dict() if hasattr(signal, "to_dict") else signal, config or {})

    def execute_signal(self, sig: dict, config: dict) -> dict:
        rules = self.risk.get_rules()["rules"]
        account = self.ensure_account(sig["strategy_id"])
        with self.db.session() as s:
            balance = self._balance(s, account)
            open_positions = s.query(PaperPosition).all()
            same_inst = any(p.inst_id == sig["inst_id"] for p in open_positions)
            risk_res = self.risk.evaluate_entry(sig, balance, len(open_positions), same_inst, self.is_paused())
            now = iso()
            order = PaperOrder(account_id=account.id, client_order_id=f"paper-{uuid.uuid4().hex[:20]}", strategy_id=sig["strategy_id"], signal_id=sig.get("signal_id", ""),
                               inst_id=sig["inst_id"], inst_type=sig.get("inst_type", "SPOT"), side="BUY" if sig.get("direction") == "LONG" else "SELL",
                               ord_type="market", price="", size="", notional="", status="NEW", reduce_only=False, reason="", created_at=now, updated_at=now)
            s.add(order)
            s.flush()
            if not risk_res["approved"]:
                order.status = "REJECTED"
                order.reason = "；".join(f"[{v['rule_id']}] {v['message']}" for v in risk_res["violations"])
                order.updated_at = iso()
                order.price = "" if not self.cache.get_ticker(sig["inst_id"]) else self.cache.get_ticker(sig["inst_id"]).get("last", "")
                s.commit()
                self.risk.log_event("WARN", "PAPER_ORDER_REJECTED", f"模拟开仓被风控拒绝: {sig['inst_id']} {sig.get('direction')} — {order.reason[:200]}", {"order_id": order.id, "violations": risk_res["violations"]})
                self._publish("paper.order.updated", {"order_id": order.id, "status": "REJECTED", "inst_id": order.inst_id, "reason": order.reason[:160]})
                result = self._order_dict(order)
                result["risk"] = risk_res
                result["env"] = self.ENV_TAG
                return result

            sizing = risk_res["sizing"]
            inst = self.registry.get(sig["inst_id"])
            tick = D(inst.get("tick_sz") or "0.00000001")
            mark = self._mark_price(sig["inst_id"])
            side = "BUY" if sig["direction"] == "LONG" else "SELL"
            fill_px = self._price_with_slippage(mark, side, tick)
            qty = D(sizing["qty"])
            contracts = D(sizing["contracts"]) if sizing.get("contracts") else None
            notional = qty * fill_px
            fee_rate = D(str(rules["paper_fee_rate"]))
            fee = notional * fee_rate
            pos_side = "LONG" if sig["direction"] == "LONG" else "SHORT"
            meta = {"contracts": sizing.get("contracts"), "fee_entry": fmt(fee, 8), "funding_paid": "0", "signal_direction": sig["direction"], "entry_ref": sizing["entry_ref"], "strategy_id": sig["strategy_id"]}
            if inst["inst_type"] == "SPOT":
                cash_delta = -(notional + fee)
                margin = notional
                leverage = "1"
            else:
                cash_delta = -fee
                margin = D(sizing["margin"])
                leverage = sizing["leverage"]
            order.price = fmt(fill_px, 10)
            order.size = sizing["qty"]
            order.notional = fmt(notional, 6)
            order.status = "FILLED"
            order.updated_at = iso()
            s.add(PaperFill(order_id=order.id, account_id=account.id, fill_price=fmt(fill_px, 10), fill_size=sizing["qty"], fee=fmt(fee, 8), fee_ccy="USDT",
                            liquidity="taker", realized_pnl="", cash_delta=fmt(cash_delta, 8), note="OPEN", ts=iso()))
            pos = PaperPosition(account_id=account.id, inst_id=sig["inst_id"], inst_type=inst["inst_type"], side=pos_side, size=sizing["qty"], entry_price=fmt(fill_px, 10),
                                leverage=leverage, margin=fmt(margin, 6), stop_loss=sizing.get("stop") or "", take_profit=sizing.get("take_profit") or "",
                                opened_at=iso(), updated_at=iso(), meta_json=json.dumps(meta, ensure_ascii=False))
            s.add(pos)
            s.flush()
            write_audit(s, "paper_engine", "paper.order.fill", str(order.id), None, {"inst_id": order.inst_id, "side": order.side, "size": order.size, "price": order.price, "env": self.ENV_TAG, "signal_id": order.signal_id})
            s.commit()
            self._publish("paper.order.updated", {"order_id": order.id, "status": "FILLED", "inst_id": order.inst_id, "env": self.ENV_TAG})
            self._publish("paper.position.updated", {"position_id": pos.id, "inst_id": pos.inst_id, "side": pos.side, "env": self.ENV_TAG})
            result = self._order_dict(order)
            result["risk"] = risk_res
            result["env"] = self.ENV_TAG
            return result

    @staticmethod
    def _order_dict(o: PaperOrder) -> dict:
        return {"id": o.id, "account_id": o.account_id, "client_order_id": o.client_order_id, "strategy_id": o.strategy_id, "signal_id": o.signal_id, "inst_id": o.inst_id,
                "inst_type": o.inst_type, "side": o.side, "ord_type": o.ord_type, "price": o.price, "size": o.size, "notional": o.notional, "status": o.status,
                "reduce_only": bool(o.reduce_only), "reason": o.reason, "created_at": o.created_at, "updated_at": o.updated_at, "env": "LOCAL_PAPER"}

    # ---- position lifecycle ------------------------------------------------
    def close_position(self, position_id: int, price: Decimal | None = None, reason: str = "MANUAL_CLOSE", actor: str = "paper_engine") -> dict:
        with self.db.session() as s:
            pos = s.get(PaperPosition, position_id)
            if not pos:
                raise NotFound(f"模拟持仓不存在: {position_id}")
            inst = self.registry.get(pos.inst_id)
            tick = D(inst.get("tick_sz") or "0.00000001")
            mark = price if price is not None else self._mark_price(pos.inst_id)
            if mark is None:
                raise ValidationFailed("无法获取该品种最新价，暂不能平仓")
            side = "SELL" if pos.side == "LONG" else "BUY"
            fill_px = self._price_with_slippage(mark, side, tick)
            qty = D(pos.size)
            entry = D(pos.entry_price)
            notional_exit = qty * fill_px
            rules = self.risk.get_rules()["rules"]
            fee_exit = notional_exit * D(str(rules["paper_fee_rate"]))
            meta = json.loads(pos.meta_json or "{}")
            fee_entry = D(meta.get("fee_entry") or "0")
            funding_paid = D(meta.get("funding_paid") or "0")
            gross = (fill_px - entry) * qty if pos.side == "LONG" else (entry - fill_px) * qty
            pnl = gross - fee_entry - fee_exit - funding_paid
            if pos.inst_type == "SPOT":
                cash_delta = notional_exit - fee_exit
            else:
                cash_delta = gross - fee_exit - funding_paid
            now = iso()
            order = PaperOrder(account_id=pos.account_id, client_order_id=f"paper-{uuid.uuid4().hex[:20]}", strategy_id=meta.get("strategy_id") or "", signal_id="",
                               inst_id=pos.inst_id, inst_type=pos.inst_type, side=side, ord_type="market", price=fmt(fill_px, 10), size=pos.size,
                               notional=fmt(notional_exit, 6), status="FILLED", reduce_only=True, reason=reason, created_at=now, updated_at=now)
            s.add(order)
            s.flush()
            s.add(PaperFill(order_id=order.id, account_id=pos.account_id, fill_price=fmt(fill_px, 10), fill_size=pos.size, fee=fmt(fee_exit, 8), fee_ccy="USDT",
                            liquidity="taker", realized_pnl=fmt(pnl, 8), cash_delta=fmt(cash_delta, 8), note=reason if reason in ("STOP_LOSS", "TAKE_PROFIT") else "CLOSE", ts=now))
            pos_info = {"position_id": pos.id, "inst_id": pos.inst_id, "side": pos.side, "size": pos.size, "entry_price": pos.entry_price, "exit_price": fmt(fill_px, 10),
                        "pnl": fmt(pnl, 8), "fee": fmt(fee_entry + fee_exit, 8), "funding": fmt(funding_paid, 8), "reason": reason, "closed_at": now, "account_id": pos.account_id}
            s.delete(pos)
            write_audit(s, actor, "paper.position.close", f"{pos.inst_id}#{pos.id}", {"size": pos.size, "entry_price": pos.entry_price}, pos_info)
            s.commit()
            self._publish("paper.order.updated", {"order_id": order.id, "status": "FILLED", "inst_id": order.inst_id, "reason": "CLOSE", "env": self.ENV_TAG})
            self._publish("paper.position.updated", {"position_id": pos_info["position_id"], "inst_id": pos_info["inst_id"], "side": "CLOSED", "reason": reason, "env": self.ENV_TAG})
            self.risk.record_trade_closed(pnl)
            return pos_info

    def tick(self) -> list[dict]:
        """Called periodically: monitor preset stop-loss / take-profit, accrue swap funding."""
        closed = []
        if not self.registry:
            return closed
        with self.db.session() as s:
            positions = s.query(PaperPosition).all()
            rules = self.risk.get_rules()["rules"]
            max_age = float(rules["max_ticker_age_sec"])
            funding_rate = D(str(rules["funding_rate_8h"]))
        for p in positions:
            age = self.cache.ticker_age(p.inst_id)
            if age is None or age > max_age:
                continue  # never act on stale quotes
            price = self._mark_price(p.inst_id)
            if price is None:
                continue
            sl = D(p.stop_loss) if p.stop_loss else None
            tp = D(p.take_profit) if p.take_profit else None
            if p.side == "LONG":
                if sl is not None and price <= sl:
                    closed.append(self.close_position(p.id, price=price, reason="STOP_LOSS"))
                    continue
                if tp is not None and price >= tp:
                    closed.append(self.close_position(p.id, price=price, reason="TAKE_PROFIT"))
                    continue
            else:
                if sl is not None and price >= sl:
                    closed.append(self.close_position(p.id, price=price, reason="STOP_LOSS"))
                    continue
                if tp is not None and price <= tp:
                    closed.append(self.close_position(p.id, price=price, reason="TAKE_PROFIT"))
                    continue
            if p.inst_type == "SWAP" and funding_rate > 0:
                self._apply_funding(p, price, funding_rate)
        return closed

    def _apply_funding(self, p: PaperPosition, price: Decimal, funding_rate: Decimal) -> None:
        with self.db.session() as s:
            pos = s.get(PaperPosition, p.id)
            if not pos:
                return
            meta = json.loads(pos.meta_json or "{}")
            last_ms = int(meta.get("last_funding_ms") or int(from_ms(pos.opened_at).timestamp() * 1000))
            now_ms = int(now_utc().timestamp() * 1000)
            first = (last_ms // FUNDING_INTERVAL_MS + 1) * FUNDING_INTERVAL_MS
            if first > now_ms:
                return
            n = (now_ms - first) // FUNDING_INTERVAL_MS + 1
            amt = price * D(pos.size) * funding_rate * Decimal(n)
            paid = D(meta.get("funding_paid") or "0")
            # positive funding: longs pay, shorts receive (negative paid = received)
            meta["funding_paid"] = fmt(paid + amt if pos.side == "LONG" else paid - amt, 8)
            meta["last_funding_ms"] = first + (n - 1) * FUNDING_INTERVAL_MS
            pos.meta_json = json.dumps(meta, ensure_ascii=False)
            pos.updated_at = iso()
            s.commit()

    # ---- queries -----------------------------------------------------------
    def accounts(self) -> list[dict]:
        with self.db.session() as s:
            accs = s.query(PaperAccount).order_by(PaperAccount.id).all()
            return [self._account_dict(s, a) for a in accs]

    def positions(self) -> list[dict]:
        with self.db.session() as s:
            rows = s.query(PaperPosition).order_by(PaperPosition.id.desc()).all()
            out = []
            for p in rows:
                d = self._position_dict(p)
                px = self._mark_price(p.inst_id)
                if px is not None:
                    qty, entry = D(p.size), D(p.entry_price)
                    unreal = (px - entry) * qty if p.side == "LONG" else (entry - px) * qty
                    d["mark_price"] = fmt(px, 10)
                    d["unrealized_pnl"] = fmt(unreal, 6)
                    d["unrealized_pct"] = fmt(unreal / D(p.margin) * Decimal(100) if D(p.margin) > 0 else ZERO(), 4)
                out.append(d)
            return out

    def orders(self, limit: int = 100, account_id: int | None = None, status: str | None = None) -> list[dict]:
        with self.db.session() as s:
            q = s.query(PaperOrder)
            if account_id:
                q = q.filter_by(account_id=account_id)
            if status:
                q = q.filter_by(status=status)
            return [self._order_dict(o) for o in q.order_by(PaperOrder.id.desc()).limit(min(limit, 300)).all()]

    def fills(self, limit: int = 100, account_id: int | None = None) -> list[dict]:
        with self.db.session() as s:
            q = s.query(PaperFill)
            if account_id:
                q = q.filter_by(account_id=account_id)
            rows = q.order_by(PaperFill.id.desc()).limit(min(limit, 300)).all()
            return [{"id": f.id, "order_id": f.order_id, "account_id": f.account_id, "fill_price": f.fill_price, "fill_size": f.fill_size, "fee": f.fee, "fee_ccy": f.fee_ccy,
                     "liquidity": f.liquidity, "realized_pnl": f.realized_pnl, "cash_delta": f.cash_delta, "note": f.note, "ts": f.ts, "env": "LOCAL_PAPER"} for f in rows]

    def performance(self) -> dict:
        accs = self.accounts()
        total_initial = sum((D(a["initial_balance"]) for a in accs), ZERO())
        total_equity = sum((D(a["equity"]) for a in accs), ZERO())
        total_unreal = sum((D(a["unrealized_pnl"]) for a in accs), ZERO())
        total_balance = sum((D(a["balance"]) for a in accs), ZERO())
        total_fees = ZERO()
        total_realized = ZERO()
        fills_count = 0
        with self.db.session() as s:
            for f in s.query(PaperFill).all():
                total_fees += D(f.fee or "0")
                if f.fill_size and D(f.fill_size) > 0:
                    fills_count += 1
                if f.note in CLOSE_NOTES and f.realized_pnl not in ("", None):
                    total_realized += D(f.realized_pnl)
            strat_map = {}
            for a in accs:
                acc_fills = s.query(PaperFill).filter_by(account_id=a["id"]).all()
                acc_real = sum((D(f.realized_pnl) for f in acc_fills if f.note in CLOSE_NOTES and f.realized_pnl not in ("", None)), ZERO())
                acc_fee = sum((D(f.fee or "0") for f in acc_fills), ZERO())
                acc_closed = sum(1 for f in acc_fills if f.note in CLOSE_NOTES)
                strat_map[a["strategy_id"]] = {**{k: a[k] for k in ("id", "name", "strategy_id", "initial_balance", "balance", "equity", "unrealized_pnl", "return_pct")},
                                                "realized_pnl": fmt(acc_real, 6), "fees": fmt(acc_fee, 6), "closed_trades": acc_closed, "fills": len(acc_fills), "positions": a["positions"]}
        open_pos = sum(len(a["positions"]) for a in accs)
        return {"env": self.ENV_TAG, "summary": {"total_initial": fmt(total_initial, 4), "total_equity": fmt(total_equity, 4), "total_balance": fmt(total_balance, 4),
                                                   "total_unrealized": fmt(total_unreal, 4), "total_realized": fmt(total_realized, 6), "total_fees": fmt(total_fees, 6),
                                                   "total_return_pct": fmt((total_equity - total_initial) / total_initial * Decimal(100) if total_initial > 0 else ZERO(), 4),
                                                   "open_positions": open_pos, "accounts": len(accs), "fills": fills_count},
                "accounts": accs, "strategies": strat_map, "engine": self.engine_status()}