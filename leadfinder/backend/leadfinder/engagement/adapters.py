"""E-mail platform webhook adapters.

Each adapter turns one platform's payload into common `ParsedEvent`s. Adding a
platform (Lemlist, Brevo, …) = one new class + one line in ADAPTERS.

Open events are recognised and deliberately ignored: Apple Mail Privacy
Protection makes open tracking unreliable.
"""
from __future__ import annotations

import hashlib
import json
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from leadfinder.pipeline.normalize import normalize_email

IGNORED = "ignored"


@dataclass
class ParsedEvent:
    event_type: str                  # reply | click | site_visit | bounce | unsubscribe | complaint | ignored
    email: str | None
    occurred_at: datetime
    external_event_id: str
    campaign_ref: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)
    original_type: str | None = None


def parse_time(value: Any) -> datetime:
    if value in (None, ""):
        return datetime.now(timezone.utc)
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(value / 1000 if value > 1e12 else value, tz=timezone.utc)
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return datetime.now(timezone.utc)
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def stable_id(*parts: Any) -> str:
    """Platforms that send no event id: hash the fields that identify the event."""
    return hashlib.sha256(json.dumps(parts, default=str, sort_keys=True).encode()).hexdigest()[:32]


class PlatformAdapter(ABC):
    platform: str
    TYPE_MAP: dict[str, str] = {}

    def parse(self, payload: Any) -> list[ParsedEvent]:
        items = payload if isinstance(payload, list) else payload.get("events", [payload]) if isinstance(payload, dict) else []
        return [e for e in (self.parse_one(i) for i in items if isinstance(i, dict)) if e is not None]

    @abstractmethod
    def parse_one(self, item: dict[str, Any]) -> ParsedEvent | None: ...

    def map_type(self, raw: Any) -> str:
        key = str(raw or "").strip().lower()
        return self.TYPE_MAP.get(key, IGNORED)


class InstantlyAdapter(PlatformAdapter):
    """https://developer.instantly.ai/guides/webhook-events"""

    platform = "instantly"
    TYPE_MAP = {
        "reply_received": "reply", "lead_interested": "reply", "lead_meeting_booked": "reply",
        "lead_meeting_completed": "reply",
        "link_clicked": "click",
        "email_bounced": "bounce",
        "lead_unsubscribed": "unsubscribe",
        # email_sent, email_opened, auto_reply_received, lead_out_of_office, ... -> ignored
    }

    def parse_one(self, item):
        raw_type = item.get("event_type")
        email = normalize_email(item.get("lead_email") or item.get("email"))
        ts = item.get("timestamp")
        return ParsedEvent(
            event_type=self.map_type(raw_type), email=email, occurred_at=parse_time(ts),
            external_event_id=str(item.get("id") or stable_id(self.platform, raw_type, email, ts, item.get("campaign_id"))),
            campaign_ref=str(item["campaign_id"]) if item.get("campaign_id") else None,
            metadata={k: item[k] for k in ("campaign_name",) if item.get(k)}, original_type=str(raw_type or ""))


class SmartleadAdapter(PlatformAdapter):
    """https://api.smartlead.ai/api-reference/webhooks/events"""

    platform = "smartlead"
    TYPE_MAP = {
        "email_reply": "reply", "untracked_replies": "reply",
        "email_link_click": "click",
        "email_bounce": "bounce",
        "lead_unsubscribed": "unsubscribe",
    }
    TIME_FIELDS = ("event_timestamp", "time_replied", "time_clicked", "time_bounced", "time_unsubscribed", "time_sent")

    def parse_one(self, item):
        raw_type = item.get("event_type")
        email = normalize_email(item.get("to_email") or item.get("lead_email") or item.get("email"))
        ts = next((item[f] for f in self.TIME_FIELDS if item.get(f)), None)
        meta: dict[str, Any] = {}
        if item.get("link_clicked"):
            links = item["link_clicked"]
            meta["links"] = links[:5] if isinstance(links, list) else [str(links)]
        if item.get("lead_category"):
            meta["category"] = item.get("lead_category")
        return ParsedEvent(
            event_type=self.map_type(raw_type), email=email, occurred_at=parse_time(ts),
            external_event_id=str(item.get("id") or item.get("event_id") or
                                  stable_id(self.platform, raw_type, email, ts, item.get("campaign_id"),
                                            item.get("stats_id"), item.get("message_id"))),
            campaign_ref=str(item["campaign_id"]) if item.get("campaign_id") else None,
            metadata=meta, original_type=str(raw_type or ""))


class GenericAdapter(PlatformAdapter):
    """For site-visit trackers, Zapier/Make, or any tool you control:

    {"email": "jane@acme.com", "event": "site_visit", "occurred_at": "2026-10-01T10:00:00Z", "event_id": "abc"}
    """

    platform = "generic"
    TYPE_MAP = {
        "reply": "reply", "replied": "reply",
        "click": "click", "clicked": "click", "link_clicked": "click",
        "site_visit": "site_visit", "visit": "site_visit", "page_view": "site_visit", "pageview": "site_visit",
        "bounce": "bounce", "bounced": "bounce",
        "unsubscribe": "unsubscribe", "unsubscribed": "unsubscribe",
        "complaint": "complaint", "spam": "complaint", "spam_complaint": "complaint",
    }

    def parse_one(self, item):
        raw_type = item.get("event") or item.get("event_type") or item.get("type")
        email = normalize_email(item.get("email"))
        ts = item.get("occurred_at") or item.get("timestamp")
        return ParsedEvent(
            event_type=self.map_type(raw_type), email=email, occurred_at=parse_time(ts),
            external_event_id=str(item.get("event_id") or item.get("id") or stable_id(self.platform, raw_type, email, ts)),
            campaign_ref=str(item["campaign"]) if item.get("campaign") else None,
            metadata={k: str(item[k])[:300] for k in ("url", "page") if item.get(k)}, original_type=str(raw_type or ""))


ADAPTERS: dict[str, PlatformAdapter] = {a.platform: a for a in (InstantlyAdapter(), SmartleadAdapter(), GenericAdapter())}
