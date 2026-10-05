// Talks to Supabase Auth (login, refresh, password) and to our own API.
// The browser only ever holds the public (publishable) Supabase key and the
// user's own session tokens — never a secret key or database credentials.

export interface AppConfig {
  supabase_url: string;
  supabase_publishable_key: string;
  public_base_url: string;
}

export interface Session {
  access_token: string;
  refresh_token: string;
  expires_at: number; // epoch seconds
  email: string;
}

export class ApiError extends Error {
  constructor(public status: number, message: string, public code = "error") {
    super(message);
  }
}

const SESSION_KEY = "leadfinder.session";
let config: AppConfig | null = null;
let session: Session | null = null;
let refreshing: Promise<boolean> | null = null;
let onSignedOut: () => void = () => undefined;

function store(s: Session | null): void {
  session = s;
  try {
    if (s) localStorage.setItem(SESSION_KEY, JSON.stringify(s));
    else localStorage.removeItem(SESSION_KEY);
  } catch {
    /* private mode: session lives in memory only */
  }
}

export function currentSession(): Session | null {
  return session;
}

export function setSignedOutHandler(fn: () => void): void {
  onSignedOut = fn;
}

export async function loadConfig(): Promise<AppConfig> {
  const res = await fetch("/api/config");
  if (!res.ok) throw new ApiError(res.status, "The server is not ready yet. Please try again in a minute.");
  config = (await res.json()) as AppConfig;
  try {
    const raw = localStorage.getItem(SESSION_KEY);
    session = raw ? (JSON.parse(raw) as Session) : null;
  } catch {
    session = null;
  }
  return config;
}

// ---------------------------------------------------------------- Supabase Auth
async function auth(path: string, init: { method?: string; body?: unknown; token?: string } = {}): Promise<any> {
  if (!config) throw new Error("config not loaded");
  const headers: Record<string, string> = { apikey: config.supabase_publishable_key, "Content-Type": "application/json" };
  if (init.token) headers.Authorization = `Bearer ${init.token}`;
  const res = await fetch(`${config.supabase_url}/auth/v1/${path}`, {
    method: init.method ?? "POST",
    headers,
    body: init.body === undefined ? undefined : JSON.stringify(init.body),
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    const msg = data.error_description || data.msg || data.message || "Request failed";
    throw new ApiError(res.status, friendlyAuthError(String(msg)));
  }
  return data;
}

function friendlyAuthError(msg: string): string {
  if (/invalid login credentials/i.test(msg)) return "Wrong e-mail or password.";
  if (/email not confirmed/i.test(msg)) return "Please confirm your e-mail first (check your inbox).";
  if (/password should be/i.test(msg)) return msg;
  return msg;
}

function fromTokenResponse(data: any, fallbackEmail = ""): Session {
  const now = Math.floor(Date.now() / 1000);
  return {
    access_token: data.access_token,
    refresh_token: data.refresh_token,
    expires_at: data.expires_at ?? now + Number(data.expires_in ?? 3600),
    email: data.user?.email ?? fallbackEmail,
  };
}

export async function signIn(email: string, password: string): Promise<void> {
  const data = await auth("token?grant_type=password", { body: { email, password } });
  store(fromTokenResponse(data, email));
}

export async function signOut(): Promise<void> {
  const s = session;
  store(null);
  if (s) await auth("logout", { token: s.access_token }).catch(() => undefined);
}

export async function sendPasswordReset(email: string): Promise<void> {
  const redirect = encodeURIComponent(`${location.origin}/`);
  await auth(`recover?redirect_to=${redirect}`, { body: { email } });
}

export async function setPassword(password: string): Promise<void> {
  if (!session) throw new ApiError(401, "Your link has expired. Ask for a new one.");
  await auth("user", { method: "PUT", body: { password }, token: session.access_token });
}

/** Handles links from Supabase e-mails (#access_token=…&type=invite|recovery). */
export async function consumeAuthRedirect(): Promise<"invite" | "recovery" | "signin" | null> {
  const hash = location.hash.startsWith("#") ? location.hash.slice(1) : "";
  if (!hash) return null;
  const p = new URLSearchParams(hash);
  history.replaceState(null, "", location.pathname + location.search);
  if (p.get("error")) {
    throw new ApiError(400, (p.get("error_description") || "This link is invalid or has expired.").replace(/\+/g, " "));
  }
  const access = p.get("access_token");
  const refresh = p.get("refresh_token");
  if (!access || !refresh) return null;
  const user = await auth("user", { method: "GET", token: access });
  store({ access_token: access, refresh_token: refresh,
          expires_at: Number(p.get("expires_at")) || Math.floor(Date.now() / 1000) + Number(p.get("expires_in") || 3600),
          email: user.email ?? "" });
  const type = p.get("type");
  return type === "invite" || type === "recovery" ? type : "signin";
}

async function refreshSession(): Promise<boolean> {
  if (!session) return false;
  if (!refreshing) {
    const current = session;
    refreshing = auth("token?grant_type=refresh_token", { body: { refresh_token: current.refresh_token } })
      .then((data) => { store(fromTokenResponse(data, current.email)); return true; })
      .catch(() => { store(null); return false; })
      .finally(() => { refreshing = null; });
  }
  return refreshing;
}

// ---------------------------------------------------------------- our API
export async function api<T = any>(method: string, path: string, body?: unknown): Promise<T> {
  if (session && session.expires_at - 60 < Date.now() / 1000) await refreshSession();
  for (let attempt = 0; attempt < 2; attempt++) {
    if (!session) {
      onSignedOut();
      throw new ApiError(401, "Please sign in again.");
    }
    const res = await fetch(path, {
      method,
      headers: { Authorization: `Bearer ${session.access_token}`, ...(body === undefined ? {} : { "Content-Type": "application/json" }) },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
    if (res.status === 401 && attempt === 0 && (await refreshSession())) continue;
    if (res.status === 401) {
      store(null);
      onSignedOut();
      throw new ApiError(401, "Your session ended. Please sign in again.");
    }
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      throw new ApiError(res.status, data?.error?.message || `Request failed (${res.status})`, data?.error?.code);
    }
    return data as T;
  }
  throw new ApiError(401, "Please sign in again.");
}

export async function download(path: string, filename: string): Promise<void> {
  if (session && session.expires_at - 60 < Date.now() / 1000) await refreshSession();
  if (!session) throw new ApiError(401, "Please sign in again.");
  const res = await fetch(path, { headers: { Authorization: `Bearer ${session.access_token}` } });
  if (!res.ok) throw new ApiError(res.status, "Export failed");
  const url = URL.createObjectURL(await res.blob());
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.append(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 5000);
}
