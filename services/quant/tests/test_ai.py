from __future__ import annotations

import pytest

from app.ai.provider import AIProvider, OpenAICompatibleProvider, RuleBasedProvider
from app.core.errors import AppError, ValidationFailed
from helpers import TS0, H1, gen_candles, make_settings, register_inst, seed_ticker, spot_inst
from app.state import build_state

BTC = "BTC-USDT"


def _setup(state):
    register_inst(state, spot_inst(BTC))
    seed_ticker(state, BTC, 100.0)
    state.cache.set_derived(BTC, {"change_24h_pct": 3.2, "turnover_24h": 5_000_000.0, "amplitude_24h_pct": 5.0, "volatility_level": "MEDIUM", "anomaly_tags": []})
    seed_ticker(state, "ETH-USDT", 200.0)
    state.cache.set_derived("ETH-USDT", {"change_24h_pct": -8.5, "turnover_24h": 8_000_000.0, "amplitude_24h_pct": 11.0, "volatility_level": "HIGH", "anomaly_tags": ["PRICE_DUMP"]})


async def test_rule_based_market_summary_validated_and_saved(state):
    _setup(state)
    ai = state.ai_engine
    assert ai.status()["provider"] == "rule-based" and ai.status()["llm_configured"] is False
    rep = await ai.run("market_summary")
    assert rep["is_llm"] is False and rep["provider"] == "rule-based" and rep["model"] == "rule-based-v1"
    out = rep["output"]
    for k in ("role", "as_of", "summary", "conclusions", "evidence", "risk_factors", "invalidation_conditions", "confidence", "confidence_note", "model", "referenced_features"):
        assert k in out, k
    assert out["role"] == "market_analyst" and out["confidence"] in ("low", "medium", "high") and out["model"] == "rule-based-v1"
    assert len(out["conclusions"]) >= 1 and len(out["summary"]) >= 5
    assert out["confidence_note"] and "不代表" in out["confidence_note"]
    # persisted + listed
    reports = ai.list_reports()
    assert len(reports) == 1 and reports[0]["report_type"] == "market_summary"
    assert ai.get_report(rep["report_id"])["report_id"] == rep["report_id"]
    # cache hit within TTL does not add a new DB row
    rep2 = await ai.run("market_summary")
    assert rep2["cached"] is True
    assert len(ai.list_reports()) == 1
    assert ai.status()["ai_can_trade"] is False and ai.status()["ai_can_modify_risk"] is False


async def test_trade_review_and_strategy_review(state):
    _setup(state)
    ai = state.ai_engine
    tr = await ai.run("trade_review")
    assert tr["output"]["role"] == "trade_reviewer"
    sr = await ai.run("strategy_review", strategy_id="breakout")
    assert sr["output"]["role"] == "strategy_researcher"
    with pytest.raises(ValidationFailed):
        await ai.run("strategy_review")
    with pytest.raises(ValidationFailed):
        await ai.run("weekly_bogus")


async def test_instrument_analysis_uses_multi_timeframe_features(state, monkeypatch):
    _setup(state)
    ai = state.ai_engine

    async def fake_get_series(inst_id, bar, limit=300, closed_only=True):
        rows = gen_candles(260, bar_ms=H1, drift=0.002, vol=0.004, seed=7)
        return rows[-limit:]

    monkeypatch.setattr(state.candle_service, "get_series", fake_get_series)
    rep = await ai.run("instrument_analysis", inst_id=BTC)
    out = rep["output"]
    assert rep["report_type"] == "instrument_analysis"
    assert out["role"] == "market_analyst"
    assert "ticker" in out["evidence"] and any(isinstance(v, dict) and "4H" in v for v in out["evidence"].values())
    # instrument not in scope → NOT_FOUND, instrument analysis without inst → validation error
    with pytest.raises(ValidationFailed):
        await ai.run("instrument_analysis")
    with pytest.raises(AppError) as ei:
        await ai.run("instrument_analysis", inst_id="NOPE-USDT")
    assert ei.value.code == "NOT_FOUND"


class FakeProvider(AIProvider):
    def __init__(self, text: str, model: str = "fake-llm"):
        self.text = text
        self.model = model
        self.calls = 0

    async def generate(self, system_prompt: str, user_prompt: str, max_tokens: int) -> dict:
        self.calls += 1
        return {"text": self.text, "model": self.model, "usage": {"prompt_tokens": 10, "completion_tokens": 5}, "cost_usd": "0.0001"}


async def test_llm_provider_invalid_json_and_schema_rejected(state):
    _setup(state)
    ai = state.ai_engine
    ai.providers["fake"] = FakeProvider("not a json {{{")
    ai.default_provider = "fake"
    with pytest.raises(AppError) as ei:
        await ai.run("market_summary", provider_name="fake")
    assert ei.value.code == "AI_OUTPUT_INVALID" and ei.value.status_code == 502
    # two attempts were made
    assert ai.providers["fake"].calls == 2
    # valid JSON but schema violation (confidence outside allowed enum / empty conclusions)
    bad = '{"summary": "ok summary text", "conclusions": [], "confidence": "very-high"}'
    ai.providers["fake2"] = FakeProvider(bad)
    with pytest.raises(AppError) as ei2:
        await ai.run("market_summary", provider_name="fake2")
    assert ei2.value.code == "AI_OUTPUT_INVALID"
    # valid LLM JSON passes and is marked as is_llm
    good = '{"summary": "市场整体震荡偏多，BTC 领涨。", "conclusions": ["BTC 相对强势"], "evidence": {"BTC": "3.2%"}, "risk_factors": ["波动放大"], "invalidation_conditions": ["跌破前低"], "confidence": "medium", "referenced_features": ["change_24h_pct"]}'
    ai.providers["fake3"] = FakeProvider(good)
    rep = await ai.run("market_summary", provider_name="fake3")
    assert rep["is_llm"] is True and rep["provider"] == "fake3"
    assert rep["output"]["model"] == "fake-llm" and rep["output"]["confidence"] == "medium"
    assert rep["output"]["role"] == "market_analyst"   # default filled from context
    assert rep["output"]["as_of"]


