import { ApiError, api, download } from "./api.js";
import { clear, debounce, field, fmtDate, fmtPhone, h, num, safeUrl, select, setWidth, toast } from "./dom.js";
import { EMAIL_STATUS, EVENT, TEMPERATURE, sourceLabel } from "./labels.js";
import type { Job, LeadDetail, LeadRow, Page, SearchReport, Workspace } from "./types.js";

interface Filters {
  niche: string; location: string; min_score: string; max_score: string; temperature: string;
  source: string; email_status: string; q: string; job_id: string;
}

const emptyFilters = (): Filters => ({ niche: "", location: "", min_score: "", max_score: "", temperature: "",
  source: "", email_status: "", q: "", job_id: "" });

export function leadsView(root: HTMLElement, ws: Workspace): () => void {
  const isAdmin = ws.role === "admin";
  const base = `/api/w/${ws.id}`;
  const state = { filters: emptyFilters(), page: 1, pageSize: 25, sort: "score", total: 0,
                  selected: new Set<string>(), jobTimer: 0, alive: true };

  let filterInputs: Record<string, HTMLInputElement | HTMLSelectElement> = {};
  let tempButtons: HTMLButtonElement[] = [];

  // ------------------------------------------------------------ layout
  const searchBox = isAdmin ? buildSearchForm() : null;
  const jobBox = h("div");
  const filterBox = buildFilters();
  const countEl = h("span", { class: "muted" });
  const tbody = h("tbody");
  const emptyEl = h("div", { class: "empty", hidden: true });
  const pageInfo = h("span", { class: "muted small" });
  const prevBtn = h("button", { class: "btn small", onclick: () => { state.page--; loadLeads(); } }, "Previous");
  const nextBtn = h("button", { class: "btn small", onclick: () => { state.page++; loadLeads(); } }, "Next");
  const sizeSel = select([["25", "25 per page"], ["50", "50 per page"], ["100", "100 per page"]], "25",
    { "aria-label": "Rows per page" });
  sizeSel.addEventListener("change", () => { state.pageSize = Number(sizeSel.value); state.page = 1; loadLeads(); });
  const checkAll = h("input", { type: "checkbox", "aria-label": "Select all on this page" });
  const recheckBtn = h("button", { class: "btn", onclick: recheckSelected }, "Find & verify emails");

  const headCells = ["Business", "Niche", "Location", "Website", "Email", "Email Status", "Source", "Score", "Temperature", "Created At"];
  const table = h("table", { class: "leads-table" },
    h("thead", {}, h("tr", {}, isAdmin ? h("th", { class: "cb" }, checkAll) : null, ...headCells.map((c) => h("th", {}, c)))),
    tbody);

  clear(root);
  root.append(h("h1", {}, "Leads"));
  if (searchBox) root.append(searchBox);
  root.append(
    jobBox,
    h("div", { class: "card" }, filterBox),
    h("div", { class: "toolbar" },
      countEl,
      h("div", { class: "actions" },
        isAdmin ? recheckBtn : null,
        h("button", { class: "btn", onclick: exportCsv }, "Export CSV"))),
    h("div", { class: "table-wrap" }, table, emptyEl),
    h("div", { class: "pager" }, sizeSel, prevBtn, pageInfo, nextBtn),
  );

  checkAll.addEventListener("change", () => {
    tbody.querySelectorAll<HTMLTableRowElement>("tr[data-id]").forEach((tr) => {
      const id = tr.dataset.id!;
      if (checkAll.checked) state.selected.add(id); else state.selected.delete(id);
    });
    renderSelection();
  });

  loadJobs();
  loadLeads();
  return () => { state.alive = false; window.clearTimeout(state.jobTimer); };

  // ------------------------------------------------------------ search form
  function buildSearchForm(): HTMLElement {
    const configured = ws.sources.filter((s) => s.configured);
    const niche = h("input", { required: true, maxlength: 120, placeholder: "Dental Clinics", autocomplete: "off" });
    const location = h("input", { required: true, maxlength: 160, placeholder: "New York", autocomplete: "off" });
    const sourceSel = select(ws.sources.map((s) => [s.key, s.configured ? s.label : `${s.label} (not set up)`]),
      configured.find((s) => s.key === "google_maps")?.key ?? configured[0]?.key ?? "");
    ws.sources.forEach((s, i) => { if (!s.configured) (sourceSel.options[i] as HTMLOptionElement).disabled = true; });
    const limit = h("input", { type: "number", min: 1, max: 500, value: 100 });
    const findEmails = h("input", { type: "checkbox", checked: true });
    const err = h("div", { class: "error-text", role: "alert" });
    const btn = h("button", { class: "btn primary", type: "submit" }, "Find Leads");
    const hint = h("div", { class: "muted small" });
    const updateHint = () => {
      const s = ws.sources.find((x) => x.key === sourceSel.value);
      hint.textContent = s ? `${s.label}: niche ${s.niche_hint}; location ${s.location_hint}` : "";
    };
    sourceSel.addEventListener("change", updateHint);
    updateHint();

    const form = h("form", { class: "card search-card", "aria-label": "Find leads" },
      field("Niche", niche), field("Location", location), btn,
      h("details", { class: "more" }, h("summary", {}, "More options"),
        h("div", { class: "row" },
          field("Source", sourceSel), field("How many new leads", limit),
          h("label", { class: "check" }, findEmails, "Find and verify emails")),
        hint),
      h("div", { class: "more" }, err));
    if (!configured.length) {
      err.textContent = "No lead source is set up yet. Add OUTSCRAPER_API_KEY on the server (see the setup guide).";
      btn.disabled = true;
    }
    form.addEventListener("submit", async (e) => {
      e.preventDefault();
      err.textContent = "";
      btn.disabled = true;
      try {
        const res = await api<{ id: string; created: boolean }>("POST", `${base}/searches`, {
          niche: niche.value, location: location.value, source: sourceSel.value, limit: Number(limit.value) || 100,
          find_emails: findEmails.checked, idempotency_key: crypto.randomUUID(),
        });
        toast(`Search started: ${niche.value} in ${location.value}`);
        loadJobs(res.id);
      } catch (ex) {
        err.textContent = (ex as Error).message;
      } finally {
        btn.disabled = false;
      }
    });
    return form;
  }

  // ------------------------------------------------------------ jobs
  async function loadJobs(focusId?: string): Promise<void> {
    if (!state.alive) return;
    window.clearTimeout(state.jobTimer);
    let jobs: Job[] = [];
    try {
      jobs = await api<Job[]>("GET", `${base}/jobs`);
    } catch {
      return;
    }
    const searches = jobs.filter((j) => j.kind === "search");
    const job = (focusId && jobs.find((j) => j.id === focusId)) || searches[0];
    const active = jobs.some((j) => j.status === "queued" || j.status === "running");
    renderJob(job ?? null, jobs);
    if (active) {
      state.jobTimer = window.setTimeout(() => { loadJobs(focusId); loadLeads(); }, 3000);
    }
  }

  function renderJob(job: Job | null, all: Job[]): void {
    clear(jobBox);
    const other = all.find((j) => j.kind !== "search" && (j.status === "queued" || j.status === "running"));
    if (other) {
      const what = other.kind === "rescore" ? "Re-scoring leads with the new rules" : "Finding and verifying emails";
      jobBox.append(h("div", { class: "card job" }, h("span", { class: `status-dot ${other.status}` }),
        h("span", {}, `${what}… ${num(other.processed_count)} done`)));
    }
    if (!job) return;
    const running = job.status === "queued" || job.status === "running";
    const target = job.requested_limit ?? 0;
    const statusText = { queued: "Waiting to start", running: "Running", done: "Finished", failed: "Failed" }[job.status];
    const bar = setWidth(h("i"), target ? (job.new_count / target) * 100 : 0);
    const card = h("div", { class: "card" },
      h("div", { class: "job" },
        h("div", {},
          h("div", { class: "job-title" }, h("span", { class: `status-dot ${job.status}` }),
            `${job.niche} in ${job.location}`),
          h("div", { class: "muted small" }, `${statusText} · ${sourceLabel(job.source ?? "")} · started ${fmtDate(job.created_at, true)}`)),
        h("div", { class: "progress", role: "progressbar", "aria-valuemin": 0, "aria-valuemax": target,
                   "aria-valuenow": job.new_count, "aria-label": "New leads" }, bar),
        h("div", { class: "stats" },
          h("span", {}, h("b", {}, num(job.new_count)), ` / ${num(target)} new`),
          h("span", {}, h("b", {}, num(job.found_count)), " places checked"),
          h("span", {}, h("b", {}, num(job.duplicate_count)), " duplicates"),
          h("span", {}, h("b", {}, num(job.emails_found_count)), " emails found"),
          h("span", {}, h("b", {}, num(job.emails_verified_count)), " verified")),
        !running ? h("button", { class: "btn small", onclick: () => {
          state.filters = { ...emptyFilters(), job_id: job.id }; state.page = 1; syncFilterInputs(); loadLeads();
        } }, "Show these leads") : null),
      job.status === "failed" ? h("p", { class: "error-text" }, job.error ?? "The search failed.") : null);
    if (job.status === "done" && job.report && "places_seen" in job.report) {
      card.append(renderReport(job.report as SearchReport));
    }
    jobBox.append(card);
  }

  function renderReport(r: SearchReport): HTMLElement {
    const dl = (rows: [string, number | string][]) =>
      h("dl", {}, ...rows.flatMap(([k, v]) => [h("dt", {}, k), h("dd", {}, typeof v === "number" ? num(v) : v)]));
    const by = r.leads_by_best_email_status || {};
    const found = Object.entries(r.emails_found_by || {}).map(([k, v]) => [sourceLabel(k), v] as [string, number]);
    const details = h("details", {},
      h("summary", {}, `Report: ${num(r.new_leads)} new leads, ${num(r.verified_leads)} with a verified email`),
      h("div", { class: "report" },
        h("section", {}, h("h4", {}, "Leads"), h("div", { class: "big" }, num(r.new_leads)),
          dl([["Places checked on Google Maps", r.places_seen], ["Duplicates skipped", r.duplicates],
              ["Permanently closed (skipped)", r.rejected.permanently_closed],
              ["Not matching the niche (skipped)", r.rejected.not_relevant],
              ["Target reached", r.target_reached ? "Yes" : "No — Google Maps had no more results"]])),
        h("section", {}, h("h4", {}, "Verified email"), h("div", { class: "big" }, num(r.verified_leads)),
          dl([["Leads with any email", r.leads_with_email], ["Website, but no email published", r.leads_website_but_no_email],
              ["No website", r.leads_without_website], ["Only a social media page", r.leads_with_social_link_only],
              ["Leads with a phone number", r.leads_with_phone]])),
        h("section", {}, h("h4", {}, "Best email per lead"),
          dl(["verified", "likely_valid", "risky", "unknown", "invalid", "suppressed", "unverified"]
            .filter((k) => by[k]).map((k) => [EMAIL_STATUS[k], by[k]] as [string, number]))),
        h("section", {}, h("h4", {}, "Verification failures (per email)"),
          dl([["Invalid (would bounce)", r.verification_failures.invalid],
              ["Risky (catch-all domain)", r.verification_failures.risky_catch_all],
              ["Unknown (server did not answer)", r.verification_failures.unknown],
              ["Verification service errors", r.verification_failures.provider_errors],
              ["Verification credits used", r.verification_credits_used]])),
        found.length ? h("section", {}, h("h4", {}, "Where emails were found"), dl(found)) : null,
        r.errors?.length || r.source_error ? h("section", {}, h("h4", {}, "Problems"),
          r.source_error ? h("p", { class: "error-text" }, r.source_error) : null,
          h("ul", { class: "list small" }, ...(r.errors || []).slice(0, 10).map((e) => h("li", {}, e.reason)))) : null));
    return details;
  }

  // ------------------------------------------------------------ filters
  function buildFilters(): HTMLElement {
    const nicheList = h("datalist", { id: "niche-options" });
    api<{ niches: string[] }>("GET", `${base}/facets`).then((f) => {
      f.niches.forEach((n) => nicheList.append(h("option", { value: n })));
    }).catch(() => undefined);
    const niche = h("input", { list: "niche-options", placeholder: "Any", maxlength: 120 });
    const location = h("input", { placeholder: "City, state or ZIP", maxlength: 160 });
    const minScore = h("input", { type: "number", min: 0, max: 100, placeholder: "0", "aria-label": "Minimum score" });
    const maxScore = h("input", { type: "number", min: 0, max: 100, placeholder: "100", "aria-label": "Maximum score" });
    const source = select([["", "All sources"], ...ws.sources.map((s) => [s.key, s.label] as [string, string])]);
    const status = select([["", "Any"], ...["verified", "likely_valid", "risky", "unknown", "invalid", "suppressed", "unverified", "none"]
      .map((k) => [k, EMAIL_STATUS[k]] as [string, string])]);
    const q = h("input", { type: "search", placeholder: "Name, domain, email, phone", maxlength: 120 });
    filterInputs = { niche, location, min_score: minScore, max_score: maxScore, source, email_status: status, q };
    const seg = h("div", { class: "segmented", role: "group", "aria-label": "Temperature" });
    tempButtons = [["", "All"], ["cold", "Cold"], ["warm", "Warm"], ["hot", "Hot"]].map(([v, label]) => {
      const b = h("button", { type: "button", "data-v": v, "aria-pressed": v === "" ? "true" : "false" }, label);
      b.addEventListener("click", () => { state.filters.temperature = v; state.page = 1; syncFilterInputs(); loadLeads(); });
      seg.append(b);
      return b;
    });
    const onInput = debounce(() => {
      for (const [k, el] of Object.entries(filterInputs)) (state.filters as any)[k] = el.value.trim();
      state.page = 1;
      loadLeads();
    }, 300);
    Object.values(filterInputs).forEach((el) => el.addEventListener(el.tagName === "SELECT" ? "change" : "input", onInput));
    const reset = h("button", { class: "btn", type: "button", onclick: () => {
      state.filters = emptyFilters(); state.page = 1; syncFilterInputs(); loadLeads();
    } }, "Clear filters");
    return h("div", { class: "filters" },
      field("Niche", niche), field("Location", location),
      field("Score", h("div", { class: "score-range" }, minScore, maxScore)),
      h("div", { class: "field temp-field" }, h("span", {}, "Temperature"), h("div", {}, seg)),
      field("Source", source), field("Email status", status), field("Search", q), reset, nicheList);
  }

  function syncFilterInputs(): void {
    for (const [k, el] of Object.entries(filterInputs)) el.value = (state.filters as any)[k] ?? "";
    tempButtons.forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.v === state.filters.temperature)));
  }

  function query(extra: Record<string, string> = {}): string {
    const p = new URLSearchParams();
    for (const [k, v] of Object.entries(state.filters)) if (v) p.set(k, v);
    p.set("sort", state.sort);
    for (const [k, v] of Object.entries(extra)) p.set(k, v);
    return p.toString();
  }

  // ------------------------------------------------------------ table
  async function loadLeads(): Promise<void> {
    if (!state.alive) return;
    let data: Page<LeadRow>;
    try {
      data = await api<Page<LeadRow>>("GET", `${base}/leads?${query({ page: String(state.page), page_size: String(state.pageSize) })}`);
    } catch (e) {
      if ((e as ApiError).status !== 401) toast((e as Error).message);
      return;
    }
    state.total = data.total;
    const pages = Math.max(1, Math.ceil(data.total / state.pageSize));
    if (state.page > pages) { state.page = pages; return loadLeads(); }
    clear(tbody);
    for (const lead of data.items) tbody.append(row(lead));
    const filtered = Object.values(state.filters).some(Boolean);
    emptyEl.hidden = data.items.length > 0;
    clear(emptyEl);
    if (!data.items.length) {
      emptyEl.append(filtered
        ? h("div", {}, h("strong", {}, "No leads match these filters"), "Clear a filter or lower the minimum score.")
        : h("div", {}, h("strong", {}, "No leads yet"),
            isAdmin ? "Type a niche and a location above, then press Find Leads." : "Your team has not added leads yet."));
    }
    countEl.textContent = `${num(data.total)} lead${data.total === 1 ? "" : "s"}${state.filters.job_id ? " from the selected search" : ""}`;
    pageInfo.textContent = `Page ${state.page} of ${pages}`;
    prevBtn.disabled = state.page <= 1;
    nextBtn.disabled = state.page >= pages;
    renderSelection();
  }

  function row(l: LeadRow): HTMLTableRowElement {
    const site = safeUrl(l.website);
    const where = [l.city, l.state].filter(Boolean).join(", ") || l.location_query || "";
    const cb = isAdmin ? h("input", { type: "checkbox", "aria-label": `Select ${l.business_name}` }) : null;
    if (cb) {
      cb.checked = state.selected.has(l.id);
      cb.addEventListener("click", (e) => e.stopPropagation());
      cb.addEventListener("change", () => { if (cb.checked) state.selected.add(l.id); else state.selected.delete(l.id); renderSelection(); });
    }
    const tr = h("tr", { "data-id": l.id, tabindex: 0 },
      cb ? h("td", { class: "cb" }, cb) : null,
      h("td", {}, h("div", { class: "name" }, l.business_name), l.phone ? h("div", { class: "sub nowrap" }, fmtPhone(l.phone)) : null),
      h("td", {}, l.niche ?? ""),
      h("td", {}, where),
      h("td", { class: "trunc" }, site ? h("a", { href: site, target: "_blank", rel: "noopener noreferrer",
        onclick: (e: Event) => e.stopPropagation() }, l.domain ?? site.replace(/^https?:\/\//, "")) : h("span", { class: "muted" }, "None")),
      h("td", { class: "trunc" }, l.primary_email ?? h("span", { class: "muted" }, "—")),
      h("td", {}, statusChip(l.primary_email_status ?? "none")),
      h("td", {}, h("span", { class: "tag" }, sourceLabel(l.source))),
      h("td", {}, scoreGauge(l.score, l.temperature)),
      h("td", {}, h("span", { class: `temp ${l.temperature}` }, TEMPERATURE[l.temperature]),
        l.do_not_contact ? h("div", { class: "sub" }, "Do not contact") : null),
      h("td", { class: "nowrap" }, fmtDate(l.created_at)));
    tr.classList.toggle("selected", state.selected.has(l.id));
    const open = () => openDrawer(l.id);
    tr.addEventListener("click", open);
    tr.addEventListener("keydown", (e) => { if ((e as KeyboardEvent).key === "Enter") open(); });
    return tr;
  }

  function renderSelection(): void {
    tbody.querySelectorAll<HTMLTableRowElement>("tr[data-id]").forEach((tr) =>
      tr.classList.toggle("selected", state.selected.has(tr.dataset.id!)));
    const ids = Array.from(tbody.querySelectorAll<HTMLTableRowElement>("tr[data-id]")).map((tr) => tr.dataset.id!);
    checkAll.checked = ids.length > 0 && ids.every((id) => state.selected.has(id));
    recheckBtn.textContent = state.selected.size ? `Find & verify emails (${state.selected.size})` : "Find & verify emails";
  }

  async function recheckSelected(): Promise<void> {
    const body = state.selected.size
      ? { lead_ids: Array.from(state.selected) }
      : { filters: Object.fromEntries(Object.entries(state.filters).filter(([, v]) => v)) };
    if (!state.selected.size && !confirm(`Find and verify emails again for all ${state.total} leads matching these filters? This uses verification credits.`)) return;
    try {
      const res = await api<{ leads: number }>("POST", `${base}/email-checks`, body);
      toast(`Checking emails for ${res.leads} lead${res.leads === 1 ? "" : "s"}`);
      state.selected.clear();
      loadJobs();
    } catch (e) {
      toast((e as Error).message);
    }
  }

  async function exportCsv(): Promise<void> {
    try {
      await download(`${base}/leads/export.csv?${query()}`, `leads-${new Date().toISOString().slice(0, 10)}.csv`);
    } catch (e) {
      toast((e as Error).message);
    }
  }

  // ------------------------------------------------------------ drawer
  async function openDrawer(id: string): Promise<void> {
    let lead: LeadDetail;
    try {
      lead = await api<LeadDetail>("GET", `${base}/leads/${id}`);
    } catch (e) {
      toast((e as Error).message);
      return;
    }
    document.querySelector(".drawer")?.remove();
    const site = safeUrl(lead.website);
    const maps = lead.sources.map((s) => safeUrl(s.reference?.maps_url)).find(Boolean);
    const close = h("button", { class: "close", "aria-label": "Close" }, "×");
    const drawer = h("aside", { class: "drawer", role: "dialog", "aria-label": `Lead: ${lead.business_name}` },
      close,
      h("h2", {}, lead.business_name),
      h("div", { class: "sub" }, [lead.category, lead.niche].filter(Boolean).join(" · ")),
      h("div", { class: "row" }, scoreGauge(lead.score, lead.temperature),
        h("span", { class: `temp ${lead.temperature}` }, TEMPERATURE[lead.temperature]),
        lead.do_not_contact ? h("span", { class: "chip suppressed" }, "Do not contact") : null),
      h("dl", { class: "kv" },
        h("dt", {}, "Website"), h("dd", {}, site ? h("a", { href: site, target: "_blank", rel: "noopener noreferrer" }, lead.website!) : "None"),
        h("dt", {}, "Phone"), h("dd", {}, lead.phone ? fmtPhone(lead.phone) : "—"),
        h("dt", {}, "Address"), h("dd", {}, lead.address ?? "—"),
        h("dt", {}, "Rating"), h("dd", {}, lead.rating !== null ? `${lead.rating} (${num(lead.reviews_count)} reviews)` : "—"),
        maps ? h("dt", {}, "Map") : null, maps ? h("dd", {}, h("a", { href: maps, target: "_blank", rel: "noopener noreferrer" }, "Open in Google Maps")) : null,
        h("dt", {}, "Added"), h("dd", {}, fmtDate(lead.created_at, true))),
      h("h3", {}, "Why this score"),
      lead.score_breakdown.length
        ? h("ul", { class: "list breakdown" }, ...lead.score_breakdown.map((b) => h("li", {}, h("span", {}, b.rule), h("b", {}, b.points > 0 ? `+${b.points}` : String(b.points)))))
        : h("p", { class: "muted" }, "No scoring rule matched."),
      h("h3", {}, "Emails"),
      lead.emails.length
        ? h("ul", { class: "list" }, ...lead.emails.map((e) => h("li", {},
            h("div", {}, e.email, " ", statusChip(e.status), e.is_primary ? h("span", { class: "sub" }, " · used for outreach") : null),
            h("div", { class: "sub" }, `Found on ${sourceLabel(e.found_by)}${e.confidence ? ` (${e.confidence}% confidence)` : ""}` +
              `${e.is_role ? " · shared inbox" : ""}${e.verified_by ? ` · checked by ${e.verified_by}${e.status_reason ? `: ${e.status_reason}` : ""}` : ""}`))))
        : h("p", { class: "muted" }, !lead.domain ? "No business website, so there was nowhere to look for an email."
            : lead.emails_checked_at ? "No email is published on the website or known to the email finder." : "Not checked yet."),
      lead.verifications.length ? h("details", {}, h("summary", { class: "small" }, "Verification history"),
        h("ul", { class: "list small" }, ...lead.verifications.map((v) => h("li", {},
          `${fmtDate(v.checked_at, true)} · ${v.email} · ${v.provider}: ${EMAIL_STATUS[v.status] ?? v.status}${v.reason ? ` (${v.reason})` : ""}`)))) : null,
      h("h3", {}, "Engagement"),
      lead.events.length
        ? h("ul", { class: "list" }, ...lead.events.map((e) => h("li", {}, EVENT[e.event_type] ?? e.event_type,
            h("div", { class: "sub" }, `${fmtDate(e.occurred_at, true)} · ${e.platform}${e.email ? ` · ${e.email}` : ""}`))))
        : h("p", { class: "muted" }, "No replies, clicks or visits yet. These arrive from Instantly/Smartlead webhooks."),
      h("h3", {}, "Sources"),
      h("ul", { class: "list" }, ...lead.sources.map((s) => h("li", {}, sourceLabel(s.source),
        h("div", { class: "sub" }, `${s.niche ?? ""}${s.location_query ? ` in ${s.location_query}` : ""} · ${fmtDate(s.first_seen_at)}`)))),
      lead.duplicates_merged.length ? h("div", {}, h("h3", {}, "Duplicates merged into this lead"),
        h("ul", { class: "list" }, ...lead.duplicates_merged.map((d) => h("li", {}, `Same ${d.matched_kind.replace("_", " ")}: ${d.matched_value}`,
          h("div", { class: "sub" }, `${sourceLabel(d.source)} · ${fmtDate(d.created_at)}`))))) : null,
      isAdmin ? h("div", { class: "drawer-actions" },
        h("button", { class: "btn", onclick: async () => {
          await api("POST", `${base}/email-checks`, { lead_ids: [lead.id], force: true });
          toast("Checking emails again"); loadJobs();
        } }, "Check emails again"),
        h("button", { class: "btn", onclick: async () => {
          await api("PATCH", `${base}/leads/${lead.id}`, { do_not_contact: !lead.do_not_contact });
          toast(lead.do_not_contact ? "Lead can be contacted again" : "Marked as do not contact");
          loadLeads(); openDrawer(lead.id);
        } }, lead.do_not_contact ? "Allow contact" : "Mark do not contact"),
        h("button", { class: "btn danger", onclick: async () => {
          if (!confirm(`Delete ${lead.business_name}? This cannot be undone.`)) return;
          await api("DELETE", `${base}/leads/${lead.id}`);
          drawer.remove(); toast("Lead deleted"); loadLeads();
        } }, "Delete lead")) : null);
    const onKey = (e: KeyboardEvent) => { if (e.key === "Escape") shut(); };
    const shut = () => { drawer.remove(); document.removeEventListener("keydown", onKey); };
    close.addEventListener("click", shut);
    document.addEventListener("keydown", onKey);
    document.body.append(drawer);
    close.focus();
  }
}

export function statusChip(status: string): HTMLElement {
  return h("span", { class: `chip ${status}` }, EMAIL_STATUS[status] ?? status);
}

export function scoreGauge(score: number, temp: string): HTMLElement {
  const fill = setWidth(h("i"), score);
  return h("div", { class: `score ${temp}`, title: `Score ${score} of 100` }, h("div", { class: "bar" }, fill), h("b", {}, String(score)));
}

