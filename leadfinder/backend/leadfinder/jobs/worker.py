"""Job worker. Polls the `jobs` table (FOR UPDATE SKIP LOCKED), so any number
of worker threads/processes can run without taking the same job twice.

Failures: transient errors are retried with backoff up to `max_attempts`;
configuration errors fail immediately with a clear message. A job whose worker
died is put back in the queue after 15 minutes without a heartbeat.
"""
from __future__ import annotations

import logging
import os
import socket
import threading
import time
from typing import Callable

from leadfinder.db.database import Database
from leadfinder.db.repo import compliance as compliance_repo
from leadfinder.db.repo import jobs as job_repo
from leadfinder.jobs.handlers import PermanentJobError

log = logging.getLogger(__name__)


class Worker:
    def __init__(self, db: Database, handlers: dict[str, Callable[[dict], dict]], concurrency: int = 2,
                 poll_seconds: float = 2.0):
        self.db = db
        self.handlers = handlers
        self.concurrency = concurrency
        self.poll_seconds = poll_seconds
        self.worker_id = f"{socket.gethostname()}:{os.getpid()}"
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []
        self._last_maintenance = 0.0

    # ------------------------------------------------------------------ lifecycle
    def start(self) -> None:
        for i in range(self.concurrency):
            t = threading.Thread(target=self._loop, name=f"worker-{i}", daemon=True)
            t.start()
            self._threads.append(t)
        log.info("Worker started with %s threads", self.concurrency)

    def stop(self, timeout: float = 10.0) -> None:
        self._stop.set()
        for t in self._threads:
            t.join(timeout)

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self._maintenance()
                if not self.run_once():
                    self._stop.wait(self.poll_seconds)
            except Exception:
                log.exception("Worker loop error")
                self._stop.wait(5)

    # ------------------------------------------------------------------ work
    def run_once(self) -> bool:
        """Process one due job. Returns False when the queue was empty."""
        with self.db.service() as conn:
            job = job_repo.claim_next(conn, f"{self.worker_id}:{threading.current_thread().name}")
        if not job:
            return False
        jid = job["id"]
        log.info("Job %s (%s) started, attempt %s", jid, job["kind"], job["attempts"], extra={"job_id": jid})
        handler = self.handlers.get(job["kind"])
        stop_beat = threading.Event()
        beat = threading.Thread(target=self._heartbeat, args=(jid, stop_beat), daemon=True)
        beat.start()
        try:
            if handler is None:
                raise PermanentJobError(f"No handler for job kind {job['kind']}")
            report = handler(job)
            with self.db.service() as conn:
                job_repo.finish(conn, jid, "done", report=report)
            log.info("Job %s done", jid, extra={"job_id": jid})
        except PermanentJobError as exc:
            self._fail(job, str(exc))
        except Exception as exc:
            message = f"{type(exc).__name__}: {exc}"
            if job["attempts"] < job.get("max_attempts", 3):
                delay = 30 * (2 ** (job["attempts"] - 1))
                log.warning("Job %s failed (%s); retrying in %ss", jid, message, delay, extra={"job_id": jid})
                with self.db.service() as conn:
                    job_repo.retry_later(conn, jid, delay, message)
            else:
                self._fail(job, message)
        finally:
            stop_beat.set()
        return True

    def _fail(self, job: dict, message: str) -> None:
        log.error("Job %s failed: %s", job["id"], message, extra={"job_id": job["id"]})
        with self.db.service() as conn:
            job_repo.finish(conn, job["id"], "failed", error=message)

    def _heartbeat(self, job_id: str, stop: threading.Event) -> None:
        while not stop.wait(60):
            try:
                with self.db.service() as conn:
                    job_repo.heartbeat(conn, job_id)
            except Exception:
                log.warning("Heartbeat failed for job %s", job_id)

    def _maintenance(self) -> None:
        """Every 10 minutes: requeue jobs of dead workers; purge old ingestion logs."""
        now = time.monotonic()
        if now - self._last_maintenance < 600:
            return
        self._last_maintenance = now
        with self.db.service() as conn:
            requeued = job_repo.requeue_stale(conn)
            purged = compliance_repo.purge_old_logs(conn)
        if requeued or purged:
            log.info("Maintenance: %s stale jobs requeued, %s old ingestion logs purged", requeued, purged)
