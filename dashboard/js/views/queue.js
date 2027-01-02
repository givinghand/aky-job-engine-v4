// The postings: one table to find them and to apply from, with filters that work on the whole list.
import { card, h, note, num, out, when } from "../ui.js";
import { step } from "./actions.js";
import { AREAS, CATEGORIES, CHANNELS, DOC, EMPLOYMENT, MODELS, REGIONS, SECTORS, SENIORITY, SIDES, age, applicationButtons, applicationStatus, applied, applyLink, button,
  copyLetter, countryName, dayOf, docState, download, model, needsOwner, offerButton, pill, postingStatus, published, saveBytes, sourceName, suitable } from "../posting.js";

const PAGE = 50;
const VIEWS = [
  ["apply", "Başvurulacaklar", (j) => suitable(j) && j.application_status === "NOT_APPLIED" && !j.reply],
  ["applied", "Başvurulanlar", applied],
  ["review", "İnceleme bekleyen", (j) => j.status === "REVIEW_REQUIRED" && j.application_status === "NOT_APPLIED"],
  ["all", "Tüm ilanlar", () => true],
];

// Turkish lower case turns the I of "Industrial" into a dotless ı, which nobody types for it: both count as i.
const text = (v) => String(v).toLocaleLowerCase("tr-TR").replaceAll("ı", "i");
const daysSince = (t) => (Date.now() - Date.parse(t)) / 86_400_000;

function place(j) {
  const out_ = [];
  if (j.country === "TR") out_.push("Türkiye");
  else if (j.country) out_.push("Yurt dışı");
  else if (!j.region) out_.push("Lokasyonu belirsiz");
  if (/[iİ]stanbul/.test(`${j.city ?? ""} ${j.location ?? ""}`)) out_.push("İstanbul");
  return out_.length ? out_ : ["Lokasyonu belirsiz"];
}
const docs = (j) => {
  const both = [docState(j, "cv"), docState(j, "cover")];
  if (both.includes("UNVERIFIED")) return "Doğrulanamadı";
  if (both.includes("REBUILDING")) return "Yeniden üretiliyor";
  return both.every((s) => s === "READY") ? "Doğrulama için hazır" : "Belge eksik";
};

// [key, title, values of a posting, names]. Values picked in one group widen it, the groups narrow each other.
const FACETS = [
  ["place", "Konum", place],
  ["country", "Ülke", (j) => countryName(j.country) ?? "Belirsiz"],
  ["city", "Şehir", (j) => j.city ?? "Belirsiz"],
  ["region", "Bölge", (j) => REGIONS[j.region] ?? "Belirsiz"],
  ["side", "İstanbul yakası", (j) => SIDES[j.city_side] ?? "Belirtilmemiş"],
  ["model", "Çalışma modeli", (j) => MODELS[j.work_model] ?? "Belirsiz"],
  ["area", "Çalışma alanı", (j) => (j.areas.length ? j.areas.map((a) => AREAS[a] ?? a) : "Belirsiz")],
  ["sector", "Sektör", (j) => (j.sectors.length ? j.sectors.map((s) => SECTORS[s] ?? s) : "Belirsiz")],
  ["seniority", "Kıdem", (j) => SENIORITY[j.seniority] ?? j.seniority],
  ["posting", "İlan durumu", (j) => postingStatus(j)[0]],
  ["application", "Başvuru durumu", (j) => applicationStatus(j)[0]],
  ["channel", "Başvuru kanalı", (j) => CHANNELS[j.channel] ?? "Belirsiz"],
  ["source", "Kaynak", sourceName],
  ["company", "Şirket", (j) => j.company],
  ["salary", "Maaş bilgisi", (j) => (j.salary ? "İlanda yazıyor" : "Belirtilmemiş")],
  ["employment", "İstihdam türü", (j) => EMPLOYMENT[j.employment_type] ?? "Belirtilmemiş"],
  ["cv", "CV durumu", (j) => DOC[docState(j, "cv")][0]],
  ["cover", "Ön yazı durumu", (j) => DOC[docState(j, "cover")][0]],
  ["docs", "Belge doğrulama", docs],
];
const NUMBERS = [
  ["min", "En düşük uyum puanı", [["60", "60+"], ["70", "70+"], ["75", "75+"], ["80", "80+"], ["90", "90+"]], (j, v) => j.score >= Number(v)],
  ["published", "Yayın tarihi", [["1", "Son 24 saat"], ["3", "Son 3 gün"], ["7", "Son 7 gün"], ["14", "Son 14 gün"], ["30", "Son 30 gün"], ["90", "Son 90 gün"], ["older", "Daha eski"], ["unknown", "Bilinmiyor"]],
    (j, v) => (v === "unknown" ? !j.published_at : Boolean(j.published_at) && (v === "older" ? daysSince(j.published_at) > 90 : daysSince(j.published_at) <= Number(v)))],
  ["found", "Bulunma tarihi", [["1", "Son 24 saat"], ["3", "Son 3 gün"], ["7", "Son 7 gün"], ["14", "Son 14 gün"], ["30", "Son 30 gün"]], (j, v) => Boolean(j.first_seen_at) && daysSince(j.first_seen_at) <= Number(v)],
];
const ONLY = [["new", "Bugün bulunan", (j) => j.is_new], ["action", "Müdahale gerekli", needsOwner]];

