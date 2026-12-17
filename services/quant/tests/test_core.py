from __future__ import annotations

import pytest

from app.config import Settings
from app.core.decimals import D, fmt, fmt_step, round_down_to_step, round_nearest_to_step, step_decimals
from app.core.logging_setup import redact
from app.exchange.okx_models import is_in_initial_universe, normalize_candle, normalize_instrument, normalize_ticker, normalize_books
from app.storage.db import Database


# ---------------- decimals ----------------
def test_decimal_rounding_and_steps():
    assert round_down_to_step(D("1.2399"), D("0.01")) == D("1.23")
    assert round_down_to_step(D("0.009999"), D("0.001")) == D("0.009")
    assert round_nearest_to_step(D("1.235"), D("0.01")) == D("1.24")
    assert step_decimals("0.0001") == 4
    assert fmt_step(D("104.123456"), D("0.01")) == "104.12"
    assert fmt(D("1.500000"), 4) == "1.5"
    assert fmt(D("0"), 4) == "0"
    with pytest.raises(ValueError):
        D("abc")
    with pytest.raises(ValueError):
        round_down_to_step(D("1"), D("0"))


# ---------------- okx models ----------------
def test_instrument_filter_rules():
    def inst(**kw):
        return normalize_instrument({"instId": "X", "instType": "SPOT", "state": "live", "tickSz": "0.01", "lotSz": "0.001", "minSz": "1", **kw})

    assert is_in_initial_universe(inst(instType="SPOT", quoteCcy="USDT", baseCcy="BTC"))
    assert not is_in_initial_universe(inst(instType="SPOT", quoteCcy="USDC", baseCcy="BTC"))
    assert not is_in_initial_universe(inst(instType="SPOT", quoteCcy="USDT", state="suspend"))
    assert not is_in_initial_universe(inst(instType="SPOT", quoteCcy="USDT", state="preopen"))
    assert is_in_initial_universe(inst(instType="SWAP", settleCcy="USDT", ctVal="0.01", ctValCcy="BTC"))
    assert not is_in_initial_universe(inst(instType="SWAP", settleCcy="USDC"))
    assert not is_in_initial_universe(inst(instType="SWAP", settleCcy="USDT", state="suspend"))
    assert not is_in_initial_universe(inst(instType="FUTURES", settleCcy="USDT"))
    assert not is_in_initial_universe(inst(instType="OPTION", settleCcy="USDT"))


def test_ticker_normalization_spot_vs_swap():
    raw = {"instId": "BTC-USDT", "last": "100", "lastSz": "0.1", "askPx": "100.1", "askSz": "2", "bidPx": "99.9", "bidSz": "3", "open24h": "90",
           "high24h": "110", "low24h": "80", "vol24h": "50", "volCcy24h": "5000", "ts": "1735689600000"}
    spot = normalize_ticker(raw, "SPOT")
    assert spot["vol_base_24h"] == "50"
    assert spot["turnover_24h"] == "5000"
    assert float(spot["spread"]) == pytest.approx(0.2)
    assert float(spot["spread_bps"]) == pytest.approx(20.0, abs=0.01)
    swap = normalize_ticker({**raw, "instId": "BTC-USDT-SWAP"}, "SWAP")
    assert swap["vol_base_24h"] == "5000"      # volCcy24h is base volume for derivatives
    assert float(swap["turnover_24h"]) == 500000.0  # base volume * last
    assert swap["raw"]["vol24h"] == "50"


def test_candle_normalization_short_rows():
    full = normalize_candle(["1735689600000", "1", "2", "0.5", "1.5", "10", "15", "22.5", "1"])
    assert full["ts"] == 1735689600000 and full["confirm"] == 1 and full["volume_quote"] == "22.5"
    short = normalize_candle(["1735689600000", "1", "2", "0.5", "1.5", "10"])
    assert short["confirm"] == 1 and short["volume_quote"] == ""


def test_books_normalization():
    b = normalize_books({"ts": "1", "bids": [["100", "2", "0", "3"]], "asks": [["101", "1", "0", "1"]]})
    assert b["bids"] == [["100", "2"]] and b["asks"] == [["101", "1"]]


# ---------------- logging redaction ----------------
def test_log_redaction():
    s = "api_key=abc123secret Authorization: Bearer tok.en-123 passphrase: mypass OK-ACCESS-KEY: ok-access-xyz"
    r = redact(s)
    assert "abc123secret" not in r
    assert "tok.en-123" not in r
    assert "mypass" not in r
    assert "ok-access-xyz" not in r


# ---------------- config ----------------
def test_settings_refuses_non_loopback():
    with pytest.raises(ValueError):
        Settings(host="0.0.0.0", data_dir="/tmp/x")
    with pytest.raises(ValueError):
        Settings(host="192.168.1.10", data_dir="/tmp/x")


def test_live_hard_switch_false():
    from app.live.approval import LIVE_TRADING_ENABLED
    from app.config import LIVE_TRADING_ENABLED_HARD
    assert LIVE_TRADING_ENABLED is False
    assert LIVE_TRADING_ENABLED_HARD is False


# ---------------- database migrations & backup ----------------
def test_db_migration_backup_restore(tmp_path):
    db = Database(tmp_path / "d")
    with db.engine.connect() as c:
        rows = c.exec_driver_sql("SELECT version, name FROM schema_migrations").fetchall()
    assert rows == [(1, "initial schema")]
    # idempotent reopen
    db.close()
    db2 = Database(tmp_path / "d")
    with db2.engine.connect() as c:
        assert c.exec_driver_sql("SELECT COUNT(*) FROM schema_migrations").scalar() == 1
        assert c.exec_driver_sql("PRAGMA journal_mode").scalar().lower() == "wal"
    backup = db2.backup("test")
    assert backup.exists() and backup.stat().st_size > 0
    assert any(b["name"] == backup.name for b in db2.list_backups())
    # mutate then restore
    with db2.engine.begin() as c:
        c.exec_driver_sql("INSERT INTO settings_kv(key, value_json, updated_at) VALUES ('k1','{}','now')")
    db2.close()
    db3 = Database(tmp_path / "d")
    db3.restore(backup.name)
    db4 = Database(tmp_path / "d")
    with db4.engine.connect() as c:
        assert c.exec_driver_sql("SELECT COUNT(*) FROM settings_kv WHERE key='k1'").scalar() == 0
    db4.close()
def test_parquet_store_concurrent_saves(tmp_path):
    """Regression: background candle sync + backtest history download share partitions concurrently (WinError 183)."""
    from concurrent.futures import ThreadPoolExecutor
    from app.storage.parquet_store import ParquetStore
    from tests.helpers import gen_candles
    st = ParquetStore(tmp_path)
    rows = gen_candles(200)
    with ThreadPoolExecutor(8) as ex:
        list(ex.map(lambda i: st.save_candles("BTC-USDT", "1H", rows), range(8)))
    df = st.load_candles("BTC-USDT", "1H")
    assert len(df) == 200
    assert not list((tmp_path / "candles").rglob("*.tmp.parquet"))
