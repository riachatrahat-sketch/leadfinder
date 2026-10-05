"""NPPES NPI Registry (US healthcare providers). Free, no API key.

Docs: https://npiregistry.cms.hhs.gov/api-page
  * up to 200 records per request; `skip` lets you page up to ~1,200 records
  * `taxonomy_description` accepts an exact description or a trailing wildcard
  * no email or website in this dataset — leads get emails via enrichment later
"""
from __future__ import annotations

import re
from typing import Any, Iterator

from leadfinder.domain import LeadCandidate, SearchQuery
from leadfinder.sources.base import SourceAdapter, SourceError

PAGE_SIZE = 200
MAX_RESULTS = 1200

US_STATES = {
    "AL", "AK", "AZ", "AR", "CA", "CO", "CT", "DE", "DC", "FL", "GA", "HI", "ID", "IL", "IN",
    "IA", "KS", "KY", "LA", "ME", "MD", "MA", "MI", "MN", "MS", "MO", "MT", "NE", "NV", "NH",
    "NJ", "NM", "NY", "NC", "ND", "OH", "OK", "OR", "PA", "RI", "SC", "SD", "TN", "TX", "UT",
    "VT", "VA", "WA", "WV", "WI", "WY", "PR", "GU", "VI", "AS", "MP",
}
_ZIP = re.compile(r"\b(\d{5})(?:-\d{4})?\b")


def parse_us_location(location: str) -> dict[str, str]:
    """'Austin, TX' -> {city, state}; '78701' -> {postal_code}; 'TX' -> {state};
    'Austin, TX 78701' -> {city, state, postal_code}."""
    params: dict[str, str] = {}
    text = location.strip()
    zip_match = _ZIP.search(text)
    if zip_match:
        params["postal_code"] = zip_match.group(1)
        text = (text[: zip_match.start()] + text[zip_match.end():]).strip(" ,")
    parts = [p.strip() for p in text.split(",") if p.strip()]
    if parts and parts[-1].upper() in US_STATES:
        params["state"] = parts.pop().upper()
    elif parts and len(parts[-1].split()) > 1 and parts[-1].split()[-1].upper() in US_STATES:
        # "Austin TX" without a comma
        *city_words, st = parts.pop().split()
        params["state"] = st.upper()
        parts.append(" ".join(city_words))
    if parts:
        params["city"] = parts[0]
    return params


class NPIAdapter(SourceAdapter):
    key = "npi"
    label = "NPI Registry"
    description = "US healthcare providers from the official NPPES NPI Registry (free)."
    niche_hint = "Taxonomy, e.g. Dentist, Chiropractor, Physical Therapist (use * for prefix: Dent*)"
    location_hint = "US only: City, ST  ·  ST  ·  ZIP"
    provides_email = False

    def __init__(self, session, base_url: str = "https://npiregistry.cms.hhs.gov/api/",
                 timeout: float = 30.0):
        self.session = session
        self.base_url = base_url
        self.timeout = timeout

    def search(self, query: SearchQuery) -> Iterator[LeadCandidate]:
        location = parse_us_location(query.location)
        if not location:
            raise SourceError("NPI needs a US location: 'City, ST', 'ST' or a ZIP code")
        base = {
            "version": "2.1",
            "taxonomy_description": query.niche.strip(),
            **location,
        }
        if query.options.get("enumeration_type") in {"NPI-1", "NPI-2"}:
            base["enumeration_type"] = query.options["enumeration_type"]

        wanted = min(query.limit, MAX_RESULTS)
        yielded = 0
        tried_wildcard = False
        skip = 0
        while yielded < wanted:
            page_size = min(PAGE_SIZE, wanted - yielded)
            data = self._get({**base, "limit": page_size, "skip": skip})
            results = data.get("results") or []
            if not results and skip == 0 and not tried_wildcard and not base["taxonomy_description"].endswith("*"):
                # "dentist" may not be an exact taxonomy; retry as prefix match.
                tried_wildcard = True
                base["taxonomy_description"] = base["taxonomy_description"] + "*"
                continue
            for item in results:
                candidate = self.map_item(item)
                if candidate:
                    yield candidate
                    yielded += 1
                    if yielded >= wanted:
                        return
            if len(results) < page_size:
                return
            skip += len(results)
            if skip > 1000:  # API rejects skip > 1000
                return

    def _get(self, params: dict[str, Any]) -> dict[str, Any]:
        resp = self.session.get(self.base_url, params=params, timeout=self.timeout)
        if resp.status_code >= 400:
            raise SourceError(f"NPI HTTP {resp.status_code}: {resp.text[:300]}")
        try:
            data = resp.json()
        except ValueError as exc:
            raise SourceError("NPI returned invalid JSON") from exc
        if data.get("Errors"):
            msgs = "; ".join(e.get("description", str(e)) for e in data["Errors"])
            raise SourceError(f"NPI error: {msgs}")
        return data

    @staticmethod
    def map_item(item: dict[str, Any]) -> LeadCandidate | None:
        number = str(item.get("number") or "").strip()
        basic = item.get("basic") or {}
        if not number or basic.get("status", "A") != "A":
            return None

        if item.get("enumeration_type") == "NPI-2" or basic.get("organization_name"):
            name = (basic.get("organization_name") or "").strip()
        else:
            parts = [basic.get("name_prefix"), basic.get("first_name"),
                     basic.get("middle_name"), basic.get("last_name")]
            name = " ".join(p.strip().title() for p in parts if p and p.strip() and p != "--")
            if basic.get("credential"):
                name = f"{name}, {basic['credential']}"
        if not name:
            return None

        addresses = item.get("addresses") or []
        addr = next((a for a in addresses if a.get("address_purpose") == "LOCATION"),
                    addresses[0] if addresses else {})
        taxonomies = item.get("taxonomies") or []
        primary = next((t for t in taxonomies if t.get("primary")), taxonomies[0] if taxonomies else {})

        street = ", ".join(x for x in [addr.get("address_1"), addr.get("address_2")] if x)
        postal = (addr.get("postal_code") or "")[:5] or None
        full_address = ", ".join(
            x for x in [street, addr.get("city"), f"{addr.get('state', '')} {postal or ''}".strip()] if x
        ) or None

        return LeadCandidate(
            source="npi",
            external_id=number,
            name=name,
            category=primary.get("desc"),
            phone=addr.get("telephone_number"),
            address=full_address,
            city=(addr.get("city") or "").title() or None,
            state=addr.get("state"),
            postal_code=postal,
            country=addr.get("country_code"),
            extra={
                "npi": number,
                "enumeration_type": item.get("enumeration_type"),
                "taxonomy_code": primary.get("code"),
                "license": primary.get("license"),
                "authorized_official": " ".join(
                    x for x in [basic.get("authorized_official_first_name"),
                                basic.get("authorized_official_last_name")] if x
                ) or None,
            },
            raw=item,
        )
