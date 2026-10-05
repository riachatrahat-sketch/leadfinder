"""Test-only Postgres driver on top of libpq (ctypes).

Production uses psycopg (see leadfinder/db/database.py). This sandbox cannot
install psycopg, so tests talk to a real local Postgres through libpq with the
same placeholder style and the same Python result types.
"""
from __future__ import annotations

import ctypes
import ctypes.util
import json
import re
from contextlib import contextmanager
from datetime import date, datetime
from typing import Any, Iterator

from leadfinder.db.database import Conn, Database, Params, Result, map_error

_lib = ctypes.CDLL(ctypes.util.find_library("pq") or "libpq.so.5")
_lib.PQconnectdb.restype = ctypes.c_void_p
_lib.PQconnectdb.argtypes = [ctypes.c_char_p]
_lib.PQstatus.argtypes = [ctypes.c_void_p]
_lib.PQerrorMessage.restype = ctypes.c_char_p
_lib.PQerrorMessage.argtypes = [ctypes.c_void_p]
_lib.PQfinish.argtypes = [ctypes.c_void_p]
_lib.PQexecParams.restype = ctypes.c_void_p
_lib.PQexecParams.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int, ctypes.c_void_p,
                              ctypes.POINTER(ctypes.c_char_p), ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int]
_lib.PQexec.restype = ctypes.c_void_p
_lib.PQexec.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
for fn, res, args in [
    ("PQresultStatus", ctypes.c_int, [ctypes.c_void_p]),
    ("PQntuples", ctypes.c_int, [ctypes.c_void_p]),
    ("PQnfields", ctypes.c_int, [ctypes.c_void_p]),
    ("PQfname", ctypes.c_char_p, [ctypes.c_void_p, ctypes.c_int]),
    ("PQftype", ctypes.c_uint, [ctypes.c_void_p, ctypes.c_int]),
    ("PQgetvalue", ctypes.c_char_p, [ctypes.c_void_p, ctypes.c_int, ctypes.c_int]),
    ("PQgetisnull", ctypes.c_int, [ctypes.c_void_p, ctypes.c_int, ctypes.c_int]),
    ("PQcmdTuples", ctypes.c_char_p, [ctypes.c_void_p]),
    ("PQresultErrorMessage", ctypes.c_char_p, [ctypes.c_void_p]),
    ("PQresultErrorField", ctypes.c_char_p, [ctypes.c_void_p, ctypes.c_int]),
    ("PQclear", None, [ctypes.c_void_p]),
]:
    getattr(_lib, fn).restype = res
    getattr(_lib, fn).argtypes = args

PGRES_COMMAND_OK, PGRES_TUPLES_OK = 1, 2
PG_DIAG_SQLSTATE, PG_DIAG_CONSTRAINT_NAME = ord("C"), ord("n")
_PLACEHOLDER = re.compile(r"%\((\w+)\)s|%s|%%")


def _convert(sql: str, params: Params) -> tuple[str, list[Any]]:
    values: list[Any] = []
    names: dict[str, int] = {}
    pos = iter(params) if isinstance(params, (list, tuple)) else None

    def repl(m: re.Match) -> str:
        token = m.group(0)
        if token == "%%":
            return "%"
        if token == "%s":
            values.append(next(pos))  # type: ignore[arg-type]
            return f"${len(values)}"
        name = m.group(1)
        if name not in names:
            values.append(params[name])  # type: ignore[index]
            names[name] = len(values)
        return f"${names[name]}"

    return _PLACEHOLDER.sub(repl, sql), values


def _to_text(v: Any) -> bytes | None:
    if v is None:
        return None
    if isinstance(v, bool):
        return b"true" if v else b"false"
    if isinstance(v, (datetime, date)):
        return v.isoformat().encode()
    if isinstance(v, (list, tuple)):
        items = []
        for x in v:
            s = "NULL" if x is None else '"' + str(x).replace("\\", "\\\\").replace('"', '\\"') + '"'
            items.append(s)
        return ("{" + ",".join(items) + "}").encode()
    if isinstance(v, dict):
        return json.dumps(v).encode()
    return str(v).encode()


