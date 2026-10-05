// Tiny DOM helpers. Text is always set with textContent (no innerHTML), so
// data from the database can never inject markup.
export function h(tag, attrs = {}, ...children) {
    const el = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs)) {
        if (v === null || v === undefined || v === false)
            continue;
        if (k.startsWith("on") && typeof v === "function") {
            el.addEventListener(k.slice(2).toLowerCase(), v);
        }
        else if (k === "class") {
            el.className = String(v);
        }
        else if (v === true) {
            el.setAttribute(k, "");
        }
        else {
            el.setAttribute(k, String(v));
        }
    }
    append(el, children);
    return el;
}
export function append(el, children) {
    for (const c of children.flat()) {
        if (c === null || c === undefined || c === false)
            continue;
        el.append(c instanceof Node ? c : document.createTextNode(String(c)));
    }
}
export function clear(el) {
    while (el.firstChild)
        el.removeChild(el.firstChild);
}
export function $(sel, root = document) {
    const el = root.querySelector(sel);
    if (!el)
        throw new Error(`Missing element ${sel}`);
    return el;
}
let toastTimer = 0;
export function toast(message) {
    const t = document.getElementById("toast");
    if (!t)
        return;
    t.textContent = message;
    t.classList.add("show");
    window.clearTimeout(toastTimer);
    toastTimer = window.setTimeout(() => t.classList.remove("show"), 3200);
}
export function fmtDate(iso, withTime = false) {
    if (!iso)
        return "";
    const d = new Date(iso);
    if (Number.isNaN(d.getTime()))
        return "";
    return withTime ? d.toLocaleString() : d.toLocaleDateString();
}
export function num(n) {
    return n === null || n === undefined ? "0" : n.toLocaleString();
}
export function safeUrl(u) {
    return u && /^https?:\/\//i.test(u) ? u : null;
}
export function setWidth(el, pct) {
    el.style.setProperty("--w", `${Math.max(0, Math.min(100, pct))}%`);
    return el;
}
export function field(label, control, extraClass = "") {
    return h("label", { class: `field ${extraClass}` }, h("span", {}, label), control);
}
export function select(options, value = "", attrs = {}) {
    const s = h("select", attrs);
    for (const [v, label] of options) {
        const o = h("option", { value: v }, label);
        if (v === value)
            o.selected = true;
        s.append(o);
    }
    return s;
}
export function debounce(fn, ms) {
    let t = 0;
    return ((...args) => {
        window.clearTimeout(t);
        t = window.setTimeout(() => fn(...args), ms);
    });
}
/** +12125550101 -> (212) 555-0101 for US/Canada; other numbers shown as stored. */
export function fmtPhone(p) {
    const m = /^\+1(\d{3})(\d{3})(\d{4})$/.exec(p);
    return m ? `(${m[1]}) ${m[2]}-${m[3]}` : p;
}
