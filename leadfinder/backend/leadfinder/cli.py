"""Command line tools (optional; the dashboard does the same things).

    python -m leadfinder.cli check
    python -m leadfinder.cli search --workspace internal --niche "Dental Clinics" --location "New York" --limit 100
    python -m leadfinder.cli worker
"""
from __future__ import annotations

import argparse
import json
import sys
import time

from leadfinder.core.config import Settings
from leadfinder.core.logging import setup_logging


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="leadfinder")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("check", help="check settings and database")
    s = sub.add_parser("search", help="run one search and print the report")
    s.add_argument("--workspace", required=True, help="workspace slug or id")
    s.add_argument("--niche", required=True)
    s.add_argument("--location", required=True)
    s.add_argument("--limit", type=int, default=100)
    s.add_argument("--source", default="google_maps")
    sub.add_parser("worker", help="run only the background worker")
    args = p.parse_args(argv)

    settings = Settings.from_env()
    setup_logging(settings.log_level)
    problems = settings.problems()
    if args.cmd == "check" or problems:
        for w in settings.warnings():
            print("warning:", w)
        for x in problems:
            print("problem:", x)
        if problems:
            return 1

    from leadfinder.container import build_container
    from leadfinder.db.repo import jobs as job_repo

    c = build_container(settings)
    if args.cmd == "check":
        db_problems = c.db.check_setup()
        print("database:", "ok" if not db_problems else "; ".join(db_problems))
        return 0 if not db_problems else 1
    if args.cmd == "worker":
        c.worker.start()
        try:
            while True:
                time.sleep(3600)
        except KeyboardInterrupt:
            c.worker.stop()
        return 0

    with c.db.service() as conn:
        ws = conn.scalar("select id from public.workspaces where slug = %s or id::text = %s", (args.workspace, args.workspace))
        if not ws:
            print("No workspace with that slug/id", file=sys.stderr)
            return 1
        job, _ = job_repo.create_job(conn, ws, "search", requested_by=None, source=args.source, niche=args.niche,
                                     location=args.location, requested_limit=args.limit, options={"find_emails": True})
    while c.worker.run_once():
        pass
    with c.db.service() as conn:
        done = job_repo.get_job(conn, ws, job["id"])
    print(json.dumps({"status": done["status"], "error": done["error"], "report": done["report"]}, indent=2, default=str))
    return 0 if done["status"] == "done" else 1


if __name__ == "__main__":
    sys.exit(main())
