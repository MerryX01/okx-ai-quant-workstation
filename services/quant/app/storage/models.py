from __future__ import annotations

from sqlalchemy import Boolean, Float, ForeignKey, Integer, String, Text, UniqueConstraint, Index
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class Instrument(Base):
    __tablename__ = "instruments"
    inst_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    inst_type: Mapped[str] = mapped_column(String(16), index=True)
    base_ccy: Mapped[str] = mapped_column(String(32), default="")
    quote_ccy: Mapped[str] = mapped_column(String(32), default="")
    settle_ccy: Mapped[str] = mapped_column(String(32), default="")
    state: Mapped[str] = mapped_column(String(24), default="")
    tick_sz: Mapped[str] = mapped_column(String(32), default="")
    lot_sz: Mapped[str] = mapped_column(String(32), default="")
    min_sz: Mapped[str] = mapped_column(String(32), default="")
    ct_val: Mapped[str] = mapped_column(String(32), default="")
    ct_mult: Mapped[str] = mapped_column(String(32), default="1")
    ct_val_ccy: Mapped[str] = mapped_column(String(32), default="")
    list_time: Mapped[str] = mapped_column(String(32), default="")
    tradable: Mapped[bool] = mapped_column(Boolean, default=True)
    in_universe: Mapped[bool] = mapped_column(Boolean, default=True)
    meta_json: Mapped[str] = mapped_column(Text, default="{}")
    last_sync_at: Mapped[str] = mapped_column(String(40), default="")
    updated_at: Mapped[str] = mapped_column(String(40), default="")


class Watchlist(Base):
    __tablename__ = "watchlists"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(64), unique=True)
    created_at: Mapped[str] = mapped_column(String(40), default="")


class WatchlistItem(Base):
    __tablename__ = "watchlist_items"
    __table_args__ = (UniqueConstraint("watchlist_id", "inst_id", name="uq_watch_inst"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    watchlist_id: Mapped[int] = mapped_column(Integer, ForeignKey("watchlists.id", ondelete="CASCADE"), index=True)
    inst_id: Mapped[str] = mapped_column(String(64), index=True)
    priority: Mapped[int] = mapped_column(Integer, default=0)
    note: Mapped[str] = mapped_column(String(500), default="")
    created_at: Mapped[str] = mapped_column(String(40), default="")


class MarketSnapshot(Base):
    __tablename__ = "market_snapshots"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    inst_id: Mapped[str] = mapped_column(String(64), index=True)
    ts: Mapped[str] = mapped_column(String(40), default="")
    last: Mapped[str] = mapped_column(String(48), default="")
    bid_px: Mapped[str] = mapped_column(String(48), default="")
    ask_px: Mapped[str] = mapped_column(String(48), default="")
    vol_24h: Mapped[str] = mapped_column(String(48), default="")
    quality: Mapped[str] = mapped_column(String(32), default="OK")
    payload_json: Mapped[str] = mapped_column(Text, default="{}")


class AnomalyEvent(Base):
    __tablename__ = "anomaly_events"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    inst_id: Mapped[str] = mapped_column(String(64), index=True)
    event_type: Mapped[str] = mapped_column(String(48), index=True)
    severity: Mapped[str] = mapped_column(String(16), default="LOW")
    payload_json: Mapped[str] = mapped_column(Text, default="{}")
    created_at: Mapped[str] = mapped_column(String(40), default="", index=True)


class FeatureSnapshot(Base):
    __tablename__ = "feature_snapshots"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    inst_id: Mapped[str] = mapped_column(String(64), index=True)
    timeframe: Mapped[str] = mapped_column(String(8), index=True)
    ts: Mapped[str] = mapped_column(String(40), default="")
    features_json: Mapped[str] = mapped_column(Text, default="{}")
    version: Mapped[str] = mapped_column(String(24), default="fv1")


class StrategyDefinition(Base):
    __tablename__ = "strategy_definitions"
    strategy_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(120), default="")
    description: Mapped[str] = mapped_column(Text, default="")
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[str] = mapped_column(String(40), default="")


class StrategyVersion(Base):
    __tablename__ = "strategy_versions"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    strategy_id: Mapped[str] = mapped_column(String(64), index=True)
    version: Mapped[str] = mapped_column(String(24), default="0.1.0")
    config_json: Mapped[str] = mapped_column(Text, default="{}")
    code_hash: Mapped[str] = mapped_column(String(64), default="")
    created_at: Mapped[str] = mapped_column(String(40), default="")


class StrategyState(Base):
    __tablename__ = "strategy_states"
    strategy_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    status: Mapped[str] = mapped_column(String(16), default="paused")
    active_version_id: Mapped[int] = mapped_column(Integer, default=0)
    timeframe: Mapped[str] = mapped_column(String(8), default="1H")
    inst_ids_json: Mapped[str] = mapped_column(Text, default="[]")
    updated_at: Mapped[str] = mapped_column(String(40), default="")


class StrategySignal(Base):
    __tablename__ = "strategy_signals"
    signal_id: Mapped[str] = mapped_column(String(48), primary_key=True)
    strategy_id: Mapped[str] = mapped_column(String(64), index=True)
    strategy_version: Mapped[str] = mapped_column(String(24), default="")
    strategy_version_id: Mapped[int] = mapped_column(Integer, default=0)
    inst_id: Mapped[str] = mapped_column(String(64), index=True)
    inst_type: Mapped[str] = mapped_column(String(16), default="SPOT")
    timeframe: Mapped[str] = mapped_column(String(8), default="1H")
    direction: Mapped[str] = mapped_column(String(8), default="LONG")
    signal_type: Mapped[str] = mapped_column(String(24), default="ENTRY_CANDIDATE")
    signal_json: Mapped[str] = mapped_column(Text, default="{}")
    status: Mapped[str] = mapped_column(String(16), default="NEW", index=True)
    created_at: Mapped[str] = mapped_column(String(40), default="", index=True)
    valid_until: Mapped[str] = mapped_column(String(40), default="")


class BacktestRun(Base):
    __tablename__ = "backtest_runs"
    id: Mapped[str] = mapped_column(String(48), primary_key=True)
    strategy_id: Mapped[str] = mapped_column(String(64), default="")
    strategy_version: Mapped[str] = mapped_column(String(24), default="")
    strategy_version_id: Mapped[int] = mapped_column(Integer, default=0)
    inst_id: Mapped[str] = mapped_column(String(64), default="")
    inst_type: Mapped[str] = mapped_column(String(16), default="SPOT")
    bar: Mapped[str] = mapped_column(String(8), default="1H")
    start_ts: Mapped[str] = mapped_column(String(40), default="")
    end_ts: Mapped[str] = mapped_column(String(40), default="")
    params_json: Mapped[str] = mapped_column(Text, default="{}")
    status: Mapped[str] = mapped_column(String(16), default="queued")
    progress: Mapped[float] = mapped_column(Float, default=0.0)
    error: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[str] = mapped_column(String(40), default="")
    finished_at: Mapped[str] = mapped_column(String(40), default="")


class BacktestMetric(Base):
    __tablename__ = "backtest_metrics"
    backtest_id: Mapped[str] = mapped_column(String(48), ForeignKey("backtest_runs.id", ondelete="CASCADE"), primary_key=True)
    metrics_json: Mapped[str] = mapped_column(Text, default="{}")
    trades_json: Mapped[str] = mapped_column(Text, default="[]")
    equity_json: Mapped[str] = mapped_column(Text, default="[]")


class PaperAccount(Base):
    __tablename__ = "paper_accounts"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(120), default="")
    strategy_id: Mapped[str] = mapped_column(String(64), default="manual")
    initial_balance: Mapped[str] = mapped_column(String(48), default="10000")
    currency: Mapped[str] = mapped_column(String(16), default="USDT")
    created_at: Mapped[str] = mapped_column(String(40), default="")


