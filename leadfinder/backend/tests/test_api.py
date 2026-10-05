"""HTTP API tests: real Starlette app (uvicorn), real Postgres, Supabase-style ES256 tokens."""
import json
import socket
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone

import jwt
import requests
import uvicorn
from cryptography.hazmat.primitives.asymmetric import ec

from leadfinder.api.app import create_app
from leadfinder.api.auth import SupabaseAuth
from leadfinder.container import build_container
from leadfinder.engagement.service import hash_token
from tests.base import DbTestCase
from tests.fakeweb import FakeResponse, FakeWeb
from tests.test_search_e2e import settings

SUPA = "https://demo.supabase.co"
KEY = ec.generate_private_key(ec.SECP256R1())
JWK = json.loads(jwt.algorithms.ECAlgorithm.to_jwk(KEY.public_key()))
JWK.update(kid="k1", alg="ES256", use="sig")


class AuthWeb(FakeWeb):
    def get(self, url, params=None, headers=None, timeout=None, **kw):
        if url.startswith(SUPA + "/auth/v1/.well-known/jwks.json"):
            return FakeResponse(json_data={"keys": [JWK]})
        return super().get(url, params=params, headers=headers, timeout=timeout, **kw)


def token_for(user, minutes=60, key=KEY, kid="k1"):
    now = datetime.now(timezone.utc)
    return jwt.encode({"sub": user.id, "email": user.email, "role": "authenticated", "aud": "authenticated",
                       "iss": SUPA + "/auth/v1", "iat": now, "exp": now + timedelta(minutes=minutes)},
                      key, algorithm="ES256", headers={"kid": kid})


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


