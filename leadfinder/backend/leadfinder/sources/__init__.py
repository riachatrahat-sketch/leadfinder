"""Source wiring. To add a new source (Yelp, LinkedIn, another API):

  1. create `leadfinder/sources/<name>/adapter.py` with a `SourceAdapter` subclass
  2. add one `elif` below that constructs it from settings
  3. add its key to ENABLED_SOURCES

Nothing else in the app changes.
"""
from __future__ import annotations

from leadfinder.core.config import Settings
from leadfinder.sources.base import SourceAdapter, SourceError, SourceNotConfigured
from leadfinder.sources.google_maps import ApifyProvider, GoogleMapsAdapter, OutscraperProvider
from leadfinder.sources.npi import NPIAdapter
from leadfinder.sources.registry import SourceRegistry


def build_google_maps(settings: Settings, session) -> GoogleMapsAdapter:
    if settings.google_maps_provider == "apify":
        provider = ApifyProvider(session, settings.apify_token, settings.apify_actor_id,
                                 settings.apify_scrape_contacts)
    elif settings.google_maps_provider == "outscraper":
        provider = OutscraperProvider(session, settings.outscraper_api_key,
                                      settings.outscraper_enrichment, settings.http_timeout)
    else:
        raise ValueError(f"Unknown GOOGLE_MAPS_PROVIDER '{settings.google_maps_provider}'")
    return GoogleMapsAdapter(provider)


def build_registry(settings: Settings, session) -> SourceRegistry:
    registry = SourceRegistry()
    for key in settings.enabled_sources:
        if key == "google_maps":
            registry.register(build_google_maps(settings, session))
        elif key == "npi":
            registry.register(NPIAdapter(session, settings.npi_base_url, settings.http_timeout))
        else:
            raise ValueError(f"Unknown source '{key}' in ENABLED_SOURCES")
    return registry


__all__ = ["SourceAdapter", "SourceError", "SourceNotConfigured", "SourceRegistry", "build_registry"]
