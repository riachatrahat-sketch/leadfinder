export type Role = "admin" | "client";
export type Temperature = "cold" | "warm" | "hot";

export interface Membership { id: string; name: string; slug: string; status: string; role: Role }
export interface Me {
  user: { id: string; email: string; full_name: string | null; is_platform_admin: boolean };
  workspaces: Membership[];
}

export interface SourceInfo { key: string; label: string; configured: boolean; niche_hint: string; location_hint: string }
export interface Workspace {
  id: string; name: string; slug: string; default_country: string | null; log_retention_days: number;
  role: Role; sources: SourceInfo[];
}

export interface LeadRow {
  id: string; business_name: string; niche: string | null; city: string | null; state: string | null;
  country: string | null; location_query: string | null; website: string | null; domain: string | null;
  phone: string | null; address: string | null; primary_email: string | null; primary_email_status: string | null;
  source: string; score: number; temperature: Temperature; do_not_contact: boolean; rating: number | null;
  reviews_count: number | null; created_at: string;
}

export interface LeadDetail extends LeadRow {
  category: string | null; postal_code: string | null; score_breakdown: { rule: string; points: number }[];
  reply_count: number; click_count: number; site_visit_count: number; last_engaged_at: string | null;
  emails_checked_at: string | null;
  emails: { id: string; email: string; found_by: string; confidence: number | null; is_role: boolean; is_primary: boolean;
            status: string; status_reason: string | null; verified_by: string | null; verified_at: string | null }[];
  verifications: { email: string; provider: string; status: string; sub_status: string | null; reason: string | null; checked_at: string }[];
  sources: { source: string; source_record_id: string; niche: string | null; location_query: string | null;
             reference: Record<string, string>; first_seen_at: string }[];
  duplicates_merged: { strategy: string; matched_kind: string; matched_value: string; source: string; source_record_id: string; created_at: string }[];
  events: { event_type: string; occurred_at: string; platform: string; email: string | null; campaign_ref: string | null }[];
}

export interface Page<T> { items: T[]; total: number; page: number; page_size: number }

export interface Job {
  id: string; kind: "search" | "email_recheck" | "rescore"; source: string | null; niche: string | null;
  location: string | null; requested_limit: number | null; status: "queued" | "running" | "done" | "failed";
  found_count: number; new_count: number; duplicate_count: number; rejected_count: number;
  emails_found_count: number; emails_verified_count: number; error_count: number; processed_count: number;
  report: SearchReport | Record<string, number> | null; error: string | null; options: Record<string, unknown>;
  created_at: string; finished_at: string | null;
}

export interface SearchReport {
  query: { niche: string; location: string; source: string; target_new_leads: number };
  places_seen: number; new_leads: number; duplicates: number; target_reached: boolean;
  rejected: { total: number; permanently_closed: number; not_relevant: number; other: number };
  leads_with_website: number; leads_without_website: number; leads_with_social_link_only: number;
  leads_with_phone: number; leads_with_email: number; leads_website_but_no_email: number;
  leads_by_best_email_status: Record<string, number>; verified_leads: number;
  verification_failures: { invalid: number; risky_catch_all: number; unknown: number; provider_errors: number };
  emails_found_by: Record<string, number>; verification_credits_used: number;
  errors: { source_record_id: string; kind: string; reason: string }[]; source_error?: string;
}

export interface Rule { id?: string; name: string; metric: string; operator: string; value: unknown; points: number; is_active: boolean }
