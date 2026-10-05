from __future__ import annotations

from leadfinder.db.database import Conn

RULE_COLUMNS = "id, name, metric, operator, value, points, is_active, sort_order, updated_at"


def rules(conn: Conn, ws: str, active_only: bool = False) -> list[dict]:
    extra = " and is_active" if active_only else ""
    return conn.all(f"select {RULE_COLUMNS} from public.scoring_rules where workspace_id = %s{extra} "
                    f"order by sort_order, name", (ws,))


def settings(conn: Conn, ws: str) -> dict:
    return conn.one("select hot_min_score, warm_min_score, rules_version, updated_at from public.scoring_settings "
                    "where workspace_id = %s", (ws,)) or {"hot_min_score": 70, "warm_min_score": 40, "rules_version": 1}


def bump_version(conn: Conn, ws: str) -> None:
    conn.execute("update public.scoring_settings set rules_version = rules_version + 1 where workspace_id = %s", (ws,))


def all_lead_ids(conn: Conn, ws: str, after_id: str | None, batch: int) -> list[str]:
    if after_id:
        rows = conn.all("select id from public.leads where workspace_id = %s and id > %s order by id limit %s",
                        (ws, after_id, batch))
    else:
        rows = conn.all("select id from public.leads where workspace_id = %s order by id limit %s", (ws, batch))
    return [r["id"] for r in rows]
