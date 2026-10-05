"""Google Maps data providers.

Google Maps is one *source*; Outscraper and Apify are interchangeable *providers*
of that source. Each provider maps its own payload into `LeadCandidate`, so
swapping provider never affects dedupe, scoring or storage.
"""
from __future__ import annotations

import time
from abc import ABC, abstractmethod
from typing import Any, Iterator

from leadfinder.domain import LeadCandidate, SearchQuery
from leadfinder.sources.base import SourceError, SourceNotConfigured

SOURCE_KEY = "google_maps"


def _float(v: Any) -> float | None:
    try:
        return float(v) if v not in (None, "") else None
    except (TypeError, ValueError):
        return None


def _int(v: Any) -> int | None:
    try:
        return int(float(v)) if v not in (None, "") else None
    except (TypeError, ValueError):
        return None


def _str(v: Any) -> str | None:
    if v is None:
        return None
    s = str(v).strip()
    return s or None


def _collect_emails(item: dict[str, Any]) -> list[str]:
    found: list[str] = []
    for key, value in item.items():
        if not key.lower().startswith("email"):
            continue
        values = value if isinstance(value, list) else [value]
        for v in values:
            if isinstance(v, dict):
                v = v.get("value") or v.get("email")
            if isinstance(v, str) and "@" in v:
                e = v.strip().lower()
                if e not in found:
                    found.append(e)
    return found


class GoogleMapsProvider(ABC):
    name: str

    @abstractmethod
    def is_configured(self) -> bool: ...

    @abstractmethod
    def fetch(self, query: SearchQuery) -> Iterator[LeadCandidate]: ...


