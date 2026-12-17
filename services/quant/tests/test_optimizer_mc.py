from __future__ import annotations

from decimal import Decimal

import pytest

from app.backtest.engine import BacktestParams
from app.backtest.montecarlo import run_monte_carlo
from app.backtest.optimizer import OBJECTIVE_LABELS, classify_candidate, run_optimization, trade_stats
from app.strategies.base import get_strategy, load_builtin_strategies
from helpers import H1, breakout_candles, spot_inst

load_builtin_strategies()


def test_trade_stats_basic():
    s = trade_stats([{"pnl": "10"}, {"pnl": "-5"}, {"pnl": "20"}], Decimal("10000"))
    assert s["trades"] == 3
    assert s["win_rate_pct"] == 66.67
    assert s["profit_factor"] == 6.0
    assert s["expectancy"] == 8.3333


def test_optimizer_runs_deterministic_search_and_splits():
    strat = get_strategy("breakout")
    candles = breakout_candles(80)
    inst = spot_inst("BTC-USDT", tick="0.01", lot="0.0001", min_sz="0.0001")
    params = BacktestParams(initial_capital=Decimal("10000"))
    base = strat.default_config()
    space = {"reward_risk": [0.5, 1.0], "atr_stop_mult": [2.0, 2.5]}
    r1 = run_optimization(strat, base, inst, candles, "1H", params, space, objective="win_rate",
                          max_evals=4, min_trades=1, train_ratio=0.7, seed=7, min_oos_trades=1)
    r2 = run_optimization(strat, base, inst, candles, "1H", params, space, objective="win_rate",
                          max_evals=4, min_trades=1, train_ratio=0.7, seed=7, min_oos_trades=1)
    assert r1["objective"] == "win_rate" and r1["objective_label"] == OBJECTIVE_LABELS["win_rate"]
    assert r1["total_combinations"] == 4 and r1["evaluated"] >= 1
    assert r1["split"]["train_bars"] == int(len(candles) * 0.7)
    assert r1["baseline"]["config"]["reward_risk"] == base["reward_risk"]
    assert "full" in r1["baseline"] and "train" in r1["baseline"] and "oos" in r1["baseline"]
    # deterministic: same seed returns same ordered configs/scores
    assert [x["config"] for x in r1["results"]] == [x["config"] for x in r2["results"]]
    for item in r1["results"]:
        assert set(item["config"].keys()) == set(base.keys())
        assert item["qualified"] == (item["full"]["trades"] >= 1 and item["full"]["net_pnl"] > 0)
        assert isinstance(item["warnings"], list)


def test_candidate_qualification_requires_real_profit_not_high_win_rate():
    losing_high_win = {"trades": 10, "win_rate_pct": 90.0, "net_pnl": -12.5, "expectancy": -1.25, "profit_factor": 0.8}
    losing_oos = {"trades": 5, "win_rate_pct": 80.0, "net_pnl": -4.0, "expectancy": -0.8, "profit_factor": 0.7}
    q, robust, warnings = classify_candidate(losing_high_win, losing_oos, "win_rate", min_trades=5, min_oos_trades=3)
    assert q is False and robust is False
    assert any("净收益为负" in w for w in warnings) and any("样本外净收益为负" in w for w in warnings)
    profitable = {"trades": 10, "win_rate_pct": 55.0, "net_pnl": 80.0, "expectancy": 8.0, "profit_factor": 1.6}
    profitable_oos = {"trades": 5, "win_rate_pct": 60.0, "net_pnl": 30.0, "expectancy": 6.0, "profit_factor": 1.5}
    q2, robust2, warnings2 = classify_candidate(profitable, profitable_oos, "expectancy", min_trades=5, min_oos_trades=3)
    assert q2 is True and robust2 is True and warnings2 == []


def test_optimizer_rejects_bad_objective_or_space():
    strat = get_strategy("breakout")
    candles = breakout_candles(80)
    inst = spot_inst("BTC-USDT")
    params = BacktestParams()
    with pytest.raises(ValueError):
        run_optimization(strat, strat.default_config(), inst, candles, "1H", params, {"reward_risk": [1.0]}, objective="sharpe")
    with pytest.raises(ValueError):
        run_optimization(strat, strat.default_config(), inst, candles, "1H", params, {"not_a_param": [1.0]})
    with pytest.raises(ValueError):
        run_optimization(strat, strat.default_config(), inst, candles, "1H", params, {"reward_risk": [999.0]})


def test_master_optimize_space_available_for_all_builtins():
    for sid in ("trend_following", "breakout", "mean_reversion", "momentum"):
        st = get_strategy(sid)
        space = st.optimize_space(st.default_config())
        assert isinstance(space, dict) and len(space) >= 3
        for k, vals in space.items():
            assert k in st.default_config() and len(vals) >= 2


def test_monte_carlo_shuffle_and_bootstrap():
    trades = [{"pnl": str(x)} for x in [12, -5, 8, -10, 20, 6, -15, 9, -3, 18]]
    a = run_monte_carlo(trades, Decimal("10000"), simulations=300, method="bootstrap", seed=42)
    b = run_monte_carlo(trades, Decimal("10000"), simulations=300, method="bootstrap", seed=42)
    c = run_monte_carlo(trades, Decimal("10000"), simulations=300, method="shuffle", seed=42)
    assert a["trades"] == 10 and a["simulations"] == 300
    assert a["final_return_pct"] == b["final_return_pct"]
    assert 0.0 <= a["prob_profit_pct"] <= 100.0 and 0.0 <= a["prob_ruin_pct"] <= 100.0
    assert a["final_return_pct"]["p5"] <= a["final_return_pct"]["p50"] <= a["final_return_pct"]["p95"]
    assert c["method"] == "shuffle" and c["trades"] == 10
    assert len(a["histogram"]) >= 1
    empty = run_monte_carlo([], Decimal("10000"))
    assert empty["trades"] == 0 and "note" in empty
    with pytest.raises(ValueError):
        run_monte_carlo(trades, Decimal("10000"), method="bogus")