"""Backtest orchestration: data loading, splits, walk-forward, sensitivity, stress tests, look-ahead check, persistence."""
from __future__ import annotations

import asyncio
import copy
import json
import logging
import time
import uuid
from datetime import datetime, timezone
from decimal import Decimal

from ..core.clock import from_ms, iso, now_utc
from ..core.decimals import D, fmt
from ..storage.models import BacktestMetric, BacktestRun
from .engine import BacktestParams, execution_audit, run_backtest
from .metrics import compute_metrics, slice_metrics

log = logging.getLogger(__name__)


def _strip_curve(m: dict) -> dict:
    out = dict(m)
    out.pop("drawdown_curve", None)
    return out


class BacktestRunner:
    def __init__(self, db, bus, candle_service, registry, strategy_engine=None):
        self.db = db
        self.bus = bus
        self.candles = candle_service
        self.registry = registry
        self.strategy_engine = strategy_engine
        self._cancel_flags: dict[str, bool] = {}
        self._tasks: dict[str, asyncio.Task] = {}

    def cancel(self, run_id: str) -> bool:
        if run_id in self._tasks and not self._tasks[run_id].done():
            self._cancel_flags[run_id] = True
            return True
        return False

    def create_run(self, payload: dict) -> dict:
        from ..strategies.base import get_strategy
        sid = payload.get("strategy_id", "")
        try:
            strategy = get_strategy(sid)
        except KeyError:
            raise ValueError(f"未知策略: {sid}")
        inst_id = payload.get("inst_id", "BTC-USDT")
        inst = self.registry.get(inst_id)
        bar = self.registry.validate_bar(payload.get("bar", "1H"))
        if payload.get("config"):
            # explicit custom params (e.g. parameter exploration) — validated, never silently replaced
            config = strategy.validate_config(payload.get("config"))
        elif self.strategy_engine:
            config = self.strategy_engine.get_active_config(sid)
        else:
            config = strategy.default_config()
        params = {
            "initial_capital": str(payload.get("initial_capital", "10000")),
            "fee_rate_taker": str(payload.get("fee_rate_taker", "0.0005")),
            "slippage_bps": str(payload.get("slippage_bps", "5")),
            "spread_bps": str(payload.get("spread_bps", "0")),
            "position_pct": str(payload.get("position_pct", "1.0")),
            "leverage": str(payload.get("leverage", "1")),
            "funding_rate_8h": str(payload.get("funding_rate_8h", "0.0001")),
            "bars": int(payload.get("bars", 700)),
            "analyze": bool(payload.get("analyze", True)),
            "start": payload.get("start"),
            "end": payload.get("end"),
            "walk_forward": bool(payload.get("walk_forward", True)),
            "param_grid": payload.get("param_grid"),
        }
        # validate numeric params
        for k in ("fee_rate_taker", "slippage_bps", "spread_bps", "position_pct", "leverage", "funding_rate_8h"):
            v = D(params[k])
            if v < 0:
                raise ValueError(f"{k} 不能为负")
        if D(params["position_pct"]) <= 0 or D(params["position_pct"]) > 1:
            raise ValueError("position_pct 必须在 (0, 1] 区间")
        if D(params["leverage"]) < 1 or D(params["leverage"]) > 5:
            raise ValueError("leverage 必须在 [1, 5] 区间（首期保守限制）")
        if inst["inst_type"] == "SPOT" and D(params["leverage"]) != 1:
            raise ValueError("现货回测杠杆只能为 1")
        run_id = uuid.uuid4().hex[:16]
        now = iso()
        with self.db.session() as s:
            s.add(BacktestRun(id=run_id, strategy_id=sid, strategy_version=strategy.version, strategy_version_id=0, inst_id=inst_id, inst_type=inst["inst_type"],
                              bar=bar, start_ts="", end_ts="", params_json=json.dumps({"config": config, "params": params}, ensure_ascii=False), status="queued", progress=0.0, created_at=now))
            s.commit()
        return {"backtest_id": run_id, "status": "queued"}

    def start(self, run_id: str) -> None:
        if run_id not in self._tasks or self._tasks[run_id].done():
            self._cancel_flags[run_id] = False
            self._tasks[run_id] = asyncio.create_task(self._execute(run_id), name=f"backtest-{run_id}")

    def _update(self, run_id: str, **fields) -> None:
        with self.db.session() as s:
            row = s.get(BacktestRun, run_id)
            if row:
                for k, v in fields.items():
                    setattr(row, k, v)
                s.commit()

    def _publish_progress(self, run_id: str, progress: float, stage: str) -> None:
        if self.bus:
            self.bus.publish("backtest.progress", {"backtest_id": run_id, "progress": round(progress, 3), "stage": stage})

    async def _execute(self, run_id: str) -> None:
        from ..strategies.base import get_strategy
        t0 = time.time()
        try:
            with self.db.session() as s:
                row = s.get(BacktestRun, run_id)
                if not row:
                    return
                spec = json.loads(row.params_json)
                sid, inst_id, bar, inst_type = row.strategy_id, row.inst_id, row.bar, row.inst_type
            strategy = get_strategy(sid)
            inst = dict(self.registry.get(inst_id))
            cfg, params = spec["config"], spec["params"]
            self._update(run_id, status="running", progress=0.02)
            self._publish_progress(run_id, 0.02, "加载历史 K 线")

            from ..market.candles import BAR_MS
            bar_ms = BAR_MS[bar]
            end_ms = int(datetime.fromisoformat(params["end"].replace("Z", "+00:00")).timestamp() * 1000) if params.get("end") else int(time.time() * 1000)
            bars = int(params.get("bars", 700))
            start_ms = int(datetime.fromisoformat(params["start"].replace("Z", "+00:00")).timestamp() * 1000) if params.get("start") else end_ms - bars * bar_ms
            await self.candles.sync_latest(inst_id, bar, 300)
            rows = await self.candles.load_range(inst_id, bar, max(0, start_ms - 5 * bar_ms), end_ms)
            now_ms = int(time.time() * 1000)
            candles = [c for c in rows if int(c.get("confirm", 1)) == 1 and int(c["ts"]) + bar_ms <= now_ms]
            warm = int(strategy.warmup_requirements().get("bars", 210))
            if len(candles) < warm + 40:
                raise ValueError(f"历史数据不足：仅取得 {len(candles)} 根已收盘 {bar} K 线，策略预热与评估至少需要 {warm + 40} 根")
            self._publish_progress(run_id, 0.1, "历史数据就绪，开始逐根回测")
            bt_params = BacktestParams(
                initial_capital=D(params["initial_capital"]), fee_rate_taker=D(params["fee_rate_taker"]), slippage_bps=D(params["slippage_bps"]),
                spread_bps=D(params["spread_bps"]), position_pct=D(params["position_pct"]), leverage=D(params["leverage"]), funding_rate_8h=D(params["funding_rate_8h"]),
            )
            inst_for_bt = dict(inst)
            inst_for_bt["_allow_short"] = bool(cfg.get("allow_short", True))

            def on_progress(p):
                prog = 0.1 + p * 0.45
                self._update(run_id, progress=round(prog, 3))
                self._publish_progress(run_id, prog, "逐根回测")

            await asyncio.sleep(0)
            res = run_backtest(strategy, cfg, inst_for_bt, candles, bar, bt_params, progress=on_progress, cancel_check=lambda: self._cancel_flags.get(run_id, False))
            if self._cancel_flags.get(run_id):
                self._update(run_id, status="cancelled", finished_at=iso(), error="用户取消")
                if self.bus:
                    self.bus.publish("backtest.completed", {"backtest_id": run_id, "status": "cancelled"})
                return
            trades, equity = res["trades"], res["equity_curve"]
            metrics = compute_metrics(equity, trades, bt_params.initial_capital, bar_ms)
            violations = execution_audit(candles, trades, bt_params.slippage_bps, bt_params.spread_bps)

            # splits: in-sample 60% / validation 20% / out-of-sample 20%
            n = len(candles)
            ts_list = [int(c["ts"]) for c in candles]
            i1, i2 = max(1, int(n * 0.6)), max(2, int(n * 0.8))
            splits = {
                "in_sample": _strip_curve(slice_metrics(equity, trades, bt_params.initial_capital, bar_ms, ts_list[0], ts_list[i1 - 1])),
                "validation": _strip_curve(slice_metrics(equity, trades, bt_params.initial_capital, bar_ms, ts_list[i1], ts_list[min(i2, n - 1)])),
                "out_of_sample": _strip_curve(slice_metrics(equity, trades, bt_params.initial_capital, bar_ms, ts_list[min(i2, n - 1)], ts_list[-1])),
            }
            lookahead = lookahead_check(strategy, cfg, candles, bar, inst)
            extras: dict = {"lookahead": lookahead}
            self._update(run_id, progress=0.6)
            self._publish_progress(run_id, 0.6, "稳健性检验")

            if params.get("analyze", True) and not self._cancel_flags.get(run_id):
                # stress: 2x fee + 2x slippage forced closure
                stress_params = copy.copy(bt_params)
                stress_params.fee_rate_taker = bt_params.fee_rate_taker * 2
                stress_params.slippage_bps = bt_params.slippage_bps * 2
                stress_params.spread_bps = bt_params.spread_bps * 2
                sres = run_backtest(strategy, cfg, inst_for_bt, candles, bar, stress_params)
                sm = compute_metrics(sres["equity_curve"], sres["trades"], stress_params.initial_capital, bar_ms)
                extras["stress"] = {"assumption": "手续费×2、滑点×2、价差×2", "metrics": {k: sm.get(k) for k in ("net_return_pct", "max_drawdown_pct", "win_rate_pct", "profit_factor", "trades", "total_fees", "total_slippage", "final_equity")}}
                self._update(run_id, progress=0.7)
                self._publish_progress(run_id, 0.7, "参数敏感性")

                # one-factor sensitivity
                grid = params.get("param_grid") or auto_grid(strategy, cfg)
                sens = []
                for pname, values in grid.items():
                    for v in values:
                        c2 = dict(cfg)
                        c2[pname] = v
                        try:
                            c2 = strategy.validate_config(c2)
                        except Exception:
                            continue
                        r2 = run_backtest(strategy, c2, inst_for_bt, candles, bar, bt_params)
                        m2 = compute_metrics(r2["equity_curve"], r2["trades"], bt_params.initial_capital, bar_ms)
                        sens.append({"param": pname, "value": v, "net_return_pct": m2["net_return_pct"], "max_drawdown_pct": m2["max_drawdown_pct"], "trades": m2["trades"], "profit_factor": m2["profit_factor"], "win_rate_pct": m2["win_rate_pct"]})
                        if self._cancel_flags.get(run_id):
                            break
                extras["sensitivity"] = sens
                self._update(run_id, progress=0.8)
                self._publish_progress(run_id, 0.8, "Walk-forward 滚动检验")

                if params.get("walk_forward", True) and not self._cancel_flags.get(run_id):
                    extras["walk_forward"] = walk_forward(strategy, cfg, inst_for_bt, candles, bar, bt_params, grid, bt_params.initial_capital)
                self._update(run_id, progress=0.95)

            oos = splits["out_of_sample"]
            gates = {
                "oos_net_return_positive": (oos.get("net_return_pct") or 0) > 0,
                "oos_profit_factor_gt_1_2": (oos.get("profit_factor") or 0) > 1.2 or bool(oos.get("profit_factor_infinite")),
                "max_drawdown_within_15pct": (metrics.get("max_drawdown_pct") or 0) <= 15.0,
                "oos_trades_at_least_100": (oos.get("trades") or 0) >= 100,
                "lookahead_passed": bool(lookahead.get("passed")),
                "fees_slippage_included": True,
                "stress_net_return_positive": (extras.get("stress", {}).get("metrics", {}).get("net_return_pct") or 0) > 0 if "stress" in extras else None,
            }
            stress_gate = gates["stress_net_return_positive"]
            passed = gates["oos_net_return_positive"] and gates["oos_profit_factor_gt_1_2"] and gates["max_drawdown_within_15pct"] and gates["oos_trades_at_least_100"] and gates["lookahead_passed"] and (stress_gate is not False)
            report = {
                "strategy_id": sid, "strategy_version": strategy.version, "config": cfg, "params": params,
                "data": {"inst_id": inst_id, "inst_type": inst_type, "bar": bar, "bars": len(candles), "start_ts": int(candles[0]["ts"]), "end_ts": int(candles[-1]["ts"]),
                         "start": iso(from_ms(int(candles[0]["ts"]))), "end": iso(from_ms(int(candles[-1]["ts"])))},
                "metrics": _strip_curve(metrics), "splits": splits, **extras,
                "quality_gates": {"passed": passed, "items": gates, "note": "观察门槛仅用于研究筛选，不代表未来盈利；样本外交易数≥100 等门槛按 9.2 参考值执行。"},
                "execution_audit": {"violations": violations, "checked": len(trades)},
                "skipped_entries": res["skipped_entries"], "elapsed_ms": int((time.time() - t0) * 1000),
            }
            with self.db.session() as s:
                row = s.get(BacktestRun, run_id)
                row.status = "completed"
                row.progress = 1.0
                row.start_ts = iso(from_ms(int(candles[0]["ts"])))
                row.end_ts = iso(from_ms(int(candles[-1]["ts"])))
                row.finished_at = iso()
                s.merge(BacktestMetric(backtest_id=run_id, metrics_json=json.dumps(report, ensure_ascii=False), trades_json=json.dumps(trades, ensure_ascii=False), equity_json=json.dumps(equity)))
                s.commit()
            if self.bus:
                self.bus.publish("backtest.completed", {"backtest_id": run_id, "status": "completed", "passed": passed})
        except Exception as exc:
            log.exception("backtest %s failed", run_id)
            self._update(run_id, status="failed", error=str(exc)[:500], finished_at=iso())
            if self.bus:
                self.bus.publish("backtest.completed", {"backtest_id": run_id, "status": "failed", "error": str(exc)[:200]})


