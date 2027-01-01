// The owner's working screen: the list of the day, its documents, the draft, and what happened.
import { card, day, h, note, num, out, select, table, when } from "../ui.js";
import { label } from "../labels.js";
import { step } from "./actions.js";

const go = (args) => { location.hash = "#/basvuru?" + new URLSearchParams(Object.entries(args).filter(([, v]) => v)); };
const STAGES = [["new", "Yeni uygun ilan"], ["preparing", "Hazırlanıyor"], ["cv_ready", "CV hazır"], ["draft_ready", "E-posta taslağı hazır"], ["applicable", "Başvurulabilir"],
  ["applied", "Başvuruldu"], ["mailed", "Başvuru sonrası e-posta gitti"], ["replied", "Yanıt alındı"], ["interview", "Mülakat"]];
const PREP = { NEEDS_TEXT: "İlan metni eksik", QUEUED: "CV sırada", CV_READY: "CV hazır", READY: "CV ve taslak hazır" };
const APPLIED = { NOT_APPLIED: "Başvurulmadı", SUBMITTED_UNVERIFIED: "Doğrulama bekliyor", APPLIED_CONFIRMED: "Başvuruldu", SKIPPED: "Atlandı" };
const MAIL = { QUEUED: "E-posta sırada", NEEDS_APPROVAL: "E-posta onayını bekliyor", NO_VERIFIED_CONTACT: "Doğrulanmış adres yok", NOT_ELIGIBLE: "E-posta gönderilmeyecek",
  LIMIT: "E-posta sınırı doldu, sırada", SENT: "E-posta gönderildi", BLOCKED: "E-posta gönderilemedi", UNCERTAIN: "E-posta sonucu belirsiz, Gmail'e bak" };
const REPLY = { REPLY: "Yanıt geldi", INTERVIEW: "Mülakat daveti", REJECTION: "Olumsuz yanıt" };

// Loads one thing of a posting only when it is asked for.
function later(button, work) {
  const box = h("div", {}), go_ = h("button", { class: "plain", type: "button", onclick: async () => {
    go_.disabled = true;
    try { box.replaceChildren(...[await work()].flat().filter(Boolean)); } catch (e) { box.replaceChildren(note(`Açılamadı (${e.code ?? "HATA"}).`)); go_.disabled = false; }
  } }, button);
  return h("div", {}, go_, box);
}

const draft = (api, id) => later("Taslağı gör", async () => {
  const [c, d] = [await api.assist("GET", `/v4/assistant/jobs/${id}/contacts`), await api.assist("GET", `/v4/assistant/jobs/${id}/drafts`)];
  const who = c.contacts[0];
  return [who ? h("p", {}, [who.name, who.role, who.email].filter(Boolean).join(" · "), " ", out(who.source_url, "Kaynak")) : note("Yayımlanmış bir iş adresi bulunamadı."),
    d.drafts.map((x) => h("details", { open: true }, h("summary", {}, x.subject), h("pre", { class: "draft" }, x.sent_at ? x.body_after_application : x.body)))];
});

// The extension reports the same way. A mail can only follow a confirmed application.
function report(api, job, result, button, question) {
  const say = h("p", { class: "error", role: "alert" });
  const b = h("button", { class: "plain", type: "button", onclick: async () => {
    if (!confirm(question)) return;
    b.disabled = true;
    try {
      const r = await api.assist("POST", `/v4/assistant/jobs/${job.job_id}/application-result`, { result, platform: "panel", cv_revision: job.cv_revision });
      say.textContent = `Kaydedildi. ${MAIL[r.followup] ?? ""}`;
      setTimeout(() => dispatchEvent(new Event("aky-refresh")), 1200);
    } catch (e) { say.textContent = `Kaydedilemedi (${e.code ?? "HATA"}).`; b.disabled = false; }
  } }, button);
  return h("div", {}, b, say);
}

const PARTS = [["role", "Rol", 40], ["office", "Ofis", 25], ["location", "Konum", 15], ["seniority", "Kıdem", 10], ["company", "Sektör", 10]];
export const reason = (j) => [j.family && label(j.family),
  ...PARTS.filter(([k]) => j.dimensions?.[k] !== undefined).map(([k, name, max]) => `${name} ${j.dimensions[k]}/${max}`),
  j.flags?.length ? `Dikkat: ${j.flags.map(label).join(", ")}` : ""].filter(Boolean).join(" · ");
const extension = (j) => (!j.documents_ready ? "CV bekleniyor" : j.apply_url || j.source_url ? "Eklentiyle başvurulabilir" : "Bağlantı yok");
const draftState = (j) => (!j.drafts_ready ? "Taslak yok" : MAIL[j.followup] ?? "Taslak hazır");

