"""Step 5 — Store.

Writes one processed lead in a single transaction: lead (insert or merge),
identity keys, source provenance, e-mails, verification results, dedupe audit,
ingestion log and score. Dedupe is re-checked inside the transaction and the
unique (workspace_id, domain) index backs it up, so parallel workers can never
create two leads for one domain.
"""
from __future__ import annotations

from dataclasses import dataclass

from leadfinder.db.database import Conn, UniqueViolation
from leadfinder.db.repo import compliance as compliance_repo
from leadfinder.db.repo import leads as repo
from leadfinder.domain import EmailStatus, FoundEmail, NormalizedLead, VerificationResult
from leadfinder.pipeline.dedupe import DedupeResult, Deduplicator, IdentityKey, all_identity_keys
from leadfinder.pipeline.email_verify.basic import is_role_address
from leadfinder.scoring.service import ScoringService

FILLABLE = ("website", "domain", "phone", "address", "city", "state", "postal_code", "country", "category",
            "niche", "latitude", "longitude")
REFRESHABLE = ("rating", "reviews_count")


@dataclass(frozen=True)
class StoreResult:
    lead_id: str
    is_new: bool
    dedupe: DedupeResult
    new_emails: int


def lead_fields(lead: NormalizedLead, job_id: str | None) -> dict:
    return {
        "business_name": lead.business_name[:300], "website": lead.website, "domain": lead.domain,
        "phone": lead.phone, "address": lead.address, "city": lead.city, "state": lead.state,
        "postal_code": lead.postal_code, "country": (lead.country or "")[:2] or None, "niche": lead.niche,
        "category": lead.category, "location_query": lead.location_query, "latitude": lead.latitude,
        "longitude": lead.longitude, "rating": lead.rating, "reviews_count": lead.reviews_count,
        "source": lead.source, "source_record_id": lead.source_id, "created_by_job_id": job_id,
    }


def reference_for(lead: NormalizedLead) -> dict:
    """Minimal provenance — never the raw provider payload."""
    keep = ("provider", "maps_url", "npi", "taxonomy_code")
    return {k: lead.extra.get(k) for k in keep if lead.extra.get(k)}


