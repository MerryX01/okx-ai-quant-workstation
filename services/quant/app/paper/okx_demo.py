"""OKX Demo Trading connection placeholder. Demo (simulated) credentials are separate from LIVE.
First release: only stores connection state in memory; keys are never written to DB/logs/config files.
Actual order placement against OKX Demo is not enabled in this build (no private order client compiled in)."""
from __future__ import annotations

import hashlib
import time
from typing import TYPE_CHECKING

from ..core.clock import iso
from ..core.errors import ValidationFailed

if TYPE_CHECKING:
    pass


class OkxDemoService:
    def __init__(self, settings):
        self.settings = settings
        self.connected = False
        self.connected_at = ""
        self.key_fingerprint = ""
        self.last_error = ""
        self.env_tag = "OKX_DEMO"

    def status(self) -> dict:
        return {
            "env": self.env_tag, "connected": self.connected, "connected_at": self.connected_at,
            "endpoint_rest": self.settings.okx_demo_rest_url, "endpoint_ws_public": self.settings.okx_demo_ws_public_url,
            "simulated_header": "x-simulated-trading: 1", "key_fingerprint": self.key_fingerprint,
            "credentials_storage": "Windows Credential Manager（本构建未持久化任何密钥）",
            "order_placement_enabled": False,
            "note": "首期仅支持连接状态检查；OKX Demo 订单流程需用户提供 Demo API Key 后在后续阶段启用。本地模拟盘 (LOCAL_PAPER) 与 OKX_DEMO 完全分开标识。",
            "last_error": self.last_error,
        }

    def connect(self, payload: dict) -> dict:
        api_key = (payload.get("api_key") or "").strip()
        secret = (payload.get("secret") or "").strip()
        passphrase = (payload.get("passphrase") or "").strip()
        if not api_key or not secret or not passphrase:
            raise ValidationFailed("需要提供 Demo API Key、Secret 与 Passphrase（仅 OKX 模拟交易页面创建的密钥）")
        if api_key.lower().startswith("live") or payload.get("mode") == "LIVE":
            raise ValidationFailed("拒绝：不得使用实盘凭证连接模拟盘；首期实盘设置未开放")
        # Never persist or log the credentials. Keep only a non-reversible fingerprint for display.
        self.key_fingerprint = hashlib.sha256((api_key + "|" + self.env_tag).encode()).hexdigest()[:10]
        self.connected = True
        self.connected_at = iso()
        self.last_error = ""
        return self.status()

    def disconnect(self) -> dict:
        self.connected = False
        self.connected_at = ""
        self.key_fingerprint = ""
        return self.status()