"""Is a Google Maps result actually about the niche the user searched for?

Google returns some loosely related places (a pharmacy for "dental clinics").
We compare word stems of the niche with the place's name and categories.
Generic words ("clinic", "services", "near me") do not count on their own.
"""
from __future__ import annotations

import re

from leadfinder.domain import NormalizedLead

GENERIC_WORDS = {
    "clinic", "clinics", "service", "services", "company", "companies", "center", "centre", "centers",
    "office", "offices", "shop", "shops", "store", "stores", "near", "best", "top", "local", "the", "and",
    "for", "of", "in", "my", "me", "business", "businesses", "group", "agency", "agencies", "professional",
    "professionals", "practice", "practices", "provider", "providers",
}
STEM_LEN = 4


def _words(text: str) -> list[str]:
    return re.findall(r"[a-z]+", text.lower())


def niche_stems(niche: str) -> set[str]:
    words = [w for w in _words(niche) if len(w) >= 3]
    specific = [w for w in words if w not in GENERIC_WORDS]
    return {w[:STEM_LEN] for w in (specific or words)}


def is_relevant(lead: NormalizedLead, niche: str) -> bool:
    stems = niche_stems(niche)
    if not stems:
        return True
    haystack = " ".join(filter(None, [lead.business_name, lead.category, str(lead.extra.get("subtypes") or "")]))
    words = _words(haystack)
    return any(any(stem in w for w in words) for stem in stems)
