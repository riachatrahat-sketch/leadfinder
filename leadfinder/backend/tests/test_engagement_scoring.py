import unittest
from datetime import datetime, timedelta, timezone

from leadfinder.db.repo import compliance as compliance_repo
from leadfinder.engagement.adapters import ADAPTERS
from leadfinder.engagement.service import EngagementService, hash_token
from leadfinder.pipeline.relevance import is_relevant
from leadfinder.domain import NormalizedLead
from leadfinder.scoring.engine import Rule, RuleError, score_lead, validate_rule
from leadfinder.scoring.service import ScoringService
from tests.base import DbTestCase


class ScoringEngineTests(unittest.TestCase):
    RULES = [Rule("Website", "website", "exists", None, 10), Rule("Verified", "primary_email_status", "eq", "verified", 30),
             Rule("Phone", "phone", "exists", None, 10), Rule("Replied", "reply_count", "gte", 1, 30),
             Rule("No website", "website", "not_exists", None, 20), Rule("Dentists", "niche", "in", ["Dentist", "dental clinics"], 5)]

    def test_user_example_rules(self):
        lead = {"website": "https://a.com", "phone": "+1", "primary_email": "a@a.com",
                "primary_email_status": "verified", "reply_count": 0, "niche": "Dental Clinics"}
        r = score_lead(lead, self.RULES, 70, 40)
        self.assertEqual(r.score, 55)
        self.assertEqual(r.temperature, "warm")
        self.assertEqual([b["rule"] for b in r.breakdown], ["Website", "Verified", "Phone", "Dentists"])
        r = score_lead({**lead, "reply_count": 2}, self.RULES, 70, 40)
        self.assertEqual((r.score, r.temperature), (85, "hot"))
        r = score_lead({"phone": "+1"}, self.RULES, 70, 40)
        self.assertEqual((r.score, r.temperature), (30, "cold"))

    def test_do_not_contact_is_always_cold_and_score_capped(self):
        lead = {"website": "x", "phone": "x", "primary_email_status": "verified", "primary_email": "a@b.co",
                "reply_count": 5, "do_not_contact": True}
        r = score_lead(lead, self.RULES + [Rule("Bonus", "phone", "exists", None, 100)], 70, 40)
        self.assertEqual((r.score, r.temperature), (100, "cold"))

    def test_days_since_engagement(self):
        rules = [Rule("Recent", "days_since_last_engagement", "lte", 7, 40)]
        now = datetime(2026, 10, 1, tzinfo=timezone.utc)
        self.assertEqual(score_lead({"last_engaged_at": now - timedelta(days=3)}, rules, 70, 40, now).score, 40)
        self.assertEqual(score_lead({"last_engaged_at": now - timedelta(days=30)}, rules, 70, 40, now).score, 0)
        self.assertEqual(score_lead({}, rules, 70, 40, now).score, 0)

    def test_validation(self):
        validate_rule("rating", "gte", 4.5, 5)
        for args in [("nope", "eq", 1, 1), ("rating", "gte", "high", 1), ("niche", "gte", 3, 1),
                     ("rating", "gte", 4, 500), ("niche", "in", "x", 1), ("phone", "eq", None, 1)]:
            with self.assertRaises(RuleError, msg=str(args)):
                validate_rule(*args)


class RelevanceTests(unittest.TestCase):
    def lead(self, name, category, subtypes=""):
        return NormalizedLead(business_name=name, source="google_maps", source_id="x", category=category,
                              extra={"subtypes": subtypes})

    def test_relevance(self):
        self.assertTrue(is_relevant(self.lead("Park Smiles", "Dentist"), "Dental Clinics"))
        self.assertTrue(is_relevant(self.lead("NYC Braces", "Orthodontist", "Orthodontist, Dentist"), "Dental Clinics"))
        self.assertFalse(is_relevant(self.lead("Corner Pharmacy", "Pharmacy"), "Dental Clinics"))
        self.assertTrue(is_relevant(self.lead("Joe's", "Plumber"), "plumbers"))
        self.assertTrue(is_relevant(self.lead("Mercy", "Medical clinic"), "clinic"))  # only generic words


