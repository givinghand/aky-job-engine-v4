// The application centre: every suitable posting by category, with its CV, its letter, and what happened.
import { card, day, h, note, num, out, when } from "../ui.js";
import { label } from "../labels.js";
import { step } from "./actions.js";

const CATEGORIES = [["CONTROLS_OFFICE", "Proje Kontrol ve Teknik Ofis"], ["COMMERCIAL_CONTRACTS", "Ticari ve Sözleşme Yönetimi"],
  ["PROJECT_ENGINEERING", "Proje ve Mühendislik Yönetimi"], ["CONSULTANCY_TECHNICAL", "Danışmanlık ve Diğer Teknik Roller"]];
const SENIORITY = [["JUNIOR", "Junior"], ["ENGINEER", "Mühendis"], ["SPECIALIST", "Uzman"], ["SENIOR", "Kıdemli"], ["LEAD_CHIEF", "Lider / Şef"], ["SUPERVISOR", "Süpervizör"],
  ["MANAGER", "Müdür"], ["SENIOR_MANAGER", "Kıdemli Müdür"], ["DIRECTOR", "Direktör"], ["EXECUTIVE", "Üst Yönetim"], ["UNKNOWN", "Belirsiz"]];
const MODEL = { REMOTE: "Uzaktan", HYBRID: "Hibrit", ONSITE: "Ofiste" };
const SIDE = { EUROPE: "İstanbul Avrupa", ASIA: "İstanbul Anadolu" };
const MAIL = { QUEUED: "E-posta sırada", NEEDS_APPROVAL: "E-posta onayını bekliyor", NO_VERIFIED_CONTACT: "Doğrulanmış adres yok", NOT_ELIGIBLE: "E-posta gönderilmeyecek",
  LIMIT: "E-posta sınırı doldu, sırada", SENT: "E-posta gönderildi", BLOCKED: "E-posta gönderilemedi", UNCERTAIN: "E-posta sonucu belirsiz, Gmail'e bak" };

// One status per posting, the furthest it got.
export function status(j) {
  if (j.reply === "INTERVIEW") return ["Mülakat daveti", "warn"];
  if (j.reply === "REJECTION") return ["Olumsuz yanıt", "none"];
  if (j.reply) return ["Yanıt geldi", "warn"];
  if (j.application_status === "SKIPPED") return ["Atlandı", "none"];
  if (j.application_status === "SUBMITTED_UNVERIFIED") return ["Başvuru sonucu belirsiz", "warn"];
  if (j.application_status === "APPLIED_CONFIRMED") {
    if (j.followup === "SENT") return ["E-posta gönderildi", "good"];
    if (["UNCERTAIN", "BLOCKED"].includes(j.followup)) return [MAIL[j.followup], "bad"];
    return ["Başvuruldu", "good"];
  }
  if (j.documents_ready && j.letter_text) return ["Başvuruya hazır", "good"];
  if (j.documents_ready) return ["Ön yazı hazırlanıyor", "wait"];
  return ["CV hazırlanıyor", "wait"];
}
const needsOwner = (j) => ["UNCERTAIN", "BLOCKED"].includes(j.followup) || j.application_status === "SUBMITTED_UNVERIFIED" || (j.reply && j.reply !== "REJECTION");
const ready = (j) => j.application_status === "NOT_APPLIED" && j.documents_ready && Boolean(j.letter_text);
const category = (j) => j.category ?? "CONSULTANCY_TECHNICAL";
const seniority = (j) => j.seniority ?? "UNKNOWN";
const letterOf = (j) => j.letter_edited ?? j.letter_text ?? "";
const letterScore = (j) => (j.letter_edited ? j.letter_edited_info?.score : j.letter_info?.score);
const coverage = (j) => (j.keyword_coverage === null || j.keyword_coverage === undefined ? null : Math.round(j.keyword_coverage * 100));
const posted = (j) => j.published_at ?? j.first_seen_at ?? "";
const salary = (j) => Number((j.salary_expectation ?? "").replace(/[.,](?=\d{3})/g, "").match(/\d+/)?.[0] ?? 0);

