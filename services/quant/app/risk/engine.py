"""Independent Risk Engine — highest priority module. Strategies, AI and UI cannot bypass it."""
from __future__ import annotations

import json
import logging
from decimal import Decimal
from typing import TYPE_CHECKING

from ..core.audit import write_audit
from ..core.clock import iso, now_utc, parse_iso
from ..core.decimals import D, ZERO, round_down_to_step, fmt
from ..core.errors import Conflict, NotFound, ValidationFailed
from ..storage.models import RiskEvent, SettingKV

if TYPE_CHECKING:
    from ..core.events import EventBus
    from ..market.cache import MarketCache
    from ..market.instruments import InstrumentRegistry

log = logging.getLogger(__name__)

RULES_VERSION = "risk-rules-v1"

DEFAULT_RULES: dict = {
    "risk_per_trade_pct": 0.5,          # 单笔计划风险 = 模拟净值 × 0.5%（按止损距离计算数量）
    "daily_loss_limit_pct": 1.5,        # 单日亏损熔断
    "max_consecutive_losses": 3,        # 连续亏损暂停
    "max_drawdown_alert_pct": 8.0,      # 账户最大回撤警戒
    "max_concurrent_positions": 1,      # 组合同时持仓数
    "max_ticker_age_sec": 30.0,         # 行情新鲜度
    "max_spread_bps": 50.0,             # 价差限制
    "min_turnover_24h": 100000.0,       # 流动性下限 (USDT)
    "max_position_pct": 25.0,           # 单仓名义价值占净值上限 %
    "default_leverage": 1.0,            # 永续模拟杠杆
    "max_leverage": 2.0,                # 杠杆上限（禁止自动调高）
    "paper_fee_rate": 0.0005,           # 模拟 Taker 手续费率
    "paper_slippage_bps": 5.0,          # 模拟滑点
    "allow_short_swap": True,           # 永续模拟允许做空
    "funding_rate_8h": 0.0001,          # 模拟资金费率（每 8 小时）
}

_INT_KEYS = {"max_consecutive_losses", "max_concurrent_positions"}
_BOOL_KEYS = {"allow_short_swap"}


