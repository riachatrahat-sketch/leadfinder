-- =====================================================================
-- Lead Finder — schema (tables, constraints, indexes, triggers)
-- Target: Supabase Postgres 15+.  Security (RLS, grants) is in the next file.
--
-- Conventions
--   * uuid primary keys, created_at / updated_at on every table
--   * every tenant table has workspace_id NOT NULL
--   * children reference parents through (workspace_id, parent_id) so a row
--     can never point at another workspace's data (tenant-safe foreign keys)
--   * emails, domains and suppression values are stored lower-case
-- =====================================================================

create extension if not exists pg_trgm with schema extensions;

-- ---------------------------------------------------------------- enums
create type public.member_role        as enum ('admin', 'client');
create type public.job_kind           as enum ('search', 'email_recheck', 'rescore');
create type public.job_status         as enum ('queued', 'running', 'done', 'failed');
create type public.lead_temperature   as enum ('cold', 'warm', 'hot');
create type public.email_status       as enum ('unverified', 'verified', 'likely_valid', 'risky',
                                               'invalid', 'unknown', 'suppressed');
create type public.engagement_type    as enum ('reply', 'click', 'site_visit', 'bounce',
                                               'unsubscribe', 'complaint');
create type public.suppression_type   as enum ('email', 'domain');
create type public.suppression_reason as enum ('unsubscribe', 'bounce', 'complaint', 'manual', 'legal_request');
create type public.ingestion_status   as enum ('accepted', 'duplicate', 'rejected', 'ignored', 'error');

-- ---------------------------------------------------------------- helpers
create or replace function public.set_updated_at()
returns trigger language plpgsql set search_path = '' as $$
begin
  new.updated_at := now();
  return new;
end $$;

-- ---------------------------------------------------------------- profiles
create table public.profiles (
  id                uuid primary key references auth.users (id) on delete cascade,
  email             text not null unique check (email = lower(email)),
  full_name         text check (length(full_name) <= 200),
  is_platform_admin boolean not null default false,
  created_at        timestamptz not null default now(),
  updated_at        timestamptz not null default now()
);

-- ---------------------------------------------------------------- workspaces
create table public.workspaces (
  id                 uuid primary key default gen_random_uuid(),
  name               text not null check (length(name) between 1 and 120),
  slug               text not null unique check (slug ~ '^[a-z0-9-]{2,60}$'),
  status             text not null default 'active' check (status in ('active', 'suspended')),
  default_country    char(2) check (default_country = upper(default_country)),
  log_retention_days int not null default 90 check (log_retention_days between 7 and 730),
  created_by         uuid references public.profiles (id) on delete set null,
  created_at         timestamptz not null default now(),
  updated_at         timestamptz not null default now()
);

create table public.workspace_members (
  id           uuid primary key default gen_random_uuid(),
  workspace_id uuid not null references public.workspaces (id) on delete cascade,
  user_id      uuid not null references public.profiles (id) on delete cascade,
  role         public.member_role not null,
  invited_by   uuid references public.profiles (id) on delete set null,
  created_at   timestamptz not null default now(),
  updated_at   timestamptz not null default now(),
  unique (workspace_id, user_id)
);
create index workspace_members_user_idx on public.workspace_members (user_id);
create index workspace_members_role_idx on public.workspace_members (workspace_id, role);

-- ---------------------------------------------------------------- jobs (worker queue)
create table public.jobs (
  id                    uuid primary key default gen_random_uuid(),
  workspace_id          uuid not null references public.workspaces (id) on delete cascade,
  kind                  public.job_kind not null,
  source                text,
  niche                 text check (length(niche) <= 120),
  location              text check (length(location) <= 160),
  requested_limit       int check (requested_limit between 1 and 500),
  options               jsonb not null default '{}',
  idempotency_key       text check (length(idempotency_key) <= 100),
  status                public.job_status not null default 'queued',
  found_count           int not null default 0,
  new_count             int not null default 0,
  duplicate_count       int not null default 0,
  rejected_count        int not null default 0,
  emails_found_count    int not null default 0,
  emails_verified_count int not null default 0,
  error_count           int not null default 0,
  processed_count       int not null default 0,
  report                jsonb,
  error                 text,
  requested_by          uuid references public.profiles (id) on delete set null,
  attempts              int not null default 0,
  max_attempts          int not null default 3,
  run_after             timestamptz not null default now(),
  locked_by             text,
  locked_at             timestamptz,
  started_at            timestamptz,
  finished_at           timestamptz,
  created_at            timestamptz not null default now(),
  updated_at            timestamptz not null default now(),
  unique (workspace_id, id),
  unique (workspace_id, idempotency_key)
);
create index jobs_ws_created_idx on public.jobs (workspace_id, created_at desc);
create index jobs_queue_idx      on public.jobs (run_after) where status = 'queued';
create index jobs_running_idx    on public.jobs (locked_at) where status = 'running';

