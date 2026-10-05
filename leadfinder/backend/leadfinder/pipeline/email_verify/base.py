"""Step 4 — Email Verify: provider contract and the step that runs it."""
from __future__ import annotations

import logging
from abc import ABC, abstractmethod

from leadfinder.domain import EmailStatus, VerificationResult

log = logging.getLogger(__name__)


class EmailVerifierProvider(ABC):
    """Checks one address. Implement this for NeverBounce, Kickbox, MillionVerifier…

    Must map the vendor's answer onto `EmailStatus`:
      verified      mailbox exists (only real SMTP-level providers may return this)
      likely_valid  domain accepts mail, mailbox not checked
      risky         catch-all / accept-all / disposable-ish
      invalid       will bounce
      unknown       provider could not decide
    """

    name: str

    def is_configured(self) -> bool:
        return True

    @abstractmethod
    def verify(self, email: str) -> VerificationResult: ...


class EmailVerifier:
    """The pipeline step. Never raises: a provider failure becomes `unknown`."""

    def __init__(self, provider: EmailVerifierProvider):
        self.provider = provider

    @property
    def name(self) -> str:
        return self.provider.name

    def verify(self, email: str) -> VerificationResult:
        try:
            return self.provider.verify(email)
        except Exception as exc:  # noqa: BLE001
            log.warning("Verifier %s failed for %s: %s", self.provider.name, email, exc)
            return VerificationResult(EmailStatus.UNKNOWN, f"provider_error: {exc}"[:200], False,
                                      self.provider.name)

    def verify_many(self, emails: list[str]) -> dict[str, VerificationResult]:
        return {e: self.verify(e) for e in dict.fromkeys(emails)}