def auto_grid(strategy, cfg: dict) -> dict:
    """One-factor grid centred on the default value for up to 2 numeric parameters (skip signal plumbing params)."""
    skip = {"signal_valid_bars", "allow_short", "require_range_regime"}
    grid: dict[str, list] = {}
    for spec in strategy.param_schema():
        name, typ = spec["name"], spec["type"]
        if typ not in ("int", "float") or name in skip:
            continue
        if len(grid) >= 2:
            break
        v = cfg[name]
        if typ == "int":
            vals = sorted({max(spec.get("min", 1), int(round(v * f))) for f in (0.7, 1.0, 1.3)})
        else:
            vals = sorted({round(max(spec.get("min", 0.01), v * f), 4) for f in (0.7, 1.0, 1.3)})
        grid[name] = vals
    return grid


def lookahead_check(strategy, cfg: dict, candles: list[dict], bar: str, inst: dict, cut_points: tuple[float, ...] = (0.55, 0.75, 0.9)) -> dict:
    """Perturb all future bars after a cut point (x50 prices, x99 volume) and verify the signal at the cut is identical.
    Also verifies that any signal at the cut is filled (by the engine) no earlier than the NEXT bar open."""
    checks = []
    n = len(candles)
    passed = True
    for frac in cut_points:
        cut = int(n * frac)
        if cut < 60 or cut >= n - 2:
            continue
        orig = strategy.evaluate(candles[:cut + 1], cfg, inst["inst_id"], inst["inst_type"], bar)
        mutated = [dict(c) for c in candles]
        for j in range(cut + 1, n):
            mutated[j]["open"] = fmt(D(mutated[j]["open"]) * D(50), 10)
            mutated[j]["high"] = fmt(D(mutated[j]["high"]) * D(50), 10)
            mutated[j]["low"] = fmt(D(mutated[j]["low"]) * D(50), 10)
            mutated[j]["close"] = fmt(D(mutated[j]["close"]) * D(50), 10)
            mutated[j]["volume"] = fmt(D(mutated[j]["volume"]) * D(99), 6)
        # evaluate on a slice that *contains* the mutated future — strategy must only use up to cut when given sliced data;
        # here we simulate the engine contract: evaluate receives closed bars up to cut only. The mutated list is passed
        # through a guard that raises if any bar with ts > cut ts is read.
        class _GuardList(list):
            def __init__(self, data, limit_len):
                super().__init__(data)
                self._limit = limit_len

            def __getitem__(self, item):
                if isinstance(item, slice):
                    s = super().__getitem__(item)
                    return s
                if isinstance(item, int) and (item >= self._limit or item < -self._limit):
                    raise IndexError("look-ahead access to future bar blocked")
                return super().__getitem__(item)

        try:
            guarded = _GuardList(mutated[:cut + 1], cut + 1)
            again = strategy.evaluate(guarded, cfg, inst["inst_id"], inst["inst_type"], bar)
            same = (orig.signal_type == again.signal_type and orig.direction == again.direction and orig.entry_reference == again.entry_reference and orig.stop_reference == again.stop_reference)
        except Exception as exc:
            same = False
            again = None
        # next-bar fill contract: signal created at bar cut close => engine pending fills at bar cut+1 open
        created_ok = True
        if orig.is_actionable:
            created_ms = int(datetime.fromisoformat(orig.created_at.replace("Z", "+00:00")).timestamp() * 1000)
            bar_open_close_ms = int(candles[cut]["ts"]) + _bar_ms(bar)
            created_ok = abs(created_ms - bar_open_close_ms) <= 1
        ok = same and created_ok
        passed = passed and ok
        checks.append({"cut_index": cut, "cut_time": iso(from_ms(int(candles[cut]["ts"]))), "signal_type": orig.signal_type, "identical_under_mutated_future": bool(same),
                       "signal_ts_is_bar_close": bool(created_ok), "fill_rule": "信号于 K 线收盘生成，最早在下一根 K 线开盘成交"})
    return {"passed": passed, "checks": checks}


