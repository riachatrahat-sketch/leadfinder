"""Outbound HTTP: retries with backoff for transient failures, and per-provider
rate limiting so we never exceed a vendor's limits."""
from __future__ import annotations

import threading
import time

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry


def build_session(user_agent: str = "LeadFinder/1.0") -> requests.Session:
    session = requests.Session()
    retry = Retry(
        total=3, connect=3, read=2, backoff_factor=1.5,
        status_forcelist=(429, 500, 502, 503, 504),
        allowed_methods=frozenset({"GET", "HEAD"}),     # never auto-retry POSTs (could double-bill)
        respect_retry_after_header=True, raise_on_status=False,
    )
    adapter = HTTPAdapter(max_retries=retry, pool_connections=20, pool_maxsize=40)
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    session.headers["User-Agent"] = user_agent
    return session


class RateLimiter:
    """Token bucket: at most `rate` calls per `per` seconds (thread-safe, blocking)."""

    def __init__(self, rate: float, per: float = 1.0):
        self.capacity = max(rate, 1.0)
        self.tokens = self.capacity
        self.fill_rate = rate / per
        self.updated = time.monotonic()
        self.lock = threading.Lock()

    def acquire(self) -> None:
        while True:
            with self.lock:
                now = time.monotonic()
                self.tokens = min(self.capacity, self.tokens + (now - self.updated) * self.fill_rate)
                self.updated = now
                if self.tokens >= 1:
                    self.tokens -= 1
                    return
                wait = (1 - self.tokens) / self.fill_rate
            time.sleep(wait)


class RateLimitedSession:
    """Wraps a session so every call to one vendor goes through its limiter."""

    def __init__(self, session, limiter: RateLimiter):
        self.session = session
        self.limiter = limiter

    def get(self, url, **kw):
        self.limiter.acquire()
        return self.session.get(url, **kw)

    def post(self, url, **kw):
        self.limiter.acquire()
        return self.session.post(url, **kw)


class KeyedRateLimiter:
    """Non-blocking per-key limiter for incoming requests (API users, webhooks).
    In-memory: correct for one app instance (the default deployment)."""

    def __init__(self, per_minute: int):
        self.per_minute = per_minute
        self.buckets: dict[str, list[float]] = {}
        self.lock = threading.Lock()

    def allow(self, key: str) -> bool:
        now = time.monotonic()
        with self.lock:
            tokens, updated = self.buckets.get(key, (float(self.per_minute), now))
            tokens = min(float(self.per_minute), tokens + (now - updated) * self.per_minute / 60.0)
            if tokens < 1:
                self.buckets[key] = [tokens, now]
                return False
            self.buckets[key] = [tokens - 1, now]
            if len(self.buckets) > 50_000:
                self.buckets.clear()
            return True
