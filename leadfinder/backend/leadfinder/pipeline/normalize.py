"""Step 1 — Normalize.

Converts any source's `LeadCandidate` into the standard `NormalizedLead`:
cleaned names, canonical website + bare domain, E.164 phone, ISO country,
2-letter US state, lower-cased emails. Pure functions, no I/O.
"""
from __future__ import annotations

import re
import unicodedata
from urllib.parse import urlparse

from leadfinder.domain import LeadCandidate, NormalizedLead

# Hosts that are not a business's own website: never a dedupe key, never crawled.
GENERIC_HOSTS = {
    "facebook.com", "fb.com", "instagram.com", "twitter.com", "x.com", "linkedin.com",
    "youtube.com", "tiktok.com", "linktr.ee", "google.com", "goo.gl", "g.page",
    "business.site", "sites.google.com", "yelp.com", "wa.me", "whatsapp.com",
    "pinterest.com", "booking.com", "tripadvisor.com", "zocdoc.com", "healthgrades.com",
    "vagaro.com", "square.site", "squareup.com", "calendly.com", "bit.ly",
    "wixsite.com", "godaddysites.com", "mystrikingly.com",
}

COUNTRY_ALIASES = {
    "united states": "US", "united states of america": "US", "usa": "US", "u.s.": "US",
    "u.s.a.": "US", "america": "US", "canada": "CA", "united kingdom": "GB", "uk": "GB",
    "great britain": "GB", "england": "GB", "bangladesh": "BD", "india": "IN",
    "australia": "AU", "new zealand": "NZ", "ireland": "IE", "germany": "DE",
    "united arab emirates": "AE", "uae": "AE", "singapore": "SG", "pakistan": "PK",
}
CALLING_CODES = {"US": "1", "CA": "1", "GB": "44", "BD": "880", "IN": "91", "AU": "61",
                 "NZ": "64", "IE": "353", "DE": "49", "AE": "971", "SG": "65", "PK": "92"}
US_STATES = {
    "alabama": "AL", "alaska": "AK", "arizona": "AZ", "arkansas": "AR", "california": "CA",
    "colorado": "CO", "connecticut": "CT", "delaware": "DE", "district of columbia": "DC",
    "florida": "FL", "georgia": "GA", "hawaii": "HI", "idaho": "ID", "illinois": "IL",
    "indiana": "IN", "iowa": "IA", "kansas": "KS", "kentucky": "KY", "louisiana": "LA",
    "maine": "ME", "maryland": "MD", "massachusetts": "MA", "michigan": "MI", "minnesota": "MN",
    "mississippi": "MS", "missouri": "MO", "montana": "MT", "nebraska": "NE", "nevada": "NV",
    "new hampshire": "NH", "new jersey": "NJ", "new mexico": "NM", "new york": "NY",
    "north carolina": "NC", "north dakota": "ND", "ohio": "OH", "oklahoma": "OK", "oregon": "OR",
    "pennsylvania": "PA", "rhode island": "RI", "south carolina": "SC", "south dakota": "SD",
    "tennessee": "TN", "texas": "TX", "utah": "UT", "vermont": "VT", "virginia": "VA",
    "washington": "WA", "west virginia": "WV", "wisconsin": "WI", "wyoming": "WY",
    "puerto rico": "PR",
}
_KEEP_UPPER = {"LLC", "PLLC", "LLP", "PC", "PA", "INC", "LTD", "DDS", "DMD", "MD", "DO", "DC",
               "PT", "NP", "RN", "PHD", "OD", "CPA", "USA", "II", "III", "IV"}
_STATE_CODES = set(US_STATES.values())
_LEGAL_SUFFIXES = {"llc", "inc", "incorporated", "ltd", "limited", "co", "corp", "corporation",
                   "pllc", "pc", "pa", "plc", "llp", "lp", "company", "the"}
_EMAIL_RE = re.compile(r"^[a-z0-9._%+\-]+@[a-z0-9.\-]+\.[a-z]{2,24}$")


# ------------------------------------------------------------------ field helpers

def clean_text(value: str | None) -> str | None:
    if value is None:
        return None
    text = re.sub(r"\s+", " ", str(value)).strip(" ,")
    return text or None


def smart_title(value: str | None) -> str | None:
    """Title-case text that arrives in ALL CAPS (NPI), leave mixed case alone."""
    text = clean_text(value)
    if not text or text != text.upper() or not any(c.isalpha() for c in text):
        return text
    words = []
    for w in text.split(" "):
        bare = w.strip(".,")
        keep = bare in _KEEP_UPPER or bare in _STATE_CODES or any(ch.isdigit() for ch in bare)
        words.append(w if keep else w.capitalize())
    return " ".join(words)


def normalize_country(value: str | None) -> str | None:
    text = clean_text(value)
    if not text:
        return None
    if len(text) == 2 and text.isalpha():
        return text.upper()
    return COUNTRY_ALIASES.get(text.lower(), text)


