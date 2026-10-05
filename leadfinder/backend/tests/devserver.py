"""Local demo: real app + real Postgres + a fake Supabase Auth + the fake internet.

    TEST_PG_DSN=... python -m tests.devserver   (then open http://127.0.0.1:8800)

Users: admin@agency.com / client@clinic.com  (any password)
"""
from __future__ import annotations

import json
import sys
import threading
import time
from datetime import datetime, timedelta, timezone

import jwt
import requests
import uvicorn
from cryptography.hazmat.primitives.asymmetric import ec
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.middleware.cors import CORSMiddleware
from starlette.responses import JSONResponse
from starlette.routing import Route

from leadfinder.api.app import create_app
from leadfinder.api.auth import SupabaseAuth
from leadfinder.container import build_container
from leadfinder.db.repo import jobs as job_repo
from tests.base import DbTestCase
from tests.fakeweb import FakeWeb
from tests.test_search_e2e import settings

AUTH_PORT, APP_PORT = 8801, 8800
AUTH_URL = f"http://127.0.0.1:{AUTH_PORT}"
KEY = ec.generate_private_key(ec.SECP256R1())
JWK = json.loads(jwt.algorithms.ECAlgorithm.to_jwk(KEY.public_key()))
JWK.update(kid="dev", alg="ES256", use="sig")


def fake_auth(db) -> Starlette:
    def issue(uid: str, email: str) -> dict:
        now = datetime.now(timezone.utc)
        tok = jwt.encode({"sub": uid, "email": email, "role": "authenticated", "aud": "authenticated",
                          "iss": AUTH_URL + "/auth/v1", "iat": now, "exp": now + timedelta(hours=1)},
                         KEY, algorithm="ES256", headers={"kid": "dev"})
        return {"access_token": tok, "refresh_token": f"r.{uid}.{email}", "expires_in": 3600, "token_type": "bearer",
                "user": {"id": uid, "email": email}}

    async def token(request):
        body = await request.json()
        if request.query_params.get("grant_type") == "refresh_token":
            _, uid, email = body["refresh_token"].split(".", 2)
            return JSONResponse(issue(uid, email))
        with db.service() as c:
            uid = c.scalar("select id from auth.users where email = %s", (body.get("email", "").lower(),))
        if not uid:
            return JSONResponse({"error_description": "Invalid login credentials"}, status_code=400)
        return JSONResponse(issue(uid, body["email"].lower()))

    async def user(request):
        tok = request.headers.get("authorization", "")[7:]
        claims = jwt.decode(tok, KEY.public_key(), algorithms=["ES256"], audience="authenticated")
        return JSONResponse({"id": claims["sub"], "email": claims["email"]})

    async def ok(request):
        return JSONResponse({})

    async def jwks(request):
        return JSONResponse({"keys": [JWK]})

    return Starlette(routes=[Route("/auth/v1/token", token, methods=["POST"]), Route("/auth/v1/user", user, methods=["GET", "PUT"]),
                             Route("/auth/v1/logout", ok, methods=["POST"]), Route("/auth/v1/recover", ok, methods=["POST"]),
                             Route("/auth/v1/.well-known/jwks.json", jwks)],
                     middleware=[Middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])])


def main() -> None:
    DbTestCase.setUpClass()
    t = DbTestCase("run")
    db = DbTestCase.db
    admin = t.make_user("admin@agency.com")
    client = t.make_user("client@clinic.com")
    ws = t.make_workspace("Internal", admin, (client,))
    t.make_workspace("Smile Group", admin)

    web = FakeWeb(places=180)
    s = settings(supabase_url=AUTH_URL, supabase_publishable_key="sb_publishable_demo",
                 public_base_url=f"http://127.0.0.1:{APP_PORT}", api_rate_limit_per_minute=5000)
    c = build_container(s, db=db, session=web)
    with db.service() as conn:
        job_repo.create_job(conn, ws, "search", requested_by=admin.id, source="google_maps", niche="Dental Clinics",
                            location="New York", requested_limit=100, options={"find_emails": True})
    while c.worker.run_once():
        pass
    # some engagement so Hot/Warm exist
    with db.service() as conn:
        emails = conn.all("select email from public.lead_emails where workspace_id = %s and status = 'verified' "
                          "order by email limit 6", (ws,))
        token = "dev-token-" + "x" * 30
        from leadfinder.engagement.service import hash_token
        conn.execute("insert into public.webhook_endpoints (workspace_id, platform, name, token_hash, token_hint) "
                     "values (%s, 'instantly', 'main', %s, 'xxxx')", (ws, hash_token(token)))
    for i, e in enumerate(emails):
        ev = "reply_received" if i < 3 else "link_clicked"
        requests.Session()  # noqa
        ep = c.engagement.endpoint_for_token("instantly", token)
        c.engagement.ingest(ep, {"event_type": ev, "lead_email": e["email"], "timestamp": f"2026-10-0{i + 1}T10:00:00Z"})

    auth_server = uvicorn.Server(uvicorn.Config(fake_auth(db), host="127.0.0.1", port=AUTH_PORT, log_level="warning"))
    threading.Thread(target=auth_server.run, daemon=True).start()
    time.sleep(0.5)
    app = create_app(c, auth=SupabaseAuth(AUTH_URL, "sb_publishable_demo", session=requests.Session()), start_worker=True)
    print(f"ready http://127.0.0.1:{APP_PORT}", flush=True)
    try:
        uvicorn.run(app, host="127.0.0.1", port=APP_PORT, log_level="warning")
    finally:
        DbTestCase.tearDownClass()


if __name__ == "__main__":
    sys.exit(main())