async def test_ai_disabled_and_budget_guard(tmp_path):
    # disabled
    s0 = make_settings(tmp_path / "d0", ai_enabled=False)
    st0 = build_state(s0)
    try:
        with pytest.raises(AppError) as ei:
            await st0.ai_engine.run("market_summary")
        assert ei.value.code == "AI_DISABLED" and ei.value.status_code == 403
    finally:
        st0.db.close()
    # daily call cap: 仅约束外部 LLM；离线 rule-based 不应被配额拦截（后台自动报告会消耗配额）
    s1 = make_settings(tmp_path / "d1", ai_daily_max_calls=1)
    st1 = build_state(s1)
    try:
        _setup(st1)
        await st1.ai_engine.run("market_summary")
        # cached call still works without budget
        cached = await st1.ai_engine.run("market_summary")
        assert cached["cached"] is True
        # rule-based force regeneration must NEVER be blocked by LLM quota, and does not count toward it
        regen = await st1.ai_engine.run("market_summary", force=True)
        assert regen["provider"] == "rule-based" and regen["cached"] is not True
        assert st1.ai_engine.status()["calls_today"] == 0
        # external LLM provider is still limited: 1st ok, 2nd generation raises 429
        good = '{"summary": "市场整体震荡偏多，BTC 领涨。", "conclusions": ["BTC 相对强势"], "evidence": {"BTC": "3.2%"}, "risk_factors": ["波动放大"], "invalidation_conditions": ["跌破前低"], "confidence": "medium", "referenced_features": ["change_24h_pct"]}'
        st1.ai_engine.providers["fake_cap"] = FakeProvider(good)
        await st1.ai_engine.run("market_summary", provider_name="fake_cap", force=True)
        with pytest.raises(AppError) as ei2:
            await st1.ai_engine.run("market_summary", provider_name="fake_cap", force=True)
        assert ei2.value.code == "AI_BUDGET_EXCEEDED" and ei2.value.status_code == 429
        assert st1.ai_engine.status()["calls_today"] == 1
    finally:
        st1.db.close()
    # cost budget exhausted (pre-seed a cost report row) → external LLM blocked, rule-based still works
    s2 = make_settings(tmp_path / "d2", ai_daily_budget_usd=0.00001)
    st2 = build_state(s2)
    try:
        _setup(st2)
        from app.storage.models import AiReport
        from app.core.clock import iso
        with st2.db.session() as se:
            se.add(AiReport(id="seed", provider="fake", model="x", report_type="daily", inst_id="", trigger="seed", input_snapshot_id="x", output_json="{}", cost_usd="0.0001", created_at=iso()))
            se.commit()
        good = '{"summary": "ok summary text", "conclusions": ["c"], "confidence": "low"}'
        st2.ai_engine.providers["fake_cost"] = FakeProvider(good)
        with pytest.raises(AppError) as ei3:
            await st2.ai_engine.run("market_summary", provider_name="fake_cost")
        assert ei3.value.code == "AI_BUDGET_EXCEEDED"
        rep_rule = await st2.ai_engine.run("market_summary")
        assert rep_rule["provider"] == "rule-based"
    finally:
        st2.db.close()


async def test_ai_status_reports_unconfigured_llm_and_rule_based_note(tmp_path, monkeypatch):
    monkeypatch.delenv("QUANT_AI_API_KEY", raising=False)
    s = make_settings(tmp_path / "d", ai_base_url="https://api.example.com/v1", ai_model="gpt-x")
    st = build_state(s)
    try:
        status = st.ai_engine.status()
        assert status["provider"] == "rule-based" and status["llm_configured"] is False
        assert "非大模型" in status["mode_note"] or "rule-based" in status["mode_note"]
    finally:
        st.db.close()


async def test_openai_provider_parses_usage_and_cost():
    def handler(request):
        assert request.url.path.endswith("/chat/completions")
        body = __import__("json").loads(request.content)
        assert body["model"] == "test-model" and body["messages"][0]["role"] == "system"
        return __import__("httpx").Response(200, json={
            "choices": [{"message": {"content": "```json\n{\"summary\": \"ok\", \"conclusions\": [\"c\"]}\n```"}}],
            "usage": {"prompt_tokens": 1000, "completion_tokens": 500}, "model": "test-model-2026"})

    import httpx
    from decimal import Decimal
    prov = OpenAICompatibleProvider("https://llm.example.com/v1", "sk-test", "test-model", transport=httpx.MockTransport(handler), price_in_per_1m=Decimal("1"), price_out_per_1m=Decimal("2"))
    out = await prov.generate("system", "user", 100)
    assert __import__("json").loads(out["text"])["summary"] == "ok"   # fenced code block stripped
    assert out["model"] == "test-model-2026"
    # cost = 1000/1e6*1 + 500/1e6*2 = 0.001 + 0.001 = 0.002
    assert Decimal(out["cost_usd"]) == Decimal("0.002")


async def test_rule_based_provider_is_offline_deterministic():
    p = RuleBasedProvider()
    assert p.model == "rule-based-v1" and p.name == "rule-based"
    # the offline provider is never called as an external model; the engine builds its output from the snapshot
    with pytest.raises(RuntimeError):
        await p.generate("sys", "user", 100)
