-- =====================================================================
-- Lead Finder — security: role helpers, grants, Row Level Security
--
-- Model
--   * client  : read-only access to its own workspace
--   * admin   : manages its own workspace (leads, scoring, suppression, webhooks, members)
--   * anon    : nothing
--   * Jobs, invites, webhook ingestion and the pipeline run in the backend with the
--     database owner connection (bypasses RLS). Nothing else can bypass RLS.
-- =====================================================================

-- ---------------------------------------------------------------- role helpers
-- security definer so policies can call them without recursive RLS checks.
create or replace function public.is_member(ws uuid)
returns boolean language sql stable security definer set search_path = '' as $$
  select exists (select 1 from public.workspace_members m
                 where m.workspace_id = ws and m.user_id = (select auth.uid()));
$$;

create or replace function public.is_admin(ws uuid)
returns boolean language sql stable security definer set search_path = '' as $$
  select exists (select 1 from public.workspace_members m
                 where m.workspace_id = ws and m.user_id = (select auth.uid()) and m.role = 'admin');
$$;

create or replace function public.is_platform_admin()
returns boolean language sql stable security definer set search_path = '' as $$
  select coalesce((select p.is_platform_admin from public.profiles p where p.id = (select auth.uid())), false);
$$;

create or replace function public.shares_workspace_with(other uuid)
returns boolean language sql stable security definer set search_path = '' as $$
  select exists (select 1 from public.workspace_members a
                 join public.workspace_members b on b.workspace_id = a.workspace_id
                 where a.user_id = (select auth.uid()) and b.user_id = other);
$$;

revoke all on function public.is_member(uuid), public.is_admin(uuid), public.is_platform_admin(),
                       public.shares_workspace_with(uuid) from public, anon;
grant execute on function public.is_member(uuid), public.is_admin(uuid), public.is_platform_admin(),
                          public.shares_workspace_with(uuid) to authenticated;

-- Trigger functions are never called directly.
revoke all on function public.handle_new_user(), public.seed_workspace_defaults(),
                       public.keep_one_admin(), public.set_updated_at() from public, anon, authenticated;

-- ---------------------------------------------------------------- grants
-- Start from nothing, then grant only what each table needs. RLS filters the rows.
revoke all on all tables in schema public from anon, authenticated;
revoke all on all sequences in schema public from anon, authenticated;
alter default privileges in schema public revoke all on tables from anon, authenticated;

grant select on public.workspaces, public.workspace_members, public.jobs, public.leads,
                public.lead_sources, public.dedupe_events, public.lead_emails,
                public.email_verifications, public.engagement_events, public.scoring_rules,
                public.scoring_settings, public.suppression_list, public.ingestion_logs,
                public.audit_logs, public.profiles
  to authenticated;

grant update (name, default_country, log_retention_days) on public.workspaces to authenticated;
grant insert, update (role), delete on public.workspace_members to authenticated;
grant update (business_name, website, phone, address, city, state, postal_code, niche, category,
              do_not_contact) on public.leads to authenticated;
grant delete on public.leads to authenticated;
grant insert, update, delete on public.scoring_rules to authenticated;
grant update (hot_min_score, warm_min_score, rules_version) on public.scoring_settings to authenticated;
grant insert, update (note), delete on public.suppression_list to authenticated;
grant update (full_name) on public.profiles to authenticated;

-- webhook_endpoints: the token hash is never readable from the browser.
grant select (id, workspace_id, platform, name, token_hint, is_active, last_received_at,
              created_by, created_at, updated_at) on public.webhook_endpoints to authenticated;
grant insert (workspace_id, platform, name, token_hash, token_hint, created_by),
      update (name, is_active), delete on public.webhook_endpoints to authenticated;

-- lead_identities: no grants at all (dedupe internals).

-- ---------------------------------------------------------------- enable RLS everywhere
do $$
declare t text;
begin
  foreach t in array array['profiles','workspaces','workspace_members','jobs','leads','lead_sources',
    'lead_identities','dedupe_events','lead_emails','email_verifications','webhook_endpoints',
    'engagement_events','scoring_rules','scoring_settings','suppression_list','ingestion_logs','audit_logs']
  loop
    execute format('alter table public.%I enable row level security', t);
  end loop;
end $$;

-- ---------------------------------------------------------------- policies
-- profiles
create policy profiles_select on public.profiles for select to authenticated
  using (id = (select auth.uid()) or public.shares_workspace_with(id));
