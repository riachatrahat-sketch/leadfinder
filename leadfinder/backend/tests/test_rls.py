"""Row Level Security and tenant isolation, tested against real Postgres."""
import unittest

from leadfinder.db import CheckViolation, ForeignKeyViolation, PermissionDenied, RaisedException, UniqueViolation
from tests.base import DbTestCase


class RlsTests(DbTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        t = cls("run")
        cls.admin_a = t.make_user("admin.a@example.com")
        cls.client_a = t.make_user("client.a@example.com")
        cls.admin_b = t.make_user("admin.b@example.com")
        cls.outsider = t.make_user("nobody@example.com")
        cls.ws_a = t.make_workspace("Agency A", cls.admin_a, (cls.client_a,))
        cls.ws_b = t.make_workspace("Client B", cls.admin_b)
        cls.lead_a = t.make_lead(cls.ws_a, "A Dental", "a-dental.com")
        cls.lead_b = t.make_lead(cls.ws_b, "B Dental", "b-dental.com")
        with cls.db.service() as c:
            c.execute("insert into public.lead_emails (workspace_id, lead_id, email, email_domain, found_by) "
                      "values (%s, %s, 'dr@a-dental.com', 'a-dental.com', 'website')", (cls.ws_a, cls.lead_a))
            c.execute("insert into public.lead_identities (workspace_id, lead_id, kind, value) "
                      "values (%s, %s, 'domain', 'a-dental.com')", (cls.ws_a, cls.lead_a))
            c.execute("insert into public.webhook_endpoints (workspace_id, platform, name, token_hash, token_hint) "
                      "values (%s, 'instantly', 'main', 'secret-hash', 'abcd')", (cls.ws_a,))

    def names(self, user, sql="select business_name from public.leads order by 1"):
        with self.db.as_user(user) as c:
            return [next(iter(r.values())) for r in c.all(sql)]

    # ---------------------------------------------------------- isolation
    def test_members_only_see_their_workspace(self):
        self.assertEqual(self.names(self.admin_a), ["A Dental"])
        self.assertEqual(self.names(self.client_a), ["A Dental"])
        self.assertEqual(self.names(self.admin_b), ["B Dental"])
        self.assertEqual(self.names(self.outsider), [])

    def test_child_tables_are_isolated(self):
        self.assertEqual(self.names(self.client_a, "select email from public.lead_emails"), ["dr@a-dental.com"])
        self.assertEqual(self.names(self.admin_b, "select email from public.lead_emails"), [])
        self.assertEqual(len(self.names(self.admin_b, "select name from public.workspaces")), 1)

    def test_cannot_read_other_workspace_even_by_id(self):
        with self.db.as_user(self.admin_b) as c:
            self.assertIsNone(c.one("select id from public.leads where id = %s", (self.lead_a,)))

    def test_dedupe_index_is_invisible(self):
        with self.assertRaises(PermissionDenied):
            self.names(self.admin_a, "select value from public.lead_identities")

    def test_webhook_token_hash_is_never_readable(self):
        self.assertEqual(self.names(self.admin_a, "select name from public.webhook_endpoints"), ["main"])
        with self.assertRaises(PermissionDenied):
            self.names(self.admin_a, "select token_hash from public.webhook_endpoints")
        self.assertEqual(self.names(self.client_a, "select name from public.webhook_endpoints"), [])

    def test_anon_gets_nothing(self):
        with self.db.service() as c:
            c.execute("set local role anon")
            with self.assertRaises(PermissionDenied):
                c.execute("select 1 from public.leads")

    # ---------------------------------------------------------- client is read-only
    def test_client_cannot_write(self):
        with self.db.as_user(self.client_a) as c:
            r = c.execute("update public.leads set business_name = 'hacked' where id = %s", (self.lead_a,))
            self.assertEqual(r.rowcount, 0)
            r = c.execute("delete from public.leads where id = %s", (self.lead_a,))
            self.assertEqual(r.rowcount, 0)
        with self.assertRaises(PermissionDenied):
            with self.db.as_user(self.client_a) as c:
                c.execute("insert into public.suppression_list (workspace_id, type, value, reason, origin) "
                          "values (%s, 'email', 'x@y.com', 'manual', 'manual')", (self.ws_a,))
        with self.assertRaises(PermissionDenied):
            with self.db.as_user(self.client_a) as c:
                c.execute("insert into public.workspace_members (workspace_id, user_id, role, invited_by) "
                          "values (%s, %s, 'admin', %s)", (self.ws_a, self.outsider.id, self.client_a.id))
        self.assertEqual(self.names(self.admin_a), ["A Dental"])

    def test_nobody_can_insert_leads_or_jobs_directly(self):
        for sql in ("insert into public.leads (workspace_id, business_name, source, source_record_id) "
                    "values (%s, 'x', 'manual', 'x')",
                    "insert into public.jobs (workspace_id, kind) values (%s, 'search')"):
            with self.assertRaises(PermissionDenied):
                with self.db.as_user(self.admin_a) as c:
                    c.execute(sql, (self.ws_a,))

    # ---------------------------------------------------------- admin manages own workspace only
    def test_admin_manages_own_workspace(self):
        with self.db.as_user(self.admin_a) as c:
            c.execute("insert into public.suppression_list (workspace_id, type, value, reason, origin, created_by) "
                      "values (%s, 'email', 'stop@a.com', 'manual', 'manual', %s)", (self.ws_a, self.admin_a.id))
            r = c.execute("update public.scoring_rules set points = 25 where workspace_id = %s and name = 'Has phone'",
                          (self.ws_a,))
            self.assertEqual(r.rowcount, 1)

    def test_admin_cannot_touch_other_workspace(self):
        with self.db.as_user(self.admin_a) as c:
            r = c.execute("update public.scoring_rules set points = 99 where workspace_id = %s", (self.ws_b,))
            self.assertEqual(r.rowcount, 0)
            r = c.execute("delete from public.leads where id = %s", (self.lead_b,))
            self.assertEqual(r.rowcount, 0)
        with self.assertRaises(PermissionDenied):
            with self.db.as_user(self.admin_a) as c:
                c.execute("insert into public.suppression_list (workspace_id, type, value, reason, origin) "
                          "values (%s, 'email', 'x@b.com', 'manual', 'manual')", (self.ws_b,))

    def test_admin_cannot_write_global_suppression(self):
        with self.assertRaises(PermissionDenied):
            with self.db.as_user(self.admin_a) as c:
                c.execute("insert into public.suppression_list (workspace_id, type, value, reason, origin) "
                          "values (null, 'email', 'g@x.com', 'manual', 'manual')")

    def test_last_admin_cannot_be_removed(self):
        with self.assertRaises(RaisedException):
            with self.db.as_user(self.admin_b) as c:
                c.execute("update public.workspace_members set role = 'client' where workspace_id = %s", (self.ws_b,))

    # ---------------------------------------------------------- integrity
    def test_tenant_safe_foreign_keys(self):
        # Even the backend cannot attach an email of workspace A to a lead of workspace B.
        with self.assertRaises(ForeignKeyViolation):
            with self.db.service() as c:
                c.execute("insert into public.lead_emails (workspace_id, lead_id, email, email_domain, found_by) "
                          "values (%s, %s, 'x@b-dental.com', 'b-dental.com', 'website')", (self.ws_a, self.lead_b))

    def test_one_lead_per_domain(self):
        with self.assertRaises(UniqueViolation):
            self.make_lead(self.ws_a, "Copy", "a-dental.com")
        self.make_lead(self.ws_b, "Same domain other tenant", "a-dental.com")  # allowed

    def test_global_suppression_is_unique(self):
        with self.db.service() as c:
            c.execute("insert into public.suppression_list (workspace_id, type, value, reason, origin) "
                      "values (null, 'domain', 'spam.com', 'manual', 'manual')")
        with self.assertRaises(UniqueViolation):
            with self.db.service() as c:
                c.execute("insert into public.suppression_list (workspace_id, type, value, reason, origin) "
                          "values (null, 'domain', 'spam.com', 'manual', 'manual')")

    def test_lowercase_enforced(self):
        with self.assertRaises(CheckViolation):
            with self.db.service() as c:
                c.execute("insert into public.suppression_list (workspace_id, type, value, reason, origin) "
                          "values (%s, 'email', 'Mixed@Case.com', 'manual', 'manual')", (self.ws_a,))

    def test_defaults_seeded_and_updated_at(self):
        with self.db.as_user(self.client_a) as c:
            rules = c.all("select name from public.scoring_rules where workspace_id = %s", (self.ws_a,))
            settings = c.one("select hot_min_score, warm_min_score from public.scoring_settings where workspace_id = %s",
                             (self.ws_a,))
        self.assertGreaterEqual(len(rules), 5)
        self.assertEqual(settings, {"hot_min_score": 70, "warm_min_score": 40})
        with self.db.service() as c:
            before = c.scalar("select updated_at from public.leads where id = %s", (self.lead_a,))
            c.execute("select pg_sleep(0.01)")
        with self.db.service() as c:
            c.execute("update public.leads set city = 'X' where id = %s", (self.lead_a,))
            after = c.scalar("select updated_at from public.leads where id = %s", (self.lead_a,))
        self.assertGreater(after, before)


if __name__ == "__main__":
    unittest.main()