-- ---------------------------------------------------------------- leads
create table public.leads (
  id                   uuid primary key default gen_random_uuid(),
  workspace_id         uuid not null references public.workspaces (id) on delete cascade,
  business_name        text not null check (length(business_name) between 1 and 300),
  website              text check (length(website) <= 2048),
  domain               text check (domain = lower(domain)),
  phone                text check (length(phone) <= 40),
  address              text check (length(address) <= 500),
  city                 text,
  state                text,
  postal_code          text,
  country              char(2),
  niche                text,
  category             text,
  location_query       text,
  latitude             double precision check (latitude between -90 and 90),
  longitude            double precision check (longitude between -180 and 180),
  rating               numeric(2,1) check (rating between 0 and 5),
  reviews_count        int check (reviews_count >= 0),
  source               text not null,
  source_record_id     text not null,
  primary_email        text check (primary_email = lower(primary_email)),
  primary_email_status public.email_status,
  score                int not null default 0,
  temperature          public.lead_temperature not null default 'cold',
  score_breakdown      jsonb not null default '[]',
  scored_at            timestamptz,
  reply_count          int not null default 0 check (reply_count >= 0),
  click_count          int not null default 0 check (click_count >= 0),
  site_visit_count     int not null default 0 check (site_visit_count >= 0),
  last_engaged_at      timestamptz,
  do_not_contact       boolean not null default false,
  emails_checked_at    timestamptz,
  created_by_job_id    uuid,
  created_at           timestamptz not null default now(),
  updated_at           timestamptz not null default now(),
  unique (workspace_id, id),
  foreign key (workspace_id, created_by_job_id)
    references public.jobs (workspace_id, id) on delete set null (created_by_job_id)
);
-- Business rule: one lead per website domain per workspace (domain dedupe).
create unique index leads_domain_uq   on public.leads (workspace_id, domain) where domain is not null;
create index leads_score_idx          on public.leads (workspace_id, score desc, id);
create index leads_temperature_idx    on public.leads (workspace_id, temperature);
create index leads_niche_idx          on public.leads (workspace_id, niche);
create index leads_source_idx         on public.leads (workspace_id, source);
create index leads_email_status_idx   on public.leads (workspace_id, primary_email_status);
create index leads_created_idx        on public.leads (workspace_id, created_at desc, id);
create index leads_place_idx          on public.leads (workspace_id, state, city);
create index leads_job_idx            on public.leads (workspace_id, created_by_job_id);
create index leads_name_trgm_idx      on public.leads using gin (business_name extensions.gin_trgm_ops);

-- Provenance: which source records pointed to a lead. Reference metadata only, no raw payloads.
create table public.lead_sources (
  id               uuid primary key default gen_random_uuid(),
  workspace_id     uuid not null,
  lead_id          uuid not null,
  source           text not null,
  source_record_id text not null,
  job_id           uuid,
  niche            text,
  location_query   text,
  reference        jsonb not null default '{}',
  first_seen_at    timestamptz not null default now(),
  last_seen_at     timestamptz not null default now(),
  created_at       timestamptz not null default now(),
  updated_at       timestamptz not null default now(),
  foreign key (workspace_id, lead_id) references public.leads (workspace_id, id) on delete cascade,
  foreign key (workspace_id, job_id)  references public.jobs  (workspace_id, id) on delete set null (job_id),
  unique (workspace_id, source, source_record_id)
);
create index lead_sources_lead_idx on public.lead_sources (workspace_id, lead_id);
create index lead_sources_job_idx  on public.lead_sources (workspace_id, job_id);