class PaperOrder(Base):
    __tablename__ = "paper_orders"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    account_id: Mapped[int] = mapped_column(Integer, ForeignKey("paper_accounts.id", ondelete="CASCADE"), index=True)
    client_order_id: Mapped[str] = mapped_column(String(64), unique=True)
    strategy_id: Mapped[str] = mapped_column(String(64), default="")
    signal_id: Mapped[str] = mapped_column(String(48), default="")
    inst_id: Mapped[str] = mapped_column(String(64), index=True)
    inst_type: Mapped[str] = mapped_column(String(16), default="SPOT")
    side: Mapped[str] = mapped_column(String(8), default="BUY")
    ord_type: Mapped[str] = mapped_column(String(16), default="market")
    price: Mapped[str] = mapped_column(String(48), default="")
    size: Mapped[str] = mapped_column(String(48), default="")
    notional: Mapped[str] = mapped_column(String(48), default="")
    status: Mapped[str] = mapped_column(String(16), default="NEW", index=True)
    reduce_only: Mapped[bool] = mapped_column(Boolean, default=False)
    reason: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[str] = mapped_column(String(40), default="")
    updated_at: Mapped[str] = mapped_column(String(40), default="")


class PaperFill(Base):
    __tablename__ = "paper_fills"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    order_id: Mapped[int] = mapped_column(Integer, ForeignKey("paper_orders.id", ondelete="CASCADE"), index=True)
    account_id: Mapped[int] = mapped_column(Integer, index=True)
    fill_price: Mapped[str] = mapped_column(String(48), default="")
    fill_size: Mapped[str] = mapped_column(String(48), default="")
    fee: Mapped[str] = mapped_column(String(48), default="")
    fee_ccy: Mapped[str] = mapped_column(String(16), default="USDT")
    liquidity: Mapped[str] = mapped_column(String(12), default="taker")
    realized_pnl: Mapped[str] = mapped_column(String(48), default="")
    cash_delta: Mapped[str] = mapped_column(String(48), default="0")
    note: Mapped[str] = mapped_column(String(120), default="")
    ts: Mapped[str] = mapped_column(String(40), default="")


