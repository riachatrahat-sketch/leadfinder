"""Leads, their sources, identity keys, dedupe audit, e-mails and verifications.

Functions take an open `Conn` plus `workspace_id`; the caller owns the transaction.
In service transactions every query is explicitly scoped by workspace_id.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Iterable

from leadfinder.db.database import Conn

LEAD_WRITE_COLUMNS = (
    "business_name", "website", "domain", "phone", "address", "city", "state", "postal_code", "country",
    "niche", "category", "location_query", "latitude", "longitude", "rating", "reviews_count",
    "source", "source_record_id", "created_by_job_id",
)
LEAD_SCORE_COLUMNS = ("primary_email", "primary_email_status", "score", "temperature", "score_breakdown",
                      "scored_at", "do_not_contact", "emails_checked_at", "reply_count", "click_count",
                      "site_visit_count", "last_engaged_at")
LIST_COLUMNS = ("id, business_name, niche, city, state, country, location_query, website, domain, phone, "
                "address, primary_email, primary_email_status, source, score, temperature, do_not_contact, "
                "rating, reviews_count, created_at")
SORTS = {
    "score": "score desc, id",
    "newest": "created_at desc, id",
    "name": "business_name asc, id",
    "engaged": "last_engaged_at desc nulls last, id",
}


def _like(text: str) -> str:
    return "%" + text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


# ------------------------------------------------------------------ identity / dedupe
def find_lead_by_identity(conn: Conn, ws: str, kind: str, value: str) -> str | None:
    return conn.scalar("select lead_id from public.lead_identities where workspace_id = %s and kind = %s "
                       "and value = %s order by created_at limit 1", (ws, kind, value))


def lead_id_for_domain(conn: Conn, ws: str, domain: str) -> str | None:
    return conn.scalar("select id from public.leads where workspace_id = %s and domain = %s", (ws, domain))


def add_identities(conn: Conn, ws: str, lead_id: str, keys: Iterable[tuple[str, str]]) -> None:
    for kind, value in keys:
        conn.execute("insert into public.lead_identities (workspace_id, lead_id, kind, value) "
                     "values (%s, %s, %s, %s) on conflict (workspace_id, lead_id, kind, value) do nothing",
                     (ws, lead_id, kind, value))


def add_dedupe_event(conn: Conn, ws: str, lead_id: str, job_id: str | None, strategy: str, kind: str,
                     value: str, source: str, source_record_id: str) -> None:
    conn.execute("insert into public.dedupe_events (workspace_id, lead_id, job_id, strategy, matched_kind, "
                 "matched_value, source, source_record_id) values (%s, %s, %s, %s, %s, %s, %s, %s)",
                 (ws, lead_id, job_id, strategy, kind, value, source, source_record_id))


# ------------------------------------------------------------------ leads
def insert_lead(conn: Conn, ws: str, fields: dict[str, Any]) -> str:
    data = {k: v for k, v in fields.items() if k in LEAD_WRITE_COLUMNS}
    cols = ", ".join(["workspace_id", *data])
    ph = ", ".join(["%s"] * (len(data) + 1))
    return conn.scalar(f"insert into public.leads ({cols}) values ({ph}) returning id", (ws, *data.values()))


def update_lead(conn: Conn, ws: str, lead_id: str, fields: dict[str, Any]) -> None:
    allowed = set(LEAD_WRITE_COLUMNS) | set(LEAD_SCORE_COLUMNS)
    data = {k: v for k, v in fields.items() if k in allowed}
    if not data:
        return
    sets, values = [], []
    for k, v in data.items():
        if k == "score_breakdown":
            sets.append(f"{k} = %s::jsonb")
            values.append(json.dumps(v))
        else:
            sets.append(f"{k} = %s")
            values.append(v)
    conn.execute(f"update public.leads set {', '.join(sets)} where workspace_id = %s and id = %s",
                 (*values, ws, lead_id))


def get_lead(conn: Conn, ws: str, lead_id: str) -> dict | None:
    return conn.one("select * from public.leads where workspace_id = %s and id = %s", (ws, lead_id))


def upsert_source_ref(conn: Conn, ws: str, lead_id: str, source: str, source_record_id: str,
                      job_id: str | None, niche: str | None, location: str | None, reference: dict) -> None:
    conn.execute(
        """insert into public.lead_sources (workspace_id, lead_id, source, source_record_id, job_id, niche,
                                            location_query, reference)
           values (%s, %s, %s, %s, %s, %s, %s, %s::jsonb)
           on conflict (workspace_id, source, source_record_id)
           do update set last_seen_at = now(), reference = excluded.reference""",
        (ws, lead_id, source, source_record_id, job_id, niche, location, json.dumps(reference, default=str)))


@dataclass
class LeadQuery:
    niche: str | None = None
    location: str | None = None
    source: str | None = None
    temperature: str | None = None
    email_status: str | None = None
    min_score: int | None = None
    max_score: int | None = None
    q: str | None = None
    job_id: str | None = None
    include_do_not_contact: bool = True
    ids: list[str] = field(default_factory=list)


def _where(ws: str, f: LeadQuery) -> tuple[str, list[Any]]:
    where, params = ["workspace_id = %s"], [ws]
    esc = " escape '\\'"
    if f.niche:
        where.append(f"(niche ilike %s{esc} or category ilike %s{esc})")
        params += [_like(f.niche)] * 2
    if f.location:
        where.append(f"(city ilike %s{esc} or state ilike %s{esc} or postal_code ilike %s{esc} "
                     f"or address ilike %s{esc} or location_query ilike %s{esc})")
        params += [_like(f.location)] * 5
    if f.source:
        where.append("(source = %s or exists (select 1 from public.lead_sources s where s.workspace_id = leads.workspace_id "
                     "and s.lead_id = leads.id and s.source = %s))")
        params += [f.source, f.source]
    if f.temperature:
        where.append("temperature = %s::public.lead_temperature")
        params.append(f.temperature)
    if f.email_status == "none":
        where.append("primary_email is null")
    elif f.email_status:
        where.append("primary_email_status = %s::public.email_status")
        params.append(f.email_status)
    if f.min_score is not None:
        where.append("score >= %s")
        params.append(f.min_score)
    if f.max_score is not None:
        where.append("score <= %s")
        params.append(f.max_score)
    if f.q:
        where.append(f"(business_name ilike %s{esc} or domain ilike %s{esc} or primary_email ilike %s{esc} "
                     f"or phone ilike %s{esc})")
        params += [_like(f.q)] * 4
    if f.job_id:
        where.append("(created_by_job_id = %s or exists (select 1 from public.lead_sources s "
                     "where s.workspace_id = leads.workspace_id and s.lead_id = leads.id and s.job_id = %s))")
        params += [f.job_id, f.job_id]
    if not f.include_do_not_contact:
        where.append("not do_not_contact")
    if f.ids:
        where.append("id = any(%s::uuid[])")
        params.append(list(f.ids))
    return " and ".join(where), params


def search_leads(conn: Conn, ws: str, f: LeadQuery, sort: str = "score", page: int = 1,
                 page_size: int = 25) -> tuple[list[dict], int]:
    clause, params = _where(ws, f)
    total = conn.scalar(f"select count(*) from public.leads where {clause}", params)
    rows = conn.all(f"select {LIST_COLUMNS} from public.leads where {clause} order by {SORTS.get(sort, SORTS['score'])} "
                    f"limit %s offset %s", (*params, page_size, (max(page, 1) - 1) * page_size))
    return rows, int(total or 0)


def lead_ids(conn: Conn, ws: str, f: LeadQuery, limit: int) -> list[str]:
    clause, params = _where(ws, f)
    return [r["id"] for r in conn.all(f"select id from public.leads where {clause} order by score desc, id limit %s",
                                      (*params, limit))]


def facets(conn: Conn, ws: str) -> dict[str, list[str]]:
    niches = conn.all("select distinct niche from public.leads where workspace_id = %s and niche is not null "
                      "order by niche limit 200", (ws,))
    sources = conn.all("select distinct source from public.leads where workspace_id = %s order by source", (ws,))
    return {"niches": [r["niche"] for r in niches], "sources": [r["source"] for r in sources]}


def lead_detail(conn: Conn, ws: str, lead_id: str) -> dict | None:
    lead = get_lead(conn, ws, lead_id)
    if not lead:
        return None
    lead["emails"] = conn.all(
        "select id, email, found_by, confidence, is_role, is_primary, status, status_reason, verified_by, "
        "verified_at, created_at from public.lead_emails where workspace_id = %s and lead_id = %s "
        "order by is_primary desc, created_at", (ws, lead_id))
    lead["verifications"] = conn.all(
        "select e.email, v.provider, v.status, v.sub_status, v.reason, v.checked_at "
        "from public.email_verifications v join public.lead_emails e "
        "on e.workspace_id = v.workspace_id and e.id = v.lead_email_id "
        "where v.workspace_id = %s and e.lead_id = %s order by v.checked_at desc limit 50", (ws, lead_id))
    lead["sources"] = conn.all(
        "select source, source_record_id, job_id, niche, location_query, reference, first_seen_at, last_seen_at "
        "from public.lead_sources where workspace_id = %s and lead_id = %s order by first_seen_at", (ws, lead_id))
    lead["duplicates_merged"] = conn.all(
        "select strategy, matched_kind, matched_value, source, source_record_id, created_at "
        "from public.dedupe_events where workspace_id = %s and lead_id = %s order by created_at", (ws, lead_id))
    lead["events"] = conn.all(
        "select event_type, occurred_at, platform, email, campaign_ref from public.engagement_events "
        "where workspace_id = %s and lead_id = %s order by occurred_at desc limit 100", (ws, lead_id))
    return lead


# ------------------------------------------------------------------ e-mails
def list_emails(conn: Conn, ws: str, lead_id: str) -> list[dict]:
    return conn.all("select * from public.lead_emails where workspace_id = %s and lead_id = %s order by created_at",
                    (ws, lead_id))


def add_email(conn: Conn, ws: str, lead_id: str, email: str, found_by: str, confidence: int | None,
              is_role: bool, status: str = "unverified", reason: str | None = None) -> str | None:
    """Returns the new row id, or None when the lead already had this address."""
    return conn.scalar(
        """insert into public.lead_emails (workspace_id, lead_id, email, email_domain, found_by, confidence,
                                           is_role, status, status_reason)
           values (%s, %s, %s, %s, %s, %s, %s, %s::public.email_status, %s)
           on conflict (workspace_id, lead_id, email) do nothing returning id""",
        (ws, lead_id, email, email.rpartition("@")[2], found_by, confidence, is_role, status, reason))


def email_row(conn: Conn, ws: str, lead_id: str, email: str) -> dict | None:
    return conn.one("select * from public.lead_emails where workspace_id = %s and lead_id = %s and email = %s",
                    (ws, lead_id, email))


def record_verification(conn: Conn, ws: str, lead_email_id: str, provider: str, status: str, reason: str | None,
                        sub_status: str | None, is_role: bool, credits: float, reference: dict) -> None:
    conn.execute("update public.lead_emails set status = %s::public.email_status, status_reason = %s, is_role = %s, "
                 "verified_by = %s, verified_at = now() where workspace_id = %s and id = %s",
                 (status, reason, is_role, provider, ws, lead_email_id))
    conn.execute("insert into public.email_verifications (workspace_id, lead_email_id, provider, status, sub_status, "
                 "reason, credits_used, response_ref) values (%s, %s, %s, %s::public.email_status, %s, %s, %s, %s::jsonb)",
                 (ws, lead_email_id, provider, status, sub_status, reason, credits, json.dumps(reference, default=str)))


def recent_verification(conn: Conn, ws: str, email: str, provider: str, days: int) -> dict | None:
    if days <= 0:
        return None
    return conn.one(
        "select v.status, v.sub_status, v.reason, e.is_role from public.email_verifications v "
        "join public.lead_emails e on e.workspace_id = v.workspace_id and e.id = v.lead_email_id "
        "where v.workspace_id = %s and e.email = %s and v.provider = %s and v.status <> 'unknown' "
        "and v.checked_at > now() - make_interval(days => %s) order by v.checked_at desc limit 1",
        (ws, email, provider, days))


def set_primary_email(conn: Conn, ws: str, lead_id: str, email_id: str | None) -> None:
    conn.execute("update public.lead_emails set is_primary = false where workspace_id = %s and lead_id = %s "
                 "and is_primary and id is distinct from %s", (ws, lead_id, email_id))
    if email_id:
        conn.execute("update public.lead_emails set is_primary = true where workspace_id = %s and id = %s",
                     (ws, email_id))


def lead_ids_by_email(conn: Conn, ws: str, email: str) -> list[dict]:
    return conn.all("select lead_id, id as lead_email_id from public.lead_emails "
                    "where workspace_id = %s and email = %s", (ws, email))


def mark_email_everywhere(conn: Conn, ws: str, email: str, status: str, reason: str) -> list[str]:
    rows = conn.all("update public.lead_emails set status = %s::public.email_status, status_reason = %s "
                    "where workspace_id = %s and email = %s returning lead_id", (status, reason, ws, email))
    return sorted({r["lead_id"] for r in rows})
