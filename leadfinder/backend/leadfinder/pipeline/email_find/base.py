"""Step 3 — Email Find: provider contract and the configurable chain."""
from __future__ import annotations

import logging
from abc import ABC, abstractmethod

from leadfinder.domain import FoundEmail, NormalizedLead

log = logging.getLogger(__name__)


class EmailFinderError(Exception):
    pass


class EmailFinderProvider(ABC):
    """Finds email addresses for one business domain.

    Implement this to add Hunter, Snov, Apollo, Clearbit, an in-house crawler…
    Providers receive the domain and the website URL and return what they found;
    they never touch the database.
    """

    name: str
    #: True when calls cost money/credits — the chain runs free providers first.
    paid: bool = False

    def is_configured(self) -> bool:
        return True

    @abstractmethod
    def find(self, domain: str, website: str | None) -> list[FoundEmail]: ...


class EmailFinder:
    """Runs the configured providers in order (EMAIL_FINDER_PROVIDERS).

    `stop_after_first_hit=True` (default) stops as soon as a provider finds
    something, so a paid provider is only called when the free ones fail.
    Emails the source already supplied count as a hit.
    """

    def __init__(self, providers: list[EmailFinderProvider], stop_after_first_hit: bool = True,
                 max_emails: int = 5):
        self.providers = [p for p in providers if p.is_configured()]
        self.stop_after_first_hit = stop_after_first_hit
        self.max_emails = max_emails

    @property
    def names(self) -> list[str]:
        return [p.name for p in self.providers]

    def find(self, lead: NormalizedLead) -> tuple[list[FoundEmail], list[str]]:
        """Returns (new emails found by providers, warnings)."""
        warnings: list[str] = []
        if not lead.domain:
            return [], warnings
        known = set(lead.emails)
        found: list[FoundEmail] = []
        if self.stop_after_first_hit and known:
            return found, warnings
        for provider in self.providers:
            try:
                results = provider.find(lead.domain, lead.website)
            except Exception as exc:  # noqa: BLE001 - one provider failing must not stop the lead
                log.warning("Email finder %s failed for %s: %s", provider.name, lead.domain, exc)
                warnings.append(f"{provider.name}: {exc}")
                continue
            for item in results:
                if item.email not in known:
                    known.add(item.email)
                    found.append(item)
            if found and self.stop_after_first_hit:
                break
            if len(found) >= self.max_emails:
                break
        return found[: self.max_emails], warnings
