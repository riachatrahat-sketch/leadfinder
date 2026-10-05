import { api } from "./api.js";
import { clear, field, fmtDate, h, select, toast } from "./dom.js";
import { EMAIL_STATUS, METRICS, NUMERIC_METRICS, OPERATORS, sourceLabel } from "./labels.js";
const STATUS_OPTIONS = ["verified", "likely_valid", "risky", "unknown", "invalid", "unverified"]
    .map((k) => [k, EMAIL_STATUS[k]]);
export function settingsView(root, ws, me, onWorkspaceCreated) {
    const isAdmin = ws.role === "admin";
    const base = `/api/w/${ws.id}`;
    const tabs = [
        ["scoring", "Lead scoring", true], ["suppression", "Do-not-contact list", true],
        ["webhooks", "Email platform webhooks", isAdmin], ["members", "Team", true],
        ["logs", "Data log", true], ["workspace", "Workspace", isAdmin],
    ];
    const panel = h("div");
    const tabBar = h("div", { class: "tabs", role: "tablist" });
    let current = sessionStorageGet("lf.tab") || "scoring";
    if (!tabs.some(([t, , show]) => t === current && show))
        current = "scoring";
    for (const [t, label, show] of tabs) {
        if (!show)
            continue;
        const b = h("button", { role: "tab", "aria-selected": String(t === current) }, label);
        b.addEventListener("click", () => {
            current = t;
            sessionStorageSet("lf.tab", t);
            tabBar.querySelectorAll("button").forEach((x) => x.setAttribute("aria-selected", String(x === b)));
            render();
        });
        tabBar.append(b);
    }
    clear(root);
    root.append(h("h1", {}, "Settings"), tabBar, panel);
    render();
    return () => undefined;
    function render() {
        clear(panel);
        const views = { scoring, suppression, webhooks, members, logs, workspace };
        views[current]();
    }
    // ------------------------------------------------------------ scoring
    async function scoring() {
        const data = await api("GET", `${base}/scoring`);
        const rules = data.rules.map((r) => ({ ...r }));
        const tbody = h("tbody");
        const hot = h("input", { type: "number", min: 1, max: 100, value: data.settings.hot_min_score, disabled: !isAdmin });
        const warm = h("input", { type: "number", min: 0, max: 99, value: data.settings.warm_min_score, disabled: !isAdmin });
        const err = h("div", { class: "error-text", role: "alert" });
        const draw = () => {
            clear(tbody);
            rules.forEach((r, i) => tbody.append(ruleRow(r, i)));
        };
        const ruleRow = (r, i) => {
            const name = h("input", { value: r.name, maxlength: 80, "aria-label": "Rule name", disabled: !isAdmin });
            const metric = select(METRICS, r.metric, { "aria-label": "What to check", disabled: !isAdmin });
            const op = select(OPERATORS, r.operator, { "aria-label": "Condition", disabled: !isAdmin });
            const valueText = r.value === null || r.value === undefined ? "" : Array.isArray(r.value) ? r.value.join(", ") : String(r.value);
            const value = r.metric === "primary_email_status" && r.operator !== "in"
                ? select(STATUS_OPTIONS, valueText || "verified", { "aria-label": "Value", disabled: !isAdmin })
                : h("input", { value: valueText, placeholder: "value", "aria-label": "Value", disabled: !isAdmin });
            if (value instanceof HTMLSelectElement)
                r.value = value.value;
            const points = h("input", { class: "pts", type: "number", min: -100, max: 100, value: r.points, "aria-label": "Points", disabled: !isAdmin });
            const active = h("input", { type: "checkbox", "aria-label": "Active", disabled: !isAdmin });
            active.checked = r.is_active;
            const syncValue = () => { value.disabled = !isAdmin || op.value === "exists" || op.value === "not_exists"; };
            syncValue();
            name.addEventListener("input", () => { r.name = name.value; });
            metric.addEventListener("change", () => { r.metric = metric.value; r.value = null; draw(); });
            op.addEventListener("change", () => { r.operator = op.value; syncValue(); if (r.metric === "primary_email_status")
                draw(); });
            value.addEventListener(value instanceof HTMLSelectElement ? "change" : "input", () => { r.value = value.value; });
            points.addEventListener("input", () => { r.points = Number(points.value); });
            active.addEventListener("change", () => { r.is_active = active.checked; });
            return h("tr", {}, h("td", {}, active), h("td", {}, name), h("td", {}, metric), h("td", {}, op), h("td", {}, value), h("td", {}, points), isAdmin ? h("td", {}, h("button", { class: "btn small danger", onclick: () => { rules.splice(i, 1); draw(); } }, "Remove")) : null);
        };
        draw();
        const save = async () => {
            err.textContent = "";
            const payload = rules.map((r) => ({
                name: r.name.trim(), metric: r.metric, operator: r.operator, points: Number(r.points) || 0, is_active: r.is_active,
                value: parseValue(r.metric, r.operator, r.value),
            }));
            try {
                await api("PUT", `${base}/scoring`, { rules: payload, hot_min_score: Number(hot.value), warm_min_score: Number(warm.value) });
                toast("Saved. All leads are being re-scored.");
            }
            catch (e) {
                err.textContent = e.message;
            }
        };
        panel.append(h("div", { class: "card" }, h("p", { class: "muted" }, "Each rule adds (or removes) points when a lead matches. The total (0–100) decides Cold, Warm or Hot. Email opens are never counted."), h("div", { class: "table-wrap" }, h("table", { class: "rules" }, h("thead", {}, h("tr", {}, h("th", {}, "On"), h("th", {}, "Rule"), h("th", {}, "Check"), h("th", {}, "Condition"), h("th", {}, "Value"), h("th", {}, "Points"), isAdmin ? h("th", {}) : null)), tbody)), isAdmin ? h("button", { class: "btn small", onclick: () => {
                rules.push({ name: `New rule ${rules.length + 1}`, metric: "rating", operator: "gte", value: 4.5, points: 5, is_active: true });
                draw();
            } }, "Add rule") : null, h("div", { class: "thresholds" }, field("Hot from score", hot), field("Warm from score", warm), h("span", { class: "muted small" }, "Below Warm is Cold. Leads marked do-not-contact are always Cold."), isAdmin ? h("button", { class: "btn primary", onclick: save }, "Save scoring") : null), err));
    }
    // ------------------------------------------------------------ suppression
    async function suppression() {
        const list = h("tbody");
        const search = h("input", { type: "search", placeholder: "Search", "aria-label": "Search the list" });
        const load = async () => {
            const data = await api("GET", `${base}/suppression?page_size=100${search.value ? `&q=${encodeURIComponent(search.value)}` : ""}`);
            clear(list);
            if (!data.items.length)
                list.append(h("tr", {}, h("td", { colspan: 6, class: "muted" }, "Nobody is on the list yet.")));
            for (const it of data.items) {
                list.append(h("tr", {}, h("td", {}, it.value), h("td", {}, it.type), h("td", {}, it.reason.replace("_", " ")), h("td", {}, it.is_global ? "All workspaces" : it.origin), h("td", {}, fmtDate(it.created_at)), isAdmin && !it.is_global ? h("td", {}, h("button", { class: "btn small", onclick: async () => {
                        if (!confirm(`Remove ${it.value} from the do-not-contact list?`))
                            return;
                        await api("DELETE", `${base}/suppression/${it.id}`);
                        toast("Removed");
                        load();
                    } }, "Remove")) : h("td", {})));
            }
        };
        search.addEventListener("input", () => load());
        const value = h("input", { placeholder: "name@company.com or company.com", maxlength: 254 });
        const reason = select([["manual", "Asked not to be contacted"], ["unsubscribe", "Unsubscribed"], ["complaint", "Complaint"],
            ["bounce", "Bounced"], ["legal_request", "Legal request"]]);
        const err = h("div", { class: "error-text", role: "alert" });
        const form = h("form", { class: "row" }, field("Email or domain", value, "grow"), field("Reason", reason), h("button", { class: "btn primary", type: "submit" }, "Add"));
        form.addEventListener("submit", async (e) => {
            e.preventDefault();
            err.textContent = "";
            try {
                const r = await api("POST", `${base}/suppression`, { value: value.value, reason: reason.value });
                toast(`Added. ${r.leads_updated} lead(s) marked do not contact.`);
                value.value = "";
                load();
            }
            catch (ex) {
                err.textContent = ex.message;
            }
        });
        panel.append(h("div", { class: "card" }, h("p", { class: "muted" }, "Addresses and domains here are never e-mailed, never verified and are left out of CSV exports. Unsubscribes, bounces and spam complaints from Instantly/Smartlead are added automatically."), isAdmin ? form : null, err, h("div", { class: "row" }, search), h("div", { class: "table-wrap" }, h("table", {}, h("thead", {}, h("tr", {}, ...["Value", "Type", "Reason", "Added by", "Date", ""].map((x) => h("th", {}, x)))), list))));
        load();
    }
    // ------------------------------------------------------------ webhooks
    async function webhooks() {
        const list = h("tbody");
        const created = h("div");
        const load = async () => {
            const data = await api("GET", `${base}/webhooks`);
            clear(list);
            if (!data.items.length)
                list.append(h("tr", {}, h("td", { colspan: 5, class: "muted" }, "No webhooks yet.")));
            for (const w of data.items) {
                list.append(h("tr", {}, h("td", {}, w.platform), h("td", {}, w.name), h("td", { class: "muted" }, `…${w.token_hint}`), h("td", {}, w.last_received_at ? fmtDate(w.last_received_at, true) : "Never"), h("td", {}, h("button", { class: "btn small danger", onclick: async () => {
                        if (!confirm("Delete this webhook? The platform will stop sending events here."))
                            return;
                        await api("DELETE", `${base}/webhooks/${w.id}`);
                        load();
                    } }, "Delete"))));
            }
        };
        const platform = select([["instantly", "Instantly"], ["smartlead", "Smartlead"], ["generic", "Other / website tracker"]]);
        const name = h("input", { value: "main", maxlength: 80 });
        const err = h("div", { class: "error-text", role: "alert" });
        const form = h("form", { class: "row" }, field("Platform", platform), field("Name", name), h("button", { class: "btn primary", type: "submit" }, "Create webhook URL"));
        form.addEventListener("submit", async (e) => {
            e.preventDefault();
            err.textContent = "";
            try {
                const r = await api("POST", `${base}/webhooks`, { platform: platform.value, name: name.value });
                const input = h("input", { class: "input", readonly: true, value: r.url, "aria-label": "Webhook URL" });
                clear(created);
                created.append(h("div", { class: "notice" }, h("strong", {}, "Copy this URL now — it is shown only once."), h("div", { class: "copybox" }, input, h("button", { class: "btn", type: "button", onclick: async () => {
                        await navigator.clipboard.writeText(r.url).catch(() => input.select());
                        toast("Copied");
                    } }, "Copy"))));
                load();
            }
            catch (ex) {
                err.textContent = ex.message;
            }
        });
        panel.append(h("div", { class: "card" }, h("p", { class: "muted" }, "Paste the URL into Instantly (Settings → Integrations → Webhooks) or Smartlead (campaign → Webhooks). Replies, clicks, bounces and unsubscribes then update lead scores automatically. Opens are ignored."), form, err, created, h("div", { class: "table-wrap" }, h("table", {}, h("thead", {}, h("tr", {}, ...["Platform", "Name", "Key", "Last event", ""].map((x) => h("th", {}, x)))), list))));
        load();
    }
    // ------------------------------------------------------------ members
    async function members() {
        const list = h("tbody");
        const load = async () => {
            const rows = await api("GET", `${base}/members`);
            clear(list);
            for (const m of rows) {
                const role = select([["admin", "Admin"], ["client", "Client"]], m.role, { "aria-label": `Role of ${m.email}`, disabled: !isAdmin });
                role.addEventListener("change", async () => {
                    try {
                        await api("PATCH", `${base}/members/${m.id}`, { role: role.value });
                        toast("Role updated");
                    }
                    catch (e) {
                        toast(e.message);
                        role.value = m.role;
                    }
                });
                list.append(h("tr", {}, h("td", {}, m.email, m.user_id === me.user.id ? h("span", { class: "sub" }, " (you)") : null), h("td", {}, role), h("td", {}, fmtDate(m.created_at)), isAdmin ? h("td", {}, h("button", { class: "btn small danger", onclick: async () => {
                        if (!confirm(`Remove ${m.email} from this workspace?`))
                            return;
                        try {
                            await api("DELETE", `${base}/members/${m.id}`);
                            load();
                        }
                        catch (e) {
                            toast(e.message);
                        }
                    } }, "Remove")) : h("td", {})));
            }
        };
        const email = h("input", { type: "email", placeholder: "name@company.com", required: true });
        const role = select([["client", "Client — can view leads"], ["admin", "Admin — can manage everything"]]);
        const err = h("div", { class: "error-text", role: "alert" });
        const form = h("form", { class: "row" }, field("Invite by e-mail", email, "grow"), field("Role", role), h("button", { class: "btn primary", type: "submit" }, "Send invite"));
        form.addEventListener("submit", async (e) => {
            e.preventDefault();
            err.textContent = "";
            try {
                const r = await api("POST", `${base}/members`, { email: email.value, role: role.value });
                toast(r.already_member ? "Already a member" : "Invite sent");
                email.value = "";
                load();
            }
            catch (ex) {
                err.textContent = ex.message;
            }
        });
        panel.append(h("div", { class: "card" }, h("p", { class: "muted" }, "Admins can search for leads and change settings. Clients can only see this workspace's leads and export them."), isAdmin ? form : null, err, h("div", { class: "table-wrap" }, h("table", {}, h("thead", {}, h("tr", {}, ...["Person", "Role", "Joined", ""].map((x) => h("th", {}, x)))), list))));
        load();
    }
    // ------------------------------------------------------------ logs
    async function logs() {
        const status = select([["", "All"], ["accepted", "Accepted"], ["duplicate", "Duplicate"], ["rejected", "Rejected"],
            ["ignored", "Ignored"], ["error", "Error"]]);
        const list = h("tbody");
        const load = async () => {
            const rows = await api("GET", `${base}/logs${status.value ? `?status=${status.value}` : ""}`);
            clear(list);
            if (!rows.length)
                list.append(h("tr", {}, h("td", { colspan: 5, class: "muted" }, "Nothing logged yet.")));
            for (const r of rows) {
                list.append(h("tr", {}, h("td", { class: "nowrap" }, fmtDate(r.ingested_at, true)), h("td", {}, r.kind.replace("_", " ")), h("td", {}, sourceLabel(r.source)), h("td", {}, r.status), h("td", { class: "small" }, r.reason ?? "")));
            }
        };
        status.addEventListener("change", load);
        panel.append(h("div", { class: "card" }, h("p", { class: "muted" }, `Every record received from a source, webhook or verification service (last 200 shown). Kept for ${ws.log_retention_days} days. Raw provider data is not stored.`), h("div", { class: "row" }, field("Status", status)), h("div", { class: "table-wrap" }, h("table", {}, h("thead", {}, h("tr", {}, ...["When", "Kind", "Source", "Result", "Details"].map((x) => h("th", {}, x)))), list))));
        load();
    }
    // ------------------------------------------------------------ workspace
    function workspace() {
        const name = h("input", { value: ws.name, maxlength: 120 });
        const country = h("input", { value: ws.default_country ?? "", maxlength: 2, placeholder: "US" });
        const retention = h("input", { type: "number", min: 7, max: 730, value: ws.log_retention_days });
        const err = h("div", { class: "error-text", role: "alert" });
        const form = h("form", { class: "row" }, field("Workspace name", name, "grow"), field("Default country (2 letters)", country), field("Keep data log for (days)", retention), h("button", { class: "btn primary", type: "submit" }, "Save"));
        form.addEventListener("submit", async (e) => {
            e.preventDefault();
            err.textContent = "";
            try {
                await api("PATCH", base, { name: name.value, default_country: country.value || null, log_retention_days: Number(retention.value) });
                toast("Saved");
            }
            catch (ex) {
                err.textContent = ex.message;
            }
        });
        panel.append(h("div", { class: "card" }, h("h2", {}, "This workspace"), form, err));
        if (me.user.is_platform_admin) {
            const newName = h("input", { placeholder: "Client name", maxlength: 120, required: true });
            const err2 = h("div", { class: "error-text", role: "alert" });
            const create = h("form", { class: "row" }, field("New client workspace", newName, "grow"), h("button", { class: "btn", type: "submit" }, "Create workspace"));
            create.addEventListener("submit", async (e) => {
                e.preventDefault();
                err2.textContent = "";
                try {
                    await api("POST", "/api/workspaces", { name: newName.value, default_country: country.value || null });
                    toast("Workspace created. Switch to it at the top to invite the client.");
                    newName.value = "";
                    onWorkspaceCreated();
                }
                catch (ex) {
                    err2.textContent = ex.message;
                }
            });
            panel.append(h("div", { class: "card" }, h("h2", {}, "Client workspaces"), h("p", { class: "muted" }, "Each client gets a separate workspace. Their leads, settings and team are completely separate from yours."), create, err2));
        }
    }
}
function parseValue(metric, operator, raw) {
    if (operator === "exists" || operator === "not_exists")
        return null;
    const text = String(raw ?? "").trim();
    if (operator === "in")
        return text.split(",").map((x) => x.trim()).filter(Boolean);
    if (NUMERIC_METRICS.has(metric))
        return text === "" ? null : Number(text);
    return text;
}
function sessionStorageGet(k) {
    try {
        return sessionStorage.getItem(k);
    }
    catch {
        return null;
    }
}
function sessionStorageSet(k, v) {
    try {
        sessionStorage.setItem(k, v);
    }
    catch { /* ignore */ }
}