// Filters live in this browser only. A list holds what is switched OFF, so a new value is shown until it is hidden.
const STORE = "aky-panel-filters";
const empty = () => ({ off: {}, q: "", min_score: "", min_letter: "", min_cv: "", days: "", only: {}, sort: "score" });
const load = () => { try { return { ...empty(), ...JSON.parse(localStorage.getItem(STORE)) }; } catch { return empty(); } };
// What was typed into the search stays in memory only.
const keep = (f) => {
  try {
    const kept = JSON.stringify({ ...f, q: "" });
    kept === JSON.stringify(empty()) ? localStorage.removeItem(STORE) : localStorage.setItem(STORE, kept);
  } catch { /* private mode: not remembered */ }
};

const FACETS = [
  ["category", "Kategori", category, () => CATEGORIES],
  ["seniority", "Kıdem", seniority, () => SENIORITY],
  ["status", "Başvuru durumu", (j) => status(j)[0], null],
  ["source", "Kaynak", (j) => j.source, null],
  ["country", "Ülke", (j) => j.country ?? "Belirsiz", null],
  ["side", "İstanbul yakası", (j) => SIDE[j.city_side] ?? "Belirtilmemiş", null],
  ["sector", "Sektör", (j) => (j.sectors?.length ? j.sectors : ["Belirtilmemiş"]), null],
  ["model", "Çalışma modeli", (j) => MODEL[j.work_model] ?? "Belirtilmemiş", null],
];
const ONLY = [["cv", "CV hazır", (j) => j.documents_ready], ["letter", "Ön yazı hazır", (j) => Boolean(j.letter_text)], ["draft", "E-posta taslağı hazır", (j) => j.drafts_ready],
  ["ready", "Başvuruya hazır", ready], ["new", "Bugün bulunan", (j) => j.is_new], ["action", "Müdahale gerekli", needsOwner]];
const NUMBERS = [["min_score", "En düşük uyum", [["75", "75+"], ["80", "80+"], ["90", "90+"]]], ["min_letter", "En düşük ön yazı puanı", [["70", "70+"], ["80", "80+"], ["90", "90+"]]],
  ["min_cv", "En düşük CV kapsaması", [["50", "%50+"], ["70", "%70+"], ["90", "%90+"]]], ["days", "İlan tarihi", [["1", "Son 1 gün"], ["3", "Son 3 gün"], ["7", "Son 7 gün"], ["30", "Son 30 gün"]]]];
const text = (v) => String(v).toLocaleLowerCase("tr-TR");

export function filtered(items, f) {
  const q = text(f.q).trim(), since = f.days ? Date.now() - Number(f.days) * 86_400_000 : 0;
  return items.filter((j) => (!q || text(`${j.company} ${j.title} ${j.location}`).includes(q))
    && FACETS.every(([k, , get]) => !f.off[k]?.length || [get(j)].flat().some((v) => !f.off[k].includes(v)))
    && ONLY.every(([k, , is]) => !f.only[k] || is(j))
    && (!f.min_score || j.score >= Number(f.min_score))
    && (!f.min_letter || (letterScore(j) ?? 0) >= Number(f.min_letter))
    && (!f.min_cv || (coverage(j) ?? 0) >= Number(f.min_cv))
    && (!since || Date.parse(posted(j)) >= since));
}

const level = (j) => SENIORITY.findIndex(([k]) => k === seniority(j));
const SORTS = [
  ["score", "En yüksek eşleşme", (a, b) => (b.score ?? 0) - (a.score ?? 0)],
  ["new", "En yeni ilan", (a, b) => posted(b).localeCompare(posted(a))],
  ["old", "En eski ilan", (a, b) => posted(a).localeCompare(posted(b))],
  ["company", "Şirket adı", (a, b) => a.company.localeCompare(b.company, "tr")],
  ["title", "Pozisyon adı", (a, b) => a.title.localeCompare(b.title, "tr")],
  ["level", "Kıdem seviyesi", (a, b) => level(a) - level(b)],
  ["salary", "Maaş beklentisi", (a, b) => salary(b) - salary(a)],
  ["ready", "Hazırlık durumu", (a, b) => Number(ready(b)) - Number(ready(a)) || (b.score ?? 0) - (a.score ?? 0)],
];