-- Dedupe index: every identity key of every lead. Never exposed to browsers.
create table public.lead_identities (
  id           uuid primary key default gen_random_uuid(),
  workspace_id uuid not null,
  lead_id      uuid not null,
  kind         text not null check (kind in ('source_id', 'domain', 'phone', 'name_location', 'email')),
  value        text not null,
  created_at   timestamptz not null default now(),
  updated_at   timestamptz not null default now(),
  foreign key (workspace_id, lead_id) references public.leads (workspace_id, id) on delete cascade,
  unique (workspace_id, lead_id, kind, value)
);
create index lead_identities_lookup_idx on public.lead_identities (workspace_id, kind, value);

create table public.dedupe_events (
  id               uuid primary key default gen_random_uuid(),
  workspace_id     uuid not null,
  lead_id          uuid not null,
  job_id           uuid,
  strategy         text not null,
  matched_kind     text not null,
  matched_value    text not null,
  source           text not null,
  source_record_id text not null,
  created_at       timestamptz not null default now(),
  updated_at       timestamptz not null default now(),
  foreign key (workspace_id, lead_id) references public.leads (workspace_id, id) on delete cascade,
  foreign key (workspace_id, job_id)  references public.jobs  (workspace_id, id) on delete set null (job_id)
);
create index dedupe_events_lead_idx on public.dedupe_events (workspace_id, lead_id);
create index dedupe_events_job_idx  on public.dedupe_events (workspace_id, job_id);

-- ---------------------------------------------------------------- emails
create table public.lead_emails (
  id            uuid primary key default gen_random_uuid(),
  workspace_id  uuid not null,
  lead_id       uuid not null,
  email         text not null check (email = lower(email) and length(email) <= 254),
  email_domain  text not null,
  found_by      text not null,
  confidence    int check (confidence between 0 and 100),
  is_role       boolean not null default false,
  is_primary    boolean not null default false,
  status        public.email_status not null default 'unverified',
  status_reason text,
  verified_by   text,
  verified_at   timestamptz,
  created_at    timestamptz not null default now(),
  updated_at    timestamptz not null default now(),
  foreign key (workspace_id, lead_id) references public.leads (workspace_id, id) on delete cascade,
  unique (workspace_id, lead_id, email),
  unique (workspace_id, id)
);
create index lead_emails_email_idx  on public.lead_emails (workspace_id, email);
create index lead_emails_status_idx on public.lead_emails (workspace_id, status);
create index lead_emails_lead_idx   on public.lead_emails (workspace_id, lead_id);
create unique index lead_emails_one_primary on public.lead_emails (workspace_id, lead_id) where is_primary;

create table public.email_verifications (
  id            uuid primary key default gen_random_uuid(),
  workspace_id  uuid not null,
  lead_email_id uuid not null,
  provider      text not null,
  status        public.email_status not null,
  sub_status    text,
  reason        text,
  credits_used  numeric(8,2) not null default 0,
  response_ref  jsonb not null default '{}',
  checked_at    timestamptz not null default now(),
  created_at    timestamptz not null default now(),
  updated_at    timestamptz not null default now(),
  foreign key (workspace_id, lead_email_id) references public.lead_emails (workspace_id, id) on delete cascade
);
create index email_verifications_email_idx    on public.email_verifications (workspace_id, lead_email_id, checked_at desc);
create index email_verifications_provider_idx on public.email_verifications (workspace_id, provider, checked_at);

-- ---------------------------------------------------------------- engagement
create table public.webhook_endpoints (
  id               uuid primary key default gen_random_uuid(),
  workspace_id     uuid not null references public.workspaces (id) on delete cascade,
  platform         text not null check (platform in ('instantly', 'smartlead', 'generic')),
  name             text not null check (length(name) between 1 and 80),
  token_hash       text not null unique,          -- sha256 of the secret URL token
  token_hint       text not null,                 -- last 4 chars, for display
  is_active        boolean not null default true,
  last_received_at timestamptz,
  created_by       uuid references public.profiles (id) on delete set null,
  created_at       timestamptz not null default now(),
  updated_at       timestamptz not null default now(),
  unique (workspace_id, platform, name),
  unique (workspace_id, id)
);