const by = (get, dir) => (a, b) => {
  const [x, y] = [get(a), get(b)];
  if (!x || !y) return x ? -1 : y ? 1 : 0; // an unknown date stands last in both directions
  return dir * x.localeCompare(y, "tr");
};
const SORTS = [
  ["score", "En yüksek uyum", (a, b) => (b.score ?? -1) - (a.score ?? -1) || by((j) => j.first_seen_at, -1)(a, b)],
  ["new", "Yayın: yeni → eski", by((j) => j.published_at, -1)],
  ["old", "Yayın: eski → yeni", by((j) => j.published_at, 1)],
  ["found", "Bulunma: yeni → eski", by((j) => j.first_seen_at, -1)],
  ["company", "Şirket adı", by((j) => j.company, 1)],
  ["title", "Pozisyon adı", by((j) => j.title, 1)],
];

// Filters live in this browser only. Names of companies and cities and what was typed are data, so they are not kept.
const STORE = "aky-panel-filters-v2";
const empty = () => ({ view: "apply", cat: "", on: {}, only: {}, q: "", min: "", published: "", found: "", sort: "score" });
let state = null;
function load() {
  if (state) return state;
  try { state = { ...empty(), ...JSON.parse(localStorage.getItem(STORE)) }; } catch { state = empty(); }
  return state;
}
function keep(f) {
  try {
    const { company: _c, city: _y, ...on } = f.on;
    const kept = JSON.stringify({ ...f, q: "", on });
    kept === JSON.stringify(empty()) ? localStorage.removeItem(STORE) : localStorage.setItem(STORE, kept);
  } catch { /* private mode: not remembered */ }
}

export function filtered(items, f, { view = true } = {}) {
  const q = text(f.q).trim(), in_ = VIEWS.find(([k]) => k === f.view)?.[2] ?? VIEWS[0][2];
  return items.filter((j) => (!view || in_(j))
    && (!f.cat || j.category === f.cat)
    && (!q || text(`${j.company} ${j.title} ${j.location ?? ""} ${j.city ?? ""}`).includes(q))
    && FACETS.every(([k, , get]) => !f.on[k]?.length || [get(j)].flat().some((v) => f.on[k].includes(v)))
    && NUMBERS.every(([k, , , is]) => !f[k] || is(j, f[k]))
    && ONLY.every(([k, , is]) => !f.only[k] || is(j)));
}