const button = (name, onclick, cls = "plain") => h("button", { class: cls, type: "button", onclick }, name);

function copy(name, value, cls) {
  const b = button(name, async () => {
    try { await navigator.clipboard.writeText(value); b.textContent = "Kopyalandı"; } catch { b.textContent = "Kopyalanamadı"; }
    setTimeout(() => { b.textContent = name; }, 2000);
  }, cls);
  return b;
}

function save(name, content, type) {
  const a = h("a", {});
  a.setAttribute("href", URL.createObjectURL(new Blob([content], { type })));
  a.setAttribute("download", name);
  document.body.append(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(a.href), 1000);
}

const BROKEN = ["NOT_THIS_POSTING", "NO_FINGERPRINT", "FINGERPRINT_MISMATCH", "FILE_MISSING", "NOT_A_PDF"];

// The file is fetched and checked at the click. One that does not prove to be this posting's is not saved at all; a new
// one is queued instead.
function file(api, j, path, sha256, name) {
  if (!path) return null;
  const say = h("span", { class: "error", role: "alert" });
  const b = button(name, async () => {
    b.disabled = true;
    try {
      const got = await api.checkedFile(j.job_id, path, sha256);
      save(got.name, got.bytes, "application/pdf");
      say.textContent = "";
    } catch (e) {
      if (BROKEN.includes(e.code)) {
        say.textContent = " Bu ilanın belgesi doğrulanamadı. Yeniden hazırlanıyor.";
        await api.daily({ rebuild: String(j.job_id) }).catch(() => { say.textContent = ` Bu ilanın belgesi doğrulanamadı (${e.code}).`; });
      } else say.textContent = ` İndirilemedi (${e.code ?? "HATA"}).`;
    } finally { b.disabled = false; }
  });
  return h("span", {}, b, say);
}

// The extension reports the same way. A mail can only follow a confirmed application.
function report(api, job, result, name, question) {
  const say = h("span", { class: "error", role: "alert" });
  const b = button(name, async () => {
    if (!confirm(question)) return;
    b.disabled = true;
    try {
      const r = await api.assist("POST", `/v4/assistant/jobs/${job.job_id}/application-result`, { result, platform: "panel", cv_revision: job.cv_revision });
      say.textContent = `Kaydedildi. ${MAIL[r.followup] ?? ""}`;
      setTimeout(() => dispatchEvent(new Event("aky-refresh")), 1200);
    } catch (e) { say.textContent = `Kaydedilemedi (${e.code ?? "HATA"}).`; b.disabled = false; }
  });
  return h("span", {}, b, say);
}

const link = (j) => j.apply_url || j.source_url;
function actions(api, j) {
  const letter = letterOf(j), kariyer = /kariyer/i.test(`${j.source} ${j.source_url}`);
  const copyIt = letter && copy("Ön yazıyı kopyala", letter, kariyer ? "main" : "plain");
  const open = out(link(j), "İlanı aç", "plain");
  const done = ["NOT_APPLIED", "SUBMITTED_UNVERIFIED"].includes(j.application_status)
    && report(api, j, "USER_CONFIRMED", "Başvuruyu tamamladım", `"${j.title}" için başvuruyu tamamladın mı? Onay açıksa firmaya tek e-posta gider.`);
  const cv = file(api, j, j.cv_path, j.cv_sha256, "CV indir");
  const cover = j.cover_current && file(api, j, j.cover_path, j.cover_sha256, "Ön yazı PDF");
  const skip = j.application_status === "NOT_APPLIED" && report(api, j, "SKIPPED", "Atla", `"${j.title}" atlansın mı?`);
  return h("div", { class: "stack" }, kariyer ? [copyIt, open, done, cv, cover] : [cv, cover, copyIt, open, done], skip);
}

const reason = (j) => [j.family && label(j.family),
  ...[["role", "Rol", 40], ["office", "Ofis", 25], ["location", "Konum", 15], ["seniority", "Kıdem", 10], ["company", "Sektör", 10]]
    .filter(([k]) => j.dimensions?.[k] !== undefined).map(([k, name, max]) => `${name} ${j.dimensions[k]}/${max}`),
  j.flags?.length ? `Dikkat: ${j.flags.map(label).join(", ")}` : ""].filter(Boolean).join(" · ");

