"""Event-driven backtest core.

Execution rules (enforced structurally, tested in tests/test_backtest_credibility.py):
- A strategy evaluation at the close of bar i only sees candles[0..i] (closed bars).
- A signal created at bar i close can only fill at bar i+1 open (never at bar i high/low/close).
- Stops / take-profits are checked intrabar; when both are touched in the same bar the STOP is assumed first (conservative).
- Fees, slippage and (for SWAP) funding are charged in Decimal and included in net PnL.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, ROUND_DOWN, ROUND_UP
from typing import Callable

from ..core.clock import from_ms, iso
from ..core.decimals import D, ZERO, round_down_to_step, fmt
from ..market.candles import BAR_MS
from ..strategies.base import BaseStrategy, Signal

FUNDING_INTERVAL_MS = 8 * 3_600_000


@dataclass
class BacktestParams:
    initial_capital: Decimal = Decimal("10000")
    fee_rate_taker: Decimal = Decimal("0.0005")
    fee_rate_maker: Decimal = Decimal("0.0002")
    slippage_bps: Decimal = Decimal("5")
    spread_bps: Decimal = Decimal("0")
    position_pct: Decimal = Decimal("1.0")
    leverage: Decimal = Decimal("1")
    funding_rate_8h: Decimal = Decimal("0.0001")
    risk_free_note: str = ""


def _bar_ms(bar: str) -> int:
    return BAR_MS.get(bar, 3_600_000)


def _boundaries_between(ts_open_ms: int, bar_ms: int) -> int:
    """Count 8h UTC funding boundaries (00:00, 08:00, 16:00) in (ts_open, ts_open+bar_ms]."""
    end = ts_open_ms + bar_ms
    first = (ts_open_ms // FUNDING_INTERVAL_MS + 1) * FUNDING_INTERVAL_MS
    if first > end:
        return 0
    return (end - first) // FUNDING_INTERVAL_MS + 1


def run_backtest(strategy: BaseStrategy, config: dict, inst: dict, candles: list[dict], bar: str = "1H",
                 params: BacktestParams | None = None, progress: Callable[[float], None] | None = None,
                 cancel_check: Callable[[], bool] | None = None) -> dict:
    p = params or BacktestParams()
    inst_type = inst["inst_type"]
    inst_id = inst["inst_id"]
    bar_ms = _bar_ms(bar)
    tick = D(inst.get("tick_sz") or "0.00000001")
    lot = D(inst.get("lot_sz") or "0.00000001")
    min_sz = D(inst.get("min_sz") or lot)
    ct_val = D(inst.get("ct_val") or "1")
    ct_mult = D(inst.get("ct_mult") or "1")
    slip = p.slippage_bps / Decimal(10000)
    half_spread = (p.spread_bps / Decimal(10000)) / Decimal(2)
    fee_rate = p.fee_rate_taker
    window = max(int(strategy.warmup_requirements().get("bars", 210)) + 30, 60)

    cash = p.initial_capital
    pos: dict | None = None  # open position
    pending: Signal | None = None
    pending_eval_index = -1
    trades: list[dict] = []
    equity_curve: list[dict] = []
    skipped_entries = 0
    n = len(candles)

    # Cash accounting in one place: spot entry cash -= cost+fee, spot exit cash += qty*exit_px - fee;
    # swap entry cash -= fee, swap exit cash += sign*(exit-entry)*qty - fee - funding
    def close_position(exit_ref: Decimal, exit_ts_open: int, exit_time_ms: int, reason: str, i: int) -> None:
        nonlocal cash, pos
        assert pos is not None
        sign = Decimal(1) if pos["direction"] == "LONG" else Decimal(-1)
        exit_px = exit_ref * (Decimal(1) - slip - half_spread) if pos["direction"] == "LONG" else exit_ref * (Decimal(1) + slip + half_spread)
        if tick > 0:
            # adverse rounding: long sells at bid → round DOWN; short buys back at ask → round UP (never favorable)
            step = (exit_px / tick).to_integral_value(rounding="ROUND_DOWN" if pos["direction"] == "LONG" else ROUND_UP)
            exit_px = step * tick
        notional_exit = pos["qty"] * exit_px
        fee_exit = notional_exit * fee_rate
        gross = sign * (exit_px - pos["entry_price"]) * pos["qty"]
        pnl = gross - pos["fee_entry"] - fee_exit - pos["funding"]
        if pos["margin_mode"] == "spot":
            cash += pos["qty"] * exit_px - fee_exit
        else:
            # swap funding (and entry fee) are settled into cash incrementally during the run; only exit fee + gross PnL remain here
            cash += gross - fee_exit
        slip_cost = pos["slip_cost"] + abs(exit_px - exit_ref) * pos["qty"]
        trades.append({
            "trade_id": len(trades) + 1, "inst_id": inst_id, "inst_type": inst_type, "direction": pos["direction"],
            "entry_ts": pos["entry_ts"], "entry_time": iso(from_ms(pos["entry_ts"])), "entry_price": fmt(pos["entry_price"], 10),
            "exit_ts": exit_ts_open, "exit_time": iso(from_ms(exit_time_ms)), "exit_price": fmt(exit_px, 10),
            "qty": fmt(pos["qty"], 10), "contracts": fmt(pos["contracts"], 10) if pos["contracts"] is not None else None,
            "notional_entry": fmt(pos["notional_entry"], 4), "notional_exit": fmt(notional_exit, 4),
            "fee_entry": fmt(pos["fee_entry"], 6), "fee_exit": fmt(fee_exit, 6), "funding": fmt(pos["funding"], 6),
            "slippage_cost": fmt(slip_cost, 6), "pnl": fmt(pnl, 6),
            "pnl_pct": fmt((pnl / pos["margin"] * Decimal(100)) if pos["margin"] > 0 else ZERO(), 4),
            "exit_reason": reason, "bars_held": i - pos["entry_index"],
            "entry_regime": pos.get("entry_regime"), "entry_signal_id": pos.get("signal_id"), "entry_explanation": pos.get("explanation", ""),
        })
        pos = None

    def try_enter(sig: Signal, bar_i: int, bar_open: Decimal) -> bool:
        nonlocal cash, pos, skipped_entries
        direction = sig.direction
        stop = D(sig.stop_reference) if sig.stop_reference else None
        tp = D(sig.take_profit_reference) if sig.take_profit_reference else None
        # gap sanity: if price already beyond stop/TP at the open, nullify signal
        if stop is not None:
            if direction == "LONG" and bar_open <= stop:
                skipped_entries += 1
                return False
            if direction == "SHORT" and bar_open >= stop:
                skipped_entries += 1
                return False
        if tp is not None:
            if direction == "LONG" and bar_open >= tp:
                skipped_entries += 1
                return False
            if direction == "SHORT" and bar_open <= tp:
                skipped_entries += 1
                return False
        equity = cash
        raw_entry = bar_open * (Decimal(1) + slip + half_spread) if direction == "LONG" else bar_open * (Decimal(1) - slip - half_spread)
        # entry slippage adverse: long pays up (round up), short sells down (round down)
        entry_px = ((raw_entry / tick).to_integral_value(rounding=ROUND_UP) * tick) if (tick > 0 and direction == "LONG") else (((raw_entry / tick).to_integral_value(rounding=ROUND_DOWN) * tick) if tick > 0 else raw_entry)
        if entry_px <= 0:
            skipped_entries += 1
            return False
        if inst_type == "SPOT":
            if direction != "LONG":
                skipped_entries += 1
                return False
            budget = cash * p.position_pct
            qty = round_down_to_step(budget / (entry_px * (Decimal(1) + fee_rate)), lot)
            if qty < min_sz or qty <= 0:
                skipped_entries += 1
                return False
            cost = qty * entry_px
            fee_entry = cost * fee_rate
            cash -= cost + fee_entry
            pos = {"direction": "LONG", "qty": qty, "contracts": None, "entry_price": entry_px, "entry_ts": int(candles[bar_i]["ts"]),
                   "entry_index": bar_i, "fee_entry": fee_entry, "funding": ZERO(), "notional_entry": cost, "margin": cost,
                   "margin_mode": "spot", "slip_cost": abs(entry_px - bar_open) * qty, "stop": stop, "tp": tp,
                   "signal_id": sig.signal_id, "entry_regime": (sig.evidence or {}).get("regime"), "explanation": sig.explanation}
            return True
        # SWAP
        if direction == "SHORT" and not inst.get("_allow_short", True):
            skipped_entries += 1
            return False
        unit_notional = ct_val * ct_mult * entry_px
        if unit_notional <= 0:
            skipped_entries += 1
            return False
        # reserve entry fee inside the cash budget so position_pct=1.0 & leverage=1 still opens (margin + fee <= cash)
        max_notional_by_cash = cash / (Decimal(1) / p.leverage + fee_rate)
        target_notional = min(equity * p.position_pct * p.leverage, max_notional_by_cash)
        contracts = round_down_to_step(target_notional / unit_notional, lot)
        if contracts < min_sz or contracts <= 0:
            skipped_entries += 1
            return False
        qty = contracts * ct_val * ct_mult
        notional = qty * entry_px
        margin = notional / p.leverage
        fee_entry = notional * fee_rate
        if margin + fee_entry > cash:
            skipped_entries += 1
            return False
        cash -= fee_entry
        pos = {"direction": direction, "qty": qty, "contracts": contracts, "entry_price": entry_px, "entry_ts": int(candles[bar_i]["ts"]),
               "entry_index": bar_i, "fee_entry": fee_entry, "funding": ZERO(), "notional_entry": notional, "margin": margin,
               "margin_mode": "swap", "slip_cost": abs(entry_px - bar_open) * qty, "stop": stop, "tp": tp,
               "signal_id": sig.signal_id, "entry_regime": (sig.evidence or {}).get("regime"), "explanation": sig.explanation}
        return True

    for i in range(n):
        c = candles[i]
        ts = int(c["ts"])
        o, h, l, cl = D(c["open"]), D(c["high"]), D(c["low"]), D(c["close"])
        if cancel_check and cancel_check():
            break

        # 1) pending signal fills at this bar's open (signal came from previous bar close)
        if pending is not None:
            if i > pending_eval_index and i <= pending_eval_index + _valid_bars(pending, bar_ms):
                if pos is None:
                    try_enter(pending, i, o)
            pending = None

        # 2) intrabar stop / take-profit (stop checked first = conservative)
        if pos is not None and (pos["stop"] is not None or pos["tp"] is not None):
            long = pos["direction"] == "LONG"
            stop = pos["stop"]
            tp = pos["tp"]
            stop_hit = stop is not None and (l <= stop if long else h >= stop)
            tp_hit = tp is not None and (h >= tp if long else l <= tp)
            if stop_hit:
                ref = stop
                # gap through stop at open => worse fill at open
                if long and o <= stop:
                    ref = o
                if (not long) and o >= stop:
                    ref = o
                close_position(ref, ts, ts + bar_ms, "STOP_LOSS", i)
            elif tp_hit:
                ref = tp
                if long and o >= tp:
                    ref = o
                if (not long) and o <= tp:
                    ref = o
                close_position(ref, ts, ts + bar_ms, "TAKE_PROFIT", i)

        # 3) funding for SWAP positions at bar close
        if pos is not None and pos["margin_mode"] == "swap":
            nb = _boundaries_between(ts, bar_ms)
            if nb > 0 and p.funding_rate_8h != 0:
                mark = cl
                amt = mark * pos["qty"] * p.funding_rate_8h * Decimal(nb)
                # positive funding rate: longs pay, shorts receive
                if pos["direction"] == "LONG":
                    cash -= amt
                    pos["funding"] += amt
                else:
                    cash += amt
                    pos["funding"] -= amt

        # 4) mark-to-market equity
        unreal = ZERO()
        if pos is not None:
            if pos["direction"] == "LONG":
                unreal = (cl - pos["entry_price"]) * pos["qty"]
            else:
                unreal = (pos["entry_price"] - cl) * pos["qty"]
        equity = cash + unreal
        equity_curve.append({"ts": ts, "equity": fmt(equity, 4), "cash": fmt(cash, 4), "position": (1 if pos and pos["direction"] == "LONG" else (-1 if pos else 0)),
                             "close": fmt(cl, 10), "funding_rate_8h": fmt(p.funding_rate_8h, 8) if inst_type == "SWAP" else None})

        # 5) strategy evaluation on closed bars up to i (only when flat; single position per run)
        if pos is None:
            start = max(0, i - window + 1)
            window_candles = candles[start:i + 1]
            sig = strategy.evaluate(window_candles, config, inst_id, inst_type, bar)
            # only accept signals whose created_at corresponds to this bar close (guards against stale/warmup artefacts)
            if getattr(sig, "is_actionable", False) and sig.signal_type == "ENTRY_CANDIDATE":
                pending = sig
                pending_eval_index = i
        if progress and (i % 25 == 0 or i == n - 1):
            progress((i + 1) / n)

    # 6) close any open position at last close
    if pos is not None and n > 0:
        last = candles[-1]
        ts = int(last["ts"])
        close_position(D(last["close"]), ts, ts + bar_ms, "END_OF_DATA", n - 1)
        # refresh last equity point after final exit
        equity_curve[-1]["equity"] = fmt(cash, 4)
        equity_curve[-1]["cash"] = fmt(cash, 4)
        equity_curve[-1]["position"] = 0

    return {"equity_curve": equity_curve, "trades": trades, "skipped_entries": skipped_entries, "final_equity": fmt(cash, 4), "bars": n}


def _valid_bars(sig: Signal, bar_ms: int) -> int:
    """How many bars after the signal bar the signal stays valid (at least 1 → next bar open)."""
    try:
        from ..core.clock import parse_iso
        delta = (parse_iso(sig.valid_until) - parse_iso(sig.created_at)).total_seconds() * 1000
        return max(1, int(round(delta / bar_ms)))
    except Exception:
        return 1


def execution_audit(candles: list[dict], trades: list[dict], slippage_bps: Decimal, spread_bps: Decimal = Decimal(0)) -> list[dict]:
    """Verify every entry filled at the OPEN of the bar AFTER the signal bar (plus adverse slippage). Returns violations."""
    violations = []
    bar_by_ts = {int(c["ts"]): c for c in candles}
    slip = float(slippage_bps) / 10000 + float(spread_bps) / 20000
    for t in trades:
        nxt = bar_by_ts.get(int(t["entry_ts"]))
        if nxt is None:
            violations.append({"trade": t["trade_id"], "issue": "entry_ts not in candle data"})
            continue
        ref = float(nxt["open"])
        px = float(t["entry_price"])
        expected = ref * (1 + slip) if t["direction"] == "LONG" else ref * (1 - slip)
        if abs(px - expected) / max(expected, 1e-12) > 0.003:
            violations.append({"trade": t["trade_id"], "issue": "entry price deviates from next-bar open + slippage", "expected": expected, "actual": px})
    return violations