const CSV = [["Uyum", (j) => j.score], ["Şirket", (j) => j.company], ["Pozisyon", (j) => j.title], ["Ülke", (j) => countryName(j.country)], ["Şehir", (j) => j.city ?? j.location],
  ["Çalışma alanı", (j) => j.areas.map((a) => AREAS[a] ?? a).join(", ")], ["Kıdem", (j) => SENIORITY[j.seniority]], ["İlandaki maaş", (j) => j.salary], ["Çalışma modeli", (j) => MODELS[j.work_model]],
  ["İlan durumu", (j) => postingStatus(j)[0]], ["Başvuru durumu", (j) => applicationStatus(j)[0]], ["Yayın tarihi", published], ["Bulunma", (j) => (j.first_seen_at ?? "").slice(0, 10)],
  ["Kaynak", sourceName], ["İlan bağlantısı", (j) => j.url], ["CV", (j) => DOC[docState(j, "cv")][0]], ["Ön yazı", (j) => DOC[docState(j, "cover")][0]]];
// A cell that a spreadsheet would run as a formula gets a quote mark in front.
export const csv = (rows) => "\uFEFF" + [CSV.map((c) => c[0]), ...rows.map((j) => CSV.map((c) => c[1](j)))]
  .map((r) => r.map((v) => { const t = String(v ?? ""); return `"${(/^[=+\-@\t\r]/.test(t) ? "'" + t : t).replaceAll('"', '""')}"`; }).join(";")).join("\r\n");

const HEAD = ["Pozisyon ve şirket", "Konum ve model", "Alan ve kıdem", "Uyum", "İlan ve başvuru durumu", "Yayın ve bulunma", "Belgeler (PDF)", "Başvuru"];
const cell = (i, cls, ...body) => h("td", { class: cls, "data-head": HEAD[i] }, ...body);

function documents(api, j) {
  const line = (kind, name) => {
    const [title, tone] = DOC[docState(j, kind)];
    return h("small", {}, `${name}: `, h("span", { class: `tone ${tone}` }, title));
  };
  return h("div", { class: "docs" },
    h("div", { class: "row" },
      download(api, j, "cv", "CV", { "aria-label": `CV PDF indir: ${j.title}` }),
      download(api, j, "cover", "Ön yazı", { "aria-label": `Ön yazı PDF indir: ${j.title}` }),
      copyLetter(api, j, "Kopyala", { "aria-label": `Ön yazı metnini kopyala: ${j.title}` }),
      j.drafts_ready && h("a", { class: "plain", href: `#/ilan/${j.job_id}?bolum=eposta`, "aria-label": `E-posta taslağını aç: ${j.title}` }, "E-posta")),
    line("cv", "CV"), line("cover", "Ön yazı"));
}

function row(api, j) {
  const [posting, postingTone, why] = postingStatus(j), [application, tone] = applicationStatus(j);
  const country = countryName(j.country);
  return h("tr", { "data-job": String(j.job_id) },
    cell(0, "lead", h("a", { class: "title", href: `#/ilan/${j.job_id}` }, j.title), h("div", { class: "who" }, j.company, j.is_new && h("span", { class: "badge wait" }, "Yeni")),
      h("div", { class: "src" }, out(j.url, sourceName(j)) ?? h("small", {}, "Kaynak bağlantısı yok"))),
    cell(1, null, h("div", {}, j.city || j.location || "Belirtilmemiş"), country && h("small", {}, country), j.work_model && h("small", {}, MODELS[j.work_model])),
    cell(2, null, h("div", {}, j.areas.length ? AREAS[j.areas[0]] ?? j.areas[0] : CATEGORIES[j.category] ?? "Belirsiz"), h("small", {}, SENIORITY[j.seniority] ?? j.seniority),
      j.salary && h("small", { class: "pay" }, `Maaş: ${j.salary}`)),
    cell(3, "score", h("span", { class: `points ${j.score >= 80 ? "good" : j.score >= 60 ? "wait" : "none"}` }, j.score === null || j.score === undefined ? "–" : num(j.score))),
    cell(4, "status", h("div", {}, pill(posting, postingTone)), why && h("small", {}, why), h("div", {}, pill(application, tone)),
      j.link_status === "GONE" && h("small", {}, "Bağlantı kaldırılmış görünüyor")),
    cell(5, "dates", h("div", {}, published(j)), j.first_seen_at && h("small", {}, `Bulundu: ${age(j.first_seen_at)}`)),
    cell(6, null, documents(api, j)),
    cell(7, "apply", h("div", { class: "row" }, applyLink(j), applicationButtons(api, j), offers && offerButton(api, j))));
}