class RiskEngine:
    def __init__(self, db, bus: "EventBus | None", cache: "MarketCache", registry: "InstrumentRegistry"):
        self.db = db
        self.bus = bus
        self.cache = cache
        self.registry = registry
        self.paper_engine = None
        self._ensure_defaults()

    # ---- KV helpers --------------------------------------------------------
    def _get(self, key: str) -> dict:
        with self.db.session() as s:
            row = s.get(SettingKV, key)
            return json.loads(row.value_json) if row else {}

    def _set(self, key: str, value: dict) -> None:
        with self.db.session() as s:
            row = s.get(SettingKV, key)
            if row:
                row.value_json = json.dumps(value, ensure_ascii=False)
                row.updated_at = iso()
            else:
                s.add(SettingKV(key=key, value_json=json.dumps(value, ensure_ascii=False), updated_at=iso()))
            s.commit()

    def _ensure_defaults(self) -> None:
        if not self._get("risk_rules"):
            self._set("risk_rules", dict(DEFAULT_RULES))
        if not self._get("risk_state"):
            today = now_utc().strftime("%Y-%m-%d")
            self._set("risk_state", {"halted": False, "halt_reason": "", "halted_at": "", "halted_by": "", "day": today, "day_start_equity": "0", "peak_equity": "0", "consecutive_losses": 0, "updated_at": iso()})

    # ---- rules -------------------------------------------------------------
    def get_rules(self) -> dict:
        rules = dict(DEFAULT_RULES)
        rules.update(self._get("risk_rules"))
        return {"rules_version": RULES_VERSION, "rules": rules, "scope": "PAPER_ONLY", "live_rules_editable": False}

    def update_rules(self, partial: dict, actor: str = "user") -> dict:
        current = self.get_rules()["rules"]
        before = dict(current)
        for k, v in (partial or {}).items():
            if k not in DEFAULT_RULES:
                raise ValidationFailed(f"未知风控参数: {k}", {"allowed": sorted(DEFAULT_RULES.keys())})
            if k in _BOOL_KEYS:
                if not isinstance(v, bool):
                    raise ValidationFailed(f"{k} 必须为布尔值")
                current[k] = v
                continue
            if isinstance(v, bool) or not isinstance(v, (int, float)):
                raise ValidationFailed(f"{k} 必须为数值")
            if k in _INT_KEYS:
                if int(v) != v or v < 1:
                    raise ValidationFailed(f"{k} 必须为正整数")
                current[k] = int(v)
                continue
            fv = float(v)
            if fv < 0:
                raise ValidationFailed(f"{k} 不能为负")
            if k in ("risk_per_trade_pct", "max_position_pct") and not (0 < fv <= 100):
                raise ValidationFailed(f"{k} 必须在 (0, 100] 区间")
            if k in ("daily_loss_limit_pct", "max_drawdown_alert_pct") and not (0 < fv <= 100):
                raise ValidationFailed(f"{k} 必须在 (0, 100] 区间")
            if k == "max_leverage" and not (1 <= fv <= 5):
                raise ValidationFailed("max_leverage 必须在 [1, 5] 区间")
            if k == "default_leverage" and not (1 <= fv <= 5):
                raise ValidationFailed("default_leverage 必须在 [1, 5] 区间")
            current[k] = fv
        if current.get("default_leverage", 1) > current.get("max_leverage", 2):
            raise ValidationFailed("default_leverage 不能大于 max_leverage")
        self._set("risk_rules", current)
        with self.db.session() as s:
            write_audit(s, actor, "risk.rules.update", "risk_rules", before, current)
            s.commit()
        if self.bus:
            self.bus.publish("risk.state.changed", {"reason": "rules_updated", "scope": "PAPER_ONLY"})
        return self.get_rules()

    # ---- state & status ----------------------------------------------------
    def _paper_summary(self) -> dict:
        if self.paper_engine is None:
            return {"total_equity": "0", "open_positions": 0}
        return self.paper_engine.performance().get("summary", {"total_equity": "0", "open_positions": 0})

    def _roll_state(self, state: dict, equity: Decimal) -> dict:
        today = now_utc().strftime("%Y-%m-%d")
        changed = False
        if state.get("day") != today:
            state["day"] = today
            state["day_start_equity"] = str(equity)
            changed = True
        if Decimal(state.get("peak_equity") or "0") < equity:
            state["peak_equity"] = str(equity)
            changed = True
        if state.get("day_start_equity") in ("", None):
            state["day_start_equity"] = str(equity)
            changed = True
        if changed:
            state["updated_at"] = iso()
            self._set("risk_state", state)
        return state

    def status(self, evaluate: bool = False) -> dict:
        rules = self.get_rules()["rules"]
        summary = self._paper_summary()
        equity = D(summary.get("total_equity") or "0")
        state = self._get("risk_state")
        state.setdefault("consecutive_losses", 0)
        state = self._roll_state(state, equity)
        day_start = D(state.get("day_start_equity") or "0") or equity
        peak = D(state.get("peak_equity") or "0") or equity
        day_pnl_pct = ((equity - day_start) / day_start * Decimal(100)) if day_start > 0 else ZERO()
        drawdown_pct = ((peak - equity) / peak * Decimal(100)) if peak > 0 else ZERO()
        result = {
            "status": "RISK_HALTED" if state.get("halted") else "NORMAL",
            "halted": bool(state.get("halted")),
            "halt_reason": state.get("halt_reason", ""),
            "halted_at": state.get("halted_at", ""),
            "halted_by": state.get("halted_by", ""),
            "rules_version": RULES_VERSION,
            "scope": "PAPER_ONLY",
            "equity": str(equity.quantize(Decimal("0.01"))),
            "day": state.get("day"),
            "day_start_equity": str(day_start),
            "day_pnl_pct": str(day_pnl_pct.quantize(Decimal("0.0001"))),
            "daily_loss_limit_pct": rules["daily_loss_limit_pct"],
            "max_drawdown_pct": str(drawdown_pct.quantize(Decimal("0.0001"))),
            "max_drawdown_alert_pct": rules["max_drawdown_alert_pct"],
            "consecutive_losses": int(state.get("consecutive_losses", 0)),
            "max_consecutive_losses": rules["max_consecutive_losses"],
            "risk_per_trade_pct": rules["risk_per_trade_pct"],
            "max_position_pct": rules["max_position_pct"],
            "open_positions": int(summary.get("open_positions", 0)),
            "max_concurrent_positions": rules["max_concurrent_positions"],
            "evaluated_at": iso(),
        }
        if evaluate:
            self._check_circuit(result)
            return self.status(evaluate=False)
        return result

    def _check_circuit(self, st: dict) -> None:
        rules = self.get_rules()["rules"]
        if st["halted"]:
            return
        reason = None
        detail = {}
        if D(st["day_pnl_pct"]) <= -D(str(rules["daily_loss_limit_pct"])):
            reason = "DAILY_LOSS_LIMIT"
            detail = {"day_pnl_pct": st["day_pnl_pct"], "limit": rules["daily_loss_limit_pct"]}
        elif int(st["consecutive_losses"]) >= int(rules["max_consecutive_losses"]):
            reason = "CONSECUTIVE_LOSSES"
            detail = {"consecutive_losses": st["consecutive_losses"], "limit": rules["max_consecutive_losses"]}
        elif D(st["max_drawdown_pct"]) >= D(str(rules["max_drawdown_alert_pct"])):
            reason = "MAX_DRAWDOWN_ALERT"
            detail = {"max_drawdown_pct": st["max_drawdown_pct"], "limit": rules["max_drawdown_alert_pct"]}
        if reason:
            self._activate_halt(reason, "circuit_breaker", detail)

    def _activate_halt(self, reason: str, actor: str, detail: dict | None = None) -> None:
        state = self._get("risk_state")
        if state.get("halted"):
            return
        state.update({"halted": True, "halt_reason": reason, "halted_at": iso(), "halted_by": actor, "updated_at": iso()})
        self._set("risk_state", state)
        msg = {"DAILY_LOSS_LIMIT": "触发单日亏损熔断", "CONSECUTIVE_LOSSES": "触发连续亏损暂停", "MAX_DRAWDOWN_ALERT": "触发最大回撤警戒", "USER_HALT": "用户手动停止新的模拟开仓"}.get(reason, reason)
        with self.db.session() as s:
            s.add(RiskEvent(level="CRITICAL", rule_id=reason, message=msg, payload_json=json.dumps(detail or {}, ensure_ascii=False), created_at=iso()))
            write_audit(s, actor, "risk.halt", "paper_engine", {"halted": False}, {"halted": True, "reason": reason, "detail": detail})
            s.commit()
        if self.bus:
            self.bus.publish("risk.alert.created", {"rule_id": reason, "level": "CRITICAL", "message": msg, "details": detail or {}})
            self.bus.publish("risk.state.changed", {"status": "RISK_HALTED", "reason": reason})

    def halt(self, reason: str = "USER_HALT", actor: str = "user") -> dict:
        self._activate_halt(reason, actor, {"manual": True})
        return self.status()

    def resume(self, actor: str = "user") -> dict:
        rules = self.get_rules()["rules"]
        st = self.status(evaluate=False)
        blockers = []
        if D(st["day_pnl_pct"]) <= -D(str(rules["daily_loss_limit_pct"])):
            blockers.append(f"当日亏损 {st['day_pnl_pct']}% 仍触及熔断线 -{rules['daily_loss_limit_pct']}%")
        if int(st["consecutive_losses"]) >= int(rules["max_consecutive_losses"]):
            blockers.append(f"连续亏损 {st['consecutive_losses']} 次仍达到上限 {rules['max_consecutive_losses']}")
        if D(st["max_drawdown_pct"]) >= D(str(rules["max_drawdown_alert_pct"])):
            blockers.append(f"回撤 {st['max_drawdown_pct']}% 仍高于警戒线 {rules['max_drawdown_alert_pct']}%")
        if blockers:
            with self.db.session() as s:
                s.add(RiskEvent(level="WARN", rule_id="RESUME_BLOCKED", message="恢复条件未满足：" + "；".join(blockers), payload_json="{}", created_at=iso()))
                s.commit()
            raise Conflict("恢复条件未满足：" + "；".join(blockers), {"blockers": blockers}, code="RISK_CONDITIONS_UNMET")
        state = self._get("risk_state")
        before = dict(state)
        state.update({"halted": False, "halt_reason": "", "halted_at": "", "halted_by": "", "consecutive_losses": 0 if before.get("halt_reason") == "CONSECUTIVE_LOSSES" else state.get("consecutive_losses", 0), "updated_at": iso()})
        self._set("risk_state", state)
        with self.db.session() as s:
            s.add(RiskEvent(level="INFO", rule_id="RESUME", message="人工恢复模拟开仓（已检查熔断条件）", payload_json="{}", created_at=iso()))
            write_audit(s, actor, "risk.resume", "paper_engine", before, state)
            s.commit()
        if self.bus:
            self.bus.publish("risk.state.changed", {"status": "NORMAL", "reason": "manual_resume"})
        return self.status()

    def record_trade_closed(self, pnl: Decimal) -> None:
        state = self._get("risk_state")
        if pnl > 0:
            state["consecutive_losses"] = 0
        else:
            state["consecutive_losses"] = int(state.get("consecutive_losses", 0)) + 1
        state["updated_at"] = iso()
        self._set("risk_state", state)
        self.status(evaluate=True)

    # ---- pre-trade evaluation ---------------------------------------------
    def evaluate_entry(self, signal: dict, account_balance: Decimal, open_positions: int, same_inst_position: bool, paper_paused: bool) -> dict:
        rules = self.get_rules()["rules"]
        violations: list[dict] = []

        def v(rule_id: str, message: str):
            violations.append({"rule_id": rule_id, "message": message})

        inst_id = signal.get("inst_id", "")
        inst = self.cache.instruments.get(inst_id)
        now = now_utc()
        st = self.status(evaluate=False)
        if st["halted"]:
            v("RISK_HALTED", f"风控处于 RISK_HALTED（{st['halt_reason']}），禁止新的开仓")
        if paper_paused:
            v("PAPER_ENGINE_PAUSED", "模拟执行引擎已暂停，不接受新的模拟开仓")
        if not inst or not self.registry.is_tradable(inst_id):
            v("INSTRUMENT_NOT_TRADABLE", f"品种 {inst_id} 不在首期范围或当前不可交易")
        if signal.get("inst_type") == "SPOT" and signal.get("direction") == "SHORT":
            v("SPOT_SHORT_FORBIDDEN", "现货模拟不支持做空")
        if signal.get("inst_type") == "SWAP" and signal.get("direction") == "SHORT" and not rules["allow_short_swap"]:
            v("SHORT_SWAP_DISABLED", "风控关闭了永续做空")
        # signal validity
        try:
            if parse_iso(signal["valid_until"]) < now:
                v("SIGNAL_EXPIRED", f"策略信号已于 {signal['valid_until']} 过期")
        except Exception:
            v("SIGNAL_INVALID", "策略信号缺少有效的有效期字段")
        if signal.get("signal_type") != "ENTRY_CANDIDATE" or signal.get("direction") not in ("LONG", "SHORT"):
            v("SIGNAL_INVALID", "仅接受 ENTRY_CANDIDATE 类型的新开仓信号")
        # market data freshness & quality
        age = self.cache.ticker_age(inst_id)
        if age is None or age > rules["max_ticker_age_sec"]:
            v("MARKET_DATA_STALE", f"行情数据过期或缺失（最新数据年龄 {None if age is None else round(age, 1)}s，上限 {rules['max_ticker_age_sec']}s），禁止新开仓")
        ticker = self.cache.get_ticker(inst_id)
        last = None
        if ticker:
            try:
                last = D(ticker["last"])
            except Exception:
                last = None
            derived = ticker.get("derived") or {}
            try:
                if D(ticker.get("spread_bps") or "0") > D(str(rules["max_spread_bps"])):
                    v("SPREAD_TOO_WIDE", f"买卖价差 {ticker.get('spread_bps')} bps 超过上限 {rules['max_spread_bps']} bps")
                if D(derived.get("turnover_24h") or ticker.get("turnover_24h") or "0") < D(str(rules["min_turnover_24h"])):
                    v("LOW_LIQUIDITY", f"24H 成交额低于下限 {rules['min_turnover_24h']} USDT")
            except Exception:
                pass
        if last is None or last <= 0:
            v("MARKET_DATA_STALE", "最新价缺失或非正数")
        # positions
        if open_positions >= int(rules["max_concurrent_positions"]):
            v("MAX_CONCURRENT_POSITIONS", f"组合持仓数 {open_positions} 已达上限 {rules['max_concurrent_positions']}（同方向重复开仓被禁止）")
        if same_inst_position:
            v("DUPLICATE_POSITION", f"{inst_id} 已有未平模拟持仓，禁止重复开仓/加仓")
        # sizing / precision
        sizing = None
        if inst and last and last > 0 and account_balance > 0:
            try:
                sizing, size_err = self.compute_sizing(signal, inst, last, account_balance, rules)
                if size_err:
                    v(size_err[0], size_err[1])
            except Exception as exc:
                v("SIZING_ERROR", f"下单数量计算失败: {exc}")
        approved = len(violations) == 0 and sizing is not None
        return {"approved": approved, "violations": violations, "sizing": sizing, "rules_version": RULES_VERSION, "evaluated_at": iso()}

    def compute_sizing(self, signal: dict, inst: dict, price: Decimal, balance: Decimal, rules: dict):
        direction = signal["direction"]
        stop_s = signal.get("stop_reference")
        if not stop_s:
            return None, ("STOP_REQUIRED", "风控要求每笔开仓必须附带止损参考价（stop_reference），否则无法计算计划风险")
        stop = D(stop_s)
        entry_ref = price
        if direction == "LONG" and stop >= entry_ref:
            return None, ("INVALID_STOP", f"多头止损 {stop} 必须低于当前价 {entry_ref}")
        if direction == "SHORT" and stop <= entry_ref:
            return None, ("INVALID_STOP", f"空头止损 {stop} 必须高于当前价 {entry_ref}")
        risk_amount = balance * D(str(rules["risk_per_trade_pct"])) / Decimal(100)
        stop_distance = abs(entry_ref - stop)
        if stop_distance <= 0:
            return None, ("INVALID_STOP", "止损距离为 0")
        lot = D(inst.get("lot_sz") or "0.00000001")
        min_sz = D(inst.get("min_sz") or lot)
        tick = D(inst.get("tick_sz") or "0.00000001")
        notional_cap = balance * D(str(rules["max_position_pct"])) / Decimal(100)
        fee_rate = D(str(rules["paper_fee_rate"]))
        if inst["inst_type"] == "SPOT":
            qty_by_risk = risk_amount / stop_distance
            qty_by_cap = notional_cap / entry_ref
            qty = round_down_to_step(min(qty_by_risk, qty_by_cap), lot)
            if qty < min_sz or qty <= 0:
                return None, ("ORDER_TOO_SMALL", f"按风险预算计算的现货数量 {qty} 低于最小下单量 {min_sz}")
            cost = qty * entry_ref
            if cost * (Decimal(1) + fee_rate) > balance:
                return None, ("INSUFFICIENT_BALANCE", "模拟账户余额不足以支付数量与手续费")
            return {"inst_type": "SPOT", "qty": fmt(qty, 10), "contracts": None, "entry_ref": fmt(entry_ref, 10), "stop": fmt(stop, 10),
                    "take_profit": signal.get("take_profit_reference"), "notional": fmt(cost, 6), "risk_amount": fmt(risk_amount, 6),
                    "planned_loss": fmt(qty * stop_distance, 6), "risk_per_trade_pct": rules["risk_per_trade_pct"], "leverage": "1", "margin": fmt(cost, 6), "tick_sz": str(tick), "lot_sz": str(lot)}, None
        # SWAP
        ct_val = D(inst.get("ct_val") or "1")
        ct_mult = D(inst.get("ct_mult") or "1")
        unit = ct_val * ct_mult
        lev = D(str(rules["default_leverage"]))
        if lev > D(str(rules["max_leverage"])):
            return None, ("LEVERAGE_LIMIT", "默认杠杆超过风控上限")
        contracts_by_risk = risk_amount / (stop_distance * unit)
        contracts_by_cap = notional_cap / (entry_ref * unit)
        contracts = round_down_to_step(min(contracts_by_risk, contracts_by_cap), lot)
        if contracts < min_sz or contracts <= 0:
            return None, ("ORDER_TOO_SMALL", f"按风险预算计算的合约张数 {contracts} 低于最小下单张数 {min_sz}")
        qty = contracts * unit
        notional = qty * entry_ref
        margin = notional / lev
        if margin + notional * fee_rate > balance:
            return None, ("INSUFFICIENT_BALANCE", "模拟账户余额不足以支付保证金与手续费")
        return {"inst_type": "SWAP", "qty": fmt(qty, 10), "contracts": fmt(contracts, 10), "entry_ref": fmt(entry_ref, 10), "stop": fmt(stop, 10),
                "take_profit": signal.get("take_profit_reference"), "notional": fmt(notional, 6), "risk_amount": fmt(risk_amount, 6),
                "planned_loss": fmt(qty * stop_distance, 6), "risk_per_trade_pct": rules["risk_per_trade_pct"], "leverage": fmt(lev, 4), "margin": fmt(margin, 6),
                "tick_sz": str(tick), "lot_sz": str(lot)}, None

    def alerts(self, limit: int = 100) -> list[dict]:
        with self.db.session() as s:
            rows = s.query(RiskEvent).order_by(RiskEvent.id.desc()).limit(min(limit, 300)).all()
            return [{"id": r.id, "level": r.level, "rule_id": r.rule_id, "message": r.message, "payload": json.loads(r.payload_json or "{}"), "created_at": r.created_at} for r in rows]

    def log_event(self, level: str, rule_id: str, message: str, payload: dict | None = None) -> None:
        with self.db.session() as s:
            s.add(RiskEvent(level=level, rule_id=rule_id, message=message, payload_json=json.dumps(payload or {}, ensure_ascii=False), created_at=iso()))
            s.commit()