class AdapterTests(unittest.TestCase):
    def test_instantly(self):
        evs = ADAPTERS["instantly"].parse({"event_type": "reply_received", "lead_email": "Jane@Acme.com",
                                           "timestamp": "2026-10-01T10:00:00Z", "campaign_id": "c1"})
        self.assertEqual((evs[0].event_type, evs[0].email, evs[0].campaign_ref), ("reply", "jane@acme.com", "c1"))
        opened = ADAPTERS["instantly"].parse({"event_type": "email_opened", "lead_email": "jane@acme.com"})
        self.assertEqual(opened[0].event_type, "ignored")
        # same payload twice -> same id (dedupe), different time -> different id
        a = ADAPTERS["instantly"].parse({"event_type": "link_clicked", "lead_email": "j@a.com", "timestamp": "t1"})[0]
        b = ADAPTERS["instantly"].parse({"event_type": "link_clicked", "lead_email": "j@a.com", "timestamp": "t1"})[0]
        c = ADAPTERS["instantly"].parse({"event_type": "link_clicked", "lead_email": "j@a.com", "timestamp": "t2"})[0]
        self.assertEqual(a.external_event_id, b.external_event_id)
        self.assertNotEqual(a.external_event_id, c.external_event_id)

    def test_smartlead(self):
        evs = ADAPTERS["smartlead"].parse([
            {"event_type": "EMAIL_REPLY", "to_email": "lead@example.com", "time_replied": "2025-01-15T11:00:00Z"},
            {"event_type": "EMAIL_LINK_CLICK", "to_email": "lead@example.com", "link_clicked": ["https://x.com"]},
            {"event_type": "LEAD_UNSUBSCRIBED", "lead_email": "lead@example.com", "campaign_id": 123},
            {"event_type": "EMAIL_OPEN", "to_email": "lead@example.com"}])
        self.assertEqual([e.event_type for e in evs], ["reply", "click", "unsubscribe", "ignored"])
        self.assertEqual(evs[0].occurred_at.year, 2025)
        self.assertEqual(evs[1].metadata["links"], ["https://x.com"])

    def test_generic(self):
        evs = ADAPTERS["generic"].parse({"events": [{"email": "a@b.com", "event": "site_visit", "url": "https://b.com/pricing"}]})
        self.assertEqual(evs[0].event_type, "site_visit")


class EngagementServiceTests(DbTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        t = cls("run")
        cls.admin = t.make_user("a@agency.com")
        cls.ws = t.make_workspace("WS", cls.admin)
        cls.lead = t.make_lead(cls.ws, "Acme Dental", "acme.com", phone="+12125550100")
        with cls.db.service() as c:
            c.execute("insert into public.lead_emails (workspace_id, lead_id, email, email_domain, found_by, status) "
                      "values (%s, %s, 'dr@acme.com', 'acme.com', 'website', 'verified')", (cls.ws, cls.lead))
            cls.endpoint = c.one("insert into public.webhook_endpoints (workspace_id, platform, name, token_hash, token_hint) "
                                 "values (%s, 'instantly', 'main', %s, 'abcd') returning id, workspace_id, platform",
                                 (cls.ws, hash_token("tok")))
            ScoringService().refresh_lead(c, cls.ws, cls.lead)
        cls.svc = EngagementService(cls.db, ScoringService())

    def lead_row(self):
        with self.db.service() as c:
            return c.one("select * from public.leads where id = %s", (self.lead,))

    def test_flow(self):
        self.assertEqual(self.svc.endpoint_for_token("instantly", "tok")["id"], self.endpoint["id"])
        self.assertIsNone(self.svc.endpoint_for_token("instantly", "wrong"))
        self.assertIsNone(self.svc.endpoint_for_token("smartlead", "tok"))

        start = self.lead_row()
        self.assertEqual(start["temperature"], "warm")   # website 10 + verified 30 + phone 10 = 50

        s = self.svc.ingest(self.endpoint, {"event_type": "email_opened", "lead_email": "dr@acme.com"})
        self.assertEqual((s.ignored, s.accepted), (1, 0))
        self.assertEqual(self.lead_row()["score"], start["score"])   # opens never count

        payload = {"event_type": "reply_received", "lead_email": "dr@acme.com", "timestamp": "2026-10-01T10:00:00Z"}
        s = self.svc.ingest(self.endpoint, payload)
        self.assertEqual(s.accepted, 1)
        hot = self.lead_row()
        self.assertEqual((hot["reply_count"], hot["temperature"]), (1, "hot"))
        self.assertEqual(self.svc.ingest(self.endpoint, payload).duplicates, 1)

        s = self.svc.ingest(self.endpoint, {"event_type": "lead_unsubscribed", "lead_email": "dr@acme.com"})
        self.assertEqual(s.suppressed, 1)
        after = self.lead_row()
        self.assertTrue(after["do_not_contact"])
        self.assertEqual(after["temperature"], "cold")
        self.assertIsNone(after["primary_email"])
        with self.db.service() as c:
            self.assertEqual(compliance_repo.suppressed_values(c, self.ws, ["dr@acme.com"], []), {"dr@acme.com": "unsubscribe"})

    def test_unknown_email_is_logged_and_still_suppressed_on_bounce(self):
        s = self.svc.ingest(self.endpoint, {"event_type": "email_bounced", "lead_email": "ghost@nowhere.com"})
        self.assertEqual((s.unmatched, s.suppressed), (1, 1))
        with self.db.service() as c:
            logs = c.all("select status, reason from public.ingestion_logs where workspace_id = %s and kind = 'webhook_event'",
                         (self.ws,))
        self.assertIn({"status": "ignored", "reason": "no lead with this e-mail"}, logs)


if __name__ == "__main__":
    unittest.main()
