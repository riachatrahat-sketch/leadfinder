from __future__ import annotations

from leadfinder.db.database import Conn


def memberships(conn: Conn, user_id: str) -> list[dict]:
    return conn.all("select w.id, w.name, w.slug, w.status, m.role from public.workspace_members m "
                    "join public.workspaces w on w.id = m.workspace_id where m.user_id = %s order by w.name", (user_id,))


def role_in(conn: Conn, ws: str, user_id: str) -> str | None:
    return conn.scalar("select role::text from public.workspace_members where workspace_id = %s and user_id = %s",
                       (ws, user_id))


def profile(conn: Conn, user_id: str) -> dict | None:
    return conn.one("select id, email, full_name, is_platform_admin from public.profiles where id = %s", (user_id,))


def ensure_profile(conn: Conn, user_id: str, email: str) -> None:
    """Profiles are created by a trigger on auth.users; this covers users created before the migration."""
    conn.execute("insert into public.profiles (id, email) values (%s, %s) on conflict (id) do nothing",
                 (user_id, email.lower()))


def workspace_count(conn: Conn) -> int:
    return int(conn.scalar("select count(*) from public.workspaces") or 0)


def create_workspace(conn: Conn, name: str, slug: str, created_by: str, default_country: str | None) -> str:
    ws = conn.scalar("insert into public.workspaces (name, slug, created_by, default_country) values (%s, %s, %s, %s) "
                     "returning id", (name, slug, created_by, default_country))
    conn.execute("insert into public.workspace_members (workspace_id, user_id, role) values (%s, %s, 'admin')",
                 (ws, created_by))
    return ws


def set_platform_admin(conn: Conn, user_id: str) -> None:
    conn.execute("update public.profiles set is_platform_admin = true where id = %s", (user_id,))


def get_workspace(conn: Conn, ws: str) -> dict | None:
    return conn.one("select id, name, slug, status, default_country, log_retention_days, created_at "
                    "from public.workspaces where id = %s", (ws,))


def members(conn: Conn, ws: str) -> list[dict]:
    return conn.all("select m.id, m.user_id, p.email, p.full_name, m.role, m.created_at from public.workspace_members m "
                    "join public.profiles p on p.id = m.user_id where m.workspace_id = %s order by p.email", (ws,))


def profile_by_email(conn: Conn, email: str) -> dict | None:
    return conn.one("select id, email from public.profiles where email = %s", (email.lower(),))


def add_member(conn: Conn, ws: str, user_id: str, role: str, invited_by: str) -> bool:
    return conn.execute("insert into public.workspace_members (workspace_id, user_id, role, invited_by) "
                        "values (%s, %s, %s::public.member_role, %s) on conflict (workspace_id, user_id) do nothing",
                        (ws, user_id, role, invited_by)).rowcount > 0


def workspace_ids(conn: Conn) -> list[str]:
    return [r["id"] for r in conn.all("select id from public.workspaces where status = 'active'")]
