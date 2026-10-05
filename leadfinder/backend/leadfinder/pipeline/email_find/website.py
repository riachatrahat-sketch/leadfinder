"""Email finder provider: crawl the business's own website (free).

Polite by design: respects robots.txt, identifies itself, fetches only a few
well-known pages, and keeps only addresses on the business's domain (or a
common free-mail domain, which small businesses often use).
"""
from __future__ import annotations

import html
import logging
import re
from urllib.parse import urljoin, urlparse
from urllib.robotparser import RobotFileParser

from leadfinder.domain import FoundEmail
from leadfinder.pipeline.email_find.base import EmailFinderProvider
from leadfinder.pipeline.normalize import normalize_url

log = logging.getLogger(__name__)

EMAIL_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,24}")
MAILTO_RE = re.compile(r"mailto:([^\"'?>\s]+)", re.I)
CFEMAIL_RE = re.compile(r'data-cfemail="([0-9a-fA-F]+)"')
OBFUSCATED_RE = re.compile(
    r"([A-Za-z0-9._%+\-]+)\s*(?:\[at\]|\(at\)|\s+at\s+)\s*([A-Za-z0-9\-]+)\s*(?:\[dot\]|\(dot\)|\s+dot\s+)\s*([A-Za-z]{2,24})",
    re.I,
)
JUNK_SUFFIXES = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".css", ".js", ".ico", ".pdf")
JUNK_DOMAINS = {
    "example.com", "example.org", "domain.com", "email.com", "yourdomain.com", "sentry.io",
    "wixpress.com", "sentry-next.wixpress.com", "godaddy.com", "squarespace.com", "wordpress.com",
    "schema.org", "w3.org",
}
JUNK_LOCAL_PARTS = {"user", "name", "email", "your", "yourname", "john.doe", "test", "example"}
FREEMAIL = {
    "gmail.com", "yahoo.com", "hotmail.com", "outlook.com", "aol.com", "icloud.com",
    "live.com", "msn.com", "protonmail.com", "proton.me", "ymail.com", "me.com", "comcast.net",
}


def decode_cfemail(hex_string: str) -> str | None:
    """Decode Cloudflare's email obfuscation (data-cfemail)."""
    try:
        data = bytes.fromhex(hex_string)
        key = data[0]
        return "".join(chr(b ^ key) for b in data[1:])
    except (ValueError, IndexError):
        return None


def extract_emails(page_html: str) -> list[str]:
    text = html.unescape(page_html)
    found: list[str] = []
    candidates = MAILTO_RE.findall(text)
    candidates += [decode_cfemail(h) or "" for h in CFEMAIL_RE.findall(text)]
    candidates += EMAIL_RE.findall(text)
    candidates += [f"{u}@{d}.{t}" for u, d, t in OBFUSCATED_RE.findall(text)]
    for raw in candidates:
        email = clean_email(raw)
        if email and email not in found:
            found.append(email)
    return found


def clean_email(raw: str) -> str | None:
    email = raw.strip().strip(".,;:'\"()<>[]").lower()
    email = email.split("?")[0]
    if email.startswith("mailto:"):
        email = email[7:]
    if not EMAIL_RE.fullmatch(email):
        return None
    local, _, domain = email.rpartition("@")
    if email.endswith(JUNK_SUFFIXES) or domain in JUNK_DOMAINS or local in JUNK_LOCAL_PARTS:
        return None
    if re.search(r"@\d+x\.", email):  # retina image names like logo@2x.png
        return None
    if len(email) > 254 or len(local) > 64:
        return None
    return email


def keep_for_domain(emails: list[str], site_domain: str) -> list[str]:
    kept = []
    for e in emails:
        d = e.rpartition("@")[2]
        if d == site_domain or d.endswith("." + site_domain) or site_domain.endswith("." + d) or d in FREEMAIL:
            kept.append(e)
    return kept


class WebsiteCrawlerProvider(EmailFinderProvider):
    name = "website"
    paid = False

    def __init__(self, session, paths: list[str], user_agent: str, timeout: float = 10.0,
                 max_bytes: int = 1_500_000):
        self.session = session
        self.paths = paths
        self.user_agent = user_agent
        self.timeout = timeout
        self.max_bytes = max_bytes

    def find(self, domain: str, website: str | None) -> list[FoundEmail]:
        url = normalize_url(website) or f"https://{domain}/"
        parsed = urlparse(url)
        root = f"{parsed.scheme}://{parsed.netloc}"
        robots = self._robots(root)

        found: list[str] = []
        visited: set[str] = set()
        for path in self.paths:
            page = urljoin(root + "/", path.lstrip("/"))
            if page in visited:
                continue
            visited.add(page)
            if robots is not None and not robots.can_fetch(self.user_agent, page):
                continue
            body = self._fetch(page)
            if body is None:
                continue
            for e in keep_for_domain(extract_emails(body), domain):
                if e not in found:
                    found.append(e)
        # Emails on the business's own domain first.
        found.sort(key=lambda e: e.rpartition("@")[2] in FREEMAIL)
        return [FoundEmail(e, self.name) for e in found]

    def _headers(self) -> dict[str, str]:
        return {"User-Agent": self.user_agent, "Accept": "text/html,application/xhtml+xml"}

    def _robots(self, root: str) -> RobotFileParser | None:
        try:
            resp = self.session.get(f"{root}/robots.txt", headers=self._headers(), timeout=self.timeout)
        except Exception:  # noqa: BLE001 - network errors mean "no robots info"
            return None
        if resp.status_code != 200:
            return None
        parser = RobotFileParser()
        parser.parse(resp.text.splitlines())
        return parser

    def _fetch(self, url: str) -> str | None:
        try:
            resp = self.session.get(url, headers=self._headers(), timeout=self.timeout,
                                    allow_redirects=True)
        except Exception as exc:  # noqa: BLE001
            log.debug("fetch failed %s: %s", url, exc)
            return None
        ctype = resp.headers.get("Content-Type", "")
        if resp.status_code != 200 or ("html" not in ctype and "text" not in ctype):
            return None
        return resp.text[: self.max_bytes]