def _parse_array(text: str) -> list[str | None]:
    inner = text[1:-1]
    if not inner:
        return []
    out, cur, quoted, i = [], "", False, 0
    was_quoted = False
    while i < len(inner):
        ch = inner[i]
        if quoted:
            if ch == "\\":
                i += 1
                cur += inner[i]
            elif ch == '"':
                quoted = False
            else:
                cur += ch
        elif ch == '"':
            quoted = was_quoted = True
        elif ch == ",":
            out.append(None if (cur == "NULL" and not was_quoted) else cur)
            cur, was_quoted = "", False
        else:
            cur += ch
        i += 1
    out.append(None if (cur == "NULL" and not was_quoted) else cur)
    return out


def _from_text(oid: int, raw: bytes) -> Any:
    s = raw.decode()
    if oid in (20, 21, 23):
        return int(s)
    if oid == 16:
        return s == "t"
    if oid in (700, 701, 1700):
        return float(s)
    if oid in (114, 3802):
        return json.loads(s)
    if oid in (1184, 1114):
        return datetime.fromisoformat(s)
    if oid == 1082:
        return date.fromisoformat(s)
    if oid in (1009, 2951, 1015):
        return _parse_array(s)
    return s


class _LibpqConn(Conn):
    def __init__(self, pg):
        self.pg = pg

    def _raw(self, sql: str) -> None:
        res = _lib.PQexec(self.pg, sql.encode())
        try:
            self._check(res)
        finally:
            _lib.PQclear(res)

    @staticmethod
    def _check(res) -> None:
        status = _lib.PQresultStatus(res)
        if status not in (PGRES_COMMAND_OK, PGRES_TUPLES_OK):
            sqlstate = (_lib.PQresultErrorField(res, PG_DIAG_SQLSTATE) or b"").decode() or None
            constraint = (_lib.PQresultErrorField(res, PG_DIAG_CONSTRAINT_NAME) or b"").decode() or None
            msg = (_lib.PQresultErrorMessage(res) or b"").decode().strip()
            raise map_error(sqlstate, msg, constraint)

    def execute(self, sql: str, params: Params = None) -> Result:
        text, values = _convert(sql, params) if params is not None else (sql.replace("%%", "%"), [])
        arr = (ctypes.c_char_p * max(len(values), 1))(*[_to_text(v) for v in values])
        res = _lib.PQexecParams(self.pg, text.encode(), len(values), None, arr, None, None, 0)
        try:
            self._check(res)
            rows = []
            nf = _lib.PQnfields(res)
            names = [_lib.PQfname(res, i).decode() for i in range(nf)]
            types = [_lib.PQftype(res, i) for i in range(nf)]
            for r in range(_lib.PQntuples(res)):
                row = {}
                for c in range(nf):
                    row[names[c]] = None if _lib.PQgetisnull(res, r, c) else _from_text(types[c], _lib.PQgetvalue(res, r, c))
                rows.append(row)
            count = (_lib.PQcmdTuples(res) or b"").decode()
            return Result(rows, int(count) if count.isdigit() else len(rows))
        finally:
            _lib.PQclear(res)


class LibpqDatabase(Database):
    def __init__(self, dsn: str):
        self.dsn = dsn

    @contextmanager
    def _transaction(self) -> Iterator[Conn]:
        pg = _lib.PQconnectdb(self.dsn.encode())
        if _lib.PQstatus(pg) != 0:
            msg = _lib.PQerrorMessage(pg).decode()
            _lib.PQfinish(pg)
            raise RuntimeError(msg)
        conn = _LibpqConn(pg)
        try:
            conn._raw("begin")
            yield conn
            conn._raw("commit")
        except BaseException:
            try:
                conn._raw("rollback")
            except Exception:
                pass
            raise
        finally:
            _lib.PQfinish(pg)

    def run_script(self, sql: str) -> None:
        pg = _lib.PQconnectdb(self.dsn.encode())
        try:
            _LibpqConn(pg)._raw(sql)
        finally:
            _lib.PQfinish(pg)