function letterBox(api, j) {
  if (!j.letter_text) return note("Ön yazı bir sonraki hazırlık çalışmasında yazılır.");
  const info = j.letter_edited ? j.letter_edited_info : j.letter_info;
  const area = h("textarea", { rows: 14, "aria-label": "Ön yazı", lang: j.letter_language ?? "en" });
  area.defaultValue = letterOf(j);
  const say = h("span", { class: "error", role: "status" });
  const put = async (value) => {
    try {
      await api.daily({ job_id: String(j.job_id), letter: value });
      say.textContent = "Kaydedildi.";
      area.defaultValue = area.value;
      setTimeout(() => dispatchEvent(new Event("aky-refresh")), 800);
    } catch (e) { say.textContent = `Kaydedilemedi (${e.code ?? "HATA"}).`; }
  };
  return h("div", { class: "act" },
    h("p", {}, info ? `İç kalite puanı ${info.score}/100 · ${info.words} kelime` : "Düzenlediğin metin bir sonraki çalışmada puanlanır.", j.letter_edited && " · senin metnin"),
    info?.reasons?.length ? note(info.reasons.join(". ")) : null,
    area,
    h("div", { class: "stack" }, button("Ön yazıyı kopyala", async (e) => {
      const b = e.target;
      try { await navigator.clipboard.writeText(area.value); b.textContent = "Kopyalandı"; } catch { b.textContent = "Kopyalanamadı"; }
    }, "main"),
      j.letter_short && copy("Kısa sürümü kopyala", j.letter_short),
      button("Metni indir", () => save(`on-yazi-${j.job_id}.txt`, area.value, "text/plain;charset=utf-8")),
      j.cover_current ? file(api, j, j.cover_path, j.cover_sha256, "PDF indir") : note("PDF yeni metinle hazırlanıyor."),
      button("Kaydet", () => put(area.value)),
      j.letter_edited && button("Otomatik metne dön", () => put(""))),
    say);
}

// What is long is loaded only when the row is opened.
function detail(api, j) {
  const posting = h("div", {}, note("İlan metni yükleniyor…")), drafts = h("div", {});
  (async () => {
    try {
      const full = await api.assist("GET", `/v4/assistant/jobs/${j.job_id}`);
      posting.replaceChildren(h("pre", { class: "draft" }, full.description || "İlan metni yok."));
      const [c, d] = [await api.assist("GET", `/v4/assistant/jobs/${j.job_id}/contacts`), await api.assist("GET", `/v4/assistant/jobs/${j.job_id}/drafts`)];
      const who = c.contacts[0];
      drafts.replaceChildren(who ? h("p", {}, [who.name, who.role, who.email].filter(Boolean).join(" · "), " ", out(who.source_url, "Kaynak")) : note("Yayımlanmış bir iş adresi bulunamadı."),
        ...d.drafts.map((x) => h("details", {}, h("summary", {}, x.subject), h("pre", { class: "draft" }, x.sent_at ? x.body_after_application : x.body))),
        d.drafts.length ? "" : note("E-posta taslağı henüz yok."));
    } catch (e) { posting.replaceChildren(note(`Açılamadı (${e.code ?? "HATA"}).`)); }
  })();
  const block = (title, ...body) => h("details", { class: "block", open: title === "Ön yazı" }, h("summary", {}, title), ...body);
  const need = j.requirements ?? {};
  return h("div", { class: "detail" },
    block("Ön yazı", letterBox(api, j)),
    block("Uygunluk", h("p", {}, reason(j)),
      need.matched?.length ? h("p", {}, `Profilde karşılığı olan beklentiler: ${need.matched.join(", ")}`) : null,
      need.gaps?.length ? h("p", {}, `Karşılanmayan veya belirsiz beklentiler: ${need.gaps.join(", ")}`) : null,
      h("p", {}, `Maaş beklentisi: ${j.salary_expectation ?? "kayıtlı değil"}`)),
    block("CV", j.documents_ready ? h("p", {}, `Sürüm ${j.cv_revision} · `, when(j.cv_built_at), coverage(j) === null ? "" : ` · anahtar kelime kapsaması %${coverage(j)}`,
      h("small", {}, `SHA-256 ${(j.cv_sha256 ?? "").slice(0, 16)}…`)) : note("CV hazırlanıyor.")),
    block("İlan açıklaması", posting),
    block("Firma ve e-posta", h("p", {}, j.followup && j.followup !== "NONE" ? MAIL[j.followup] ?? j.followup : j.drafts_ready ? "Taslak hazır" : "Taslak yok"), drafts),
    block("Geçmiş", h("p", {}, "Sisteme giriş: ", when(j.first_seen_at)), j.applied_at ? h("p", {}, "Başvuru: ", when(j.applied_at), ` · ${j.applied_on || ""}`) : note("Henüz başvuru bildirilmedi."),
      h("p", {}, h("a", { href: `#/ilan/${j.job_id}` }, "İlanın tam kaydı"))));
}