create table public.engagement_events (
  id                  uuid primary key default gen_random_uuid(),
  workspace_id        uuid not null,
  lead_id             uuid not null,
  lead_email_id       uuid,
  email               text check (email = lower(email)),
  event_type          public.engagement_type not null,
  occurred_at         timestamptz not null,
  platform            text not null,
  webhook_endpoint_id uuid,
  external_event_id   text not null,
  campaign_ref        text,
  metadata            jsonb not null default '{}',
  created_at          timestamptz not null default now(),
  updated_at          timestamptz not null default now(),
  foreign key (workspace_id, lead_id) references public.leads (workspace_id, id) on delete cascade,
  foreign key (workspace_id, lead_email_id)
    references public.lead_emails (workspace_id, id) on delete set null (lead_email_id),
  foreign key (workspace_id, webhook_endpoint_id)
    references public.webhook_endpoints (workspace_id, id) on delete set null (webhook_endpoint_id),
  unique (workspace_id, platform, external_event_id, lead_id)
);
create index engagement_events_lead_idx on public.engagement_events (workspace_id, lead_id, occurred_at desc);
create index engagement_events_type_idx on public.engagement_events (workspace_id, event_type, occurred_at);

-- ---------------------------------------------------------------- scoring
create table public.scoring_rules (
  id           uuid primary key default gen_random_uuid(),
  workspace_id uuid not null references public.workspaces (id) on delete cascade,
  name         text not null check (length(name) between 1 and 80),
  metric       text not null check (metric in (
                 'website', 'phone', 'email', 'primary_email_status', 'rating', 'reviews_count',
                 'reply_count', 'click_count', 'site_visit_count', 'days_since_last_engagement',
                 'niche', 'source')),
  operator     text not null check (operator in ('exists', 'not_exists', 'eq', 'neq', 'gte', 'lte', 'in')),
  value        jsonb,
  points       int not null check (points between -100 and 100),
  is_active    boolean not null default true,
  sort_order   int not null default 0,
  created_by   uuid references public.profiles (id) on delete set null,
  created_at   timestamptz not null default now(),
  updated_at   timestamptz not null default now(),
  unique (workspace_id, name),
  check (operator in ('exists', 'not_exists') or value is not null)
);
create index scoring_rules_ws_idx on public.scoring_rules (workspace_id, is_active, sort_order);

create table public.scoring_settings (
  workspace_id   uuid primary key references public.workspaces (id) on delete cascade,
  hot_min_score  int not null default 70,
  warm_min_score int not null default 40,
  rules_version  int not null default 1,
  created_at     timestamptz not null default now(),
  updated_at     timestamptz not null default now(),
  check (hot_min_score > warm_min_score)
);

-- ---------------------------------------------------------------- compliance
create table public.suppression_list (
  id           uuid primary key default gen_random_uuid(),
  workspace_id uuid references public.workspaces (id) on delete cascade,   -- NULL = global
  type         public.suppression_type not null,
  value        text not null check (value = lower(value) and length(value) between 3 and 254),
  reason       public.suppression_reason not null,
  origin       text not null check (origin in ('webhook', 'manual', 'import')),
  note         text check (length(note) <= 500),
  created_by   uuid references public.profiles (id) on delete set null,
  created_at   timestamptz not null default now(),
  updated_at   timestamptz not null default now(),
  unique nulls not distinct (workspace_id, type, value)
);
create index suppression_lookup_idx on public.suppression_list (type, value);
create index suppression_ws_idx     on public.suppression_list (workspace_id, created_at desc);

