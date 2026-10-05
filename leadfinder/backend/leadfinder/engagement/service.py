"""Stores engagement events, keeps the suppression list in sync and re-scores leads."""
from __future__ import annotations

import hashlib
import json
import logging
import secrets
from dataclasses import dataclass, field

from leadfinder.db.database import Database
from leadfinder.db.repo import compliance as compliance_repo
from leadfinder.db.repo import leads as lead_repo
from leadfinder.engagement.adapters import ADAPTERS, IGNORED
from leadfinder.scoring.service import ScoringService

log = logging.getLogger(__name__)

SUPPRESS_ON = {"unsubscribe": "unsubscribe", "complaint": "complaint", "bounce": "bounce"}


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def new_token() -> str:
    return secrets.token_urlsafe(32)


@dataclass
class IngestSummary:
    accepted: int = 0
    duplicates: int = 0
    ignored: int = 0
    unmatched: int = 0
    suppressed: int = 0
    details: list[str] = field(default_factory=list)


class EngagementService:
    def __init__(self, db: Database, scoring: ScoringService):
        self.db = db
        self.scoring = scoring

    def endpoint_for_token(self, platform: str, token: str) -> dict | None:
        with self.db.service() as conn:
            return conn.one("select id, workspace_id, platform from public.webhook_endpoints "
                            "where token_hash = %s and platform = %s and is_active", (hash_token(token), platform))

    def ingest(self, endpoint: dict, payload) -> IngestSummary:
        platform, ws = endpoint["platform"], endpoint["workspace_id"]
        adapter = ADAPTERS[platform]
        events = adapter.parse(payload)
        summary = IngestSummary()
        touched: set[str] = set()
        with self.db.service() as conn:
            conn.execute("update public.webhook_endpoints set last_received_at = now() where id = %s", (endpoint["id"],))
            for ev in events:
                ref = {"type": ev.original_type, "campaign": ev.campaign_ref}
                if ev.event_type == IGNORED:
                    summary.ignored += 1
                    compliance_repo.log_ingestion(conn, ws, kind="webhook_event", source=platform,
                                                  source_record_id=ev.external_event_id, status="ignored",
                                                  reason=f"event type '{ev.original_type}' is not tracked", reference=ref)
                    continue
                if not ev.email:
                    summary.ignored += 1
                    compliance_repo.log_ingestion(conn, ws, kind="webhook_event", source=platform,
                                                  source_record_id=ev.external_event_id, status="rejected",
                                                  reason="no e-mail address in payload", reference=ref)
                    continue
                # Compliance first: stop-events are honoured even if the lead is unknown to us.
                if ev.event_type in SUPPRESS_ON:
                    if compliance_repo.add_suppression(conn, ws, "email", ev.email, SUPPRESS_ON[ev.event_type],
                                                       "webhook", note=f"{platform} {ev.original_type}"):
                        summary.suppressed += 1
                    status = "invalid" if ev.event_type == "bounce" else "suppressed"
                    touched.update(lead_repo.mark_email_everywhere(conn, ws, ev.email, status, f"{ev.event_type} via {platform}"))
                matches = lead_repo.lead_ids_by_email(conn, ws, ev.email)
                if not matches:
                    summary.unmatched += 1
                    compliance_repo.log_ingestion(conn, ws, kind="webhook_event", source=platform,
                                                  source_record_id=ev.external_event_id, status="ignored",
                                                  reason="no lead with this e-mail", reference=ref)
                    continue
                inserted_any = False
                for m in matches:
                    new_id = conn.scalar(
                        "insert into public.engagement_events (workspace_id, lead_id, lead_email_id, email, event_type, "
                        "occurred_at, platform, webhook_endpoint_id, external_event_id, campaign_ref, metadata) "
                        "values (%s, %s, %s, %s, %s::public.engagement_type, %s, %s, %s, %s, %s, %s::jsonb) "
                        "on conflict (workspace_id, platform, external_event_id, lead_id) do nothing returning id",
                        (ws, m["lead_id"], m["lead_email_id"], ev.email, ev.event_type, ev.occurred_at, platform,
                         endpoint["id"], ev.external_event_id, ev.campaign_ref, json.dumps(ev.metadata)))
                    if new_id:
                        inserted_any = True
                        touched.add(m["lead_id"])
                if inserted_any:
                    summary.accepted += 1
                    status = "accepted"
                else:
                    summary.duplicates += 1
                    status = "duplicate"
                compliance_repo.log_ingestion(conn, ws, kind="webhook_event", source=platform,
                                              source_record_id=ev.external_event_id, status=status,
                                              lead_id=matches[0]["lead_id"], reason=ev.event_type, reference=ref)
            for lead_id in touched:
                self.scoring.refresh_lead(conn, ws, lead_id)
        return summary
