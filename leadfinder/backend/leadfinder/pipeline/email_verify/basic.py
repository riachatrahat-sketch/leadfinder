"""Verifier provider: free checks — syntax, disposable domain, role inbox, and
whether the domain has a mail server (MX via DNS-over-HTTPS).

It proves the *domain* accepts mail, not that the mailbox exists, so the best
result it gives is `likely_valid`, never `verified`.
"""
from __future__ import annotations

import logging
import re

from leadfinder.domain import EmailStatus, VerificationResult
from leadfinder.pipeline.email_verify.base import EmailVerifierProvider

log = logging.getLogger(__name__)

SYNTAX_RE = re.compile(
    r"^(?=.{3,254}$)[a-z0-9!#$%&'*+/=?^_`{|}~-]+(?:\.[a-z0-9!#$%&'*+/=?^_`{|}~-]+)*"
    r"@(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,24}$"
)
ROLE_LOCAL_PARTS = {
    "info", "contact", "hello", "office", "admin", "support", "sales", "help", "team",
    "enquiries", "inquiries", "enquiry", "inquiry", "mail", "reception", "frontdesk",
    "appointments", "booking", "bookings", "billing", "accounts", "marketing", "careers",
    "jobs", "hr", "noreply", "no-reply", "webmaster", "postmaster",
}
DISPOSABLE_DOMAINS = {
    "mailinator.com", "guerrillamail.com", "10minutemail.com", "tempmail.com", "temp-mail.org",
    "yopmail.com", "trashmail.com", "getnada.com", "dispostable.com", "sharklasers.com",
    "throwawaymail.com", "maildrop.cc", "fakeinbox.com",
}


def is_role_address(email: str) -> bool:
    return email.partition("@")[0] in ROLE_LOCAL_PARTS


class DnsLookupError(Exception):
    pass


class DnsOverHttpsResolver:
    """MX/A lookups over HTTPS (JSON API) — no extra dependency."""

    NXDOMAIN = 3

    def __init__(self, session, url: str = "https://cloudflare-dns.com/dns-query", timeout: float = 8.0):
        self.session = session
        self.url = url
        self.timeout = timeout

    def query(self, name: str, rtype: str) -> tuple[int, list[str]]:
        try:
            resp = self.session.get(self.url, params={"name": name, "type": rtype},
                                    headers={"Accept": "application/dns-json"}, timeout=self.timeout)
            data = resp.json()
        except Exception as exc:  # noqa: BLE001
            raise DnsLookupError(str(exc)) from exc
        return int(data.get("Status", 2)), [a.get("data", "") for a in data.get("Answer") or []]


class BasicVerifier(EmailVerifierProvider):
    name = "basic"

    def __init__(self, resolver: DnsOverHttpsResolver):
        self.resolver = resolver
        self._cache: dict[str, tuple[EmailStatus, str]] = {}

    def verify(self, email: str) -> VerificationResult:
        email = email.strip().lower()
        if not SYNTAX_RE.match(email):
            return self._r(EmailStatus.INVALID, "bad_syntax", False)
        domain = email.rpartition("@")[2]
        is_role = is_role_address(email)
        if domain in DISPOSABLE_DOMAINS:
            return self._r(EmailStatus.INVALID, "disposable_domain", is_role)
        status, reason = self._domain_status(domain)
        return self._r(status, reason, is_role)

    def _domain_status(self, domain: str) -> tuple[EmailStatus, str]:
        if domain not in self._cache:
            result = self._check_domain(domain)
            if result[0] == EmailStatus.UNKNOWN:
                return result  # don't cache transient DNS failures
            if len(self._cache) > 10_000:
                self._cache.clear()
            self._cache[domain] = result
        return self._cache[domain]

    def _check_domain(self, domain: str) -> tuple[EmailStatus, str]:
        try:
            code, answers = self.resolver.query(domain, "MX")
            if code == DnsOverHttpsResolver.NXDOMAIN:
                return EmailStatus.INVALID, "domain_not_found"
            mx_hosts = [a.split()[-1].rstrip(".") for a in answers if a.strip()]
            if mx_hosts == [""]:
                return EmailStatus.INVALID, "null_mx"  # domain explicitly accepts no mail
            if mx_hosts:
                return EmailStatus.LIKELY_VALID, "mx_found"
            _, answers = self.resolver.query(domain, "A")
            if answers:
                return EmailStatus.RISKY, "no_mx_uses_a_record"
            return EmailStatus.INVALID, "no_mail_server"
        except DnsLookupError as exc:
            log.warning("DNS lookup failed for %s: %s", domain, exc)
            return EmailStatus.UNKNOWN, "dns_error"

    def _r(self, status: EmailStatus, reason: str, is_role: bool) -> VerificationResult:
        return VerificationResult(status, reason, is_role, self.name)
