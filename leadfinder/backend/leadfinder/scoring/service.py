"""Applies a workspace's scoring rules to stored leads."""
from __future__ import annotations

from datetime import datetime, timezone

from leadfinder.db.database import Conn
from leadfinder.db.repo import leads as lead_repo
from leadfinder.db.repo import scoring as scoring_repo
from leadfinder.scoring.engine import ScoreResult, rules_from_rows, score_lead

STATUS_RANK = {"verified": 6, "likely_valid": 5, "risky": 4, "unknown": 3, "unverified": 2}


def pick_primary_email(emails: list[dict]) -> dict | None:
    """Best usable address: by status, then personal over shared inboxes, then provider confidence."""
    usable = [e for e in emails if e["status"] in STATUS_RANK]
    if not usable:
        return None
    return max(usable, key=lambda e: (STATUS_RANK[e["status"]], not e["is_role"], e.get("confidence") or 0,
                                      -e["created_at"].timestamp() if isinstance(e.get("created_at"), datetime) else 0))


class ScoringService:
    def refresh_lead(self, conn: Conn, ws: str, lead_id: str) -> ScoreResult | None:
        """Recompute primary e-mail, engagement counters and score for one lead."""
        lead = lead_repo.get_lead(conn, ws, lead_id)
        if lead is None:
            return None
        emails = lead_repo.list_emails(conn, ws, lead_id)
        best = pick_primary_email(emails)
        lead_repo.set_primary_email(conn, ws, lead_id, best["id"] if best else None)
        if best:
            lead["primary_email"], lead["primary_email_status"] = best["email"], best["status"]
        elif emails:
            # Nothing usable: show the most telling status (e.g. invalid/suppressed).
            worst = sorted(emails, key=lambda e: e["created_at"])[0]
            lead["primary_email"], lead["primary_email_status"] = None, worst["status"]
        else:
            lead["primary_email"], lead["primary_email_status"] = None, None

        counts = conn.one(
            "select count(*) filter (where event_type = 'reply') as reply_count, "
            "count(*) filter (where event_type = 'click') as click_count, "
            "count(*) filter (where event_type = 'site_visit') as site_visit_count, "
            "max(occurred_at) filter (where event_type in ('reply','click','site_visit')) as last_engaged_at, "
            "bool_or(event_type in ('unsubscribe','complaint')) as stop "
            "from public.engagement_events where workspace_id = %s and lead_id = %s", (ws, lead_id)) or {}
        lead.update({k: counts.get(k) or 0 for k in ("reply_count", "click_count", "site_visit_count")})
        lead["last_engaged_at"] = counts.get("last_engaged_at")
        if counts.get("stop"):
            lead["do_not_contact"] = True

        settings = scoring_repo.settings(conn, ws)
        rules = rules_from_rows(scoring_repo.rules(conn, ws, active_only=True))
        result = score_lead(lead, rules, settings["hot_min_score"], settings["warm_min_score"])
        lead_repo.update_lead(conn, ws, lead_id, {
            "primary_email": lead["primary_email"], "primary_email_status": lead["primary_email_status"],
            "reply_count": lead["reply_count"], "click_count": lead["click_count"],
            "site_visit_count": lead["site_visit_count"], "last_engaged_at": lead["last_engaged_at"],
            "do_not_contact": bool(lead.get("do_not_contact")), "score": result.score,
            "temperature": result.temperature, "score_breakdown": result.breakdown,
            "scored_at": datetime.now(timezone.utc),
        })
        return result
