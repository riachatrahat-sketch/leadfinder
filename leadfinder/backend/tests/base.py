"""Shared test setup: a real Postgres with the Supabase shim + our migrations.

Set TEST_PG_DSN to a Postgres server we may create databases on
(default: postgresql://postgres@127.0.0.1:54329/postgres).
"""
from __future__ import annotations

import os
import unittest
import uuid
from pathlib import Path

from leadfinder.db import AuthUser
from tests.pgdriver import LibpqDatabase

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = sorted((ROOT / "supabase" / "migrations").glob("*.sql"))
SHIM = Path(__file__).with_name("sql") / "supabase_shim.sql"
ADMIN_DSN = os.environ.get("TEST_PG_DSN", "postgresql://postgres@127.0.0.1:54329/postgres")
TEMPLATE = "lf_template"
_template_ready = False


def _dsn_for(dbname: str) -> str:
    base, _, _ = ADMIN_DSN.rpartition("/")
    return f"{base}/{dbname}"


def ensure_template() -> None:
    global _template_ready
    if _template_ready:
        return
    admin = LibpqDatabase(ADMIN_DSN)
    admin.run_script(f"drop database if exists {TEMPLATE}")
    admin.run_script(f"create database {TEMPLATE}")
    tpl = LibpqDatabase(_dsn_for(TEMPLATE))
    tpl.run_script(SHIM.read_text())
    for m in MIGRATIONS:
        tpl.run_script(m.read_text())
    _template_ready = True


def fresh_database() -> tuple[LibpqDatabase, str]:
    ensure_template()
    name = "lf_" + uuid.uuid4().hex[:12]
    LibpqDatabase(ADMIN_DSN).run_script(f"create database {name} template {TEMPLATE}")
    return LibpqDatabase(_dsn_for(name)), name


def drop_database(name: str) -> None:
    LibpqDatabase(ADMIN_DSN).run_script(f"drop database if exists {name} with (force)")


class DbTestCase(unittest.TestCase):
    """Each test class gets its own fresh database."""

    db: LibpqDatabase

    @classmethod
    def setUpClass(cls):
        cls.db, cls._dbname = fresh_database()

    @classmethod
    def tearDownClass(cls):
        drop_database(cls._dbname)

    # -------------------------------------------------- fixtures
    def make_user(self, email: str, platform_admin: bool = False) -> AuthUser:
        with self.db.service() as c:
            uid = c.scalar("insert into auth.users (email) values (%s) returning id", (email,))
            if platform_admin:
                c.execute("update public.profiles set is_platform_admin = true where id = %s", (uid,))
        return AuthUser(id=uid, email=email, claims={"sub": uid, "email": email, "role": "authenticated"})

    def make_workspace(self, name: str, admin: AuthUser, clients: tuple[AuthUser, ...] = ()) -> str:
        slug = name.lower().replace(" ", "-") + "-" + uuid.uuid4().hex[:4]
        with self.db.service() as c:
            ws = c.scalar("insert into public.workspaces (name, slug, created_by) values (%s, %s, %s) returning id",
                          (name, slug, admin.id))
            c.execute("insert into public.workspace_members (workspace_id, user_id, role) values (%s, %s, 'admin')",
                      (ws, admin.id))
            for cl in clients:
                c.execute("insert into public.workspace_members (workspace_id, user_id, role) values (%s, %s, 'client')",
                          (ws, cl.id))
        return ws

    def make_lead(self, ws: str, name: str = "Acme Dental", domain: str | None = None, **extra) -> str:
        fields = {"business_name": name, "domain": domain, "website": f"https://{domain}/" if domain else None,
                  "source": "google_maps", "source_record_id": uuid.uuid4().hex, **extra}
        cols = ", ".join(["workspace_id", *fields])
        ph = ", ".join(["%s"] * (len(fields) + 1))
        with self.db.service() as c:
            return c.scalar(f"insert into public.leads ({cols}) values ({ph}) returning id", (ws, *fields.values()))