class PaperPosition(Base):
    __tablename__ = "paper_positions"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    account_id: Mapped[int] = mapped_column(Integer, ForeignKey("paper_accounts.id", ondelete="CASCADE"), index=True)
    inst_id: Mapped[str] = mapped_column(String(64), index=True)
    inst_type: Mapped[str] = mapped_column(String(16), default="SPOT")
    side: Mapped[str] = mapped_column(String(8), default="LONG")
    size: Mapped[str] = mapped_column(String(48), default="0")
    entry_price: Mapped[str] = mapped_column(String(48), default="")
    leverage: Mapped[str] = mapped_column(String(16), default="1")
    margin: Mapped[str] = mapped_column(String(48), default="0")
    stop_loss: Mapped[str] = mapped_column(String(48), default="")
    take_profit: Mapped[str] = mapped_column(String(48), default="")
    opened_at: Mapped[str] = mapped_column(String(40), default="")
    updated_at: Mapped[str] = mapped_column(String(40), default="")
    meta_json: Mapped[str] = mapped_column(Text, default="{}")


class RiskEvent(Base):
    __tablename__ = "risk_events"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    level: Mapped[str] = mapped_column(String(16), default="INFO")
    rule_id: Mapped[str] = mapped_column(String(64), default="")
    message: Mapped[str] = mapped_column(Text, default="")
    payload_json: Mapped[str] = mapped_column(Text, default="{}")
    created_at: Mapped[str] = mapped_column(String(40), default="", index=True)


class AiReport(Base):
    __tablename__ = "ai_reports"
    id: Mapped[str] = mapped_column(String(48), primary_key=True)
    provider: Mapped[str] = mapped_column(String(48), default="")
    model: Mapped[str] = mapped_column(String(80), default="")
    report_type: Mapped[str] = mapped_column(String(32), default="")
    inst_id: Mapped[str] = mapped_column(String(64), default="", index=True)
    trigger: Mapped[str] = mapped_column(String(32), default="manual")
    input_snapshot_id: Mapped[str] = mapped_column(String(64), default="")
    output_json: Mapped[str] = mapped_column(Text, default="{}")
    cost_usd: Mapped[str] = mapped_column(String(24), default="0")
    created_at: Mapped[str] = mapped_column(String(40), default="", index=True)


class SystemLog(Base):
    __tablename__ = "system_logs"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    module: Mapped[str] = mapped_column(String(48), default="")
    level: Mapped[str] = mapped_column(String(12), default="INFO")
    message: Mapped[str] = mapped_column(Text, default="")
    context_json: Mapped[str] = mapped_column(Text, default="{}")
    created_at: Mapped[str] = mapped_column(String(40), default="")


class AuditEvent(Base):
    __tablename__ = "audit_events"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    actor: Mapped[str] = mapped_column(String(48), default="user")
    action: Mapped[str] = mapped_column(String(64), default="")
    target: Mapped[str] = mapped_column(String(120), default="")
    before_json: Mapped[str] = mapped_column(Text, default="null")
    after_json: Mapped[str] = mapped_column(Text, default="null")
    created_at: Mapped[str] = mapped_column(String(40), default="", index=True)


class LiveProposal(Base):
    __tablename__ = "live_proposals"
    id: Mapped[str] = mapped_column(String(48), primary_key=True)
    strategy_id: Mapped[str] = mapped_column(String(64), default="")
    inst_id: Mapped[str] = mapped_column(String(64), default="")
    inst_type: Mapped[str] = mapped_column(String(16), default="SPOT")
    side: Mapped[str] = mapped_column(String(8), default="BUY")
    ord_type: Mapped[str] = mapped_column(String(16), default="limit")
    price: Mapped[str] = mapped_column(String(48), default="")
    size: Mapped[str] = mapped_column(String(48), default="")
    sheet_json: Mapped[str] = mapped_column(Text, default="{}")
    status: Mapped[str] = mapped_column(String(24), default="PENDING")
    created_at: Mapped[str] = mapped_column(String(40), default="")
    expires_at: Mapped[str] = mapped_column(String(40), default="")
    decided_at: Mapped[str] = mapped_column(String(40), default="")


class SettingKV(Base):
    __tablename__ = "settings_kv"
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value_json: Mapped[str] = mapped_column(Text, default="{}")
    updated_at: Mapped[str] = mapped_column(String(40), default="")


Index("ix_signals_strat_created", StrategySignal.strategy_id, StrategySignal.created_at)
Index("ix_anomaly_inst_created", AnomalyEvent.inst_id, AnomalyEvent.created_at)