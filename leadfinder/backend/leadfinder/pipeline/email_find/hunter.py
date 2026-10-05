"""Email finder provider: Hunter.io Domain Search (paid, uses credits).

https://hunter.io/api-documentation/v2#domain-search
"""
from __future__ import annotations

from leadfinder.domain import FoundEmail
from leadfinder.pipeline.email_find.base import EmailFinderError, EmailFinderProvider
from leadfinder.pipeline.normalize import normalize_email


class HunterProvider(EmailFinderProvider):
    name = "hunter"
    paid = True
    URL = "https://api.hunter.io/v2/domain-search"

    def __init__(self, session, api_key: str, limit: int = 10, timeout: float = 20.0):
        self.session = session
        self.api_key = api_key
        self.limit = limit
        self.timeout = timeout

    def is_configured(self) -> bool:
        return bool(self.api_key)

    def find(self, domain: str, website: str | None) -> list[FoundEmail]:
        resp = self.session.get(self.URL, params={"domain": domain, "api_key": self.api_key,
                                                  "limit": self.limit}, timeout=self.timeout)
        try:
            payload = resp.json()
        except ValueError as exc:
            raise EmailFinderError(f"Hunter returned invalid JSON (HTTP {resp.status_code})") from exc
        if resp.status_code >= 400 or payload.get("errors"):
            details = "; ".join(e.get("details", str(e)) for e in payload.get("errors", [])) or resp.status_code
            raise EmailFinderError(f"Hunter error: {details}")
        out: list[FoundEmail] = []
        for item in (payload.get("data") or {}).get("emails") or []:
            email = normalize_email(item.get("value"))
            if email:
                out.append(FoundEmail(email, self.name, confidence=item.get("confidence"),
                                      is_personal=item.get("type") == "personal"))
        # Highest confidence first
        out.sort(key=lambda f: -(f.confidence or 0))
        return out
