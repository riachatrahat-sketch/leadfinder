"""Small glue around Starlette: authentication, workspace role checks, body
parsing/validation, rate limiting and consistent JSON errors."""
from __future__ import annotations

import json
import logging
import re
import uuid
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Callable

from pydantic import BaseModel, ValidationError
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from leadfinder.api.auth import AuthError
from leadfinder.db.database import AuthUser, DatabaseError, PermissionDenied, RaisedException, UniqueViolation

log = logging.getLogger("leadfinder.api")
MAX_BODY = 1_000_000
_UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


class ApiError(Exception):
    def __init__(self, status: int, message: str, code: str = "error"):
        super().__init__(message)
        self.status = status
        self.message = message
        self.code = code


def _default(o: Any) -> Any:
    if isinstance(o, (datetime, date)):
        return o.isoformat()
    if isinstance(o, Decimal):
        return float(o)
    if isinstance(o, uuid.UUID):
        return str(o)
    if isinstance(o, BaseModel):
        return o.model_dump()
    raise TypeError(f"Cannot serialise {type(o).__name__}")


def json_response(data: Any, status: int = 200) -> Response:
    return Response(json.dumps(data, default=_default, ensure_ascii=False), status_code=status,
                    media_type="application/json")


def error_response(status: int, message: str, code: str = "error") -> JSONResponse:
    return JSONResponse({"error": {"code": code, "message": message}}, status_code=status)


def require_uuid(value: str, what: str = "id") -> str:
    if not _UUID.match(value or ""):
        raise ApiError(404, f"Unknown {what}", "not_found")
    return value


@dataclass
class Ctx:
    request: Request
    app: Any                          # AppState
    user: AuthUser | None = None
    ws: str | None = None
    role: str | None = None
    body: Any = None
    path: dict[str, str] = field(default_factory=dict)

    @property
    def query(self):
        return self.request.query_params


def endpoint(handler: Callable[[Ctx], Any], *, auth: bool = True, role: str | None = None,
             body: type[BaseModel] | None = None, raw_body: bool = False) -> Callable:
    """Wrap a synchronous handler: runs auth/role/body checks, then the handler in a thread."""

    async def wrapper(request: Request) -> Response:
        state = request.app.state.lf
        rid = request.headers.get("x-request-id") or uuid.uuid4().hex[:12]
        try:
            ctx = Ctx(request=request, app=state, path=dict(request.path_params))
            if auth:
                header = request.headers.get("authorization", "")
                token = header[7:] if header.lower().startswith("bearer ") else ""
                ctx.user = await run_in_threadpool(state.auth.verify, token)
                if not state.api_limiter.allow(f"user:{ctx.user.id}"):
                    raise ApiError(429, "Too many requests — please wait a moment", "rate_limited")
            if body is not None or raw_body:
                data = await request.body()
                if len(data) > MAX_BODY:
                    raise ApiError(413, "Request body too large", "too_large")
                try:
                    parsed = json.loads(data or b"{}")
                except ValueError:
                    raise ApiError(400, "Body must be JSON", "bad_json") from None
                ctx.body = body.model_validate(parsed) if body is not None else parsed
            if role is not None:
                ctx.ws = require_uuid(ctx.path.get("ws", ""), "workspace")
                ctx.role = await run_in_threadpool(state.role_of, ctx.user, ctx.ws)
                if ctx.role is None:
                    raise ApiError(404, "Workspace not found", "not_found")
                if role == "admin" and ctx.role != "admin":
                    raise ApiError(403, "Only workspace admins can do this", "forbidden")
            result = await run_in_threadpool(handler, ctx)
            if isinstance(result, Response):
                return result
            return json_response(result)
        except ApiError as exc:
            return error_response(exc.status, exc.message, exc.code)
        except AuthError as exc:
            return error_response(401, str(exc), "unauthorized")
        except ValidationError as exc:
            first = exc.errors()[0]
            where = ".".join(str(p) for p in first.get("loc", ()))
            msg = first.get("msg", "Invalid input").removeprefix("Value error, ")
            return error_response(422, f"{where}: {msg}" if where else msg, "invalid_input")
        except PermissionDenied:
            return error_response(403, "You do not have permission to do this", "forbidden")
        except UniqueViolation:
            return error_response(409, "That already exists", "conflict")
        except RaisedException as exc:
            return error_response(409, str(exc).split("\n")[0].removeprefix("ERROR:  "), "conflict")
        except DatabaseError:
            log.exception("Database error", extra={"request_id": rid})
            return error_response(500, "Database error — please try again", "db_error")
        except Exception:
            log.exception("Unhandled error on %s %s", request.method, request.url.path, extra={"request_id": rid})
            return error_response(500, "Something went wrong — please try again", "server_error")

    return wrapper
