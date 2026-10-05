// Plain-language labels shown in the UI.
export const EMAIL_STATUS: Record<string, string> = {
  verified: "Verified",
  likely_valid: "Likely valid",
  risky: "Risky (catch-all)",
  unknown: "Unknown",
  invalid: "Invalid",
  suppressed: "Do not contact",
  unverified: "Not checked",
  none: "No email",
};

export const SOURCE: Record<string, string> = { google_maps: "Google Maps", npi: "NPI Registry", website: "Website", hunter: "Hunter",
  zerobounce: "ZeroBounce", basic: "Basic check", instantly: "Instantly", smartlead: "Smartlead", generic: "Webhook" };
export const TEMPERATURE: Record<string, string> = { cold: "Cold", warm: "Warm", hot: "Hot" };
export const EVENT: Record<string, string> = {
  reply: "Replied", click: "Clicked a link", site_visit: "Visited website", bounce: "Bounced",
  unsubscribe: "Unsubscribed", complaint: "Marked as spam",
};

export const METRICS: [string, string][] = [
  ["website", "Website"], ["phone", "Phone"], ["email", "Usable email"], ["primary_email_status", "Email status"],
  ["rating", "Google rating"], ["reviews_count", "Number of reviews"], ["reply_count", "Replies"],
  ["click_count", "Link clicks"], ["site_visit_count", "Website visits"],
  ["days_since_last_engagement", "Days since last engagement"], ["niche", "Niche"], ["source", "Source"],
];
export const OPERATORS: [string, string][] = [
  ["exists", "is present"], ["not_exists", "is missing"], ["eq", "equals"], ["neq", "is not"],
  ["gte", "is at least"], ["lte", "is at most"], ["in", "is one of"],
];
export const NUMERIC_METRICS = new Set(["rating", "reviews_count", "reply_count", "click_count", "site_visit_count", "days_since_last_engagement"]);

export function sourceLabel(key: string): string {
  return SOURCE[key] ?? key;
}
