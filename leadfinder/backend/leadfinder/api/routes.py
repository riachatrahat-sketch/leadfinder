"""API handlers. Browser-facing reads/writes run as the signed-in user (RLS
applies). Service-level work (jobs, invites, webhooks) only happens after the
framework has checked the caller's workspace role."""
from __future__ import annotations

import csv
import io
import json
import re
import secrets
import unicodedata

from starlette.responses import Response

from leadfinder.api.framework import ApiError, Ctx, require_uuid
from leadfinder.api.schemas import (
    EmailCheckIn,
    InviteIn,
    LeadFilterIn,
    LeadPatchIn,
    MemberPatchIn,
    ScoringIn,
    SearchIn,
    SuppressionIn,
    WebhookIn,
    WorkspaceIn,
    WorkspacePatchIn,
)
from leadfinder.db.repo import compliance as compliance_repo
from leadfinder.db.repo import jobs as job_repo
from leadfinder.db.repo import leads as lead_repo
from leadfinder.db.repo import scoring as scoring_repo
from leadfinder.db.repo import workspaces as ws_repo
from leadfinder.engagement.service import hash_token, new_token
from leadfinder.scoring.engine import RuleError, validate_rule

PAGE_SIZES = (10, 25, 50, 100)
MAX_ACTIVE_SEARCHES = 2


def _page(ctx: Ctx) -> tuple[int, int]:
    try:
        page = max(1, int(ctx.query.get("page", 1)))
        size = int(ctx.query.get("page_size", 25))
    except ValueError:
        raise ApiError(422, "page and page_size must be numbers", "invalid_input") from None
    return page, size if size in PAGE_SIZES else 25


def _filters(params) -> lead_repo.LeadQuery:
    raw = {k: params.get(k) for k in LeadFilterIn.model_fields if params.get(k) not in (None, "")}
    f = LeadFilterIn.model_validate(raw)
    if f.job_id:
        require_uuid(f.job_id, "job")
    return lead_repo.LeadQuery(**f.model_dump())


def _slug(name: str) -> str:
    base = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower()
    base = re.sub(r"[^a-z0-9]+", "-", base).strip("-")[:40] or "workspace"
    return f"{base}-{secrets.token_hex(2)}"


# ---------------------------------------------------------------- public
def config(ctx: Ctx):
    s = ctx.app.settings
    return {"supabase_url": s.supabase_url, "supabase_publishable_key": s.supabase_publishable_key,
            "public_base_url": s.public_base_url}


def health(ctx: Ctx):
    problems = list(ctx.app.settings.problems())
    try:
        problems += ctx.app.db.check_setup()
        db_ok = True
    except Exception:
        db_ok = False
        problems.append("Cannot connect to the database (check DATABASE_URL)")
    return Response(content=json.dumps({"ok": not problems, "database": db_ok, "problems": problems,
                                                      "warnings": ctx.app.settings.warnings()}),
                    status_code=200 if not problems else 503, media_type="application/json")


# ---------------------------------------------------------------- me / workspaces
def me(ctx: Ctx):
    user, db, s = ctx.user, ctx.app.db, ctx.app.settings
    with db.service() as conn:
        ws_repo.ensure_profile(conn, user.id, user.email)
        if s.bootstrap_admin_email and user.email == s.bootstrap_admin_email:
            ws_repo.set_platform_admin(conn, user.id)
            if ws_repo.workspace_count(conn) == 0:
                ws = ws_repo.create_workspace(conn, "Internal", _slug("internal"), user.id, s.default_country or None)
                compliance_repo.audit(conn, ws, user.id, "workspace.bootstrap", "workspace", ws)
    with db.as_user(user) as conn:
        profile = ws_repo.profile(conn, user.id)
        memberships = ws_repo.memberships(conn, user.id)
    return {"user": profile, "workspaces": memberships}


def create_workspace(ctx: Ctx):
    body: WorkspaceIn = ctx.body
    with ctx.app.db.as_user(ctx.user) as conn:
        if not conn.scalar("select public.is_platform_admin()"):
            raise ApiError(403, "Only the platform admin can create workspaces", "forbidden")
    with ctx.app.db.service() as conn:
        ws = ws_repo.create_workspace(conn, body.name, _slug(body.name), ctx.user.id,
                                      (body.default_country or ctx.app.settings.default_country or "").upper() or None)
        compliance_repo.audit(conn, ws, ctx.user.id, "workspace.create", "workspace", ws, {"name": body.name})
    return {"id": ws}