class LeadStore:
    def __init__(self, deduplicator: Deduplicator, scoring: ScoringService):
        self.deduplicator = deduplicator
        self.scoring = scoring

    def save(self, conn: Conn, ws: str, lead: NormalizedLead, found: list[FoundEmail],
             verifications: dict[str, VerificationResult], suppressed: dict[str, str], *,
             job_id: str | None, emails_checked: bool) -> StoreResult:
        dedupe = self.deduplicator.check(conn, ws, lead)
        if not dedupe.is_duplicate:
            conn.execute("savepoint new_lead")
            try:
                lead_id = repo.insert_lead(conn, ws, lead_fields(lead, job_id))
                conn.execute("release savepoint new_lead")
            except UniqueViolation:
                # Another worker stored this domain between our check and insert.
                conn.execute("rollback to savepoint new_lead")
                owner = repo.lead_id_for_domain(conn, ws, lead.domain) if lead.domain else None
                if owner is None:
                    raise
                dedupe = DedupeResult(owner, "domain", IdentityKey("domain", lead.domain))  # type: ignore[arg-type]
        if dedupe.is_duplicate:
            lead_id = dedupe.lead_id  # type: ignore[assignment]
            self._merge(conn, ws, lead_id, lead, same_record=dedupe.strategy == "source_id")
            if dedupe.strategy != "source_id":
                repo.add_dedupe_event(conn, ws, lead_id, job_id, dedupe.strategy or "", dedupe.matched.kind,  # type: ignore[union-attr]
                                      dedupe.matched.value, lead.source, lead.source_id)  # type: ignore[union-attr]

        keys = all_identity_keys(lead)
        if lead.domain:
            owner = repo.lead_id_for_domain(conn, ws, lead.domain)
            if owner and owner != lead_id:
                keys = [k for k in keys if k.kind != "domain"]
        repo.add_identities(conn, ws, lead_id, [(k.kind, k.value) for k in keys])
        repo.upsert_source_ref(conn, ws, lead_id, lead.source, lead.source_id, job_id, lead.niche,
                               lead.location_query, reference_for(lead))

        all_found = [FoundEmail(e, lead.source) for e in lead.emails] + found
        new_emails = self.save_emails(conn, ws, lead_id, all_found, verifications, suppressed,
                                      emails_checked=emails_checked, rescore=False, job_id=job_id)
        if lead.domain and lead.domain in suppressed:
            repo.update_lead(conn, ws, lead_id, {"do_not_contact": True})
        self.scoring.refresh_lead(conn, ws, lead_id)
        compliance_repo.log_ingestion(
            conn, ws, kind="source_record", source=lead.source, source_record_id=lead.source_id, job_id=job_id,
            lead_id=lead_id, status="duplicate" if dedupe.is_duplicate else "accepted",
            reason=f"same {dedupe.matched.kind}" if dedupe.is_duplicate and dedupe.matched else None,
            reference=reference_for(lead))
        return StoreResult(lead_id, not dedupe.is_duplicate, dedupe, new_emails)

    def save_emails(self, conn: Conn, ws: str, lead_id: str, emails: list[FoundEmail],
                    verifications: dict[str, VerificationResult], suppressed: dict[str, str], *,
                    emails_checked: bool, rescore: bool = True, job_id: str | None = None) -> int:
        new_count = 0
        seen: set[str] = set()
        for f in emails:
            if f.email in seen:
                continue
            seen.add(f.email)
            domain = f.email.rpartition("@")[2]
            is_suppressed = f.email in suppressed or domain in suppressed
            if repo.add_email(conn, ws, lead_id, f.email, f.provider, f.confidence, is_role_address(f.email),
                              status=EmailStatus.SUPPRESSED.value if is_suppressed else EmailStatus.UNVERIFIED.value,
                              reason="on suppression list" if is_suppressed else None):
                new_count += 1
            repo.add_identities(conn, ws, lead_id, [("email", f.email)])
        for email, result in verifications.items():
            row = repo.email_row(conn, ws, lead_id, email)
            if not row or row["status"] == EmailStatus.SUPPRESSED.value:
                continue
            repo.record_verification(conn, ws, row["id"], result.provider, result.status.value, result.reason,
                                     result.sub_status, result.is_role, result.credits_used, result.raw)
            compliance_repo.log_ingestion(
                conn, ws, kind="email_verification", source=result.provider, source_record_id=row["id"],
                job_id=job_id, lead_id=lead_id,
                status="error" if result.reason.startswith("provider_error") else "accepted",
                reason=f"{result.status.value}: {result.reason}"[:500])
        if emails_checked:
            conn.execute("update public.leads set emails_checked_at = now() where workspace_id = %s and id = %s",
                         (ws, lead_id))
        if rescore:
            self.scoring.refresh_lead(conn, ws, lead_id)
        return new_count

    @staticmethod
    def _merge(conn: Conn, ws: str, lead_id: str, lead: NormalizedLead, same_record: bool) -> None:
        """Fill gaps on the existing lead; never overwrite data it already has."""
        existing = repo.get_lead(conn, ws, lead_id) or {}
        incoming = lead_fields(lead, None)
        changes = {f: incoming[f] for f in FILLABLE
                   if incoming[f] not in (None, "") and existing.get(f) in (None, "")}
        if same_record:
            changes.update({f: incoming[f] for f in REFRESHABLE
                            if incoming[f] is not None and incoming[f] != existing.get(f)})
        if "domain" in changes:
            owner = repo.lead_id_for_domain(conn, ws, changes["domain"])
            if owner and owner != lead_id:
                changes.pop("domain")
                changes.pop("website", None)
        repo.update_lead(conn, ws, lead_id, changes)