create table public.ingestion_logs (
  id               uuid primary key default gen_random_uuid(),
  workspace_id     uuid not null references public.workspaces (id) on delete cascade,
  job_id           uuid,
  lead_id          uuid,
  kind             text not null check (kind in ('source_record', 'webhook_event', 'email_verification')),
  source           text not null,
  source_record_id text,
  status           public.ingestion_status not null,
  reason           text check (length(reason) <= 500),
  reference        jsonb not null default '{}',
  ingested_at      timestamptz not null default now(),
  created_at       timestamptz not null default now(),
  updated_at       timestamptz not null default now(),
  foreign key (workspace_id, job_id)  references public.jobs  (workspace_id, id) on delete set null (job_id),
  foreign key (workspace_id, lead_id) references public.leads (workspace_id, id) on delete set null (lead_id)
);
create index ingestion_logs_ws_idx     on public.ingestion_logs (workspace_id, ingested_at desc);
create index ingestion_logs_job_idx    on public.ingestion_logs (workspace_id, job_id);
create index ingestion_logs_record_idx on public.ingestion_logs (workspace_id, source, source_record_id);

create table public.audit_logs (
  id           uuid primary key default gen_random_uuid(),
  workspace_id uuid references public.workspaces (id) on delete cascade,
  actor_id     uuid references public.profiles (id) on delete set null,
  action       text not null,
  entity_type  text not null,
  entity_id    text,
  details      jsonb not null default '{}',
  created_at   timestamptz not null default now(),
  updated_at   timestamptz not null default now()
);
create index audit_logs_ws_idx on public.audit_logs (workspace_id, created_at desc);

-- ---------------------------------------------------------------- updated_at triggers
do $$
declare t text;
begin
  foreach t in array array['profiles','workspaces','workspace_members','jobs','leads','lead_sources',
    'lead_identities','dedupe_events','lead_emails','email_verifications','webhook_endpoints',
    'engagement_events','scoring_rules','scoring_settings','suppression_list','ingestion_logs','audit_logs']
  loop
    execute format('create trigger %I before update on public.%I
                    for each row execute function public.set_updated_at()', t || '_updated_at', t);
  end loop;
end $$;

-- ---------------------------------------------------------------- profile per auth user
create or replace function public.handle_new_user()
returns trigger language plpgsql security definer set search_path = '' as $$
begin
  insert into public.profiles (id, email, full_name)
  values (new.id, lower(new.email), new.raw_user_meta_data ->> 'full_name')
  on conflict (id) do update set email = excluded.email;
  return new;
end $$;

create trigger on_auth_user_created
  after insert on auth.users
  for each row execute function public.handle_new_user();

-- ---------------------------------------------------------------- workspace defaults
-- Every new workspace starts with scoring thresholds and a default rule set
-- (editable by the workspace admin afterwards).
create or replace function public.seed_workspace_defaults()
returns trigger language plpgsql security definer set search_path = '' as $$
begin
  insert into public.scoring_settings (workspace_id) values (new.id);
  insert into public.scoring_rules (workspace_id, name, metric, operator, value, points, is_active, sort_order) values
    (new.id, 'Website available',     'website',              'exists',     null,          10, true,  10),
    (new.id, 'Verified email',        'primary_email_status', 'eq',         '"verified"',  30, true,  20),
    (new.id, 'Likely valid email',    'primary_email_status', 'eq',         '"likely_valid"', 15, true, 25),
    (new.id, 'Has phone',             'phone',                'exists',     null,          10, true,  30),
    (new.id, 'High engagement (reply)', 'reply_count',        'gte',        '1',           30, true,  40),
    (new.id, 'Clicked a link',        'click_count',          'gte',        '1',           15, true,  50),
    (new.id, 'Visited website',       'site_visit_count',     'gte',        '1',           15, true,  60),
    (new.id, 'No website',            'website',              'not_exists', null,          20, false, 70);
  return new;
end $$;

create trigger workspaces_seed_defaults
  after insert on public.workspaces
  for each row execute function public.seed_workspace_defaults();

-- A workspace must always keep at least one admin.
create or replace function public.keep_one_admin()
returns trigger language plpgsql security definer set search_path = '' as $$
declare ws uuid := coalesce(old.workspace_id, new.workspace_id);
begin
  if exists (select 1 from public.workspaces w where w.id = ws) and not exists (
       select 1 from public.workspace_members m where m.workspace_id = ws and m.role = 'admin') then
    raise exception 'A workspace must keep at least one admin' using errcode = 'P0001';
  end if;
  return null;
end $$;

create constraint trigger workspace_members_keep_admin
  after update or delete on public.workspace_members
  deferrable initially deferred
  for each row execute function public.keep_one_admin();
