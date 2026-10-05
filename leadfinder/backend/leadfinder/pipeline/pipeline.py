"""The lead processing pipeline:

    Source ─► Normalize ─► Dedupe ─► Email Find ─► Email Verify ─► Store (+ Scoring)

Each step is its own module; this class decides the order and what passes
between them. Network-heavy steps run outside database transactions; Store is
one short transaction. A failing provider never loses the lead.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field

from leadfinder.db.database import Database
from leadfinder.db.repo import compliance as compliance_repo
from leadfinder.db.repo import leads as lead_repo
from leadfinder.domain import EmailStatus, FoundEmail, LeadCandidate, NormalizedLead, VerificationResult
from leadfinder.pipeline.dedupe import Deduplicator
from leadfinder.pipeline.email_find import EmailFinder
from leadfinder.pipeline.email_verify import EmailVerifier
from leadfinder.pipeline.normalize import Normalizer
from leadfinder.pipeline.relevance import is_relevant
from leadfinder.pipeline.store import LeadStore, reference_for

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class PipelineOptions:
    find_emails: bool = True
    verify_emails: bool = True
    require_relevance: bool = True
    verification_cache_days: int = 30


@dataclass
class PipelineResult:
    outcome: str                       # new | duplicate | rejected
    lead_id: str | None = None
    reason: str | None = None
    new_emails: int = 0
    verified_emails: int = 0
    warnings: list[str] = field(default_factory=list)


class LeadPipeline:
    def __init__(self, db: Database, normalizer: Normalizer, deduplicator: Deduplicator, finder: EmailFinder,
                 verifier: EmailVerifier, store: LeadStore):
        self.db = db
        self.normalizer = normalizer
        self.deduplicator = deduplicator
        self.finder = finder
        self.verifier = verifier
        self.store = store

    # ------------------------------------------------------------------ one source record
    def process(self, ws: str, candidate: LeadCandidate, *, job_id: str | None = None, niche: str | None = None,
                location: str | None = None, options: PipelineOptions = PipelineOptions()) -> PipelineResult:
        # 1. Normalize
        lead = self.normalizer.normalize(candidate, niche=niche, location_query=location)

        rejection = self._rejection_reason(lead, niche, options)
        if rejection:
            with self.db.service() as conn:
                compliance_repo.log_ingestion(conn, ws, kind="source_record", source=lead.source,
                                              source_record_id=lead.source_id, job_id=job_id, status="rejected",
                                              reason=rejection, reference=reference_for(lead))
            return PipelineResult("rejected", reason=rejection)

        # 2. Dedupe (Store re-checks inside its transaction)
        with self.db.service() as conn:
            dedupe = self.deduplicator.check(conn, ws, lead)
            known = ({e["email"] for e in lead_repo.list_emails(conn, ws, dedupe.lead_id)}
                     if dedupe.is_duplicate else set())
            suppressed = compliance_repo.suppressed_values(conn, ws, lead.emails, [lead.domain] if lead.domain else [])

        # 3. Email Find — new leads with their own website only; never guesses addresses.
        found: list[FoundEmail] = []
        warnings: list[str] = []
        emails_checked = False
        domain_blocked = bool(lead.domain and lead.domain in suppressed)
        if options.find_emails and not dedupe.is_duplicate and lead.domain and not domain_blocked:
            found, warnings = self.finder.find(lead)
            emails_checked = True
            if found:
                with self.db.service() as conn:
                    suppressed.update(compliance_repo.suppressed_values(conn, ws, [f.email for f in found], []))

        # 4. Email Verify — every new, non-suppressed address
        verifications: dict[str, VerificationResult] = {}
        if options.verify_emails:
            candidates = [e for e in [*lead.emails, *(f.email for f in found)]
                          if e not in known and e not in suppressed and e.rpartition("@")[2] not in suppressed]
            verifications = self._verify(ws, candidates, options.verification_cache_days)

        # 5. Store (+ scoring)
        with self.db.service() as conn:
            stored = self.store.save(conn, ws, lead, found, verifications, suppressed, job_id=job_id,
                                     emails_checked=emails_checked)
        verified = sum(1 for v in verifications.values() if v.status == EmailStatus.VERIFIED)
        return PipelineResult("new" if stored.is_new else "duplicate", stored.lead_id, None,
                              stored.new_emails, verified, warnings)

    # ------------------------------------------------------------------ existing lead
    def recheck_emails(self, ws: str, lead_id: str, *, force: bool = False, job_id: str | None = None,
                       cache_days: int = 30) -> PipelineResult:
        """Run Email Find + Email Verify again for a stored lead."""
        with self.db.service() as conn:
            row = lead_repo.get_lead(conn, ws, lead_id)
            if row is None:
                raise KeyError(f"lead {lead_id} not found")
            emails = lead_repo.list_emails(conn, ws, lead_id)
            suppressed = compliance_repo.suppressed_values(conn, ws, [e["email"] for e in emails],
                                                           [row["domain"]] if row["domain"] else [])
        known = [e["email"] for e in emails]
        found: list[FoundEmail] = []
        warnings: list[str] = []
        if row["domain"] and row["domain"] not in suppressed and (force or not row["emails_checked_at"]):
            probe = NormalizedLead(business_name=row["business_name"], source=row["source"],
                                   source_id=row["source_record_id"], website=row["website"], domain=row["domain"])
            found, warnings = self.finder.find(probe)
            found = [f for f in found if f.email not in known]
            if found:
                with self.db.service() as conn:
                    suppressed.update(compliance_repo.suppressed_values(conn, ws, [f.email for f in found], []))
        to_check = [f.email for f in found if f.email not in suppressed] + [
            e["email"] for e in emails
            if e["status"] != EmailStatus.SUPPRESSED.value and e["email"] not in suppressed
            and (force or e["status"] == EmailStatus.UNVERIFIED.value)]
        verifications = self._verify(ws, to_check, 0 if force else cache_days)
        with self.db.service() as conn:
            new = self.store.save_emails(conn, ws, lead_id, found, verifications, suppressed,
                                         emails_checked=bool(row["domain"]), job_id=job_id)
        verified = sum(1 for v in verifications.values() if v.status == EmailStatus.VERIFIED)
        return PipelineResult("duplicate", lead_id, None, new, verified, warnings)

    # ------------------------------------------------------------------ helpers
    @staticmethod
    def _rejection_reason(lead: NormalizedLead, niche: str | None, options: PipelineOptions) -> str | None:
        if not lead.business_name or not lead.source_id:
            return "missing name or source id"
        if lead.extra.get("permanently_closed"):
            return "permanently closed"
        if options.require_relevance and niche and lead.source == "google_maps" and not is_relevant(lead, niche):
            return f"not relevant to '{niche}' (category: {lead.category or 'unknown'})"
        return None

    def _verify(self, ws: str, emails: list[str], cache_days: int) -> dict[str, VerificationResult]:
        results: dict[str, VerificationResult] = {}
        for email in dict.fromkeys(emails):
            cached = None
            if cache_days > 0:
                with self.db.service() as conn:
                    cached = lead_repo.recent_verification(conn, ws, email, self.verifier.name, cache_days)
            if cached:
                results[email] = VerificationResult(EmailStatus(cached["status"]), cached["reason"] or "cached",
                                                    bool(cached["is_role"]), self.verifier.name,
                                                    sub_status=cached["sub_status"], credits_used=0.0)
            else:
                results[email] = self.verifier.verify(email)
        return results
