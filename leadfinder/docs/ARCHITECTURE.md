# Lead Finder — Architecture

## Stack

| Layer | Choice |
|---|---|
| Frontend | TypeScript (strict, no framework), compiled with `tsc` to ES modules, served by the backend |
| Backend | Python 3.13, Starlette (API) + an in-process job worker (threads) |
| Database | Supabase PostgreSQL (migrations in `supabase/migrations`) |
| Auth | Supabase Auth; roles per workspace (`admin`, `client`) in `workspace_members` |
| Data source | Google Maps via Outscraper (default) or Apify; NPI Registry |
| Email finder | Own website crawler → Hunter.io fallback (provider chain) |
| Email verification | Free DNS/syntax pre-check → ZeroBounce |
| Deployment | One Docker service on Railway (dashboard + API + worker) + Supabase cloud |

The browser only receives the Supabase **publishable** key and the user's own session.
The secret key, database URL and provider keys live only in the server environment.

## Folders

```
supabase/
  migrations/…_schema.sql      tables, constraints, indexes, triggers
  migrations/…_security.sql    role helpers, grants, RLS policies
  setup.sql                    both, concatenated (pasted into the SQL editor)
backend/leadfinder/
  core/        config (env only), JSON logging with masking, HTTP retry + rate limiting
  domain.py    LeadCandidate, NormalizedLead, FoundEmail, VerificationResult, enums
  sources/     SourceAdapter interface, registry, google_maps/ (outscraper, apify), npi/
  pipeline/    normalize · relevance · dedupe · email_find/ · email_verify/ · store · pipeline
  scoring/     rule engine (pure) + service (loads workspace rules, writes score)
  engagement/  webhook platform adapters (instantly, smartlead, generic) + service
  jobs/        worker (SKIP LOCKED queue), handlers (search, email_recheck, rescore), report
  db/          Database (user/RLS vs service transactions), repo/ (all SQL)
  api/         Starlette app, auth (JWKS / remote), framework (validation, errors, rate limit), routes
  main.py      entry point (shows a setup page when settings are missing)
  cli.py
backend/tests/ real-Postgres tests (RLS, pipeline, 100-lead simulation, API, providers)
web/src/       dashboard source;  web/dist/  built files served at / and /assets
```

Dependencies point one way: `api/jobs → pipeline, scoring, engagement → sources, db → domain`.
Adapters and providers never touch the database.

## Data flow

```
Admin → Dashboard → POST /api/w/{ws}/searches (JWT + admin check + validation + idempotency key)
     → jobs row (queued) → worker claims it (FOR UPDATE SKIP LOCKED)
     → Google Maps adapter (pages lazily: limit/skip; stops when the target is reached)
     → per place, in parallel:
         Normalize (E.164 phone, canonical URL + domain, ISO country, US state code)
         Reject: closed / not relevant to the niche (logged)
         Dedupe (source_id, then domain)  ─ duplicate → merge gaps, audit, skip email find
         Email Find (website crawl → Hunter only if nothing found; suppression applied)
         Email Verify (30-day cache → DNS pre-check → ZeroBounce)
         Store (one transaction; unique (workspace_id, domain) index as the final guard)
         Scoring (workspace rules → score, breakdown, Cold/Warm/Hot)
     → report computed from the database → jobs.report → Dashboard
Webhook → /hooks/{platform}/{token} → adapter → suppression / engagement_events → rescore
```

## Security model

* Every tenant table has `workspace_id`; RLS is enabled on all tables.
* Dashboard requests run as Postgres role `authenticated` with the caller's verified claims
  (`SET LOCAL role`, `request.jwt.claims`), so RLS decides what they see and change.
* `client`: read-only. `admin`: manages own workspace. `anon`: nothing.
* Jobs, invites, webhook ingestion run with the owner connection *after* the API checked the role;
  every such query filters by `workspace_id`.
* Composite foreign keys `(workspace_id, parent_id)` make cross-tenant references impossible.
* `lead_identities` (dedupe index) and `webhook_endpoints.token_hash` are never readable by browsers.
* Raw provider payloads are not stored; `lead_sources.reference` and `ingestion_logs.reference`
  keep only identifiers (place id, maps URL, provider). Ingestion logs expire per workspace.

## Extension points

| Add | Where |
|---|---|
| Lead source (Yelp, …) | `sources/<name>/adapter.py` implementing `SourceAdapter`; register in `sources/__init__.py`; add to `ENABLED_SOURCES` |
| Google Maps provider | implement `GoogleMapsProvider` |
| Email finder | implement `EmailFinderProvider`; add name in `container.build_finder_providers` |
| Email verifier | implement `EmailVerifierProvider`; add name in `container.build_verifier` |
| Email platform webhook | subclass `PlatformAdapter`; add to `ADAPTERS`; allow the name in the `webhook_endpoints.platform` check |
| Dedupe rule | subclass `DedupeStrategy`; add to `STRATEGIES`; enable via `DEDUPE_STRATEGIES` |
| Scoring metric | add to `scoring/engine.py` `METRICS` + the `scoring_rules.metric` check |
| Phase 2: AI enrichment | new pipeline step between Verify and Store with its own provider interface and table |
| Phase 2: A/B/C grades | extra thresholds next to `scoring_settings` |
| Phase 2: billing | usage is already recorded per workspace (`jobs`, `email_verifications.credits_used`) |
| Scale out | run more instances with `RUN_WORKER=false` for web and a separate worker service; the queue is already multi-worker safe |

## What is tested

71 automated tests against a real Postgres 16 with a Supabase stand-in (`tests/sql/supabase_shim.sql`):
RLS and tenant isolation, constraints, the full 100-lead search through the real adapters and providers
against a simulated internet (`tests/fakeweb.py`), retries/idempotency, scoring, webhooks,
and the HTTP API with ES256 Supabase-style tokens. The browser UI was exercised in headless Chromium.

Not exercised here (no network access from the build environment): live calls to Outscraper, Hunter,
ZeroBounce and Supabase, and the psycopg driver adapter (tests use a libpq driver with the same
interface). These are covered by the first real run.