// The link is made at the click, so it is never a stale one. The tab is opened first, or the browser would block it.
function file(api, path, name) {
  if (!path) return null;
  const say = h("span", { class: "error", role: "alert" });
  return h("span", {}, h("button", { class: "plain", type: "button", onclick: async () => {
    const tab = window.open("about:blank", "_blank");
    if (tab) tab.opener = null;
    try {
      const url = await api.fileLink(path);
      tab ? tab.location.replace(url) : location.assign(url);
      say.textContent = "";
    } catch (e) { tab?.close(); say.textContent = ` Açılamadı (${e.code ?? "HATA"}).`; }
  } }, name), say);
}

const CSV = [["Puan", (j) => j.score], ["Şirket", (j) => j.company], ["Pozisyon", (j) => j.title], ["Konum", (j) => j.location],
  ["İlan tarihi", (j) => (j.published_at ?? j.first_seen_at ?? "").slice(0, 10)], ["Kaynak", (j) => j.source], ["Maaş beklentisi", (j) => j.salary_expectation],
  ["Uygunluk gerekçesi", reason], ["İlan bağlantısı", (j) => j.source_url], ["Başvuru bağlantısı", (j) => j.apply_url],
  ["CV", (j) => (j.cv_path ? `Panelden indir (ilan ${j.job_id})` : "")], ["Ön yazı", (j) => (j.cover_path ? `Panelden indir (ilan ${j.job_id})` : "")],
  ["E-posta taslağı", draftState], ["Chrome eklentisi", extension], ["Başvuru durumu", (j) => APPLIED[j.application_status]]];
// A cell that a spreadsheet would run as a formula gets a quote mark in front.
export const csv = (rows) => "\uFEFF" + [CSV.map((c) => c[0]), ...rows.map((j) => CSV.map((c) => c[1](j)))]
  .map((r) => r.map((v) => { const t = String(v ?? ""); return `"${(/^[=+\-@\t\r]/.test(t) ? "'" + t : t).replaceAll('"', '""')}"`; }).join(";")).join("\r\n");
function download(rows) {
  const a = h("a", {});
  a.setAttribute("href", URL.createObjectURL(new Blob([csv(rows)], { type: "text/csv;charset=utf-8" })));
  a.setAttribute("download", `aky-basvuru-listesi-${new Date().toLocaleDateString("sv-SE", { timeZone: "Europe/Istanbul" })}.csv`);
  document.body.append(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(a.href), 1000);
}

const columns = (api) => [
  { head: "Pozisyon", cell: (j) => h("div", {}, h("a", { href: `#/ilan/${j.job_id}` }, j.title), h("div", {}, j.company), h("small", {}, j.location || "Konum belirtilmemiş"), j.is_new && h("strong", {}, " · Yeni")) },
  { head: "Puan", num: true, cell: (j) => h("strong", {}, num(j.score)) },
  { head: "İlan", cell: (j) => h("div", {}, h("div", {}, day(j.published_at ?? j.first_seen_at)), h("small", {}, j.source), h("div", { class: "tags" }, out(j.source_url, "İlan"), j.apply_url !== j.source_url && out(j.apply_url, "Başvur"))) },
  { head: "Maaş beklentisi", cell: (j) => j.salary_expectation ?? "Kayıtlı değil" },
  { head: "Uygunluk", cell: (j) => h("small", {}, reason(j)) },
  { head: "Belgeler", cell: (j) => h("div", { class: "stack" }, j.documents_ready ? [file(api, j.cv_path, "CV indir"), file(api, j.cover_path, "Ön yazı indir")] : h("small", {}, PREP[j.preparation_status]),
    h("small", {}, draftState(j)), j.drafts_ready && draft(api, j.job_id), h("small", {}, extension(j))) },
  { head: "Başvuru", cell: (j) => h("div", {}, h("div", {}, APPLIED[j.application_status]), j.reply && h("small", {}, REPLY[j.reply]),
    ["NOT_APPLIED", "SUBMITTED_UNVERIFIED"].includes(j.application_status) && report(api, j, "USER_CONFIRMED", "Başvurdum", `"${j.title}" için başvuruyu tamamladın mı? Onay açıksa firmaya tek e-posta gider.`),
    j.application_status === "NOT_APPLIED" && report(api, j, "SKIPPED", "Atla", `"${j.title}" atlansın mı?`)) },
];