def get_workspace(ctx: Ctx):
    with ctx.app.db.as_user(ctx.user) as conn:
        ws = ws_repo.get_workspace(conn, ctx.ws)
    ws["role"] = ctx.role
    ws["sources"] = [{"key": i.key, "label": i.label, "configured": i.configured, "niche_hint": i.niche_hint,
                      "location_hint": i.location_hint} for i in ctx.app.registry.infos()]
    return ws


def patch_workspace(ctx: Ctx):
    body: WorkspacePatchIn = ctx.body
    changes = body.model_dump(exclude_none=True)
    if "default_country" in changes:
        changes["default_country"] = changes["default_country"].upper()
    if not changes:
        return {"ok": True}
    sets = ", ".join(f"{k} = %s" for k in changes)
    with ctx.app.db.as_user(ctx.user) as conn:
        conn.execute(f"update public.workspaces set {sets} where id = %s", (*changes.values(), ctx.ws))
    with ctx.app.db.service() as conn:
        compliance_repo.audit(conn, ctx.ws, ctx.user.id, "workspace.update", "workspace", ctx.ws, changes)
    return {"ok": True}


# ---------------------------------------------------------------- leads
def list_leads(ctx: Ctx):
    page, size = _page(ctx)
    f = _filters(ctx.query)
    with ctx.app.db.as_user(ctx.user) as conn:
        rows, total = lead_repo.search_leads(conn, ctx.ws, f, sort=ctx.query.get("sort", "score"), page=page,
                                             page_size=size)
    return {"items": rows, "total": total, "page": page, "page_size": size}


def lead_detail(ctx: Ctx):
    lead_id = require_uuid(ctx.path["lead_id"], "lead")
    with ctx.app.db.as_user(ctx.user) as conn:
        lead = lead_repo.lead_detail(conn, ctx.ws, lead_id)
    if not lead:
        raise ApiError(404, "Lead not found", "not_found")
    return lead


def patch_lead(ctx: Ctx):
    lead_id = require_uuid(ctx.path["lead_id"], "lead")
    changes = ctx.body.model_dump(exclude_none=True)
    if not changes:
        return {"ok": True}
    sets = ", ".join(f"{k} = %s" for k in changes)
    with ctx.app.db.as_user(ctx.user) as conn:
        r = conn.execute(f"update public.leads set {sets} where workspace_id = %s and id = %s",
                         (*changes.values(), ctx.ws, lead_id))
        if r.rowcount == 0:
            raise ApiError(404, "Lead not found", "not_found")
    with ctx.app.db.service() as conn:
        ctx.app.scoring.refresh_lead(conn, ctx.ws, lead_id)
        compliance_repo.audit(conn, ctx.ws, ctx.user.id, "lead.update", "lead", lead_id, changes)
    return {"ok": True}


def delete_lead(ctx: Ctx):
    lead_id = require_uuid(ctx.path["lead_id"], "lead")
    with ctx.app.db.as_user(ctx.user) as conn:
        if conn.execute("delete from public.leads where workspace_id = %s and id = %s", (ctx.ws, lead_id)).rowcount == 0:
            raise ApiError(404, "Lead not found", "not_found")
    with ctx.app.db.service() as conn:
        compliance_repo.audit(conn, ctx.ws, ctx.user.id, "lead.delete", "lead", lead_id)
    return {"ok": True}


EXPORT_COLUMNS = [("Business", "business_name"), ("Niche", "niche"), ("City", "city"), ("State", "state"),
                  ("Country", "country"), ("Address", "address"), ("Website", "website"), ("Domain", "domain"),
                  ("Phone", "phone"), ("Email", "primary_email"), ("Email Status", "primary_email_status"),
                  ("Source", "source"), ("Score", "score"), ("Temperature", "temperature"),
                  ("Rating", "rating"), ("Reviews", "reviews_count"), ("Created At", "created_at")]


def _csv_safe(v) -> str:
    s = "" if v is None else str(v)
    return "'" + s if s[:1] in ("=", "+", "-", "@", "\t", "\r") else s   # spreadsheet formula injection


