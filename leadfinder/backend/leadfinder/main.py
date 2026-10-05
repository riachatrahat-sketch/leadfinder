"""Production entry point:  uvicorn leadfinder.main:app --host 0.0.0.0 --port $PORT"""
from __future__ import annotations

import html
import logging

from starlette.applications import Starlette
from starlette.responses import HTMLResponse, JSONResponse
from starlette.routing import Route

from leadfinder.core.config import ConfigError, Settings
from leadfinder.core.logging import setup_logging

log = logging.getLogger("leadfinder")


def setup_needed_app(problems: list[str]) -> Starlette:
    """Shown instead of the dashboard when required settings are missing."""
    items = "".join(f"<li>{html.escape(p)}</li>" for p in problems)
    page = (f"<!doctype html><meta charset=utf-8><title>Lead Finder setup</title>"
            f"<body style='font-family:system-ui;max-width:640px;margin:48px auto;padding:0 16px'>"
            f"<h1>Lead Finder needs a few settings</h1><p>Add these in Railway → your service → Variables, "
            f"then redeploy:</p><ul>{items}</ul><p>See the setup guide (README) for where to find each value.</p>")

    async def index(request):
        return HTMLResponse(page, status_code=503)

    async def health(request):
        return JSONResponse({"ok": False, "problems": problems}, status_code=503)

    async def alive(request):
        return HTMLResponse("ok")   # keeps the platform health check green so this page stays visible

    return Starlette(routes=[Route("/healthz", alive), Route("/api/health", health), Route("/{path:path}", index)])


def build_app():
    try:
        settings = Settings.from_env()
    except ConfigError as exc:
        setup_logging()
        return setup_needed_app([str(exc)])
    setup_logging(settings.log_level)
    problems = settings.problems()
    if problems:
        for p in problems:
            log.error("Setup problem: %s", p)
        return setup_needed_app(problems)

    from leadfinder.api.app import create_app
    from leadfinder.container import build_container

    try:
        container = build_container(settings)
        db_problems = container.db.check_setup()
    except Exception as exc:
        log.exception("Startup failed")
        return setup_needed_app([f"Cannot connect to the database: {type(exc).__name__}. Check DATABASE_URL "
                                 f"(use the Session pooler connection string from Supabase → Connect)."])
    if db_problems:
        return setup_needed_app(db_problems)
    return create_app(container)


app = build_app()