const HEAD = ["Pozisyon ve işlemler", "Uyum", "Şirket", "Kıdem", "Konum", "Maaş beklentisi", "Kaynak", "İlan tarihi", "Belgeler", "Durum", ""];
const opened = new Set();

function row(api, j) {
  const [name, tone] = status(j);
  const holder = h("td", { colspan: String(HEAD.length) });
  const more = h("tr", { class: "more", hidden: true }, holder);
  const toggle = button("Detay", () => {
    more.hidden = !more.hidden;
    toggle.setAttribute("aria-expanded", String(!more.hidden));
    if (more.hidden) return opened.delete(j.job_id);
    opened.add(j.job_id);
    if (!holder.firstChild) holder.append(detail(api, j));
  });
  toggle.setAttribute("aria-expanded", "false");
  if (opened.has(j.job_id)) queueMicrotask(() => toggle.click());
  return [h("tr", { "data-job": String(j.job_id) },
    h("td", { class: "first" }, h("strong", {}, j.title), h("div", {}, j.company, j.is_new && h("span", { class: "badge wait" }, "Yeni")), actions(api, j)),
    h("td", { class: "num" }, h("span", { class: `badge ${j.score >= 80 ? "good" : "none"}` }, num(j.score))),
    h("td", {}, j.company),
    h("td", {}, SENIORITY[level(j)]?.[1] ?? "Belirsiz"),
    h("td", {}, j.location || "Belirtilmemiş", j.work_model && h("small", {}, MODEL[j.work_model])),
    h("td", {}, j.salary_expectation ?? "Kayıtlı değil"),
    h("td", {}, j.source),
    h("td", {}, day(posted(j) || null)),
    h("td", {}, h("div", {}, j.documents_ready ? `CV hazır${coverage(j) === null ? "" : ` · %${coverage(j)}`}` : "CV bekliyor"),
      h("small", {}, letterScore(j) === undefined ? "Ön yazı bekliyor" : `Ön yazı ${letterScore(j)}/100`), h("small", {}, j.drafts_ready ? "E-posta taslağı hazır" : "Taslak yok")),
    h("td", {}, h("span", { class: `badge ${tone}` }, name)),
    h("td", {}, toggle)), more];
}

const table = (api, rows) => h("div", { class: "scroll" }, h("table", { class: "apps" },
  h("thead", {}, h("tr", {}, HEAD.map((t) => h("th", { scope: "col" }, t)))),
  h("tbody", {}, rows.flatMap((j) => row(api, j)))));

const CSV = [["Puan", (j) => j.score], ["Şirket", (j) => j.company], ["Pozisyon", (j) => j.title], ["Kategori", (j) => CATEGORIES.find(([k]) => k === category(j))[1]],
  ["Kıdem", (j) => SENIORITY[level(j)]?.[1]], ["Konum", (j) => j.location], ["İlan tarihi", (j) => posted(j).slice(0, 10)], ["Kaynak", (j) => j.source],
  ["Maaş beklentisi", (j) => j.salary_expectation], ["İlan bağlantısı", (j) => j.source_url], ["Başvuru bağlantısı", (j) => j.apply_url],
  ["CV", (j) => (j.documents_ready ? "Hazır" : "Bekliyor")], ["Ön yazı puanı", letterScore], ["Başvuru durumu", (j) => status(j)[0]]];
