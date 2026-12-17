"""Application settings. All secrets stay in memory / OS credential store, never in the repo."""
from __future__ import annotations

import os
import secrets
import sys
from dataclasses import dataclass, field
from pathlib import Path

# Hard invariant: first release never enables live trading. Not overridable by env.
LIVE_TRADING_ENABLED_HARD = False

PROJECT_ROOT = Path(__file__).resolve().parents[3]


def _default_frontend_dist() -> Path:
    """前端构建产物目录。

    - 源码运行：<repo>/apps/desktop/dist
    - PyInstaller sidecar 运行：打包时把 dist 作为 `frontend_dist` 数据目录放入，
      冻结后在 sys._MEIPASS/frontend_dist，Python 服务仍可独立托管 SPA 并注入令牌。
    """
    if getattr(sys, "frozen", False):
        base = Path(getattr(sys, "_MEIPASS", Path(sys.executable).resolve().parent))
        return base / "frontend_dist"
    return PROJECT_ROOT / "apps" / "desktop" / "dist"


def _bool_env(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


@dataclass
class Settings:
    data_dir: Path = field(default_factory=lambda: Path(os.environ.get("QUANT_DATA_DIR", str(PROJECT_ROOT / "data"))))
    host: str = "127.0.0.1"
    port: int = 8765
    api_token: str = ""
    log_level: str = "INFO"
    okx_base_url: str = "https://www.okx.com"
    okx_ws_public_url: str = "wss://ws.okx.com/ws/v5/public"
    okx_ws_business_url: str = "wss://ws.okx.com/ws/v5/business"
    okx_demo_rest_url: str = "https://www.okx.com"
    okx_demo_ws_public_url: str = "wss://wspap.okx.com:8443/ws/v5/public?brokerId=9999"
    okx_proxy: str = ""          # e.g. http://127.0.0.1:7897 ; empty = follow system/env proxy
    request_timeout: float = 15.0
    ws_heartbeat_interval: float = 20.0
    ws_max_channels_per_conn: int = 80
    ws_subscribe_batch: int = 20
    scan_interval_sec: float = 10.0
    watchlist_refresh_sec: float = 30.0
    anomaly_cooldown_sec: int = 300
    ai_enabled: bool = True
    ai_base_url: str = ""
    ai_model: str = "rule-based-v1"
    ai_timeout: float = 30.0
    ai_max_output_tokens: int = 800
    ai_daily_budget_usd: float = 1.0
    ai_daily_max_calls: int = 50
    frontend_dist: Path = field(default_factory=_default_frontend_dist)
    enable_background: bool = True
    paper_tick_sec: float = 5.0

    def __post_init__(self) -> None:
        if self.host not in ("127.0.0.1", "localhost", "::1"):
            raise ValueError("Local API must bind to loopback only (127.0.0.1)")
        self.data_dir = Path(self.data_dir)
        if not self.api_token:
            self.api_token = os.environ.get("QUANT_API_TOKEN") or secrets.token_urlsafe(32)

    @property
    def runtime_file(self) -> Path:
        return self.data_dir / "runtime.json"

    @property
    def db_path(self) -> Path:
        return self.data_dir / "quant.db"


def load_settings(**overrides) -> Settings:
    env = os.environ
    kwargs = dict(
        data_dir=Path(env.get("QUANT_DATA_DIR", str(PROJECT_ROOT / "data"))),
        port=int(env.get("QUANT_PORT", "8765")),
        log_level=env.get("QUANT_LOG_LEVEL", "INFO"),
        okx_proxy=env.get("QUANT_OKX_PROXY", ""),
        request_timeout=float(env.get("QUANT_OKX_TIMEOUT", "15")),
        ai_base_url=env.get("QUANT_AI_BASE_URL", ""),
        ai_model=env.get("QUANT_AI_MODEL", "rule-based-v1"),
        ai_daily_budget_usd=float(env.get("QUANT_AI_DAILY_BUDGET_USD", "1.0")),
        enable_background=_bool_env("QUANT_ENABLE_BACKGROUND", True),
        scan_interval_sec=float(env.get("QUANT_SCAN_INTERVAL", "10")),
    )
    kwargs.update(overrides)
    return Settings(**kwargs)