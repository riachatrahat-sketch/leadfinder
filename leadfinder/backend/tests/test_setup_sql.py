"""supabase/setup.sql (what the user pastes into the SQL editor) must match the
migrations and run cleanly on a fresh database."""
import unittest
import uuid

from tests.base import ADMIN_DSN, MIGRATIONS, ROOT, SHIM, _dsn_for, drop_database
from tests.pgdriver import LibpqDatabase


class SetupSqlTests(unittest.TestCase):
    def test_in_sync_with_migrations(self):
        setup = (ROOT / "supabase" / "setup.sql").read_text()
        for m in MIGRATIONS:
            self.assertIn(m.read_text(), setup, f"{m.name} changed: regenerate supabase/setup.sql")

    def test_runs_on_fresh_database(self):
        name = "lf_setup_" + uuid.uuid4().hex[:8]
        LibpqDatabase(ADMIN_DSN).run_script(f"create database {name}")
        try:
            db = LibpqDatabase(_dsn_for(name))
            db.run_script(SHIM.read_text())
            db.run_script((ROOT / "supabase" / "setup.sql").read_text())
            self.assertEqual(db.check_setup(), [])
        finally:
            drop_database(name)


if __name__ == "__main__":
    unittest.main()