def normalize_state(value: str | None, country: str | None) -> str | None:
    text = clean_text(value)
    if not text:
        return None
    if country in (None, "US") and text.lower() in US_STATES:
        return US_STATES[text.lower()]
    if len(text) == 2:
        return text.upper()
    return smart_title(text)


def normalize_postal(value: str | None, country: str | None = None) -> str | None:
    text = clean_text(value)
    if not text:
        return None
    if country in (None, "US") and re.fullmatch(r"\d{9}", text):
        return text[:5]  # NPI gives ZIP+4 without the dash
    return text.upper()


def normalize_url(url: str | None) -> str | None:
    """Canonical website URL: scheme added, host lower-cased, query/fragment dropped."""
    text = clean_text(url)
    if not text:
        return None
    if not re.match(r"^https?://", text, re.I):
        text = "http://" + text
    try:
        parsed = urlparse(text)
        host = (parsed.hostname or "").lower()
    except ValueError:
        return None
    if "." not in host:
        return None
    port = f":{parsed.port}" if parsed.port and parsed.port not in (80, 443) else ""
    path = parsed.path or "/"
    return f"{parsed.scheme.lower()}://{host}{port}{path}"


def extract_domain(url: str | None) -> str | None:
    """'https://www.Example.com/contact' -> 'example.com'."""
    canonical = normalize_url(url)
    if not canonical:
        return None
    host = urlparse(canonical).hostname or ""
    return host[4:] if host.startswith("www.") else host


def is_generic_host(domain: str | None) -> bool:
    if not domain:
        return True
    return any(domain == g or domain.endswith("." + g) for g in GENERIC_HOSTS)


def business_domain(url: str | None) -> str | None:
    """The business's own domain, or None for social/listing/link-in-bio URLs."""
    domain = extract_domain(url)
    return None if is_generic_host(domain) else domain


def phone_digits(phone: str | None) -> str | None:
    """Comparable key: the last 10 digits, so '+1 512…' and '512…' match."""
    if not phone:
        return None
    digits = re.sub(r"\D", "", phone)
    return digits[-10:] if len(digits) >= 7 else None


def normalize_phone(phone: str | None, country: str | None) -> str | None:
    """E.164 (+15125550101) when the country is known, otherwise cleaned digits."""
    text = clean_text(phone)
    if not text:
        return None
    digits = re.sub(r"\D", "", text)
    if len(digits) < 7:
        return None
    if text.startswith("+"):
        return "+" + digits
    if digits.startswith("00"):
        return "+" + digits[2:]
    code = CALLING_CODES.get(country or "")
    if code == "1":
        if len(digits) == 10:
            return "+1" + digits
        if len(digits) == 11 and digits.startswith("1"):
            return "+" + digits
    elif code:
        if digits.startswith(code) and len(digits) > len(code) + 6:
            return "+" + digits
        return "+" + code + digits.lstrip("0")
    return digits


def normalize_email(value: str | None) -> str | None:
    if not value:
        return None
    email = str(value).strip().strip("<>").lower()
    if email.startswith("mailto:"):
        email = email[7:]
    email = email.split("?")[0]
    return email if _EMAIL_RE.match(email) else None


def name_key(name: str | None) -> str | None:
    """Loose comparison key: 'Bright Smile Dental, PLLC' -> 'bright smile dental'."""
    if not name:
        return None
    text = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower()
    text = text.replace("&", " and ")
    text = re.sub(r"[^a-z0-9 ]+", " ", text)
    words = [w for w in text.split() if w not in _LEGAL_SUFFIXES]
    return " ".join(words) or None


# ------------------------------------------------------------------ the step

class Normalizer:
    """Step 1. `default_country` is used when a source omits the country."""

    def __init__(self, default_country: str | None = None):
        self.default_country = default_country

    def normalize(self, c: LeadCandidate, niche: str | None = None,
                  location_query: str | None = None) -> NormalizedLead:
        country = normalize_country(c.country) or self.default_country
        website = normalize_url(c.website)
        emails: list[str] = []
        for e in c.emails:
            n = normalize_email(e)
            if n and n not in emails:
                emails.append(n)
        return NormalizedLead(
            business_name=smart_title(c.name) or c.external_id,
            source=c.source,
            source_id=str(c.external_id).strip(),
            niche=clean_text(niche),
            website=website,
            domain=business_domain(website),
            emails=emails,
            phone=normalize_phone(c.phone, country),
            address=smart_title(c.address),
            city=smart_title(c.city),
            state=normalize_state(c.state, country),
            postal_code=normalize_postal(c.postal_code, country),
            country=country,
            category=clean_text(c.category),
            latitude=c.latitude,
            longitude=c.longitude,
            rating=c.rating,
            reviews_count=c.reviews_count,
            location_query=clean_text(location_query),
            extra=dict(c.extra),
            raw=c.raw,
        )