// A cell that a spreadsheet would run as a formula gets a quote mark in front.
export const csv = (rows) => "\uFEFF" + [CSV.map((c) => c[0]), ...rows.map((j) => CSV.map((c) => c[1](j)))]
  .map((r) => r.map((v) => { const t = String(v ?? ""); return `"${(/^[=+\-@\t\r]/.test(t) ? "'" + t : t).replaceAll('"', '""')}"`; }).join(";")).join("\r\n");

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
  return h("div", {}, note(on ? "Liste hazır olduğunda saat 11:00'den sonra günde bir kez kendi adresine bağlantısı gider." : "Günlük bildirim kapalı."), b);
}

// The list and its filters are redrawn in place; the page is not loaded again for a click on a filter.
function board(api, d) {
  const f = load(), items = d.items;
  const results = h("div", { class: "boards" }), count = h("p", { role: "status" }), chips = h("div", { class: "stack" });
  const closed = new Set();
  const draw = () => {
    keep(f);
    const shown = filtered(items, f).sort(SORTS.find(([k]) => k === f.sort)?.[2] ?? SORTS[0][2]);
    count.textContent = `${num(shown.length)} / ${num(items.length)} ilan gösteriliyor`;
    const active = [
      f.q && [`Arama: ${f.q}`, () => { f.q = ""; search.value = ""; }],
      ...FACETS.filter(([k]) => f.off[k]?.length).map(([k, name]) => [`${name}: ${f.off[k].length} gizli`, () => { delete f.off[k]; }]),
      ...ONLY.filter(([k]) => f.only[k]).map(([k, name]) => [name, () => { delete f.only[k]; }]),
      ...NUMBERS.filter(([k]) => f[k]).map(([k, name, opts]) => [`${name}: ${opts.find(([v]) => v === f[k])?.[1]}`, () => { f[k] = ""; }]),
    ].filter(Boolean);
    chips.replaceChildren(...active.map(([name, undo]) => button(`${name} ✕`, () => { undo(); controls(); draw(); }, "chip")));
    const boards = CATEGORIES.map(([k, name]) => {
      const rows = shown.filter((j) => category(j) === k);
      if (!rows.length) return null;
      const done = rows.filter((j) => j.documents_ready).length;
      return h("details", { class: "card", open: !closed.has(k), ontoggle: (e) => (e.target.open ? closed.delete(k) : closed.add(k)) },
        h("summary", {}, h("b", {}, name), ` ${num(rows.length)} ilan · ${num(done)} CV hazır`), table(api, rows));
    }).filter(Boolean);
    results.replaceChildren(...(boards.length ? boards : [card(null, note(items.length ? "Bu filtrelerle ilan yok." : "Henüz uygun ilan yok."))]));
  };

  const search = h("input", { type: "search", name: "q", placeholder: "Şirket, pozisyon veya konum ara", "aria-label": "Ara", oninput: (e) => { f.q = e.target.value; draw(); } });
  search.value = f.q;
  const panel = h("div", { class: "filters" });
  const pick = (title, name, opts, value, set) => h("label", { class: "field" }, h("span", {}, title),
    h("select", { name, onchange: (e) => { set(e.target.value); draw(); } }, opts.map(([v, t]) => h("option", { value: v, selected: v === value }, t))));
  function controls() {
    panel.replaceChildren(
      h("div", { class: "fields" }, pick("Sıralama", "sort", SORTS.map(([k, n]) => [k, n]), f.sort, (v) => { f.sort = v; }),
        NUMBERS.map(([k, name, opts]) => pick(name, k, [["", "Hepsi"], ...opts], f[k], (v) => { f[k] = v; }))),
      h("div", { class: "stack" }, ONLY.map(([k, name]) => h("label", { class: "check" },
        h("input", { type: "checkbox", name: k, checked: Boolean(f.only[k]), onchange: (e) => { f.only[k] = e.target.checked; draw(); } }), h("span", {}, name)))),
      ...FACETS.map(([k, name, get, fixed]) => {
        const seen = new Set(items.flatMap((j) => [get(j)].flat()));
        const values = fixed ? fixed().filter(([v]) => seen.has(v)) : [...seen].sort().map((v) => [v, v]);
        return h("details", { class: "facet" }, h("summary", {}, name), h("div", { class: "stack" }, values.map(([v, t]) => h("label", { class: "check" },
          h("input", { type: "checkbox", name: k, value: v, checked: !f.off[k]?.includes(v), onchange: (e) => {
            const off = new Set(f.off[k] ?? []);
            e.target.checked ? off.delete(v) : off.add(v);
            f.off[k] = [...off];
            draw();
          } }), h("span", {}, t)))));
      }),
      button("Filtreleri sıfırla", () => { Object.assign(f, empty()); search.value = ""; controls(); draw(); }));
  }
  controls();
  draw();
  return [card(null, h("div", { class: "fields" }, h("label", { class: "field" }, h("span", {}, "Arama"), search)), h("details", {}, h("summary", {}, "Filtreler ve sıralama"), panel),
    chips, count, button("Tabloyu indir (CSV)", () => save(`aky-basvuru-listesi-${new Date().toLocaleDateString("sv-SE", { timeZone: "Europe/Istanbul" })}.csv`,
      csv(filtered(items, f)), "text/csv;charset=utf-8"))), results];
}

