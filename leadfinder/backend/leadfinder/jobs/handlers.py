"""What each job kind does."""
from __future__ import annotations

import logging
import threading
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import dataclass
from typing import Callable

from leadfinder.core.config import Settings
from leadfinder.db.database import Database
from leadfinder.db.repo import compliance as compliance_repo
from leadfinder.db.repo import jobs as job_repo
from leadfinder.db.repo import scoring as scoring_repo
from leadfinder.domain import LeadCandidate, SearchQuery
from leadfinder.jobs.report import search_report
from leadfinder.pipeline import LeadPipeline, PipelineOptions, PipelineResult
from leadfinder.scoring.service import ScoringService
from leadfinder.sources.registry import SourceRegistry

log = logging.getLogger(__name__)


class PermanentJobError(Exception):
    """Do not retry (bad configuration, invalid input)."""


@dataclass
class HandlerContext:
    db: Database
    settings: Settings
    registry: SourceRegistry
    pipeline: LeadPipeline
    scoring: ScoringService


class SearchHandler:
    """Pulls places from a source and pushes each through the pipeline until
    `requested_limit` NEW leads are stored (duplicates and rejects don't count),
    the source runs out, or `limit × SEARCH_OVERFETCH_FACTOR` places were seen."""

    def __init__(self, ctx: HandlerContext):
        self.ctx = ctx

    def __call__(self, job: dict) -> dict:
        ctx, ws, jid = self.ctx, job["workspace_id"], job["id"]
        opts = job_repo.options(job)
        target = int(job["requested_limit"] or 100)
        with ctx.db.service() as conn:
            job_repo.reset_counters(conn, jid)
            country = conn.scalar("select default_country from public.workspaces where id = %s", (ws,))
            # A retried job continues: leads stored by an earlier attempt count towards the target.
            already_new = int(conn.scalar("select count(*) from public.leads where workspace_id = %s "
                                          "and created_by_job_id = %s", (ws, jid)) or 0)
        try:
            adapter = ctx.registry.get(job["source"])
        except KeyError:
            raise PermanentJobError(f"Unknown source '{job['source']}'") from None
        if not adapter.is_configured():
            raise PermanentJobError(f"Source '{job['source']}' is not configured (API key missing)")

        query = SearchQuery(job["niche"], job["location"], limit=target * ctx.settings.search_overfetch_factor,
                            options={"region": (country or ctx.settings.default_country or "").lower() or None,
                                     "language": opts.get("language", "en")})
        popts = PipelineOptions(find_emails=bool(opts.get("find_emails", True)),
                                verify_emails=bool(opts.get("find_emails", True)),
                                require_relevance=bool(opts.get("require_relevance", True)),
                                verification_cache_days=ctx.settings.verification_cache_days)

        lock = threading.Lock()
        state = {"new": already_new, "in_flight": 0}

        def process(candidate: LeadCandidate) -> PipelineResult:
            try:
                return ctx.pipeline.process(ws, candidate, job_id=jid, niche=job["niche"], location=job["location"],
                                            options=popts)
            except Exception as exc:  # one bad record must never stop the job
                log.exception("Pipeline failed for %s", candidate.external_id, extra={"job_id": jid})
                with ctx.db.service() as conn:
                    compliance_repo.log_ingestion(conn, ws, kind="source_record", source=candidate.source,
                                                  source_record_id=candidate.external_id, job_id=jid,
                                                  status="error", reason=f"{type(exc).__name__}: {exc}")
                return PipelineResult("error", reason=str(exc))

        def record(result: PipelineResult) -> None:
            counts = {"found_count": 1, "processed_count": 1, "emails_found_count": result.new_emails,
                      "emails_verified_count": result.verified_emails}
            counts[{"new": "new_count", "duplicate": "duplicate_count", "rejected": "rejected_count"}
                   .get(result.outcome, "error_count")] = 1
            with ctx.db.service() as conn:
                job_repo.increment(conn, jid, **counts)

        futures: set[Future] = set()

        def drain(block_until_one: bool) -> None:
            if not futures:
                return
            done, _ = wait(futures, return_when=FIRST_COMPLETED) if block_until_one else (
                {f for f in futures if f.done()}, None)
            for f in done:
                futures.discard(f)
                result = f.result()
                with lock:
                    state["in_flight"] -= 1
                    if result.outcome == "new":
                        state["new"] += 1
                record(result)

        source_error: Exception | None = None
        with ThreadPoolExecutor(max_workers=ctx.settings.pipeline_concurrency, thread_name_prefix="pipeline") as pool:
            stream = adapter.search(query)
            try:
                for candidate in stream:
                    # Never start more work than could still be needed to hit the target.
                    while futures and state["new"] + state["in_flight"] >= target:
                        drain(block_until_one=True)
                    if state["new"] >= target:
                        break
                    with lock:
                        state["in_flight"] += 1
                    futures.add(pool.submit(process, candidate))
                    drain(block_until_one=False)
            except Exception as exc:
                source_error = exc       # keep what we already have; report below
                log.exception("Source failed", extra={"job_id": jid})
            finally:
                close = getattr(stream, "close", None)
                if close:
                    close()               # stop paging the provider (no more billable calls)
            while futures:
                drain(block_until_one=True)

        with ctx.db.service() as conn:
            fresh = job_repo.get_job(conn, ws, jid) or job
            report = search_report(conn, ws, fresh)
        if source_error is not None:
            report["source_error"] = f"{type(source_error).__name__}: {source_error}"
            if report["places_seen"] == 0:
                raise source_error
        return report