const table = (api, rows) => h("table", { class: "jobs" },
  h("thead", {}, h("tr", {}, HEAD.map((t) => h("th", { scope: "col" }, t)))),
  h("tbody", {}, rows.map((j) => row(api, j))));

function facet([k, name, get], items, f, changed) {
  const count = new Map();
  for (const j of items) for (const v of new Set([get(j)].flat())) count.set(v, (count.get(v) ?? 0) + 1);
  for (const v of f.on[k] ?? []) if (!count.has(v)) count.set(v, 0);
  if (!count.size) return null;
  const values = [...count].sort((a, b) => b[1] - a[1] || String(a[0]).localeCompare(String(b[0]), "tr"));
  const options = values.map(([v, n]) => h("label", { class: "check" },
    h("input", { type: "checkbox", name: k, value: v, checked: Boolean(f.on[k]?.includes(v)), onchange: (e) => {
      const on = new Set(f.on[k] ?? []);
      e.target.checked ? on.add(v) : on.delete(v);
      f.on[k] = [...on];
      badge();
      changed();
    } }), h("span", {}, v), h("small", {}, num(n))));
  const title = h("span", {});
  const badge = () => title.replaceChildren(name, f.on[k]?.length ? ` (${f.on[k].length})` : "");
  badge();
  const find = values.length > 12 && h("input", { type: "text", "aria-label": `${name} içinde ara`, placeholder: "Listede ara", oninput: (e) => {
    const q = text(e.target.value);
    for (const o of options) o.hidden = Boolean(q) && !text(o.textContent).includes(q);
  } });
  return h("details", { class: "facet" }, h("summary", {}, title), find, h("div", { class: "options" }, options));
}

let shown = PAGE, asked = "", offers = false; // offers: the database can keep them

// A link from another page may ask for a view, a search or one posting status. It counts once, not at every redraw.
function ask(args) {
  const wanted = JSON.stringify(args);
  if (wanted === asked) return;
  asked = wanted;
  if (!Object.keys(args).length) return;
  Object.assign(load(), { ...empty(), view: args.view ?? "all", q: args.q ?? "", found: args.found ?? "", on: args.posting ? { posting: [args.posting] } : {} });
  shown = PAGE;
}

