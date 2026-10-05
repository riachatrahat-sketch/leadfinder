"""The contract every lead source implements.

Rules for adapters:
  * An adapter only knows about its own API and how to map it to `LeadCandidate`.
  * Adapters never touch the database, dedupe, scoring or other adapters.
  * Configuration (API keys etc.) and the HTTP session are injected.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import ClassVar, Iterator

from leadfinder.domain import LeadCandidate, SearchQuery


class SourceError(Exception):
    """Raised by an adapter when the upstream API fails or returns garbage."""


class SourceNotConfigured(SourceError):
    """Raised when a source is used without the credentials it needs."""


@dataclass(frozen=True)
class SourceInfo:
    key: str
    label: str
    description: str
    location_hint: str
    niche_hint: str
    provides_email: bool
    configured: bool


class SourceAdapter(ABC):
    #: Unique, stable identifier stored with every lead ("google_maps", "npi", ...)
    key: ClassVar[str]
    label: ClassVar[str]
    description: ClassVar[str] = ""
    niche_hint: ClassVar[str] = "e.g. dentist"
    location_hint: ClassVar[str] = "e.g. Austin, TX"
    #: Whether this source can return emails directly.
    provides_email: ClassVar[bool] = False

    def is_configured(self) -> bool:
        return True

    def info(self) -> SourceInfo:
        return SourceInfo(
            key=self.key,
            label=self.label,
            description=self.description,
            location_hint=self.location_hint,
            niche_hint=self.niche_hint,
            provides_email=self.provides_email,
            configured=self.is_configured(),
        )

    @abstractmethod
    def search(self, query: SearchQuery) -> Iterator[LeadCandidate]:
        """Yield up to `query.limit` candidates. Implementations should paginate
        lazily so callers can stream results into storage."""
