// Builds the page out of nodes. Text from the database only ever becomes text, never markup.
import { label, tone } from "./labels.js";

const SVG = "http://www.w3.org/2000/svg";
const SVG_TAGS = new Set(["svg", "path", "line", "rect", "g", "text"]);

export function h(tag, attrs, ...children) {
  const el = SVG_TAGS.has(tag) ? document.createElementNS(SVG, tag) : document.createElement(tag);
  for (const [k, v] of Object.entries(attrs ?? {})) {
    if (v === undefined || v === null || v === false) continue;
    if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (k === "href") { const u = safeUrl(v); if (u) el.setAttribute("href", u); }
    else el.setAttribute(k, v === true ? "" : v);
  }
  el.append(...children.flat(Infinity).filter((c) => c !== null && c !== undefined && c !== false).map((c) => (c instanceof Node ? c : String(c))));
  return el;
}

// Only web addresses and places inside the panel. Everything else, such as javascript:, is dropped.
export function safeUrl(u) {
  if (typeof u !== "string") return null;
  if (u.startsWith("#/") || u === "#") return u;
  try { return ["https:", "http:"].includes(new URL(u).protocol) ? u : null; } catch { return null; }
}
export const out = (url, text, cls) => (safeUrl(url) ? h("a", { href: url, target: "_blank", rel: "noopener noreferrer", class: cls }, text, icon("out")) : null);

const ICONS = {
  home: "M3 11 12 4l9 7v9h-6v-6H9v6H3z", list: "M4 6h16M4 12h16M4 18h10", hand: "M12 3 2 20h20zM12 10v4M12 17v.5", building: "M5 21V4h9v17M14 9h5v12M8 8h3M8 12h3M8 16h3M3 21h18",
  motor: "M12 9a3 3 0 1 0 0 6 3 3 0 0 0 0-6zM12 2v4M12 18v4M2 12h4M18 12h4M5 5l2.8 2.8M16.2 16.2 19 19M19 5l-2.8 2.8M7.8 16.2 5 19", file: "M6 3h8l4 4v14H6zM14 3v4h4M9 12h6M9 16h6",
  out: "M9 5H5v14h14v-4M13 5h6v6M19 5l-9 9", refresh: "M20 11a8 8 0 1 0-2.3 6M20 5v6h-6", exit: "M10 4H5v16h5M15 8l4 4-4 4M19 12H9", moon: "M20 14A8 8 0 0 1 10 4a8 8 0 1 0 10 10z", back: "M15 5l-7 7 7 7",
  good: "M5 12.5 10 17 19 7", warn: "M12 4 2.5 20h19zM12 10v4.5M12 17v.3", bad: "M6 6l12 12M18 6 6 18", wait: "M12 7v5l3 2M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18z", none: "M6 12h12",
};
export const icon = (name) => h("svg", { viewBox: "0 0 24 24", class: "i", "aria-hidden": "true" }, h("path", { d: ICONS[name] }));

export const badge = (code, text = label(code)) => { const t = tone(code); return h("span", { class: `badge ${t}` }, icon(t), text); };
export const access = (code) => badge(code, code === "OK" ? "Erişiliyor" : label(code));
export const world = (w) => (w ? h("span", { class: `world ${w === "REAL" ? "real" : "sim"}` }, w === "REAL" ? "Gerçek" : "Simülasyon") : null);

const TZ = "Europe/Istanbul";
const full = new Intl.DateTimeFormat("tr-TR", { timeZone: TZ, day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
const dayOnly = new Intl.DateTimeFormat("tr-TR", { timeZone: TZ, day: "numeric", month: "short", year: "numeric" });
const clock = new Intl.DateTimeFormat("tr-TR", { timeZone: TZ, hour: "2-digit", minute: "2-digit" });
const number = new Intl.NumberFormat("tr-TR");
export const when = (t) => (t ? h("time", { datetime: new Date(t).toISOString() }, full.format(new Date(t))) : "Yok");
export const day = (t) => (t ? dayOnly.format(new Date(t)) : "Yok");
export const hour = (t) => clock.format(new Date(t));
export const num = (n) => (n === null || n === undefined ? "Yok" : number.format(n));
export const size = (b) => (!b ? "0 MB" : b < 100_000 ? `${number.format(Math.round(b / 1000))} KB` : `${new Intl.NumberFormat("tr-TR", { maximumFractionDigits: 2 }).format(b / 1e6)} MB`);
export const seconds = (s) => (s === null || s === undefined ? "Yok" : s < 1 ? "1 sn'den kısa" : s < 90 ? `${s} sn` : `${Math.round(s / 60)} dk`);

export const card = (title, ...body) => h("section", { class: "card" }, title && h("h2", {}, title), ...body);
export const note = (...text) => h("p", { class: "note" }, ...text);
export const empty = (text) => h("p", { class: "empty" }, text);
export const facts = (...pairs) => h("dl", { class: "facts" }, pairs.filter(Boolean).map(([k, v]) => h("div", {}, h("dt", {}, k), h("dd", {}, v ?? "Yok"))));

// A table on a wide screen, one block per row on a phone (the header text stands before each value; `wide` columns stay out there).
export function table(columns, rows, { link, none = "Kayıt yok." } = {}) {
  if (!rows.length) return empty(none);
  return h("div", { class: "scroll" }, h("table", {},
    h("thead", {}, h("tr", {}, columns.map((c) => h("th", { scope: "col", class: c.num && "num" }, c.head)))),
    h("tbody", {}, rows.map((r) => h("tr", {}, columns.map((c, i) => {
      const v = c.cell(r);
      return h("td", { "data-head": c.head, class: [i === 0 && "lead", c.num && "num", c.wide && "wide"].filter(Boolean).join(" ") || null }, i === 0 && link ? h("a", { href: link(r) }, v) : v ?? "Yok");
    }))))));
}

export const select = (name, title, options, value, onchange) => h("label", { class: "field" }, h("span", {}, title),
  h("select", { name, onchange }, options.map(([v, t]) => h("option", { value: v, selected: v === (value ?? "") }, t))));
