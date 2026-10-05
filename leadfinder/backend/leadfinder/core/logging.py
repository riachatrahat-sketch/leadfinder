"""Structured (JSON) logging with secret and e-mail masking."""
from __future__ import annotations

import json
import logging
import re
import sys
from datetime import datetime, timezone

_EMAIL = re.compile(r"\b([A-Za-z0-9._%+\-])[A-Za-z0-9._%+\-]*@([A-Za-z0-9.\-]+\.[A-Za-z]{2,})\b")
_SECRETS = re.compile(r"(api_key|apikey|token|secret|password|authorization)(['\"]?\s*[:=]\s*['\"]?)([^\s'\"&,}]+)",
                      re.IGNORECASE)


def mask(text: str) -> str:
    text = _SECRETS.sub(lambda m: f"{m.group(1)}{m.group(2)}***", text)
    return _EMAIL.sub(lambda m: f"{m.group(1)}***@{m.group(2)}", text)


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "ts": datetime.fromtimestamp(record.created, timezone.utc).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "msg": mask(record.getMessage()),
        }
        for key in ("workspace_id", "job_id", "request_id", "user_id"):
            if hasattr(record, key):
                payload[key] = getattr(record, key)
        if record.exc_info:
            payload["error"] = mask(self.formatException(record.exc_info))
        return json.dumps(payload, ensure_ascii=False)


def setup_logging(level: str = "INFO") -> None:
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(level)
    for noisy in ("urllib3", "uvicorn.access"):
        logging.getLogger(noisy).setLevel("WARNING")
