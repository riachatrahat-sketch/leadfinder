"""Test helpers: a fake HTTP session and a container wired with fakes."""
from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any, Callable

FIXTURES = Path(__file__).with_name("fixtures")


def fixture(name: str) -> Any:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


class FakeResponse:
    def __init__(self, status_code: int = 200, json_data: Any = None, text: str = "",
                 headers: dict | None = None):
        self.status_code = status_code
        self._json = json_data
        self.text = text if text else (json.dumps(json_data) if json_data is not None else "")
        self.headers = headers or {"Content-Type": "application/json" if json_data is not None else "text/html"}

    def json(self):
        if self._json is None:
            raise ValueError("no json")
        return self._json


class FakeSession:
    """Routes requests to a handler: handler(method, url, params, json) -> FakeResponse."""

    def __init__(self, handler: Callable[..., FakeResponse]):
        self.handler = handler
        self.calls: list[dict] = []

    def _do(self, method, url, params=None, json=None, **_):
        self.calls.append({"method": method, "url": url, "params": dict(params or {}), "json": json})
        return self.handler(method, url, params or {}, json)

    def get(self, url, params=None, **kw):
        return self._do("GET", url, params=params, **kw)

    def post(self, url, params=None, json=None, **kw):
        return self._do("POST", url, params=params, json=json, **kw)


def temp_db_path() -> str:
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    os.unlink(path)
    return path
