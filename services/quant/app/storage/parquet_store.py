from __future__ import annotations

import logging
import os
import threading
import uuid
from pathlib import Path

import pandas as pd

log = logging.getLogger(__name__)

CANDLE_COLUMNS = ["ts", "open", "high", "low", "close", "volume", "volume_ccy", "volume_quote", "confirm"]

# Per-file re-entrant locks: background candle sync and backtest history downloads can hit the same
# inst_id/bar concurrently (asyncio.to_thread) — read-modify-write must be serialized per partition.
_PATH_LOCKS: dict[str, threading.RLock] = {}
_PATH_LOCKS_GUARD = threading.Lock()


def _lock_for(p: Path) -> threading.RLock:
    key = str(p)
    with _PATH_LOCKS_GUARD:
        lk = _PATH_LOCKS.get(key)
        if lk is None:
            lk = threading.RLock()
            _PATH_LOCKS[key] = lk
        return lk


def _mkdirs(p: Path) -> None:
    # Windows: concurrent mkdir(parents=True, exist_ok=True) can still raise FileExistsError (WinError 183)
    try:
        p.mkdir(parents=True, exist_ok=True)
    except FileExistsError:
        pass


class ParquetStore:
    """Historical candle archive partitioned by inst_id / bar. Canonical rows are oldest -> newest."""

    def __init__(self, data_dir: Path):
        self.root = Path(data_dir) / "candles"
        _mkdirs(self.root)

    def path_for(self, inst_id: str, bar: str) -> Path:
        safe_inst = inst_id.replace("/", "_")
        return self.root / f"inst_id={safe_inst}" / f"bar={bar}" / "data.parquet"

    def save_candles(self, inst_id: str, bar: str, rows: list[dict]) -> int:
        if not rows:
            return 0
        p = self.path_for(inst_id, bar)
        with _lock_for(p):
            return self._save_locked(p, rows)

    @staticmethod
    def _clean(df: pd.DataFrame) -> pd.DataFrame:
        """Project to canonical columns only.

        IMPORTANT: the hive-style path (inst_id=.../bar=.../data.parquet) makes pyarrow inject partition
        columns on read; if they leak back into the file, the next read fails with a dictionary-type
        schema conflict ("Unable to merge: Field inst_id has incompatible types"). Always strip them.
        """
        df = df[[c for c in CANDLE_COLUMNS if c in df.columns]].copy()
        for col in CANDLE_COLUMNS:
            if col not in df.columns:
                df[col] = None
        return df[CANDLE_COLUMNS]

    def _read(self, p: Path) -> pd.DataFrame:
        return self._clean(pd.read_parquet(p))

    def _save_locked(self, p: Path, rows: list[dict]) -> int:
        _mkdirs(p.parent)
        new_df = self._clean(pd.DataFrame(rows))
        if p.exists():
            try:
                old = self._read(p)
                df = pd.concat([old, new_df], ignore_index=True)
            except Exception as exc:  # corrupted / legacy schema file -> quarantine and rebuild
                log.warning("parquet read failed for %s: %s", p, exc)
                try:
                    p.rename(p.with_suffix(f".corrupt.{uuid.uuid4().hex[:8]}.parquet"))
                except OSError:
                    pass
                df = new_df
        else:
            df = new_df
        # stable dtypes so every rewrite keeps the same arrow schema
        df["ts"] = pd.to_numeric(df["ts"], errors="coerce")
        df = df.dropna(subset=["ts"])
        df["ts"] = df["ts"].astype("int64")
        for col in ("open", "high", "low", "close", "volume", "volume_ccy", "volume_quote"):
            df[col] = df[col].astype("string").fillna("")
        df["confirm"] = pd.to_numeric(df["confirm"], errors="coerce").fillna(1).astype("int64")
        before = len(df)
        df = df.drop_duplicates(subset=["ts"], keep="last").sort_values("ts").reset_index(drop=True)
        # unique temp name per writer + atomic replace (a fixed .tmp name races under concurrent saves)
        tmp = p.with_name(f"data.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp.parquet")
        df.to_parquet(tmp, index=False)
        try:
            for attempt in range(5):
                try:
                    os.replace(tmp, p)
                    break
                except PermissionError:
                    # Windows: a reader (pandas/pyarrow) may briefly hold the target open
                    if attempt == 4:
                        raise
                    threading.Event().wait(0.05 * (attempt + 1))
        finally:
            if tmp.exists():
                try:
                    tmp.unlink()
                except OSError:
                    pass
        return len(df) - before if len(df) > before else len(df)

    def load_candles(self, inst_id: str, bar: str, start_ms: int | None = None, end_ms: int | None = None) -> pd.DataFrame:
        p = self.path_for(inst_id, bar)
        with _lock_for(p):
            if not p.exists():
                return pd.DataFrame(columns=CANDLE_COLUMNS)
            try:
                df = self._read(p)
            except Exception as exc:
                log.warning("parquet load failed for %s: %s", p, exc)
                return pd.DataFrame(columns=CANDLE_COLUMNS)
        if start_ms is not None:
            df = df[df["ts"] >= start_ms]
        if end_ms is not None:
            df = df[df["ts"] <= end_ms]
        return df.sort_values("ts").reset_index(drop=True)

    def coverage(self, inst_id: str, bar: str) -> dict:
        p = self.path_for(inst_id, bar)
        with _lock_for(p):
            if not p.exists():
                return {"exists": False, "rows": 0, "start_ms": None, "end_ms": None}
            try:
                df = self._read(p)
            except Exception:
                return {"exists": False, "rows": 0, "start_ms": None, "end_ms": None, "corrupt": True}
        if df.empty:
            return {"exists": True, "rows": 0, "start_ms": None, "end_ms": None}
        return {"exists": True, "rows": int(len(df)), "start_ms": int(df["ts"].min()), "end_ms": int(df["ts"].max())}

    def list_archives(self) -> list[dict]:
        out = []
        for p in sorted(self.root.glob("inst_id=*/bar=*/data.parquet")):
            inst = p.parent.parent.name.split("=", 1)[1]
            bar = p.parent.name.split("=", 1)[1]
            try:
                df = pd.read_parquet(p, columns=["ts"])
                out.append({"inst_id": inst, "bar": bar, "rows": int(len(df)), "start_ms": int(df["ts"].min()) if len(df) else None, "end_ms": int(df["ts"].max()) if len(df) else None})
            except Exception:
                continue
        return out