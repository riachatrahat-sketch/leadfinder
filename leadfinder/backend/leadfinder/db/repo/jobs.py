"""Background jobs table, also used as the worker queue."""
from __future__ import annotations

import json
from typing import Any

from leadfinder.db.database import Conn

COUNTERS = {"found_count", "new_count", "duplicate_count", "rejected_count", "emails_found_count",
            "emails_verified_count", "error_count", "processed_count"}
JOB_COLUMNS = ("id, workspace_id, kind, source, niche, location, requested_limit, options, status, found_count, "
               "new_count, duplicate_count, rejected_count, emails_found_count, emails_verified_count, error_count, "
               "processed_count, report, error, requested_by, attempts, created_at, started_at, finished_at")


def create_job(conn: Conn, ws: str, kind: str, *, requested_by: str | None, source: str | None = None,
               niche: str | None = None, location: str | None = None, requested_limit: int | None = None,
               options: dict | None = None, idempotency_key: str | None = None) -> tuple[dict, bool]:
    """Returns (job, created). With an idempotency key, a repeated request returns the existing job."""
    row = conn.one(
        f"""insert into public.jobs (workspace_id, kind, source, niche, location, requested_limit, options,
                                     idempotency_key, requested_by)
            values (%s, %s::public.job_kind, %s, %s, %s, %s, %s::jsonb, %s, %s)
            on conflict (workspace_id, idempotency_key) do nothing
            returning {JOB_COLUMNS}""",
        (ws, kind, source, niche, location, requested_limit, json.dumps(options or {}), idempotency_key, requested_by))
    if row:
        return row, True
    existing = conn.one(f"select {JOB_COLUMNS} from public.jobs where workspace_id = %s and idempotency_key = %s",
                        (ws, idempotency_key))
    return existing, False  # type: ignore[return-value]


def active_job_count(conn: Conn, ws: str, kind: str) -> int:
    return int(conn.scalar("select count(*) from public.jobs where workspace_id = %s and kind = %s::public.job_kind "
                           "and status in ('queued', 'running')", (ws, kind)) or 0)


def has_pending_rescore(conn: Conn, ws: str) -> bool:
    return bool(conn.scalar("select exists (select 1 from public.jobs where workspace_id = %s and kind = 'rescore' "
                            "and status = 'queued')", (ws,)))


def claim_next(conn: Conn, worker_id: str) -> dict | None:
    """Atomically take the next due job (safe with several workers)."""
    return conn.one(
        f"""update public.jobs j set status = 'running', locked_by = %s, locked_at = now(),
                   started_at = coalesce(j.started_at, now()), attempts = j.attempts + 1
            where j.id = (select id from public.jobs where status = 'queued' and run_after <= now()
                          order by run_after, created_at for update skip locked limit 1)
            returning {JOB_COLUMNS}, max_attempts""",
        (worker_id,))


def heartbeat(conn: Conn, job_id: str) -> None:
    conn.execute("update public.jobs set locked_at = now() where id = %s and status = 'running'", (job_id,))


def increment(conn: Conn, job_id: str, **counts: int) -> None:
    counts = {k: v for k, v in counts.items() if v}
    if not counts:
        return
    if set(counts) - COUNTERS:
        raise ValueError(f"unknown counters {set(counts) - COUNTERS}")
    sets = ", ".join(f"{k} = {k} + %s" for k in counts)
    conn.execute(f"update public.jobs set {sets}, locked_at = now() where id = %s", (*counts.values(), job_id))


def reset_counters(conn: Conn, job_id: str) -> None:
    conn.execute("update public.jobs set " + ", ".join(f"{c} = 0" for c in sorted(COUNTERS)) + " where id = %s",
                 (job_id,))


def finish(conn: Conn, job_id: str, status: str, report: dict | None = None, error: str | None = None) -> None:
    conn.execute("update public.jobs set status = %s::public.job_status, finished_at = now(), locked_by = null, "
                 "report = coalesce(%s::jsonb, report), error = %s where id = %s",
                 (status, json.dumps(report, default=str) if report is not None else None,
                  (error or "")[:1000] or None, job_id))


def retry_later(conn: Conn, job_id: str, delay_seconds: int, error: str) -> None:
    conn.execute("update public.jobs set status = 'queued', locked_by = null, run_after = now() + make_interval(secs => %s), "
                 "error = %s where id = %s", (delay_seconds, error[:1000], job_id))


def requeue_stale(conn: Conn, stale_minutes: int = 15) -> int:
    """Jobs whose worker died (no heartbeat) go back to the queue."""
    return conn.execute("update public.jobs set status = 'queued', locked_by = null, run_after = now() "
                        "where status = 'running' and locked_at < now() - make_interval(mins => %s)",
                        (stale_minutes,)).rowcount


def get_job(conn: Conn, ws: str, job_id: str) -> dict | None:
    return conn.one(f"select {JOB_COLUMNS} from public.jobs where workspace_id = %s and id = %s", (ws, job_id))


def list_jobs(conn: Conn, ws: str, limit: int = 30) -> list[dict]:
    return conn.all(f"select {JOB_COLUMNS} from public.jobs where workspace_id = %s order by created_at desc limit %s",
                    (ws, limit))


def options(row: dict[str, Any]) -> dict[str, Any]:
    opts = row.get("options") or {}
    return opts if isinstance(opts, dict) else json.loads(opts)
