"""The end-of-search report, computed from the database (not from counters),
so it is correct even if a job was retried after a crash."""
from __future__ import annotations

from leadfinder.db.database import Conn

STATUSES = ("verified", "likely_valid", "risky", "unknown", "invalid", "suppressed", "unverified")


def search_report(conn: Conn, ws: str, job: dict) -> dict:
    jid = job["id"]
    # One outcome per place: the first non-error result (a retried job may have seen a place twice).
    src = conn.one(
        "with first as (select distinct on (source_record_id) status, reason from public.ingestion_logs "
        "  where workspace_id = %s and job_id = %s and kind = 'source_record' "
        "  order by source_record_id, (status = 'error'), ingested_at) "
        "select count(*) as seen, "
        "count(*) filter (where status = 'rejected') as rejected, "
        "count(*) filter (where status = 'rejected' and reason = 'permanently closed') as closed, "
        "count(*) filter (where status = 'rejected' and reason like 'not relevant%%') as not_relevant, "
        "count(*) filter (where status = 'duplicate') as duplicates, "
        "count(*) filter (where status = 'error') as errors from first", (ws, jid)) or {}

    leads = conn.one(
        "select count(*) as new_leads, "
        "count(*) filter (where domain is not null) as with_website, "
        "count(*) filter (where website is null) as without_website, "
        "count(*) filter (where website is not null and domain is null) as social_only, "
        "count(*) filter (where phone is not null) as with_phone, "
        "count(*) filter (where do_not_contact) as do_not_contact "
        "from public.leads where workspace_id = %s and created_by_job_id = %s", (ws, jid)) or {}
    duplicates = int(src.get("duplicates") or 0)

    # Per-lead e-mail outcome for the new leads
    per_lead = conn.all(
        "select l.id, l.domain, l.emails_checked_at, l.primary_email_status::text as primary_status, "
        "count(e.id) as email_count "
        "from public.leads l left join public.lead_emails e on e.workspace_id = l.workspace_id and e.lead_id = l.id "
        "where l.workspace_id = %s and l.created_by_job_id = %s group by l.id", (ws, jid))
    by_status = {s: 0 for s in STATUSES}
    with_email = website_no_email = 0
    for r in per_lead:
        if r["email_count"]:
            with_email += 1
            by_status[r["primary_status"] or "unverified"] = by_status.get(r["primary_status"] or "unverified", 0) + 1
        elif r["domain"]:
            website_no_email += 1

    emails = conn.all(
        "select e.found_by, e.status::text as status, count(*) as n from public.lead_emails e "
        "join public.leads l on l.workspace_id = e.workspace_id and l.id = e.lead_id "
        "where l.workspace_id = %s and l.created_by_job_id = %s group by 1, 2", (ws, jid))
    found_by: dict[str, int] = {}
    email_level = {s: 0 for s in STATUSES}
    for r in emails:
        found_by[r["found_by"]] = found_by.get(r["found_by"], 0) + r["n"]
        email_level[r["status"]] = email_level.get(r["status"], 0) + r["n"]

    verif = conn.one(
        "select coalesce(sum(credits_used), 0) as credits, "
        "count(*) filter (where reason like 'provider_error%%') as provider_errors "
        "from public.email_verifications v join public.lead_emails e "
        "on e.workspace_id = v.workspace_id and e.id = v.lead_email_id "
        "join public.leads l on l.workspace_id = e.workspace_id and l.id = e.lead_id "
        "where l.workspace_id = %s and l.created_by_job_id = %s", (ws, jid)) or {}

    errors = conn.all(
        "select source_record_id, kind, reason from public.ingestion_logs l "
        "where workspace_id = %s and job_id = %s and status = 'error' and not exists ("
        "  select 1 from public.ingestion_logs ok where ok.workspace_id = l.workspace_id and ok.job_id = l.job_id "
        "  and ok.kind = l.kind and ok.source_record_id = l.source_record_id and ok.status <> 'error') "
        "order by ingested_at limit 50", (ws, jid))
    rejected_examples = conn.all(
        "select source_record_id, reason from public.ingestion_logs where workspace_id = %s and job_id = %s "
        "and kind = 'source_record' and status = 'rejected' order by ingested_at limit 20", (ws, jid))

    new_leads = int(leads.get("new_leads") or 0)
    target = job.get("requested_limit") or 0
    return {
        "query": {"source": job.get("source"), "niche": job.get("niche"), "location": job.get("location"),
                  "target_new_leads": target},
        "places_seen": int(src.get("seen") or 0),
        "rejected": {"total": int(src.get("rejected") or 0), "permanently_closed": int(src.get("closed") or 0),
                     "not_relevant": int(src.get("not_relevant") or 0),
                     "other": int((src.get("rejected") or 0) - (src.get("closed") or 0) - (src.get("not_relevant") or 0))},
        "duplicates": int(duplicates),
        "new_leads": new_leads,
        "target_reached": new_leads >= target,
        "leads_with_website": int(leads.get("with_website") or 0),
        "leads_without_website": int(leads.get("without_website") or 0),
        "leads_with_social_link_only": int(leads.get("social_only") or 0),
        "leads_with_phone": int(leads.get("with_phone") or 0),
        "leads_with_email": with_email,
        "leads_website_but_no_email": website_no_email,
        "leads_by_best_email_status": by_status,
        "verified_leads": by_status.get("verified", 0),
        "verification_failures": {
            "invalid": email_level.get("invalid", 0),
            "risky_catch_all": email_level.get("risky", 0),
            "unknown": email_level.get("unknown", 0),
            "provider_errors": int(verif.get("provider_errors") or 0),
        },
        "emails_by_status": email_level,
        "emails_found_by": found_by,
        "verification_credits_used": float(verif.get("credits") or 0),
        "do_not_contact": int(leads.get("do_not_contact") or 0),
        "errors": errors,
        "rejected_examples": rejected_examples,
    }
