"""Starlette application: API + webhooks + the static dashboard, and (by default)
the background worker in the same process — one Railway service runs it all."""
from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path

from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import FileResponse, Response
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from leadfinder.api import routes as r
from leadfinder.api.auth import SupabaseAdmin, SupabaseAuth
from leadfinder.api.framework import endpoint
from leadfinder.api.schemas import (
    EmailCheckIn, InviteIn, LeadPatchIn, MemberPatchIn, ScoringIn, SearchIn, SuppressionIn, WebhookIn, WorkspaceIn,
    WorkspacePatchIn,
)
from leadfinder.container import Container
from leadfinder.core.http import KeyedRateLimiter
from leadfinder.db.database import AuthUser

log = logging.getLogger(__name__)
WEB_DIR = Path(__file__).resolve().parents[3] / "web" / "dist"


@dataclass
class AppState:
    container: Container
    auth: SupabaseAuth
    supabase_admin: SupabaseAdmin
    api_limiter: KeyedRateLimiter
    webhook_limiter: KeyedRateLimiter

    # shortcuts used by handlers
    @property
    def settings(self):
        return self.container.settings

    @property
    def db(self):
        return self.container.db

    @property
    def registry(self):
        return self.container.registry

    @property
    def scoring(self):
        return self.container.scoring

    @property
    def engagement(self):
        return self.container.engagement

    def role_of(self, user: AuthUser, ws: str) -> str | None:
        with self.db.as_user(user) as conn:
            return conn.scalar("select role::text from public.workspace_members where workspace_id = %s "
                               "and user_id = auth.uid()", (ws,))


class SecurityHeaders(BaseHTTPMiddleware):
    def __init__(self, app, supabase_url: str):
        super().__init__(app)
        self.csp = ("default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
                    f"connect-src 'self' {supabase_url}; frame-ancestors 'none'; base-uri 'self'; form-action 'self'")

    async def dispatch(self, request, call_next):
        response: Response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Strict-Transport-Security", "max-age=31536000")
        if response.media_type and response.media_type.startswith("text/html"):
            response.headers.setdefault("Content-Security-Policy", self.csp)
        if request.url.path.startswith("/api/"):
            response.headers.setdefault("Cache-Control", "no-store")
        return response


def build_routes(web_dir: Path) -> list:
    W = "/api/w/{ws}"
    routes = [
        Route("/api/config", endpoint(r.config, auth=False)),
        Route("/api/health", endpoint(r.health, auth=False)),
        Route("/healthz", lambda request: Response("ok")),
        Route("/api/me", endpoint(r.me)),
        Route("/api/workspaces", endpoint(r.create_workspace, body=WorkspaceIn), methods=["POST"]),
        Route(W, endpoint(r.get_workspace, role="member")),
        Route(W, endpoint(r.patch_workspace, role="admin", body=WorkspacePatchIn), methods=["PATCH"]),
        Route(W + "/leads", endpoint(r.list_leads, role="member")),
        Route(W + "/leads/export.csv", endpoint(r.export_leads, role="member")),
        Route(W + "/leads/{lead_id}", endpoint(r.lead_detail, role="member")),
        Route(W + "/leads/{lead_id}", endpoint(r.patch_lead, role="admin", body=LeadPatchIn), methods=["PATCH"]),
        Route(W + "/leads/{lead_id}", endpoint(r.delete_lead, role="admin"), methods=["DELETE"]),
        Route(W + "/facets", endpoint(r.facets, role="member")),
        Route(W + "/searches", endpoint(r.start_search, role="admin", body=SearchIn), methods=["POST"]),
        Route(W + "/jobs", endpoint(r.list_jobs, role="member")),
        Route(W + "/jobs/{job_id}", endpoint(r.get_job, role="member")),
        Route(W + "/email-checks", endpoint(r.start_email_check, role="admin", body=EmailCheckIn), methods=["POST"]),
        Route(W + "/logs", endpoint(r.ingestion_logs, role="member")),
        Route(W + "/scoring", endpoint(r.get_scoring, role="member")),
        Route(W + "/scoring", endpoint(r.put_scoring, role="admin", body=ScoringIn), methods=["PUT"]),
        Route(W + "/suppression", endpoint(r.list_suppression, role="member")),
        Route(W + "/suppression", endpoint(r.add_suppression, role="admin", body=SuppressionIn), methods=["POST"]),
        Route(W + "/suppression/{item_id}", endpoint(r.delete_suppression, role="admin"), methods=["DELETE"]),
        Route(W + "/webhooks", endpoint(r.list_webhooks, role="admin")),
        Route(W + "/webhooks", endpoint(r.create_webhook, role="admin", body=WebhookIn), methods=["POST"]),
        Route(W + "/webhooks/{item_id}", endpoint(r.delete_webhook, role="admin"), methods=["DELETE"]),
        Route(W + "/members", endpoint(r.list_members, role="member")),
        Route(W + "/members", endpoint(r.invite_member, role="admin", body=InviteIn), methods=["POST"]),
        Route(W + "/members/{item_id}", endpoint(r.patch_member, role="admin", body=MemberPatchIn), methods=["PATCH"]),
        Route(W + "/members/{item_id}", endpoint(r.remove_member, role="admin"), methods=["DELETE"]),
        Route("/hooks/{platform}/{token}", endpoint(r.receive_webhook, auth=False, raw_body=True), methods=["POST"]),
    ]
    if web_dir.is_dir():
        async def index(request):
            return FileResponse(web_dir / "index.html", headers={"Cache-Control": "no-cache"})
        routes += [Mount("/assets", StaticFiles(directory=web_dir / "assets"), name="assets"),
                   Route("/", index), Route("/settings", index), Route("/login", index)]
    return routes


def create_app(container: Container, *, auth: SupabaseAuth | None = None, admin: SupabaseAdmin | None = None,
               start_worker: bool | None = None, web_dir: Path = WEB_DIR) -> Starlette:
    s = container.settings
    state = AppState(
        container=container,
        auth=auth or SupabaseAuth(s.supabase_url, s.supabase_publishable_key, s.supabase_jwt_secret, container.session),
        supabase_admin=admin or SupabaseAdmin(s.supabase_url, s.supabase_secret_key, container.session),
        api_limiter=KeyedRateLimiter(s.api_rate_limit_per_minute),
        webhook_limiter=KeyedRateLimiter(s.webhook_rate_limit_per_minute),
    )
    run_worker = s.run_worker if start_worker is None else start_worker

    @asynccontextmanager
    async def lifespan(app):
        for w in s.warnings():
            log.warning("Setup: %s", w)
        if run_worker:
            container.worker.start()
        yield
        if run_worker:
            container.worker.stop()
        container.db.close()

    app = Starlette(routes=build_routes(web_dir), lifespan=lifespan,
                    middleware=[Middleware(SecurityHeaders, supabase_url=s.supabase_url)])
    app.state.lf = state
    return app
