"""Suppression list, ingestion logs, audit logs and retention."""
from __future__ import annotations

import json
from typing import Any

from leadfinder.db.database import Conn


# ------------------------------------------------------------------ suppression
def suppressed_values(conn: Conn, ws: str, emails: list[str], domains: list[str]) -> dict[str, str]:
    """Which of these emails/domains are suppressed (workspace list + global list).
    Returns {value: reason}."""
    if not emails and not domains:
        return {}
    rows = conn.all(
        "select value, reason::text as reason from public.suppression_list "
        "where (workspace_id = %s or workspace_id is null) and "
        "((type = 'email' and value = any(%s::text[])) or (type = 'domain' and value = any(%s::text[])))",
        (ws, emails or [], domains or []))
    return {r["value"]: r["reason"] for r in rows}


def add_suppression(conn: Conn, ws: str | None, type_: str, value: str, reason: str, origin: str,
                    note: str | None = None, created_by: str | None = None) -> bool:
    """Idempotent. Returns True if a new entry was added."""
    return conn.execute(
        "insert into public.suppression_list (workspace_id, type, value, reason, origin, note, created_by) "
        "values (%s, %s::public.suppression_type, %s, %s::public.suppression_reason, %s, %s, %s) "
        "on conflict (workspace_id, type, value) do nothing",
        (ws, type_, value.lower(), reason, origin, note, created_by)).rowcount > 0


def list_suppression(conn: Conn, ws: str, q: str | None, page: int, page_size: int) -> tuple[list[dict], int]:
    where = "(workspace_id = %s or workspace_id is null)"
    params: list[Any] = [ws]
    if q:
        where += " and value ilike %s"
        params.append(f"%{q.lower()}%")
    total = conn.scalar(f"select count(*) from public.suppression_list where {where}", params)
    rows = conn.all(f"select id, workspace_id, type, value, reason, origin, note, created_at from public.suppression_list "
                    f"where {where} order by created_at desc limit %s offset %s",
                    (*params, page_size, (page - 1) * page_size))
    for r in rows:
        r["is_global"] = r.pop("workspace_id") is None
    return rows, int(total or 0)


def apply_suppression_to_leads(conn: Conn, ws: str, type_: str, value: str) -> list[str]:
    """Mark matching e-mails suppressed / leads do-not-contact. Returns touched lead ids."""
    if type_ == "email":
        rows = conn.all("update public.lead_emails set status = 'suppressed', status_reason = 'on suppression list' "
                        "where workspace_id = %s and email = %s returning lead_id", (ws, value))
    else:
        rows = conn.all("update public.lead_emails set status = 'suppressed', status_reason = 'domain on suppression list' "
                        "where workspace_id = %s and email_domain = %s returning lead_id", (ws, value))
        rows += conn.all("update public.leads set do_not_contact = true where workspace_id = %s and domain = %s "
                         "returning id as lead_id", (ws, value))
    return sorted({r["lead_id"] for r in rows})


# ------------------------------------------------------------------ ingestion logs
def log_ingestion(conn: Conn, ws: str, *, kind: str, source: str, status: str, source_record_id: str | None = None,
                  job_id: str | None = None, lead_id: str | None = None, reason: str | None = None,
                  reference: dict | None = None) -> None:
    conn.execute(
        "insert into public.ingestion_logs (workspace_id, job_id, lead_id, kind, source, source_record_id, status, "
        "reason, reference) values (%s, %s, %s, %s, %s, %s, %s::public.ingestion_status, %s, %s::jsonb)",
        (ws, job_id, lead_id, kind, source, source_record_id, status, (reason or "")[:500] or None,
         json.dumps(reference or {}, default=str)))


def list_ingestion_logs(conn: Conn, ws: str, job_id: str | None, status: str | None, limit: int) -> list[dict]:
    where, params = ["workspace_id = %s"], [ws]
    if job_id:
        where.append("job_id = %s")
        params.append(job_id)
    if status:
        where.append("status = %s::public.ingestion_status")
        params.append(status)
    return conn.all(f"select id, job_id, lead_id, kind, source, source_record_id, status, reason, reference, ingested_at "
                    f"from public.ingestion_logs where {' and '.join(where)} order by ingested_at desc limit %s",
                    (*params, limit))


def purge_old_logs(conn: Conn) -> int:
    """Retention: delete ingestion logs older than each workspace's setting."""
    return conn.execute(
        "delete from public.ingestion_logs l using public.workspaces w where w.id = l.workspace_id "
        "and l.ingested_at < now() - make_interval(days => w.log_retention_days)").rowcount


# ------------------------------------------------------------------ audit
def audit(conn: Conn, ws: str | None, actor_id: str | None, action: str, entity_type: str,
          entity_id: str | None = None, details: dict | None = None) -> None:
    conn.execute("insert into public.audit_logs (workspace_id, actor_id, action, entity_type, entity_id, details) "
                 "values (%s, %s, %s, %s, %s, %s::jsonb)",
                 (ws, actor_id, action, entity_type, entity_id, json.dumps(details or {}, default=str)))