const delivered = (d) => {
  const g = d.gmail_batch, p = d.panel_batch;
  const line = (b, name) => b && h("p", {}, `${name}: `, when(b.updated_at), ` · ${num(b.total)} ilan, ${num(b.new)} yeni, ${num(b.duplicate)} mükerrer, ${num(b.needs_text)} açıklaması eksik, ${num(b.invalid + b.expired)} alınmayan`);
  return [g ? line(g, "Son Gmail aktarımı") : h("p", {}, "Gmail'den henüz Gemini aktarımı gelmedi."), line(p, "Son panel aktarımı"),
    d.refused && (!g || d.refused.at > g.updated_at) && h("p", { class: "error" }, "Son Gmail mesajı alınmadı: ", when(d.refused.at), ` (${d.refused.code})`)];
};

function notice(api, on) {
  const b = h("button", { class: "plain", type: "button", onclick: async () => {
    b.disabled = true;
    try { await api.daily({ notify: !on }); dispatchEvent(new Event("aky-refresh")); } catch { b.disabled = false; }
  } }, on ? "Öğlen bildirimini kapat" : "Öğlen bildirimini aç");
  return h("div", {}, note(on ? "Liste hazır olduğunda saat 11:00'den sonra günde bir kez kendi adresine bağlantısı gider." : "Günlük bildirim kapalı."), b);
}

export default {
  path: "basvuru", title: "Başvurular", icon: "good", live: true,
  load: async (api) => {
    const [daily, queue] = await Promise.all([api.daily(), api.assist("GET", "/v4/assistant/jobs", { limit: "1" })]);
    return { at: new Date(), data: { ...daily, counts: queue.counts, followup_approved: queue.followup_approved } };
  },
  render({ data: d }, args, api) {
    const change = (e) => go({ ...args, [e.target.name]: e.target.value });
    const shown = d.items.filter((j) => (!args.source || j.source === args.source) && (!args.min_score || j.score >= Number(args.min_score)));
    const open = shown.filter((j) => j.application_status === "NOT_APPLIED");
    const ready = open.filter((j) => j.documents_ready), waiting = open.filter((j) => !j.documents_ready);
    const applied = shown.filter((j) => j.application_status !== "NOT_APPLIED");
    const list = (rows, none) => table(columns(api), rows, { none });
    return [
      card(`Başvuruya hazır: ${num(ready.length)}`, ...delivered(d),
        h("div", { class: "fields" }, select("source", "Kaynak", [["", "Hepsi"], ...[...new Set(d.items.map((j) => j.source))].map((s) => [s, s])], args.source, change),
          select("min_score", "Eşleşme", [["", "Hepsi"], ["75", "75+"], ["80", "80+"], ["90", "90+"]], args.min_score, change)),
        h("button", { class: "plain", type: "button", disabled: !shown.length, onclick: () => download(shown) }, "Tabloyu indir (CSV)"),
        list(ready, "Henüz CV'si hazır, başvurulmamış ilan yok.")),
      waiting.length > 0 && card(null, h("details", {}, h("summary", {}, `Hazırlanıyor: ${num(waiting.length)}`), list(waiting))),
      card(`Başvurulanlar: ${num(applied.length)}`, list(applied, "Henüz başvuru bildirilmedi.")),
      card(null, h("div", { class: "tiles" }, STAGES.map(([k, name]) => h("div", { class: "tile" }, h("span", {}, name), h("b", {}, num(d.counts[k])))))),
      card("Günlük bildirim", notice(api, d.notify)),
      card("Başvuru sonrası e-posta",
        note(d.followup_approved ? "Onay açık: doğrulanmış başvurudan sonra yayımlanmış profesyonel adrese tek e-posta gider (günde en çok 5, aynı şirkete 7 günde 2 pozisyon)."
          : "Onay kapalı: hiçbir firmaya e-posta gitmez."),
        d.followup_approved
          ? step(api, { action: "revoke_followup", args: {}, button: "E-posta onayını kapat", question: "Başvuru sonrası e-posta kapatılsın mı?" })
          : step(api, { action: "approve_followup", args: { statement: "I APPROVE MAIL AFTER APPLICATION" }, button: "Başvuru sonrası e-postayı onayla",
            question: "Tamamladığını bildirdiğin başvurulardan sonra firmaya CV ve ön yazıyla tek e-posta gönderilsin mi? Onay bekleyenler de gönderilir. Günde en çok 5. Onay 90 gün geçerlidir." })),
      card("Chrome eklentisi", note(h("a", { href: new URL("aky-extension.zip", document.baseURI).href }, "Eklenti ZIP dosyasını indir"))),
    ];
  },
};