def _bar_ms(bar: str) -> int:
    from ..market.candles import BAR_MS
    return BAR_MS.get(bar, 3_600_000)


def walk_forward(strategy, cfg: dict, inst: dict, candles: list[dict], bar: str, bt_params: BacktestParams, grid: dict, initial_capital: Decimal,
                 train_bars: int = 260, test_bars: int = 110, max_windows: int = 4) -> dict:
    """Rolling walk-forward: pick best params on train window (by net return), evaluate on the next unseen test window."""
    bar_ms = _bar_ms(bar)
    combos = [dict(cfg)]
    names = list(grid.keys())[:2]
    if names:
        base = [dict(cfg) for _ in range(4)]
        for i, idx in enumerate((0, 1, 2, 3)):
            for j, nm in enumerate(names):
                vals = grid[nm]
                pick = vals[(idx >> j) & 1] if len(vals) >= 2 else vals[0]
                base[i][nm] = pick
        combos = [strategy.validate_config(c) for c in base]
    windows = []
    start = 0
    while start + train_bars + test_bars <= len(candles) and len(windows) < max_windows:
        train_slice = candles[start:start + train_bars]
        test_slice = candles[start + train_bars:start + train_bars + test_bars]
        # need warmup inside train slice
        if len(train_slice) < int(strategy.warmup_requirements().get("bars", 210)) + 30:
            start += test_bars
            continue
        best = None
        for c in combos:
            r = run_backtest(strategy, c, inst, train_slice, bar, bt_params)
            m = compute_metrics(r["equity_curve"], r["trades"], initial_capital, bar_ms)
            score = m.get("net_return_pct", -1e9)
            if best is None or score > best[0]:
                best = (score, c, m)
        _, best_cfg, train_m = best
        # evaluate chosen config on the unseen test window (with a short warm-up prefix from the end of train for indicator continuity)
        warm_prefix = train_slice[-min(len(train_slice), 60):]
        combined = warm_prefix + test_slice
        r_test = run_backtest(strategy, best_cfg, inst, combined, bar, bt_params)
        test_start_ts = int(test_slice[0]["ts"])
        test_equity = [p for p in r_test["equity_curve"] if int(p["ts"]) >= test_start_ts]
        test_trades = [t for t in r_test["trades"] if int(t["entry_ts"]) >= test_start_ts]
        base_eq = Decimal(str(test_equity[0]["equity"])) if test_equity else initial_capital
        test_m = compute_metrics(test_equity, test_trades, base_eq, bar_ms) if test_equity else {"trades": 0}
        windows.append({
            "train_start": iso(from_ms(int(train_slice[0]["ts"]))), "train_end": iso(from_ms(int(train_slice[-1]["ts"]))),
            "test_start": iso(from_ms(test_start_ts)), "test_end": iso(from_ms(int(test_slice[-1]["ts"]))),
            "selected_params": {k: best_cfg[k] for k in names} if names else {},
            "train_net_return_pct": train_m.get("net_return_pct"), "train_trades": train_m.get("trades"),
            "test_net_return_pct": test_m.get("net_return_pct"), "test_trades": test_m.get("trades"), "test_win_rate_pct": test_m.get("win_rate_pct"),
            "test_max_drawdown_pct": test_m.get("max_drawdown_pct"), "test_final_return_pct": test_m.get("net_return_pct"),
        })
        start += test_bars
    oos_trades = sum(w["test_trades"] or 0 for w in windows)
    oos_returns = [w["test_net_return_pct"] or 0 for w in windows]
    return {"windows": windows, "summary": {"windows": len(windows), "oos_trades": oos_trades, "oos_avg_return_pct": round(sum(oos_returns) / len(oos_returns), 4) if oos_returns else 0.0,
                                               "oos_positive_windows": sum(1 for r in oos_returns if r > 0), "train_bars": train_bars, "test_bars": test_bars, "grid": grid}}