create policy profiles_update_self on public.profiles for update to authenticated
  using (id = (select auth.uid())) with check (id = (select auth.uid()));

-- workspaces
create policy workspaces_select on public.workspaces for select to authenticated
  using (public.is_member(id));
create policy workspaces_update on public.workspaces for update to authenticated
  using (public.is_admin(id)) with check (public.is_admin(id));

-- workspace_members
create policy members_select on public.workspace_members for select to authenticated
  using (public.is_member(workspace_id));
create policy members_insert on public.workspace_members for insert to authenticated
  with check (public.is_admin(workspace_id) and invited_by = (select auth.uid()));
create policy members_update on public.workspace_members for update to authenticated
  using (public.is_admin(workspace_id)) with check (public.is_admin(workspace_id));
create policy members_delete on public.workspace_members for delete to authenticated
  using (public.is_admin(workspace_id));

-- read-only for every member
create policy jobs_select           on public.jobs                for select to authenticated using (public.is_member(workspace_id));
create policy lead_sources_select   on public.lead_sources        for select to authenticated using (public.is_member(workspace_id));
create policy dedupe_events_select  on public.dedupe_events       for select to authenticated using (public.is_member(workspace_id));
create policy lead_emails_select    on public.lead_emails         for select to authenticated using (public.is_member(workspace_id));
create policy verifications_select  on public.email_verifications for select to authenticated using (public.is_member(workspace_id));
create policy events_select         on public.engagement_events   for select to authenticated using (public.is_member(workspace_id));
create policy ingestion_select      on public.ingestion_logs      for select to authenticated using (public.is_member(workspace_id));
create policy audit_select          on public.audit_logs          for select to authenticated using (public.is_admin(workspace_id));

-- leads: members read, admins edit/delete
create policy leads_select on public.leads for select to authenticated using (public.is_member(workspace_id));
create policy leads_update on public.leads for update to authenticated
  using (public.is_admin(workspace_id)) with check (public.is_admin(workspace_id));
create policy leads_delete on public.leads for delete to authenticated using (public.is_admin(workspace_id));

-- scoring
create policy scoring_rules_select on public.scoring_rules for select to authenticated using (public.is_member(workspace_id));
create policy scoring_rules_insert on public.scoring_rules for insert to authenticated with check (public.is_admin(workspace_id));
create policy scoring_rules_update on public.scoring_rules for update to authenticated
  using (public.is_admin(workspace_id)) with check (public.is_admin(workspace_id));
create policy scoring_rules_delete on public.scoring_rules for delete to authenticated using (public.is_admin(workspace_id));

create policy scoring_settings_select on public.scoring_settings for select to authenticated using (public.is_member(workspace_id));
create policy scoring_settings_update on public.scoring_settings for update to authenticated
  using (public.is_admin(workspace_id)) with check (public.is_admin(workspace_id));

-- suppression: members read their workspace list + the global list; admins manage their own
create policy suppression_select on public.suppression_list for select to authenticated
  using (workspace_id is null or public.is_member(workspace_id));
create policy suppression_insert on public.suppression_list for insert to authenticated
  with check (workspace_id is not null and public.is_admin(workspace_id));
create policy suppression_update on public.suppression_list for update to authenticated
  using (workspace_id is not null and public.is_admin(workspace_id))
  with check (workspace_id is not null and public.is_admin(workspace_id));
create policy suppression_delete on public.suppression_list for delete to authenticated
  using (workspace_id is not null and public.is_admin(workspace_id));

-- webhook endpoints: admins only
create policy webhooks_select on public.webhook_endpoints for select to authenticated using (public.is_admin(workspace_id));
create policy webhooks_insert on public.webhook_endpoints for insert to authenticated with check (public.is_admin(workspace_id));
create policy webhooks_update on public.webhook_endpoints for update to authenticated
  using (public.is_admin(workspace_id)) with check (public.is_admin(workspace_id));
create policy webhooks_delete on public.webhook_endpoints for delete to authenticated using (public.is_admin(workspace_id));

-- lead_identities: RLS on, no policies => invisible to every browser role.

-- ---------------------------------------------------------------- backend access
-- The API runs browser requests as `authenticated` (SET LOCAL ROLE) so RLS applies.
-- The connection user (postgres) must be allowed to switch to that role.
do $$
begin
  if not pg_has_role(current_user, 'authenticated', 'MEMBER') then
    execute format('grant authenticated to %I', current_user);
  end if;
exception when others then
  raise notice 'Could not grant authenticated to %: %', current_user, sqlerrm;
end $$;
