"""Database access.

Two kinds of transactions:

* ``db.as_user(user)`` — runs as the Postgres role ``authenticated`` with the
  caller's verified JWT claims, so Supabase Row Level Security applies exactly
  as it would for a browser. Used for everything a dashboard user reads/writes.
* ``db.service()`` — runs as the connection owner and bypasses RLS. Used only by
  the worker, webhook ingestion and admin operations *after* the API has checked
  permissions. Every service query must filter by ``workspace_id``.

SQL uses psycopg placeholders (``%s`` / ``%(name)s``). Parameters must be plain
Python values (str, int, float, bool, None, datetime, list); JSON goes in as a
string with an explicit ``::jsonb`` cast.
"""
from __future__ import annotations

import json
import logging
from abc import ABC, abstractmethod
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, Iterator, Mapping, Sequence

log = logging.getLogger(__name__)

Params = Sequence[Any] | Mapping[str, Any] | None


# ------------------------------------------------------------------ errors
class DatabaseError(Exception):
    def __init__(self, message: str, sqlstate: str | None = None, constraint: str | None = None):
        super().__init__(message)
        self.sqlstate = sqlstate
        self.constraint = constraint


class UniqueViolation(DatabaseError): ...
class ForeignKeyViolation(DatabaseError): ...
class CheckViolation(DatabaseError): ...
class PermissionDenied(DatabaseError): ...      # includes RLS "new row violates row-level security"
class RaisedException(DatabaseError): ...       # RAISE EXCEPTION from our triggers


_SQLSTATE_MAP = {
    "23505": UniqueViolation,
    "23503": ForeignKeyViolation,
    "23514": CheckViolation,
    "22P02": CheckViolation,     # invalid text representation (bad uuid/enum)
    "42501": PermissionDenied,
    "P0001": RaisedException,
}


def map_error(sqlstate: str | None, message: str, constraint: str | None = None) -> DatabaseError:
    return _SQLSTATE_MAP.get(sqlstate or "", DatabaseError)(message, sqlstate, constraint)


# ------------------------------------------------------------------ connection API
@dataclass
class Result:
    rows: list[dict[str, Any]] = field(default_factory=list)
    rowcount: int = 0

    def one(self) -> dict[str, Any] | None:
        return self.rows[0] if self.rows else None

    def scalar(self) -> Any:
        if not self.rows:
            return None
        return next(iter(self.rows[0].values()))


class Conn(ABC):
    """One open transaction."""

    @abstractmethod
    def execute(self, sql: str, params: Params = None) -> Result: ...

    def one(self, sql: str, params: Params = None) -> dict[str, Any] | None:
        return self.execute(sql, params).one()

    def all(self, sql: str, params: Params = None) -> list[dict[str, Any]]:
        return self.execute(sql, params).rows

    def scalar(self, sql: str, params: Params = None) -> Any:
        return self.execute(sql, params).scalar()


@dataclass(frozen=True)
class AuthUser:
    """A verified Supabase user (from the access token)."""

    id: str
    email: str
    claims: dict[str, Any]


class Database(ABC):
    @abstractmethod
    @contextmanager
    def _transaction(self) -> Iterator[Conn]: ...

    @contextmanager
    def service(self) -> Iterator[Conn]:
        with self._transaction() as conn:
            yield conn

    @contextmanager
    def as_user(self, user: AuthUser) -> Iterator[Conn]:
        with self._transaction() as conn:
            claims = {**user.claims, "sub": user.id, "role": "authenticated"}
            conn.execute("select set_config('request.jwt.claims', %s, true), "
                         "set_config('request.jwt.claim.sub', %s, true), "
                         "set_config('role', 'authenticated', true)",
                         (json.dumps(claims), user.id))
            yield conn

    def check_setup(self) -> list[str]:
        """Problems that would break the app, in plain words (empty = OK)."""
        problems = []
        with self.service() as conn:
            if not conn.scalar("select to_regclass('public.leads') is not null"):
                problems.append("Database tables are missing: run supabase/setup.sql in the Supabase SQL editor.")
                return problems
            if not conn.scalar("select pg_has_role(current_user, 'authenticated', 'MEMBER')"):
                problems.append("The database user cannot switch to the 'authenticated' role "
                                "(run: grant authenticated to postgres;).")
        return problems

    def close(self) -> None:
        pass


# ------------------------------------------------------------------ psycopg (production)
class PsycopgDatabase(Database):
    def __init__(self, dsn: str, min_size: int = 1, max_size: int = 10):
        import psycopg
        from psycopg.rows import dict_row
        from psycopg.types.numeric import FloatLoader
        from psycopg.types.string import TextLoader
        from psycopg_pool import ConnectionPool

        self._psycopg = psycopg

        def configure(conn) -> None:
            # Same Python types as the test driver: uuid -> str, numeric -> float.
            conn.adapters.register_loader("uuid", TextLoader)
            conn.adapters.register_loader("numeric", FloatLoader)

        self.pool = ConnectionPool(
            dsn, min_size=min_size, max_size=max_size, open=True, configure=configure,
            # prepare_threshold=None: works behind Supabase's transaction pooler too.
            kwargs={"autocommit": False, "prepare_threshold": None, "row_factory": dict_row},
        )

    @contextmanager
    def _transaction(self) -> Iterator[Conn]:
        psycopg = self._psycopg
        with self.pool.connection() as raw:
            try:
                with raw.transaction():
                    yield _PsycopgConn(raw, psycopg)
            except psycopg.Error as exc:
                diag = getattr(exc, "diag", None)
                raise map_error(getattr(exc, "sqlstate", None), str(exc).strip(),
                                getattr(diag, "constraint_name", None)) from exc

    def close(self) -> None:
        self.pool.close()


class _PsycopgConn(Conn):
    def __init__(self, raw, psycopg):
        self.raw = raw
        self.psycopg = psycopg

    def execute(self, sql: str, params: Params = None) -> Result:
        try:
            cur = self.raw.execute(sql, params)
        except self.psycopg.Error as exc:
            diag = getattr(exc, "diag", None)
            raise map_error(getattr(exc, "sqlstate", None), str(exc).strip(),
                            getattr(diag, "constraint_name", None)) from exc
        rows = cur.fetchall() if cur.description else []
        return Result(rows, cur.rowcount)
