from __future__ import annotations

import json
import logging
import re
import sys
from datetime import datetime, timezone

_SECRET_PATTERNS = [
    # Bearer/X-API-Token credentials first so the generic key=value rule does not stop at the scheme word
    re.compile(r"(?i)bearer\s+[a-z0-9._\-]+"),
    re.compile(r"(?i)(api[_-]?key|secret|passphrase|authorization|x-api-token|ok-access-[a-z-]+|ok-secret-[a-z-]+)\s*[:=]\s*\S+"),
    re.compile(r"(?i)ok-access-[a-z0-9-]+"),
    re.compile(r"(?i)ok-secret-[a-z0-9-]+"),
]


def redact(text: str) -> str:
    out = text
    for pat in _SECRET_PATTERNS:
        out = pat.sub(lambda m: m.group(0).split(":")[0].split("=")[0] + ": [REDACTED]" if (":" in m.group(0) or "=" in m.group(0)) else "[REDACTED]", out)
    return out


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
            "level": record.levelname,
            "logger": record.name,
            "message": redact(record.getMessage()),
        }
        extra = getattr(record, "context", None)
        if extra:
            payload["context"] = json.loads(redact(json.dumps(extra, ensure_ascii=False, default=str)))
        if record.exc_info:
            payload["exc"] = redact(self.formatException(record.exc_info))
        return json.dumps(payload, ensure_ascii=False)


def setup_logging(level: str = "INFO") -> None:
    root = logging.getLogger()
    root.setLevel(level.upper())
    for h in list(root.handlers):
        root.removeHandler(h)
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    root.addHandler(handler)
    logging.getLogger("uvicorn.access").setLevel(logging.WARNING)