function board(api, items) {
  const f = load();
  const results = h("div", { class: "results" }), count = h("p", { role: "status", class: "count" }), chips = h("div", { class: "chips" });
  const views = h("div", { class: "segments", role: "group", "aria-label": "Görünüm" }), cats = h("div", { class: "cats", role: "group", "aria-label": "Kategori" });
  const panel = h("div", { class: "filterbody" }), active_ = h("span", {});

  const draw = (more = false) => {
    if (!more) shown = PAGE;
    keep(f);
    const list = filtered(items, f).sort(SORTS.find(([k]) => k === f.sort)?.[2] ?? SORTS[0][2]);
    views.replaceChildren(...VIEWS.map(([k, name, is]) => button([name, h("b", {}, num(items.filter(is).length))], () => { f.view = k; draw(); }, "segment", { "aria-pressed": String(f.view === k) })));
    const inView = filtered(items, { ...f, cat: "" });
    cats.replaceChildren(...[["", "Tüm kategoriler"], ...Object.entries(CATEGORIES)].map(([k, name]) => button(`${name} · ${num(k ? inView.filter((j) => j.category === k).length : inView.length)}`,
      () => { f.cat = k; draw(); }, "chip", { "aria-pressed": String(f.cat === k) })));
    const active = [
      f.q && [`Arama: ${f.q}`, () => { f.q = ""; search.value = ""; }],
      ...FACETS.flatMap(([k, name]) => (f.on[k] ?? []).map((v) => [`${name}: ${v}`, () => { f.on[k] = f.on[k].filter((x) => x !== v); }])),
      ...NUMBERS.filter(([k]) => f[k]).map(([k, name, opts]) => [`${name}: ${opts.find(([v]) => v === f[k])?.[1]}`, () => { f[k] = ""; }]),
      ...ONLY.filter(([k]) => f.only[k]).map(([k, name]) => [name, () => { delete f.only[k]; }]),
    ].filter(Boolean);
    chips.replaceChildren(...active.map(([name, undo]) => button(`${name} ✕`, () => { undo(); controls(); draw(); }, "chip on")),
      ...(active.length ? [button("Filtreleri temizle", clear, "quiet")] : []));
    active_.textContent = active.length ? ` (${active.length})` : "";
    count.textContent = `${num(list.length)} ilan${list.length > shown ? `, ilk ${num(shown)} gösteriliyor` : ""}`;
    results.replaceChildren(list.length ? table(api, list.slice(0, shown))
      : h("div", { class: "blank" }, h("p", {}, items.length ? "Bu görünümde ve filtrelerde ilan yok." : "Henüz ilan yok."), active.length > 0 && button("Filtreleri temizle", clear)),
    ...(list.length > shown ? [button(`Daha fazla göster (${num(list.length - shown)} ilan kaldı)`, () => { shown += PAGE; draw(true); }, "plain more")] : []));
  };

  function clear() { Object.assign(f, { ...empty(), view: f.view, sort: f.sort }); search.value = ""; controls(); draw(); }
  const pick = (title, name, opts, value, set) => h("label", { class: "field" }, h("span", {}, title),
    h("select", { name, onchange: (e) => { set(e.target.value); draw(); } }, opts.map(([v, t]) => h("option", { value: v, selected: v === value }, t))));
  function controls() {
    panel.replaceChildren(
      h("div", { class: "fields" }, NUMBERS.map(([k, name, opts]) => pick(name, k, [["", "Hepsi"], ...opts], f[k], (v) => { f[k] = v; }))),
      h("div", { class: "stack" }, ONLY.map(([k, name]) => h("label", { class: "check" },
        h("input", { type: "checkbox", name: k, checked: Boolean(f.only[k]), onchange: (e) => { f.only[k] = e.target.checked; draw(); } }), h("span", {}, name)))),
      h("div", { class: "facets" }, FACETS.map((x) => facet(x, items, f, draw))));
  }

  const search = h("input", { type: "search", name: "q", placeholder: "Pozisyon, şirket veya şehir ara", "aria-label": "Ara", oninput: (e) => { f.q = e.target.value; draw(); } });
  search.value = f.q;
  const sort = h("select", { name: "sort", "aria-label": "Sıralama", onchange: (e) => { f.sort = e.target.value; draw(); } }, SORTS.map(([v, t]) => h("option", { value: v, selected: v === f.sort }, t)));
  controls();
  draw(shown !== PAGE);
  return [
    views,
    h("div", { class: "toolbar" }, search, sort,
      h("details", { class: "filters" }, h("summary", {}, "Filtreler", active_), panel)),
    cats, chips,
    h("div", { class: "counter" }, count,
      button("CSV indir", () => saveBytes(`aky-ilanlar-${new Date().toLocaleDateString("sv-SE", { timeZone: "Europe/Istanbul" })}.csv`, csv(filtered(items, f)), "text/csv;charset=utf-8"), "quiet")),
    results,
  ];
}

const delivered = (d) => {
  const g = d.gmail_batch, p = d.panel_batch;
  const line = (b, name) => b && h("p", {}, `${name}: `, when(b.updated_at), ` · ${num(b.total)} ilan, ${num(b.new)} yeni, ${num(b.duplicate)} mükerrer, ${num(b.needs_text)} açıklaması eksik, ${num(b.invalid + b.expired)} alınmayan`);
  return [g ? line(g, "Son Gmail aktarımı") : h("p", {}, "Gmail'den henüz Gemini aktarımı gelmedi."), line(p, "Son panel aktarımı"),
    d.refused && (!g || d.refused.at > g.updated_at) && h("p", { class: "error" }, "Son Gmail mesajı alınmadı: ", when(d.refused.at), ` (${d.refused.code})`)];
};