class ApiTests(DbTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        t = cls("run")
        cls.boss = t.make_user("boss@agency.com")
        cls.admin = t.make_user("admin@agency.com")
        cls.client = t.make_user("client@clinic.com")
        cls.other = t.make_user("other@agency2.com")
        cls.ws = t.make_workspace("Internal", cls.admin, (cls.client,))
        cls.ws2 = t.make_workspace("Other", cls.other)
        cls.web = AuthWeb(places=60)
        s = settings(supabase_url=SUPA, supabase_publishable_key="pk", public_base_url="https://app.test",
                     bootstrap_admin_email="boss@agency.com", api_rate_limit_per_minute=1000)
        cls.c = build_container(s, db=cls.db, session=cls.web)
        app = create_app(cls.c, auth=SupabaseAuth(SUPA, "pk", session=cls.web), start_worker=False)
        cls.port = free_port()
        cls.server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=cls.port, log_level="warning"))
        threading.Thread(target=cls.server.run, daemon=True).start()
        while not cls.server.started:
            time.sleep(0.05)
        cls.base = f"http://127.0.0.1:{cls.port}"

    @classmethod
    def tearDownClass(cls):
        cls.server.should_exit = True
        time.sleep(0.3)
        super().tearDownClass()

    def call(self, method, path, user=None, token=None, **kw):
        headers = kw.pop("headers", {})
        if user is not None or token is not None:
            headers["Authorization"] = f"Bearer {token or token_for(user)}"
        return requests.request(method, self.base + path, headers=headers, timeout=60, **kw)

    def run_jobs(self):
        while self.c.worker.run_once():
            pass

    # ------------------------------------------------------------------ auth
    def test_auth_required_and_token_checks(self):
        self.assertEqual(self.call("GET", "/api/me").status_code, 401)
        self.assertEqual(self.call("GET", "/api/me", token="garbage").status_code, 401)
        self.assertEqual(self.call("GET", "/api/me", token=token_for(self.admin, minutes=-5)).status_code, 401)
        forged = token_for(self.admin, key=ec.generate_private_key(ec.SECP256R1()))
        self.assertEqual(self.call("GET", "/api/me", token=forged).status_code, 401)
        r = self.call("GET", "/api/me", self.admin)
        self.assertEqual(r.status_code, 200)
        self.assertEqual([w["role"] for w in r.json()["workspaces"]], ["admin"])

    def test_config_is_public_and_has_no_secrets(self):
        body = self.call("GET", "/api/config").json()
        self.assertEqual(set(body), {"supabase_url", "supabase_publishable_key", "public_base_url"})

    def test_bootstrap_admin(self):
        r = self.call("GET", "/api/me", self.boss).json()
        self.assertTrue(r["user"]["is_platform_admin"])
        r = self.call("POST", "/api/workspaces", self.boss, json={"name": "Client Dental Co", "default_country": "us"})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(self.call("POST", "/api/workspaces", self.admin, json={"name": "Nope"}).status_code, 403)

    # ------------------------------------------------------------------ roles & isolation
    def test_client_is_read_only_and_isolated(self):
        W = f"/api/w/{self.ws}"
        self.assertEqual(self.call("GET", W + "/leads", self.client).status_code, 200)
        r = self.call("POST", W + "/searches", self.client, json={"niche": "Dentist", "location": "NYC"})
        self.assertEqual(r.status_code, 403)
        self.assertEqual(self.call("PUT", W + "/scoring", self.client,
                                   json={"rules": [], "hot_min_score": 70, "warm_min_score": 40}).status_code, 403)
        self.assertEqual(self.call("GET", W + "/webhooks", self.client).status_code, 403)
        self.assertEqual(self.call("GET", W + "/leads", self.other).status_code, 404)
        self.assertEqual(self.call("GET", "/api/w/not-a-uuid/leads", self.admin).status_code, 404)

    # ------------------------------------------------------------------ main flow
    def test_1_search_filters_export_and_detail(self):
        W = f"/api/w/{self.ws}"
        bad = self.call("POST", W + "/searches", self.admin, json={"niche": "", "location": "NYC"})
        self.assertEqual(bad.status_code, 422)
        r = self.call("POST", W + "/searches", self.admin,
                      json={"niche": "Dental Clinics", "location": "New York", "limit": 20, "idempotency_key": "abc"})
        self.assertEqual(r.status_code, 202, r.text)
        again = self.call("POST", W + "/searches", self.admin,
                          json={"niche": "Dental Clinics", "location": "New York", "limit": 20, "idempotency_key": "abc"})
        self.assertEqual(again.json()["id"], r.json()["id"])
        self.assertFalse(again.json()["created"])
        self.run_jobs()
        job = self.call("GET", f"{W}/jobs/{r.json()['id']}", self.client).json()
        self.assertEqual((job["status"], job["report"]["new_leads"]), ("done", 20))

        page = self.call("GET", W + "/leads?page_size=10&sort=score", self.client).json()
        self.assertEqual((page["total"], len(page["items"])), (20, 10))
        scores = [i["score"] for i in page["items"]]
        self.assertEqual(scores, sorted(scores, reverse=True))
        self.assertEqual(self.call("GET", W + "/leads?page=2&page_size=10", self.client).json()["items"][0]["id"],
                         self.call("GET", W + "/leads?page_size=25", self.client).json()["items"][10]["id"])
        for q in ("temperature=warm", "email_status=verified", "min_score=40", "source=google_maps",
                  "niche=dental", "location=Brooklyn"):
            res = self.call("GET", f"{W}/leads?{q}", self.client)
            self.assertEqual(res.status_code, 200, q)
        verified = self.call("GET", W + "/leads?email_status=verified", self.client).json()
        self.assertTrue(all(i["primary_email_status"] == "verified" for i in verified["items"]))
        self.assertEqual(self.call("GET", W + "/leads?temperature=boiling", self.client).status_code, 422)

        lead = verified["items"][0]
        detail = self.call("GET", f"{W}/leads/{lead['id']}", self.client).json()
        self.assertTrue(detail["emails"] and detail["verifications"] and detail["score_breakdown"])
        self.assertNotIn("lead_identities", detail)

        csv_text = self.call("GET", W + "/leads/export.csv", self.client).text
        self.assertTrue(csv_text.lstrip("﻿").startswith("Business,Niche,City"))
        self.assertEqual(len(csv_text.strip().splitlines()), 21)

    def test_scoring_update_triggers_rescore(self):
        W = f"/api/w/{self.ws}"
        current = self.call("GET", W + "/scoring", self.client).json()
        self.assertGreaterEqual(len(current["rules"]), 5)
        bad = {"rules": [{"name": "x", "metric": "rating", "operator": "gte", "value": "high", "points": 5}],
               "hot_min_score": 70, "warm_min_score": 40}
        self.assertEqual(self.call("PUT", W + "/scoring", self.admin, json=bad).status_code, 422)
        rules = {"rules": [{"name": "Has phone", "metric": "phone", "operator": "exists", "points": 50},
                           {"name": "Good rating", "metric": "rating", "operator": "gte", "value": 4.5, "points": 30}],
                 "hot_min_score": 75, "warm_min_score": 45}
        self.assertEqual(self.call("PUT", W + "/scoring", self.admin, json=rules).status_code, 200)
        self.run_jobs()
        leads = self.call("GET", W + "/leads?page_size=100", self.admin).json()["items"]
        self.assertGreater(len(leads), 0)
        for lead in leads:
            self.assertIn(lead["score"], (0, 50, 30, 80))

    def test_suppression_webhook_and_members(self):
        W = f"/api/w/{self.ws}"
        self.assertEqual(self.call("POST", W + "/suppression", self.admin, json={"value": "not valid"}).status_code, 422)
        r = self.call("POST", W + "/suppression", self.admin, json={"value": "Blocked@Example.com"})
        self.assertEqual(r.status_code, 200)
        items = self.call("GET", W + "/suppression", self.client).json()["items"]
        self.assertIn("blocked@example.com", [i["value"] for i in items])

        hook = self.call("POST", W + "/webhooks", self.admin, json={"platform": "instantly"}).json()
        self.assertTrue(hook["url"].startswith("https://app.test/hooks/instantly/"))
        token = hook["url"].rsplit("/", 1)[1]
        listed = self.call("GET", W + "/webhooks", self.admin).json()["items"]
        self.assertNotIn("token_hash", listed[0])
        self.assertEqual(listed[0]["token_hint"], token[-4:])
        r = requests.post(f"{self.base}/hooks/instantly/{token}", json={"event_type": "email_opened",
                                                                       "lead_email": "x@y.com"})
        self.assertEqual(r.json()["ignored"], 1)
        self.assertEqual(requests.post(f"{self.base}/hooks/instantly/{'x' * 40}", json={}).status_code, 404)
        self.assertEqual(requests.post(f"{self.base}/hooks/smartlead/{token}", json={}).status_code, 404)

        members = self.call("GET", W + "/members", self.client).json()
        self.assertEqual({m["role"] for m in members}, {"admin", "client"})
        client_member = next(m for m in members if m["role"] == "client")
        r = self.call("PATCH", f"{W}/members/{client_member['id']}", self.client, json={"role": "admin"})
        self.assertEqual(r.status_code, 403)
        me = next(m for m in members if m["role"] == "admin")
        r = self.call("DELETE", f"{W}/members/{me['id']}", self.admin)
        self.assertEqual(r.status_code, 409)       # last admin protected
        r = self.call("POST", W + "/members", self.admin, json={"email": "other@agency2.com", "role": "client"})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(self.call("GET", W + "/leads", self.other).status_code, 200)

    def test_html_has_security_headers(self):
        r = self.call("GET", "/api/config")
        self.assertEqual(r.headers.get("x-content-type-options"), "nosniff")
        self.assertEqual(r.headers.get("cache-control"), "no-store")


if __name__ == "__main__":
    unittest.main()
