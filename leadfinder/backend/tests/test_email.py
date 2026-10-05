import unittest

from leadfinder.domain import EmailStatus
from leadfinder.domain import NormalizedLead
from leadfinder.pipeline.email_find import EmailFinder, HunterProvider, WebsiteCrawlerProvider
from leadfinder.pipeline.email_find.website import extract_emails, keep_for_domain
from leadfinder.pipeline.email_verify import BasicVerifier, DnsLookupError, EmailVerifier, ZeroBounceVerifier
from tests.helpers import FakeResponse, FakeSession

HTML = """
<html><body>
<a href="mailto:Office@AcmeDental.com?subject=Hi">Email us</a>
<p>Billing: billing [at] acmedental [dot] com</p>
<img src="/img/logo@2x.png">
<span class="__cf_email__" data-cfemail="{cf}">[email protected]</span>
<p>Built by studio@webagency.io — contact owner.acme@gmail.com</p>
<script>var x = "user@example.com"; sentry = "abc@o123.ingest.sentry.io";</script>
</body></html>
"""


def cf_encode(email: str, key: int = 0x42) -> str:
    return f"{key:02x}" + "".join(f"{ord(ch) ^ key:02x}" for ch in email)


class ExtractTests(unittest.TestCase):
    def test_extract_and_filter(self):
        html = HTML.format(cf=cf_encode("dr.ray@acmedental.com"))
        found = extract_emails(html)
        self.assertIn("office@acmedental.com", found)
        self.assertIn("billing@acmedental.com", found)
        self.assertIn("dr.ray@acmedental.com", found)
        self.assertNotIn("logo@2x.png", found)
        self.assertNotIn("user@example.com", found)
        kept = keep_for_domain(found, "acmedental.com")
        self.assertIn("owner.acme@gmail.com", kept)        # free-mail kept
        self.assertNotIn("studio@webagency.io", kept)      # third-party domain dropped


class FinderTests(unittest.TestCase):
    def test_respects_robots_and_visits_paths(self):
        pages = {
            "https://www.acmedental.com/robots.txt": FakeResponse(text="User-agent: *\nDisallow: /about\n", headers={"Content-Type": "text/plain"}),
            "https://www.acmedental.com/": FakeResponse(text='<a href="mailto:hi@acmedental.com">x</a>', headers={"Content-Type": "text/html"}),
            "https://www.acmedental.com/contact": FakeResponse(text="team@acmedental.com owner@gmail.com", headers={"Content-Type": "text/html; charset=utf-8"}),
            "https://www.acmedental.com/about": FakeResponse(text="secret@acmedental.com", headers={"Content-Type": "text/html"}),
        }
        session = FakeSession(lambda m, url, p, b: pages.get(url, FakeResponse(404, text="nf")))
        finder = WebsiteCrawlerProvider(session, ["/", "/contact", "/about"], "TestBot")
        emails = finder.find("acmedental.com", "https://www.acmedental.com/some/page")
        self.assertEqual([e.email for e in emails], ["hi@acmedental.com", "team@acmedental.com", "owner@gmail.com"])
        self.assertTrue(all(e.provider == "website" for e in emails))
        self.assertNotIn("https://www.acmedental.com/about", [c["url"] for c in session.calls])

    def test_chain_skips_leads_without_domain(self):
        session = FakeSession(lambda *a: self.fail("should not fetch"))
        chain = EmailFinder([WebsiteCrawlerProvider(session, ["/"], "x")])
        lead = NormalizedLead("Acme", "x", "1", website="https://facebook.com/acme", domain=None)
        self.assertEqual(chain.find(lead), ([], []))

    def test_hunter_provider(self):
        payload = {"data": {"emails": [
            {"value": "Info@Acme.com", "type": "generic", "confidence": 70},
            {"value": "jane@acme.com", "type": "personal", "confidence": 96}]}}
        session = FakeSession(lambda *a: FakeResponse(json_data=payload))
        found = HunterProvider(session, "k").find("acme.com", None)
        self.assertEqual([(f.email, f.confidence, f.is_personal) for f in found],
                         [("jane@acme.com", 96, True), ("info@acme.com", 70, False)])
        self.assertEqual(session.calls[0]["params"]["domain"], "acme.com")

    def test_hunter_errors_raise(self):
        session = FakeSession(lambda *a: FakeResponse(401, json_data={"errors": [{"details": "No user found"}]}))
        with self.assertRaises(Exception):
            HunterProvider(session, "k").find("acme.com", None)