def export_leads(ctx: Ctx):
    f = _filters(ctx.query)
    include_blocked = ctx.query.get("include_do_not_contact") == "1"
    f.include_do_not_contact = include_blocked
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow([c[0] for c in EXPORT_COLUMNS])
    with ctx.app.db.as_user(ctx.user) as conn:
        page = 1
        while True:
            rows, total = lead_repo.search_leads(conn, ctx.ws, f, sort=ctx.query.get("sort", "score"), page=page,
                                                 page_size=500)
            for r in rows:
                if not include_blocked and r["primary_email_status"] in ("suppressed", "invalid"):
                    r["primary_email"] = None
                w.writerow([_csv_safe(r.get(col)) for _, col in EXPORT_COLUMNS])
            if page * 500 >= total or not rows or page >= 40:
                break
            page += 1
    return Response("﻿" + buf.getvalue(), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": 'attachment; filename="leads.csv"'})


def facets(ctx: Ctx):
    with ctx.app.db.as_user(ctx.user) as conn:
        return lead_repo.facets(conn, ctx.ws)


# ---------------------------------------------------------------- searches / jobs
def start_search(ctx: Ctx):
    body: SearchIn = ctx.body
    registry = ctx.app.registry
    if body.source not in registry.keys():
        raise ApiError(422, f"Unknown source '{body.source}'", "invalid_input")
    if not registry.get(body.source).is_configured():
        raise ApiError(422, "This source is not set up yet (API key missing on the server)", "not_configured")
    with ctx.app.db.service() as conn:
        if job_repo.active_job_count(conn, ctx.ws, "search") >= MAX_ACTIVE_SEARCHES:
            raise ApiError(429, "Two searches are already running — wait for one to finish", "busy")
        job, created = job_repo.create_job(
            conn, ctx.ws, "search", requested_by=ctx.user.id, source=body.source, niche=body.niche,
            location=body.location, requested_limit=body.limit, idempotency_key=body.idempotency_key,
            options={"find_emails": body.find_emails, "require_relevance": body.require_relevance})
        if created:
            compliance_repo.audit(conn, ctx.ws, ctx.user.id, "search.start", "job", job["id"],
                                  {"niche": body.niche, "location": body.location, "limit": body.limit})
    return Response(json.dumps({"id": job["id"], "created": created}), status_code=202,
                    media_type="application/json")


def list_jobs(ctx: Ctx):
    with ctx.app.db.as_user(ctx.user) as conn:
        return job_repo.list_jobs(conn, ctx.ws, limit=30)


def get_job(ctx: Ctx):
    jid = require_uuid(ctx.path["job_id"], "job")
    with ctx.app.db.as_user(ctx.user) as conn:
        job = job_repo.get_job(conn, ctx.ws, jid)
    if not job:
        raise ApiError(404, "Job not found", "not_found")
    return job


def start_email_check(ctx: Ctx):
    body: EmailCheckIn = ctx.body
    ids = [require_uuid(i, "lead") for i in body.lead_ids]
    with ctx.app.db.as_user(ctx.user) as conn:
        if not ids and body.filters is not None:
            ids = lead_repo.lead_ids(conn, ctx.ws, lead_repo.LeadQuery(**body.filters.model_dump()), limit=2000)
        elif ids:
            ids = [r["id"] for r in conn.all("select id from public.leads where workspace_id = %s and id = any(%s::uuid[])",
                                             (ctx.ws, ids))]
    if not ids:
        raise ApiError(422, "No leads selected", "invalid_input")
    with ctx.app.db.service() as conn:
        job, _ = job_repo.create_job(conn, ctx.ws, "email_recheck", requested_by=ctx.user.id,
                                     options={"lead_ids": ids, "force": body.force})
    return {"id": job["id"], "leads": len(ids)}


def ingestion_logs(ctx: Ctx):
    job_id = ctx.query.get("job_id")
    status = ctx.query.get("status")
    if status and status not in ("accepted", "duplicate", "rejected", "ignored", "error"):
        raise ApiError(422, "Unknown status", "invalid_input")
    with ctx.app.db.as_user(ctx.user) as conn:
        return compliance_repo.list_ingestion_logs(conn, ctx.ws, require_uuid(job_id, "job") if job_id else None,
                                                   status, limit=200)


# ---------------------------------------------------------------- scoring
def get_scoring(ctx: Ctx):
    with ctx.app.db.as_user(ctx.user) as conn:
        return {"rules": scoring_repo.rules(conn, ctx.ws), "settings": scoring_repo.settings(conn, ctx.ws)}


def put_scoring(ctx: Ctx):
    body: ScoringIn = ctx.body
    if body.hot_min_score <= body.warm_min_score:
        raise ApiError(422, "Hot must start above Warm", "invalid_input")
    for r in body.rules:
        try:
            validate_rule(r.metric, r.operator, r.value, r.points)
        except RuleError as exc:
            raise ApiError(422, f"Rule '{r.name}': {exc}", "invalid_input") from None
    with ctx.app.db.as_user(ctx.user) as conn:
        conn.execute("delete from public.scoring_rules where workspace_id = %s", (ctx.ws,))
        for i, r in enumerate(body.rules):
            conn.execute("insert into public.scoring_rules (workspace_id, name, metric, operator, value, points, "
                         "is_active, sort_order, created_by) values (%s, %s, %s, %s, %s::jsonb, %s, %s, %s, %s)",
                         (ctx.ws, r.name, r.metric, r.operator,
                          None if r.operator in ("exists", "not_exists") else json.dumps(r.value),
                          r.points, r.is_active, (i + 1) * 10, ctx.user.id))
        conn.execute("update public.scoring_settings set hot_min_score = %s, warm_min_score = %s, "
                     "rules_version = rules_version + 1 where workspace_id = %s",
                     (body.hot_min_score, body.warm_min_score, ctx.ws))
    with ctx.app.db.service() as conn:
        if not job_repo.has_pending_rescore(conn, ctx.ws):
            job_repo.create_job(conn, ctx.ws, "rescore", requested_by=ctx.user.id)
        compliance_repo.audit(conn, ctx.ws, ctx.user.id, "scoring.update", "scoring_rules", None,
                              {"rules": len(body.rules), "hot": body.hot_min_score, "warm": body.warm_min_score})
    return {"ok": True, "rescoring": True}


# ---------------------------------------------------------------- suppression
def list_suppression(ctx: Ctx):
    page, size = _page(ctx)
    with ctx.app.db.as_user(ctx.user) as conn:
        rows, total = compliance_repo.list_suppression(conn, ctx.ws, ctx.query.get("q"), page, size)
    return {"items": rows, "total": total, "page": page, "page_size": size}


def add_suppression(ctx: Ctx):
    body: SuppressionIn = ctx.body
    kind = body.type or ("email" if "@" in body.value else "domain")
    with ctx.app.db.as_user(ctx.user) as conn:
        added = conn.execute(
            "insert into public.suppression_list (workspace_id, type, value, reason, origin, note, created_by) "
            "values (%s, %s::public.suppression_type, %s, %s::public.suppression_reason, 'manual', %s, %s) "
            "on conflict (workspace_id, type, value) do nothing",
            (ctx.ws, kind, body.value, body.reason, body.note, ctx.user.id)).rowcount
    with ctx.app.db.service() as conn:
        touched = compliance_repo.apply_suppression_to_leads(conn, ctx.ws, kind, body.value)
        for lead_id in touched:
            ctx.app.scoring.refresh_lead(conn, ctx.ws, lead_id)
        compliance_repo.audit(conn, ctx.ws, ctx.user.id, "suppression.add", kind, body.value, {"reason": body.reason})
    return {"added": bool(added), "leads_updated": len(touched)}


def delete_suppression(ctx: Ctx):
    sid = require_uuid(ctx.path["item_id"], "entry")
    with ctx.app.db.as_user(ctx.user) as conn:
        row = conn.one("delete from public.suppression_list where workspace_id = %s and id = %s returning type, value",
                       (ctx.ws, sid))
    if not row:
        raise ApiError(404, "Entry not found (global entries can only be removed by the platform admin)", "not_found")
    with ctx.app.db.service() as conn:
        compliance_repo.audit(conn, ctx.ws, ctx.user.id, "suppression.remove", row["type"], row["value"])
    return {"ok": True}


# ---------------------------------------------------------------- webhooks
def list_webhooks(ctx: Ctx):
    with ctx.app.db.as_user(ctx.user) as conn:
        rows = conn.all("select id, platform, name, token_hint, is_active, last_received_at, created_at "
                        "from public.webhook_endpoints where workspace_id = %s order by created_at", (ctx.ws,))
    return {"items": rows, "base_url": f"{ctx.app.settings.public_base_url}/hooks"}


def create_webhook(ctx: Ctx):
    body: WebhookIn = ctx.body
    token = new_token()
    with ctx.app.db.as_user(ctx.user) as conn:
        if conn.scalar("select 1 from public.webhook_endpoints where workspace_id = %s and platform = %s and name = %s",
                       (ctx.ws, body.platform, body.name)):
            raise ApiError(409, "A webhook with this name already exists for that platform — use another name", "conflict")
        wid = conn.scalar("insert into public.webhook_endpoints (workspace_id, platform, name, token_hash, token_hint, "
                          "created_by) values (%s, %s, %s, %s, %s, %s) returning id",
                          (ctx.ws, body.platform, body.name, hash_token(token), token[-4:], ctx.user.id))
    with ctx.app.db.service() as conn:
        compliance_repo.audit(conn, ctx.ws, ctx.user.id, "webhook.create", "webhook", wid, {"platform": body.platform})
    base = ctx.app.settings.public_base_url or str(ctx.request.base_url).rstrip("/")
    return {"id": wid, "url": f"{base}/hooks/{body.platform}/{token}",
            "note": "Copy this URL now. For security it is shown only once."}


def delete_webhook(ctx: Ctx):
    wid = require_uuid(ctx.path["item_id"], "webhook")
    with ctx.app.db.as_user(ctx.user) as conn:
        if conn.execute("delete from public.webhook_endpoints where workspace_id = %s and id = %s",
                        (ctx.ws, wid)).rowcount == 0:
            raise ApiError(404, "Webhook not found", "not_found")
    with ctx.app.db.service() as conn:
        compliance_repo.audit(conn, ctx.ws, ctx.user.id, "webhook.delete", "webhook", wid)
    return {"ok": True}


def receive_webhook(ctx: Ctx):
    platform, token = ctx.path["platform"], ctx.path["token"]
    if platform not in ("instantly", "smartlead", "generic") or len(token) < 20:
        raise ApiError(404, "Unknown webhook", "not_found")
    if not ctx.app.webhook_limiter.allow(f"hook:{hash_token(token)[:16]}"):
        raise ApiError(429, "Too many events", "rate_limited")
    endpoint_row = ctx.app.engagement.endpoint_for_token(platform, token)
    if not endpoint_row:
        raise ApiError(404, "Unknown webhook", "not_found")
    summary = ctx.app.engagement.ingest(endpoint_row, ctx.body)
    return {"accepted": summary.accepted, "duplicates": summary.duplicates, "ignored": summary.ignored,
            "unmatched": summary.unmatched}


# ---------------------------------------------------------------- members
def list_members(ctx: Ctx):
    with ctx.app.db.as_user(ctx.user) as conn:
        return ws_repo.members(conn, ctx.ws)


def invite_member(ctx: Ctx):
    body: InviteIn = ctx.body
    admin = ctx.app.supabase_admin
    with ctx.app.db.service() as conn:
        existing = ws_repo.profile_by_email(conn, body.email)
    if not existing:
        if not admin.enabled:
            raise ApiError(422, "Inviting is disabled: SUPABASE_SECRET_KEY is not set on the server", "not_configured")
        base = ctx.app.settings.public_base_url or str(ctx.request.base_url).rstrip("/")
        admin.invite(body.email, redirect_to=f"{base}/")
        with ctx.app.db.service() as conn:
            existing = ws_repo.profile_by_email(conn, body.email)
        if not existing:
            raise ApiError(502, "The invite was sent but the user record is not ready yet — try again in a minute",
                           "retry")
    with ctx.app.db.as_user(ctx.user) as conn:
        added = conn.execute("insert into public.workspace_members (workspace_id, user_id, role, invited_by) "
                             "values (%s, %s, %s::public.member_role, %s) on conflict (workspace_id, user_id) do nothing",
                             (ctx.ws, existing["id"], body.role, ctx.user.id)).rowcount
    with ctx.app.db.service() as conn:
        compliance_repo.audit(conn, ctx.ws, ctx.user.id, "member.invite", "user", existing["id"],
                              {"email": body.email, "role": body.role})
    return {"ok": True, "already_member": not added}


def patch_member(ctx: Ctx):
    mid = require_uuid(ctx.path["item_id"], "member")
    body: MemberPatchIn = ctx.body
    with ctx.app.db.as_user(ctx.user) as conn:
        if conn.execute("update public.workspace_members set role = %s::public.member_role where workspace_id = %s "
                        "and id = %s", (body.role, ctx.ws, mid)).rowcount == 0:
            raise ApiError(404, "Member not found", "not_found")
    with ctx.app.db.service() as conn:
        compliance_repo.audit(conn, ctx.ws, ctx.user.id, "member.role", "member", mid, {"role": body.role})
    return {"ok": True}


def remove_member(ctx: Ctx):
    mid = require_uuid(ctx.path["item_id"], "member")
    with ctx.app.db.as_user(ctx.user) as conn:
        if conn.execute("delete from public.workspace_members where workspace_id = %s and id = %s",
                        (ctx.ws, mid)).rowcount == 0:
            raise ApiError(404, "Member not found", "not_found")
    with ctx.app.db.service() as conn:
        compliance_repo.audit(conn, ctx.ws, ctx.user.id, "member.remove", "member", mid)
    return {"ok": True}