function notice(api, on) {
  const b = button(on ? "Öğlen bildirimini kapat" : "Öğlen bildirimini aç", async () => {
    b.disabled = true;
    try { await api.daily({ notify: !on }); dispatchEvent(new Event("aky-refresh")); } catch { b.disabled = false; }
  });
  return h("div", { class: "act" }, note(on ? "Liste hazır olduğunda saat 11:00'den sonra günde bir kez kendi adresine bağlantısı gider." : "Günlük bildirim kapalı."), b);
}

// Every posting the facts name, each with what the list of the day knows about it. A database without the facts yet still
// shows the list of the day.
export function merge(facts, daily, more = []) {
  const extra = new Map(more.map(({ job_id, ...x }) => [Number(job_id), x]));
  const mine = new Map(daily.map((d) => [Number(d.job_id), d]));
  const all = (facts ?? []).map((f) => { const d = mine.get(Number(f.job_id)); mine.delete(Number(f.job_id)); return model(f, d); });
  return [...all, ...[...mine.values()].map((d) => model(null, d))].map((j) => Object.assign(j, extra.get(j.job_id)));
}

export default {
  path: "basvuru", title: "İlanlar", icon: "list", live: true,
  load: async (api) => {
    const [daily, queue, facts, more] = await Promise.all([api.daily(), api.assist("GET", "/v4/assistant/jobs", { limit: "1" }), api.facts(), api.portal()]);
    return { at: new Date(), data: { ...daily, followup_approved: queue.followup_approved, all: merge(facts?.items, daily.items, more?.items), facts: facts?.items, offers: Boolean(more) } };
  },
  render({ data: d }, args, api) {
    ask(args);
    offers = d.offers;
    return [
      ...board(api, d.all),
      !d.facts && note("Elenen ve inceleme bekleyen ilanlar veritabanı güncellendikten sonra burada görünür."),
      h("section", { class: "card" }, h("details", {}, h("summary", {}, "Aktarımlar, bildirimler, denetim verisi ve eklenti"),
        h("div", { class: "stackv" },
          h("p", {}, h("a", { href: "#/ilanlar" }, "Dosyadan veya metinden ilan ekle")),
          delivered(d),
          // the facts of every posting as the panel has them, for an independent check by the owner
          d.facts && h("div", {}, button("Denetim verisi (jobs_audit.json)", () => saveBytes("jobs_audit.json", JSON.stringify({ generated_at: new Date().toISOString(), jobs: d.facts }, null, 1), "application/json"))),
          d.needs_text?.length > 0 && h("details", {}, h("summary", {}, `Açıklaması eksik, değerlendirilemeyen: ${num(d.needs_text.length)}`),
            h("ul", { class: "plainlist" }, d.needs_text.map((j) => h("li", {}, `${j.company} · ${j.title} `, out(j.source_url, "İlanı aç"))))),
          h("h3", {}, "Günlük bildirim"), notice(api, d.notify),
          h("h3", {}, "Başvuru sonrası e-posta"),
          note(d.followup_approved ? "Onay açık: doğrulanmış başvurudan sonra yayımlanmış profesyonel adrese tek e-posta gider (80+ uyum, günde en çok 5, aynı şirkete 7 günde 2 pozisyon)."
            : "Onay kapalı: hiçbir firmaya e-posta gitmez."),
          d.followup_approved
            ? step(api, { action: "revoke_followup", args: {}, button: "E-posta onayını kapat", question: "Başvuru sonrası e-posta kapatılsın mı?" })
            : step(api, { action: "approve_followup", args: { statement: "I APPROVE MAIL AFTER APPLICATION" }, button: "Başvuru sonrası e-postayı onayla",
              question: "Tamamladığını bildirdiğin başvurulardan sonra firmaya CV ve ön yazıyla tek e-posta gönderilsin mi? Onay bekleyenler de gönderilir. Günde en çok 5. Onay 90 gün geçerlidir." }),
          h("h3", {}, "Chrome eklentisi"), note(h("a", { href: new URL("aky-extension.zip", document.baseURI).href }, "Eklenti ZIP dosyasını indir"))))),
    ];
  },
};