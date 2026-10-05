from __future__ import annotations

from dataclasses import replace
from typing import Iterator

from leadfinder.domain import LeadCandidate, SearchQuery
from leadfinder.sources.base import SourceAdapter
from leadfinder.sources.google_maps.providers import SOURCE_KEY, GoogleMapsProvider


class GoogleMapsAdapter(SourceAdapter):
    key = SOURCE_KEY
    label = "Google Maps"
    description = "Local businesses from Google Maps (via Outscraper or Apify)."
    niche_hint = "e.g. dentist, roofing contractor, coffee shop"
    location_hint = "e.g. Austin, TX  ·  Dhaka, Bangladesh  ·  10001"
    provides_email = True  # only when the provider's contact enrichment is enabled

    def __init__(self, provider: GoogleMapsProvider):
        self.provider = provider

    def is_configured(self) -> bool:
        return self.provider.is_configured()

    def info(self):
        return replace(super().info(),
                       description=f"{self.description} Provider: {self.provider.name}.")

    def search(self, query: SearchQuery) -> Iterator[LeadCandidate]:
        seen: set[str] = set()
        for candidate in self.provider.fetch(query):
            if candidate.external_id in seen:
                continue
            seen.add(candidate.external_id)
            yield candidate
            if len(seen) >= query.limit:
                return