class EmailRecheckHandler:
    def __init__(self, ctx: HandlerContext):
        self.ctx = ctx

    def __call__(self, job: dict) -> dict:
        ctx, ws, jid = self.ctx, job["workspace_id"], job["id"]
        opts = job_repo.options(job)
        force = bool(opts.get("force"))
        done = found = verified = errors = 0
        for lead_id in opts.get("lead_ids", []):
            try:
                r = ctx.pipeline.recheck_emails(ws, lead_id, force=force, job_id=jid,
                                                cache_days=ctx.settings.verification_cache_days)
                found += r.new_emails
                verified += r.verified_emails
                counts = {"processed_count": 1, "emails_found_count": r.new_emails,
                          "emails_verified_count": r.verified_emails}
            except Exception as exc:
                errors += 1
                log.exception("Email re-check failed for lead %s", lead_id, extra={"job_id": jid})
                counts = {"processed_count": 1, "error_count": 1}
                with ctx.db.service() as conn:
                    compliance_repo.log_ingestion(conn, ws, kind="email_verification", source="pipeline",
                                                  source_record_id=lead_id, job_id=jid, status="error",
                                                  reason=f"{type(exc).__name__}: {exc}")
            done += 1
            with ctx.db.service() as conn:
                job_repo.increment(conn, jid, **counts)
        return {"leads_checked": done, "new_emails": found, "verified_emails": verified, "errors": errors}


class RescoreHandler:
    BATCH = 200

    def __init__(self, ctx: HandlerContext):
        self.ctx = ctx

    def __call__(self, job: dict) -> dict:
        ctx, ws = self.ctx, job["workspace_id"]
        after, total = None, 0
        while True:
            with ctx.db.service() as conn:
                ids = scoring_repo.all_lead_ids(conn, ws, after, self.BATCH)
                for lead_id in ids:
                    ctx.scoring.refresh_lead(conn, ws, lead_id)
                job_repo.increment(conn, job["id"], processed_count=len(ids))
            total += len(ids)
            if len(ids) < self.BATCH:
                return {"leads_rescored": total}
            after = ids[-1]


def build_handlers(ctx: HandlerContext) -> dict[str, Callable[[dict], dict]]:
    return {"search": SearchHandler(ctx), "email_recheck": EmailRecheckHandler(ctx), "rescore": RescoreHandler(ctx)}
