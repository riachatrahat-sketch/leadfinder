"""Verifier provider: ZeroBounce (paid, mailbox-level).

Runs the free basic checks first and only spends a credit on addresses that
pass them. https://www.zerobounce.net/docs/email-validation-api-quickstart/
"""
from __future__ import annotations

from leadfinder.domain import EmailStatus, VerificationResult
from leadfinder.pipeline.email_verify.base import EmailVerifierProvider
from leadfinder.pipeline.email_verify.basic import BasicVerifier

STATUS_MAP = {
    "valid": EmailStatus.VERIFIED,
    "invalid": EmailStatus.INVALID,
    "spamtrap": EmailStatus.INVALID,
    "abuse": EmailStatus.INVALID,
    "do_not_mail": EmailStatus.INVALID,
    "catch-all": EmailStatus.RISKY,
    "unknown": EmailStatus.UNKNOWN,
}


class ZeroBounceVerifier(EmailVerifierProvider):
    name = "zerobounce"
    URL = "https://api.zerobounce.net/v2/validate"

    def __init__(self, session, api_key: str, precheck: BasicVerifier | None = None, timeout: float = 60.0):
        self.session = session
        self.api_key = api_key
        self.precheck = precheck
        self.timeout = timeout

    def is_configured(self) -> bool:
        return bool(self.api_key)

    def verify(self, email: str) -> VerificationResult:
        if self.precheck:
            basic = self.precheck.verify(email)
            if basic.status == EmailStatus.INVALID:
                return basic  # free rejection, no credit spent
        resp = self.session.get(self.URL, params={"api_key": self.api_key, "email": email, "ip_address": ""},
                                timeout=self.timeout)
        data = resp.json()
        if "status" not in data:
            raise RuntimeError(f"ZeroBounce: {data.get('error', resp.status_code)}")
        zb = str(data.get("status", "unknown")).lower()
        reason = zb + (f":{data['sub_status']}" if data.get("sub_status") else "")
        is_role = data.get("sub_status") == "role_based" or (self.precheck is not None and basic.is_role)
        return VerificationResult(STATUS_MAP.get(zb, EmailStatus.UNKNOWN), reason, bool(is_role), self.name,
                                  raw={k: data.get(k) for k in ("free_email", "mx_found", "did_you_mean")
                                       if data.get(k) not in (None, "")},
                                  sub_status=data.get("sub_status") or None,
                                  credits_used=0.0 if zb == "unknown" else 1.0)  # unknowns are not billed
