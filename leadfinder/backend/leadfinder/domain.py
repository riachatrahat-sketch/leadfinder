"""Core domain objects shared by every layer.

Flow of objects through the pipeline:

    Source adapter ──► LeadCandidate      (source-shaped record, as the API returned it)
    Normalize      ──► NormalizedLead     (standard format, same for every source)
    Email Find     ──► FoundEmail         (address + which provider found it)
    Email Verify   ──► VerificationResult (status per address)
    Store          ──► rows in the database
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any


@dataclass(frozen=True)
class SearchQuery:
    """What the user asked for. Each source adapter interprets it in its own way."""

    niche: str
    location: str
    limit: int = 50
    options: dict[str, Any] = field(default_factory=dict)


@dataclass
class LeadCandidate:
    """A record exactly as one source describes it (field mapping only, no cleaning).
    `external_id` must be stable for the same entity in that source."""

    source: str
    external_id: str
    name: str
    category: str | None = None
    phone: str | None = None
    website: str | None = None
    emails: list[str] = field(default_factory=list)
    address: str | None = None
    city: str | None = None
    state: str | None = None
    postal_code: str | None = None
    country: str | None = None
    latitude: float | None = None
    longitude: float | None = None
    rating: float | None = None
    reviews_count: int | None = None
    extra: dict[str, Any] = field(default_factory=dict)
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass
class NormalizedLead:
    """The standard lead format. Every source ends up in exactly this shape."""

    business_name: str
    source: str
    source_id: str
    niche: str | None = None
    website: str | None = None          # canonical URL, e.g. https://acme.com/
    domain: str | None = None           # acme.com — None for social/listing links
    emails: list[str] = field(default_factory=list)   # provided by the source itself
    phone: str | None = None            # E.164 when the country is known: +15125550101
    address: str | None = None
    city: str | None = None
    state: str | None = None            # US/CA: 2-letter code
    postal_code: str | None = None
    country: str | None = None          # ISO 3166-1 alpha-2
    category: str | None = None
    latitude: float | None = None
    longitude: float | None = None
    rating: float | None = None
    reviews_count: int | None = None
    location_query: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class FoundEmail:
    email: str
    provider: str                       # google_maps | website | hunter | manual ...
    confidence: int | None = None       # 0-100 when the provider reports it
    is_personal: bool | None = None


class EmailStatus(str, Enum):
    UNVERIFIED = "unverified"      # found, not yet checked
    VERIFIED = "verified"          # mailbox confirmed by a verification provider
    LIKELY_VALID = "likely_valid"  # syntax + domain accepts mail (mailbox not checked)
    RISKY = "risky"                # catch-all / accept-all
    INVALID = "invalid"            # will bounce
    UNKNOWN = "unknown"            # provider could not decide or failed
    SUPPRESSED = "suppressed"      # on the suppression list — never contacted, never verified


@dataclass(frozen=True)
class VerificationResult:
    status: EmailStatus
    reason: str
    is_role: bool
    provider: str
    raw: dict[str, Any] = field(default_factory=dict)   # small reference fields only
    sub_status: str | None = None
    credits_used: float = 0.0


class Temperature(str, Enum):
    COLD = "cold"
    WARM = "warm"
    HOT = "hot"


class EngagementType(str, Enum):
    """Stored engagement events. Opens are deliberately not tracked (Apple MPP makes them unreliable)."""

    REPLY = "reply"
    CLICK = "click"
    SITE_VISIT = "site_visit"
    BOUNCE = "bounce"
    UNSUBSCRIBE = "unsubscribe"
    COMPLAINT = "complaint"


class JobStatus(str, Enum):
    QUEUED = "queued"
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"


class JobKind(str, Enum):
    SEARCH = "search"
    EMAIL_RECHECK = "email_recheck"
    RESCORE = "rescore"