function tiles(items) {
  const n = (is) => num(items.filter(is).length);
  return h("div", { class: "tiles" }, [["Aktif uygun ilan", (j) => j.application_status === "NOT_APPLIED"], ["Bugün bulunan", (j) => j.is_new], ["CV hazır", (j) => j.documents_ready],
    ["Ön yazı hazır", (j) => Boolean(j.letter_text)], ["Başvuruya hazır", ready], ["Başvuruldu", (j) => ["APPLIED_CONFIRMED", "SUBMITTED_UNVERIFIED"].includes(j.application_status)],
    ["E-posta gönderildi", (j) => j.followup === "SENT"], ["Yanıt alındı", (j) => Boolean(j.reply)], ["Müdahale gerekli", needsOwner]]
    .map(([name, is]) => h("div", { class: "tile" }, h("span", {}, name), h("b", {}, n(is)))));
}

export default {
  path: "basvuru", title: "Başvurular", icon: "good", live: true,
  load: async (api) => {
    const [daily, queue] = await Promise.all([api.daily(), api.assist("GET", "/v4/assistant/jobs", { limit: "1" })]);
    return { at: new Date(), data: { ...daily, followup_approved: queue.followup_approved } };
  },
  render({ data: d }, _args, api) {
    return [
      card(null, tiles(d.items), ...delivered(d)),
      ...board(api, d),
      d.needs_text?.length > 0 && card(null, h("details", {}, h("summary", {}, `Açıklaması eksik, değerlendirilemeyen: ${num(d.needs_text.length)}`),
        h("ul", { class: "plainlist" }, d.needs_text.map((j) => h("li", {}, `${j.company} · ${j.title} `, out(j.source_url, "İlanı aç")))))),
      card("Günlük bildirim", notice(api, d.notify)),
      card("Başvuru sonrası e-posta",
        note(d.followup_approved ? "Onay açık: doğrulanmış başvurudan sonra yayımlanmış profesyonel adrese tek e-posta gider (80+ uyum, günde en çok 5, aynı şirkete 7 günde 2 pozisyon)."
          : "Onay kapalı: hiçbir firmaya e-posta gitmez."),
        d.followup_approved
          ? step(api, { action: "revoke_followup", args: {}, button: "E-posta onayını kapat", question: "Başvuru sonrası e-posta kapatılsın mı?" })
          : step(api, { action: "approve_followup", args: { statement: "I APPROVE MAIL AFTER APPLICATION" }, button: "Başvuru sonrası e-postayı onayla",
            question: "Tamamladığını bildirdiğin başvurulardan sonra firmaya CV ve ön yazıyla tek e-posta gönderilsin mi? Onay bekleyenler de gönderilir. Günde en çok 5. Onay 90 gün geçerlidir." })),
      card("Chrome eklentisi", note(h("a", { href: new URL("aky-extension.zip", document.baseURI).href }, "Eklenti ZIP dosyasını indir"))),
    ];
  },
};