class FakeResolver:
    def __init__(self, table):
        self.table = table
        self.calls = 0

    def query(self, name, rtype):
        self.calls += 1
        value = self.table.get((name, rtype), (0, []))
        if isinstance(value, Exception):
            raise value
        return value


class VerifierTests(unittest.TestCase):
    def setUp(self):
        self.resolver = FakeResolver({
            ("good.com", "MX"): (0, ["10 mx1.good.com."]),
            ("nomx.com", "MX"): (0, []), ("nomx.com", "A"): (0, ["1.2.3.4"]),
            ("dead.com", "MX"): (0, []), ("dead.com", "A"): (0, []),
            ("missing.com", "MX"): (3, []),
            ("nullmx.com", "MX"): (0, ["0 ."]),
            ("flaky.com", "MX"): DnsLookupError("timeout"),
        })
        self.v = BasicVerifier(self.resolver)

    def test_statuses(self):
        cases = {
            "jane@good.com": EmailStatus.LIKELY_VALID,
            "jane@nomx.com": EmailStatus.RISKY,
            "jane@dead.com": EmailStatus.INVALID,
            "jane@missing.com": EmailStatus.INVALID,
            "jane@nullmx.com": EmailStatus.INVALID,
            "not-an-email": EmailStatus.INVALID,
            "x@mailinator.com": EmailStatus.INVALID,
            "jane@flaky.com": EmailStatus.UNKNOWN,
        }
        for email, status in cases.items():
            with self.subTest(email=email):
                self.assertEqual(self.v.verify(email).status, status)

    def test_role_flag_and_cache(self):
        r = self.v.verify("info@good.com")
        self.assertTrue(r.is_role)
        calls = self.resolver.calls
        self.v.verify("other@good.com")
        self.assertEqual(self.resolver.calls, calls)  # domain result cached

    def test_zerobounce_only_called_after_precheck(self):
        session = FakeSession(lambda *a: FakeResponse(json_data={"status": "catch-all", "sub_status": ""}))
        zb = ZeroBounceVerifier(session, "key", precheck=self.v)
        self.assertEqual(zb.verify("jane@dead.com").status, EmailStatus.INVALID)
        self.assertEqual(len(session.calls), 0)
        r = zb.verify("jane@good.com")
        self.assertEqual(r.status, EmailStatus.RISKY)  # catch-all
        self.assertEqual(r.provider, "zerobounce")
        self.assertEqual(len(session.calls), 1)


if __name__ == "__main__":
    unittest.main()


class VerifierStepTests(unittest.TestCase):
    def test_zerobounce_valid_maps_to_verified(self):
        session = FakeSession(lambda *a: FakeResponse(json_data={"status": "valid", "sub_status": ""}))
        r = ZeroBounceVerifier(session, "key").verify("jane@good.com")
        self.assertEqual(r.status, EmailStatus.VERIFIED)

    def test_provider_crash_becomes_unknown(self):
        session = FakeSession(lambda *a: FakeResponse(500, json_data={"error": "Invalid API key"}))
        step = EmailVerifier(ZeroBounceVerifier(session, "key"))
        r = step.verify("jane@good.com")
        self.assertEqual(r.status, EmailStatus.UNKNOWN)
        self.assertIn("provider_error", r.reason)
