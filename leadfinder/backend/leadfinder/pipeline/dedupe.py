"""Step 2 — Dedupe.

Built around *identity keys*: every stored lead gets one row per key in the
`lead_identities` table (domain, source id, phone, name+location, email…).
A strategy turns a lead into keys; the deduplicator asks the strategies, in the
configured order, whether any key already belongs to a lead.

Default (as specified): `source_id`, then `domain`.
  * source_id — the same source returned the same record again (re-running a search)
  * domain    — a lead with the same website domain already exists
The domain rule is also enforced by a unique index in the database, so two
workers can never insert the same domain at the same time.

All identity kinds are written for every lead even when their strategy is off,
so turning on `phone` or `name_location` later needs no backfill. More
sophisticated matching (fuzzy names, geo distance, ML scoring) plugs in as
another `DedupeStrategy`.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass

from leadfinder.domain import NormalizedLead
from leadfinder.pipeline.normalize import name_key, phone_digits
from leadfinder.db.database import Conn
from leadfinder.db.repo import leads as repo


@dataclass(frozen=True)
class IdentityKey:
    kind: str
    value: str


@dataclass(frozen=True)
class DedupeResult:
    lead_id: str | None
    strategy: str | None = None
    matched: IdentityKey | None = None

    @property
    def is_duplicate(self) -> bool:
        return self.lead_id is not None


class DedupeStrategy(ABC):
    name: str

    @abstractmethod
    def keys(self, lead: NormalizedLead) -> list[IdentityKey]:
        """Identity keys this strategy derives from a lead (may be empty)."""


class SourceIdStrategy(DedupeStrategy):
    name = "source_id"

    def keys(self, lead):
        return [IdentityKey("source_id", f"{lead.source}:{lead.source_id}")]


class DomainStrategy(DedupeStrategy):
    name = "domain"

    def keys(self, lead):
        return [IdentityKey("domain", lead.domain)] if lead.domain else []


class PhoneStrategy(DedupeStrategy):
    name = "phone"

    def keys(self, lead):
        digits = phone_digits(lead.phone)
        return [IdentityKey("phone", digits)] if digits else []


class NameLocationStrategy(DedupeStrategy):
    """Same normalized business name in the same postal code (or city)."""

    name = "name_location"

    def keys(self, lead):
        key = name_key(lead.business_name)
        place = (lead.postal_code or (lead.city or "").lower() or "").strip()
        return [IdentityKey("name_location", f"{key}|{place}")] if key and place else []


class EmailStrategy(DedupeStrategy):
    name = "email"

    def keys(self, lead):
        return [IdentityKey("email", e) for e in lead.emails]


STRATEGIES: dict[str, type[DedupeStrategy]] = {
    s.name: s for s in (SourceIdStrategy, DomainStrategy, PhoneStrategy, NameLocationStrategy, EmailStrategy)
}
DEFAULT_STRATEGIES = ["source_id", "domain"]


def all_identity_keys(lead: NormalizedLead) -> list[IdentityKey]:
    """Every key kind we know, stored regardless of which strategies are active."""
    keys: list[IdentityKey] = []
    for cls in STRATEGIES.values():
        for k in cls().keys(lead):
            if k not in keys:
                keys.append(k)
    return keys


class Deduplicator:
    def __init__(self, strategy_names: list[str] | None = None):
        names = strategy_names or DEFAULT_STRATEGIES
        unknown = [n for n in names if n not in STRATEGIES]
        if unknown:
            raise ValueError(f"Unknown dedupe strategies: {unknown}. Available: {list(STRATEGIES)}")
        self.strategies = [STRATEGIES[n]() for n in names]

    @property
    def names(self) -> list[str]:
        return [s.name for s in self.strategies]

    def check(self, conn: Conn, workspace_id: str, lead: NormalizedLead) -> DedupeResult:
        for strategy in self.strategies:
            for key in strategy.keys(lead):
                lead_id = repo.find_lead_by_identity(conn, workspace_id, key.kind, key.value)
                if lead_id:
                    return DedupeResult(lead_id, strategy.name, key)
        return DedupeResult(None)
