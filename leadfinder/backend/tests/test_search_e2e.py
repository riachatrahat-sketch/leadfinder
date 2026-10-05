"""Phase 1 deliverable, simulated: "Dental Clinics" in "New York", 100 leads,
through the real Google Maps adapter, pipeline, providers, worker and Postgres."""
import re
import unittest

from leadfinder.container import build_container
from leadfinder.core.config import Settings
from leadfinder.db.repo import jobs as job_repo
from tests.base import DbTestCase
from tests.fakeweb import FakeWeb


def settings(**kw) -> Settings:
    base = dict(outscraper_api_key="test", hunter_api_key="test", zerobounce_api_key="test",
                email_verifier="zerobounce", email_finder_providers=["website", "hunter"],
                email_finder_paths=["/"], pipeline_concurrency=6, enabled_sources=["google_maps", "npi"])
    base.update(kw)
    return Settings(**base)


class SearchEndToEnd(DbTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        t = cls("run")
        cls.admin = t.make_user("owner@agency.com")
        cls.ws = t.make_workspace("Internal", cls.admin)
        cls.web = FakeWeb(places=180)
        cls.c = build_container(settings(), db=cls.db, session=cls.web)
        with cls.db.service() as conn:
            cls.job, _ = job_repo.create_job(conn, cls.ws, "search", requested_by=cls.admin.id, source="google_maps",
                                             niche="Dental Clinics", location="New York", requested_limit=100,
                                             options={"find_emails": True})
        assert cls.c.worker.run_once()
        with cls.db.service() as conn:
            cls.done = job_repo.get_job(conn, cls.ws, cls.job["id"])
        cls.report = cls.done["report"]

    def q(self, sql, *params):
        with self.db.service() as conn:
            return conn.all(sql, params)

    def test_job_finished_with_100_new_leads(self):
        self.assertEqual(self.done["status"], "done", self.done.get("error"))
        self.assertEqual(self.report["new_leads"], 100)
        self.assertTrue(self.report["target_reached"])
        n = self.q("select count(*) as n from public.leads where workspace_id = %s", self.ws)[0]["n"]
        self.assertEqual(n, 100)

    def test_required_fields_are_stored(self):
        rows = self.q("select * from public.leads where workspace_id = %s", self.ws)
        for r in rows:
            self.assertTrue(r["business_name"] and r["source"] == "google_maps" and r["source_record_id"])
            self.assertEqual(r["niche"], "Dental Clinics")
            self.assertTrue(r["phone"].startswith("+1"))
            self.assertTrue(r["address"])
            if r["website"] and "facebook" not in r["website"]:
                self.assertTrue(r["domain"])
        self.assertTrue(any(r["primary_email_status"] == "verified" for r in rows))

    def test_rejections_and_duplicates_are_reported(self):
        rej = self.report["rejected"]
        self.assertGreater(rej["permanently_closed"], 0)
        self.assertGreater(rej["not_relevant"], 0)
        self.assertGreater(self.report["duplicates"], 0)        # smilechain.com branches
        self.assertEqual(self.report["places_seen"],
                         self.report["new_leads"] + rej["total"] + self.report["duplicates"] + len(self.report["errors"]))
        self.assertEqual(self.done["new_count"], 100)
        chain = self.q("select count(*) as n from public.leads where workspace_id = %s and domain = 'smilechain.com'", self.ws)
        self.assertEqual(chain[0]["n"], 1)
        self.assertFalse(self.q("select 1 from public.leads where workspace_id = %s and business_name like 'Corner Pharmacy%%'", self.ws))

    def test_no_guessed_emails(self):
        emails = self.q("select e.email, e.found_by from public.lead_emails e where e.workspace_id = %s", self.ws)
        self.assertTrue(emails)
        real = set(self.web.zb) | {e for v in self.web.hunter.values() for e in v} | {
            p.get("email_1", "").lower() for p in self.web.places}
        for e in emails:
            self.assertIn(e["email"], real, f"{e['email']} was not on any page or provider")
            self.assertIn(e["found_by"], {"website", "hunter", "google_maps"})

    def test_report_matches_database(self):
        r = self.report
        with_email = self.q("select count(distinct lead_id) as n from public.lead_emails where workspace_id = %s", self.ws)[0]["n"]
        self.assertEqual(r["leads_with_email"], with_email)
        verified = self.q("select count(*) as n from public.leads where workspace_id = %s and primary_email_status = 'verified'", self.ws)[0]["n"]
        self.assertEqual(r["verified_leads"], verified)
        self.assertEqual(sum(r["leads_by_best_email_status"].values()), r["leads_with_email"])
        self.assertEqual(r["leads_with_website"] + r["leads_without_website"] + r["leads_with_social_link_only"], 100)
        self.assertGreater(r["verification_failures"]["invalid"], 0)
        self.assertGreater(r["verification_failures"]["risky_catch_all"], 0)
        self.assertGreater(r["verification_failures"]["unknown"], 0)
        self.assertIn("hunter", r["emails_found_by"])
        self.assertGreater(r["verification_credits_used"], 0)

    def test_paid_providers_used_sparingly(self):
        # Hunter only for sites where the crawler found nothing; never for leads without a website.
        crawled_empty = sum(1 for d, html in self.web.sites.items() if "@" not in html and "[at]" not in html)
        self.assertLessEqual(self.web.calls.get("hunter", 0), crawled_empty)
        # Outscraper paged lazily: stopped once 100 new leads were stored.
        self.assertLessEqual(self.web.calls["outscraper"], 2)

    def test_scores_and_temperature(self):
        rows = self.q("select score, temperature, score_breakdown from public.leads where workspace_id = %s", self.ws)
        self.assertTrue(all(0 <= r["score"] <= 100 for r in rows))
        top = max(rows, key=lambda r: r["score"])
        self.assertIn("Verified email", [b["rule"] for b in top["score_breakdown"]])
        self.assertTrue({"warm", "cold"} <= {r["temperature"] for r in rows})

    def test_ingestion_log_has_every_record_without_raw_payload(self):
        logs = self.q("select status, reference from public.ingestion_logs where workspace_id = %s "
                      "and kind = 'source_record'", self.ws)
        self.assertEqual(len(logs), self.report["places_seen"])
        for log in logs:
            self.assertLessEqual(set(log["reference"]), {"provider", "maps_url", "npi", "taxonomy_code"})

    def test_retry_is_idempotent(self):
        with self.db.service() as conn:
            conn.execute("update public.jobs set status = 'queued', run_after = now() where id = %s", (self.job["id"],))
        self.assertTrue(self.c.worker.run_once())
        with self.db.service() as conn:
            again = job_repo.get_job(conn, self.ws, self.job["id"])
        self.assertEqual(again["report"]["new_leads"], 100)
        self.assertEqual(again["report"]["places_seen"], self.report["places_seen"])
        n = self.q("select count(*) as n from public.leads where workspace_id = %s", self.ws)[0]["n"]
        self.assertEqual(n, 100)
        dupes = self.q("select domain from public.leads where workspace_id = %s and domain is not null "
                       "group by domain having count(*) > 1", self.ws)
        self.assertEqual(dupes, [])


class SearchFailures(DbTestCase):
    def test_missing_key_fails_without_retry(self):
        admin = self.make_user("a@x.com")
        ws = self.make_workspace("W", admin)
        c = build_container(settings(outscraper_api_key=""), db=self.db, session=FakeWeb(10))
        with self.db.service() as conn:
            job, _ = job_repo.create_job(conn, ws, "search", requested_by=admin.id, source="google_maps",
                                         niche="Dentist", location="NYC", requested_limit=5)
        while c.worker.run_once():
            pass
        with self.db.service() as conn:
            j = job_repo.get_job(conn, ws, job["id"])
        self.assertEqual(j["status"], "failed")
        self.assertIn("not configured", j["error"])

    def test_idempotency_key(self):
        admin = self.make_user("b@x.com")
        ws = self.make_workspace("W2", admin)
        with self.db.service() as conn:
            j1, created1 = job_repo.create_job(conn, ws, "search", requested_by=admin.id, idempotency_key="k1",
                                               source="google_maps", niche="a", location="b", requested_limit=5)
            j2, created2 = job_repo.create_job(conn, ws, "search", requested_by=admin.id, idempotency_key="k1",
                                               source="google_maps", niche="a", location="b", requested_limit=5)
        self.assertTrue(created1)
        self.assertFalse(created2)
        self.assertEqual(j1["id"], j2["id"])


if __name__ == "__main__":
    unittest.main()