class OutscraperProvider(GoogleMapsProvider):
    """https://app.outscraper.com/api-docs — Google Maps Search (v3)."""

    name = "outscraper"
    BASE_URL = "https://api.app.outscraper.com"

    def __init__(self, session, api_key: str, enrichment: str = "", timeout: float = 30.0,
                 poll_interval: float = 5.0, poll_timeout: float = 600.0):
        self.session = session
        self.api_key = api_key
        self.enrichment = enrichment
        self.timeout = timeout
        self.poll_interval = poll_interval
        self.poll_timeout = poll_timeout

    def is_configured(self) -> bool:
        return bool(self.api_key)

    def _headers(self) -> dict[str, str]:
        return {"X-API-KEY": self.api_key}

    PAGE_SIZE = 100

    def fetch(self, query: SearchQuery) -> Iterator[LeadCandidate]:
        """Lazily pages through results (limit/skip) until `query.limit` records
        have been yielded or Google Maps has no more. Callers that stop iterating
        early never trigger the next (billable) page."""
        if not self.is_configured():
            raise SourceNotConfigured("OUTSCRAPER_API_KEY is not set")
        yielded = 0
        skip = 0
        while yielded < query.limit:
            page_size = min(self.PAGE_SIZE, query.limit - yielded)
            params: dict[str, Any] = {
                "query": f"{query.niche}, {query.location}",
                "limit": page_size,
                "skip": skip,
                "language": query.options.get("language", "en"),
                "async": "true",
            }
            if query.options.get("region"):
                params["region"] = query.options["region"]
            if self.enrichment:
                params["enrichment"] = self.enrichment
            resp = self.session.get(f"{self.BASE_URL}/maps/search-v3", params=params,
                                    headers=self._headers(), timeout=self.timeout)
            payload = self._wait_until_done(self._json(resp))
            items = [i for group in (payload.get("data") or [])
                     for i in (group if isinstance(group, list) else [group]) if isinstance(i, dict)]
            for item in items:
                candidate = self.map_item(item)
                if candidate:
                    yield candidate
                    yielded += 1
            if len(items) < page_size:
                return  # Google Maps has no more results for this query
            skip += len(items)

    def _wait_until_done(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Large searches can come back as 'Pending' even with async=false."""
        deadline = time.monotonic() + self.poll_timeout
        while str(payload.get("status", "Success")).lower() == "pending":
            url = payload.get("results_location") or f"{self.BASE_URL}/requests/{payload.get('id')}"
            if time.monotonic() > deadline:
                raise SourceError("Outscraper request did not finish in time")
            time.sleep(self.poll_interval)
            payload = self._json(self.session.get(url, headers=self._headers(), timeout=self.timeout))
        if str(payload.get("status", "Success")).lower() not in {"success", ""}:
            raise SourceError(f"Outscraper returned status {payload.get('status')}: {payload.get('error')}")
        return payload

    @staticmethod
    def _json(resp) -> dict[str, Any]:
        if resp.status_code >= 400:
            raise SourceError(f"Outscraper HTTP {resp.status_code}: {resp.text[:300]}")
        try:
            return resp.json()
        except ValueError as exc:
            raise SourceError("Outscraper returned invalid JSON") from exc

    @staticmethod
    def map_item(item: dict[str, Any]) -> LeadCandidate | None:
        external_id = _str(item.get("place_id")) or _str(item.get("google_id"))
        name = _str(item.get("name"))
        if not external_id or not name:
            return None
        return LeadCandidate(
            source=SOURCE_KEY,
            external_id=external_id,
            name=name,
            category=_str(item.get("category")) or _str(item.get("type")),
            phone=_str(item.get("phone")),
            website=_str(item.get("site")) or _str(item.get("website")),
            emails=_collect_emails(item),
            address=_str(item.get("full_address")) or _str(item.get("address")),
            city=_str(item.get("city")),
            state=_str(item.get("state")),
            postal_code=_str(item.get("postal_code")),
            country=_str(item.get("country_code")),
            latitude=_float(item.get("latitude")),
            longitude=_float(item.get("longitude")),
            rating=_float(item.get("rating")),
            reviews_count=_int(item.get("reviews")),
            extra={
                "provider": "outscraper",
                "maps_url": _str(item.get("location_link")),
                "subtypes": _str(item.get("subtypes")),
                "permanently_closed": str(item.get("business_status", "")).upper() == "CLOSED_PERMANENTLY",
            },
            raw=item,
        )


class ApifyProvider(GoogleMapsProvider):
    """Apify actor `compass/crawler-google-places`.

    Starts a run, waits for it with long polling (no 5-minute sync limit), then
    reads the run's dataset page by page. The token goes in the Authorization
    header so it never appears in URLs or logs.
    """

    name = "apify"
    BASE_URL = "https://api.apify.com/v2"
    FINISHED = {"SUCCEEDED", "FAILED", "ABORTED", "TIMED-OUT"}
    PAGE_SIZE = 100

    def __init__(self, session, token: str, actor_id: str = "compass~crawler-google-places",
                 scrape_contacts: bool = False, timeout: float = 60.0, max_wait: float = 1800.0,
                 sleep=time.sleep):
        self.session = session
        self.token = token
        self.actor_id = actor_id
        self.scrape_contacts = scrape_contacts
        self.timeout = timeout          # per HTTP request
        self.max_wait = max_wait        # whole run
        self._sleep = sleep

    def is_configured(self) -> bool:
        return bool(self.token)

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.token}"}

    def _json(self, resp, what: str) -> Any:
        if resp.status_code >= 400:
            raise SourceError(f"Apify {what} HTTP {resp.status_code}: {resp.text[:300]}")
        try:
            return resp.json()
        except ValueError as exc:
            raise SourceError(f"Apify {what}: invalid JSON") from exc

    def fetch(self, query: SearchQuery) -> Iterator[LeadCandidate]:
        if not self.is_configured():
            raise SourceNotConfigured("APIFY_TOKEN is not set")
        body = {
            "searchStringsArray": [query.niche],
            "locationQuery": query.location,
            "maxCrawledPlacesPerSearch": query.limit,
            "language": query.options.get("language", "en"),
            "scrapeContacts": self.scrape_contacts,
            "skipClosedPlaces": True,
        }
        started = self._json(self.session.post(
            f"{self.BASE_URL}/acts/{self.actor_id}/runs", params={"timeout": int(self.max_wait)},
            json=body, headers=self._headers(), timeout=self.timeout), "start run")
        run = (started or {}).get("data") or {}
        run_id, dataset_id = run.get("id"), run.get("defaultDatasetId")
        if not run_id or not dataset_id:
            raise SourceError(f"Unexpected Apify response: {str(started)[:300]}")

        deadline = time.monotonic() + self.max_wait
        status = run.get("status")
        while status not in self.FINISHED:
            if time.monotonic() > deadline:
                raise SourceError(f"Apify run {run_id} did not finish in {int(self.max_wait)} s")
            polled = self._json(self.session.get(
                f"{self.BASE_URL}/actor-runs/{run_id}", params={"waitForFinish": 60},
                headers=self._headers(), timeout=self.timeout + 60), "run status")
            status = ((polled or {}).get("data") or {}).get("status")
            if status not in self.FINISHED:
                self._sleep(2)
        if status != "SUCCEEDED":
            # A timed-out or aborted run may still have usable items; a failed one usually not.
            if status == "FAILED":
                raise SourceError(f"Apify run {run_id} {status}")

        offset = 0
        while True:
            items = self._json(self.session.get(
                f"{self.BASE_URL}/datasets/{dataset_id}/items",
                params={"clean": "true", "format": "json", "offset": offset, "limit": self.PAGE_SIZE},
                headers=self._headers(), timeout=self.timeout), "dataset")
            if not isinstance(items, list):
                raise SourceError(f"Unexpected Apify dataset response: {str(items)[:300]}")
            for item in items:
                if isinstance(item, dict):
                    candidate = self.map_item(item)
                    if candidate:
                        yield candidate
            if len(items) < self.PAGE_SIZE:
                return
            offset += self.PAGE_SIZE

    @staticmethod
    def map_item(item: dict[str, Any]) -> LeadCandidate | None:
        external_id = _str(item.get("placeId"))
        name = _str(item.get("title"))
        if not external_id or not name:
            return None
        loc = item.get("location") or {}
        return LeadCandidate(
            source=SOURCE_KEY,
            external_id=external_id,
            name=name,
            category=_str(item.get("categoryName")),
            phone=_str(item.get("phone")) or _str(item.get("phoneUnformatted")),
            website=_str(item.get("website")),
            emails=_collect_emails(item),
            address=_str(item.get("address")),
            city=_str(item.get("city")),
            state=_str(item.get("state")),
            postal_code=_str(item.get("postalCode")),
            country=_str(item.get("countryCode")),
            latitude=_float(loc.get("lat")),
            longitude=_float(loc.get("lng")),
            rating=_float(item.get("totalScore")),
            reviews_count=_int(item.get("reviewsCount")),
            extra={"provider": "apify", "maps_url": _str(item.get("url")),
                   "subtypes": ", ".join(item.get("categories") or []) or None,
                   "permanently_closed": bool(item.get("permanentlyClosed"))},
            raw=item,
        )
