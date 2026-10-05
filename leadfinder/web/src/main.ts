import { ApiError, api, consumeAuthRedirect, currentSession, loadConfig, sendPasswordReset, setPassword,
         setSignedOutHandler, signIn, signOut } from "./api.js";
import { clear, field, h, select, toast } from "./dom.js";
import { leadsView } from "./leads.js";
import { settingsView } from "./settings.js";
import type { Me, Workspace } from "./types.js";

const app = document.getElementById("app")!;
const WS_KEY = "leadfinder.workspace";
let me: Me | null = null;
let disposeView: () => void = () => undefined;

function remember(key: string, value?: string): string | null {
  try {
    if (value !== undefined) localStorage.setItem(key, value);
    return localStorage.getItem(key);
  } catch {
    return null;
  }
}

// ------------------------------------------------------------------ auth screens
function authShell(...children: (Node | null)[]): void {
  disposeView();
  clear(app);
  app.append(h("div", { class: "auth" }, h("div", { class: "card" },
    h("div", { class: "brand" }, h("img", { src: "/assets/icon.svg", alt: "" }), "Lead Finder"), ...children)));
}

function showLogin(message = ""): void {
  const email = h("input", { type: "email", autocomplete: "username", required: true });
  const password = h("input", { type: "password", autocomplete: "current-password", required: true });
  const err = h("div", { class: "error-text", role: "alert" }, message);
  const btn = h("button", { class: "btn primary", type: "submit" }, "Sign in");
  const form = h("form", {}, field("E-mail", email), field("Password", password), btn, err,
    h("button", { class: "btn small", type: "button", onclick: () => showForgot(email.value) }, "Forgot password?"));
  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    btn.disabled = true;
    err.textContent = "";
    try {
      await signIn(email.value.trim(), password.value);
    } catch (ex) {
      err.textContent = (ex as Error).message;
      btn.disabled = false;
      return;
    }
    await start();
  });
  authShell(h("h1", {}, "Sign in"), form);
  email.focus();
}

function showForgot(prefill: string): void {
  const email = h("input", { type: "email", required: true, value: prefill });
  const err = h("div", { class: "error-text", role: "alert" });
  const form = h("form", {}, field("E-mail", email), h("button", { class: "btn primary", type: "submit" }, "Send reset link"), err,
    h("button", { class: "btn small", type: "button", onclick: () => showLogin() }, "Back to sign in"));
  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      await sendPasswordReset(email.value.trim());
      authShell(h("h1", {}, "Check your e-mail"), h("p", {}, "If an account exists for that address, a link to set a new password is on its way."),
        h("button", { class: "btn", onclick: () => showLogin() }, "Back to sign in"));
    } catch (ex) {
      err.textContent = (ex as Error).message;
    }
  });
  authShell(h("h1", {}, "Reset password"), form);
}

function showSetPassword(kind: "invite" | "recovery"): void {
  const pw = h("input", { type: "password", autocomplete: "new-password", minlength: 8, required: true });
  const pw2 = h("input", { type: "password", autocomplete: "new-password", minlength: 8, required: true });
  const err = h("div", { class: "error-text", role: "alert" });
  const form = h("form", {}, field("New password (at least 8 characters)", pw), field("Repeat password", pw2),
    h("button", { class: "btn primary", type: "submit" }, "Save password"), err);
  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    if (pw.value !== pw2.value) { err.textContent = "The passwords do not match."; return; }
    try {
      await setPassword(pw.value);
      toast("Password saved");
      await start();
    } catch (ex) {
      err.textContent = (ex as Error).message;
    }
  });
  authShell(h("h1", {}, kind === "invite" ? "Welcome! Choose a password" : "Choose a new password"), form);
}

// ------------------------------------------------------------------ app shell
async function start(): Promise<void> {
  if (!currentSession()) return showLogin();
  try {
    me = await api<Me>("GET", "/api/me");
  } catch (e) {
    if ((e as ApiError).status === 401) return showLogin();
    return showFatal((e as Error).message);
  }
  if (!me.workspaces.length) {
    authShell(h("h1", {}, "No workspace yet"),
      h("p", {}, `You are signed in as ${me.user.email}, but you have not been added to a workspace. Ask your admin to invite you.`),
      h("button", { class: "btn", onclick: async () => { await signOut(); showLogin(); } }, "Sign out"));
    return;
  }
  await route();
}

async function route(): Promise<void> {
  try {
    await renderRoute();
  } catch (e) {
    console.error(e);
    showFatal((e as Error).message || "The page could not be shown.");
  }
}

async function renderRoute(): Promise<void> {
  if (!me) return;
  const saved = remember(WS_KEY);
  const membership = me.workspaces.find((w) => w.id === saved) ?? me.workspaces[0];
  remember(WS_KEY, membership.id);
  let ws: Workspace;
  try {
    ws = await api<Workspace>("GET", `/api/w/${membership.id}`);
  } catch (e) {
    return showFatal((e as Error).message);
  }
  const page = location.pathname.startsWith("/settings") ? "settings" : "leads";

  const wsSel = select(me.workspaces.map((w) => [w.id, w.name] as [string, string]), ws.id, { "aria-label": "Workspace" });
  wsSel.addEventListener("change", () => { remember(WS_KEY, wsSel.value); route(); });
  const nav = h("nav", { class: "nav" },
    link("/", "Leads", page === "leads"), link("/settings", "Settings", page === "settings"));
  const main = h("main");
  disposeView();
  clear(app);
  app.append(
    h("header", { class: "topbar" },
      h("div", { class: "brand" }, h("img", { src: "/assets/icon.svg", alt: "" }), "Lead Finder"),
      nav, h("div", { class: "spacer" }),
      me.workspaces.length > 1 ? wsSel : h("span", {}, ws.name),
      h("div", { class: "userbox" }, h("span", {}, me.user.email), h("span", { class: "role" }, ws.role === "admin" ? "Admin" : "Client"),
        h("button", { class: "linkbtn", onclick: async () => { await signOut(); showLogin(); } }, "Sign out"))),
    main);
  disposeView = page === "settings"
    ? settingsView(main, ws, me, async () => { me = await api<Me>("GET", "/api/me"); route(); })
    : leadsView(main, ws);
}

function link(href: string, label: string, current: boolean): HTMLAnchorElement {
  const a = h("a", { href, "aria-current": current ? "page" : null }, label);
  a.addEventListener("click", (e) => {
    e.preventDefault();
    history.pushState(null, "", href);
    route();
  });
  return a;
}

function showFatal(message: string): void {
  authShell(h("h1", {}, "Something went wrong"), h("p", {}, message),
    h("button", { class: "btn", onclick: () => location.reload() }, "Try again"));
}

window.addEventListener("popstate", () => { if (me) route(); });
setSignedOutHandler(() => showLogin("Your session ended. Please sign in again."));

(async function boot() {
  try {
    await loadConfig();
  } catch (e) {
    return showFatal((e as Error).message);
  }
  try {
    const redirect = await consumeAuthRedirect();
    if (redirect === "invite" || redirect === "recovery") return showSetPassword(redirect);
  } catch (e) {
    return showLogin((e as Error).message);
  }
  await start();
})();
