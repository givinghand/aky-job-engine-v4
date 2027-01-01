// The owner's working screen for assisted applications: what is ready, its documents, the draft, and what happened.
import { card, empty, h, note, num, out, select } from "../ui.js";
import { step } from "./actions.js";

const FILTERS = ["source", "country", "min_score", "preparation_status", "application_status", "offset"];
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

const documents = (api, id) => later("CV ve ön yazı", async () => {
  const d = await api.assist("GET", `/v4/assistant/jobs/${id}/documents`);
  const links = [];
  for (const f of d.documents.filter((x) => x.path.endsWith(".pdf"))) links.push(h("p", {}, out(await api.fileLink(f.path), f.kind === "cv_pdf" ? "CV indir" : "Ön yazı indir")));
  return [note(`CV sürümü ${d.cv_revision}. Bağlantılar iki dakika geçerlidir.`), ...links];
});

const draft = (api, id) => later("İletişim ve e-posta taslağı", async () => {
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

const item = (api, j) => h("article", { class: "block" },
  h("h3", {}, h("a", { href: `#/ilan/${j.job_id}` }, j.title), h("small", {}, `${j.company} · ${j.location || "Konum belirtilmemiş"}`)),
  h("p", {}, [`Puan ${num(j.score)}`, j.source, PREP[j.preparation_status], APPLIED[j.application_status], MAIL[j.followup], REPLY[j.reply]].filter(Boolean).join(" · ")),
  h("p", {}, "Maaş beklentisi: ", j.salary_expectation ?? "Kayıtlı değil"),
  h("p", { class: "tags" }, out(j.source_url, "İlan"), j.apply_url !== j.source_url && out(j.apply_url, "Başvuru sayfası")),
  j.documents_ready && documents(api, j.job_id),
  j.drafts_ready && draft(api, j.job_id),
  ["NOT_APPLIED", "SKIPPED", "SUBMITTED_UNVERIFIED"].includes(j.application_status) && report(api, j, "USER_CONFIRMED", "Başvuruyu tamamladım", `"${j.title}" için başvuruyu tamamladın mı? Onay açıksa firmaya tek e-posta gider.`),
  j.application_status === "NOT_APPLIED" && report(api, j, "SKIPPED", "Atla", `"${j.title}" atlansın mı?`));

export default {
  path: "basvuru", title: "Başvurular", icon: "good", live: true,
  load: async (api, args) => ({ at: new Date(), data: await api.assist("GET", "/v4/assistant/jobs", Object.fromEntries([...FILTERS, "q"].filter((k) => args[k]).map((k) => [k, args[k]]))) }),
  render({ data: d }, args, api) {
    const change = (e) => go({ ...args, [e.target.name]: e.target.value, offset: "" });
    const at = Number(args.offset) || 0;
    return [
      card(null, h("div", { class: "tiles" }, STAGES.map(([k, name]) => h("div", { class: "tile" }, h("span", {}, name), h("b", {}, num(d.counts[k])))))),
      card("Başvuru sonrası e-posta",
        note(d.followup_approved ? "Onay açık: doğrulanmış başvurudan sonra yayımlanmış profesyonel adrese tek e-posta gider (günde en çok 5, aynı şirkete 7 günde 2 pozisyon)."
          : "Onay kapalı: hiçbir firmaya e-posta gitmez."),
        d.followup_approved
          ? step(api, { action: "revoke_followup", args: {}, button: "E-posta onayını kapat", question: "Başvuru sonrası e-posta kapatılsın mı?" })
          : step(api, { action: "approve_followup", args: { statement: "I APPROVE MAIL AFTER APPLICATION" }, button: "Başvuru sonrası e-postayı onayla",
            question: "Tamamladığını bildirdiğin başvurulardan sonra firmaya CV ve ön yazıyla tek e-posta gönderilsin mi? Onay bekleyenler de gönderilir. Günde en çok 5. Onay 90 gün geçerlidir." })),
      card("Chrome eklentisi", note(h("a", { href: new URL("aky-extension.zip", document.baseURI).href }, "Eklenti ZIP dosyasını indir"))),
      card("Filtreler", h("div", { class: "fields" },
        select("source", "Kaynak", [["", "Hepsi"], ...d.sources.map((s) => [s, s])], args.source, change),
        select("country", "Ülke", [["", "Hepsi"], ...d.countries.map((c) => [c, c])], args.country, change),
        select("min_score", "Eşleşme", [["", "Hepsi"], ["75", "75+"], ["80", "80+"], ["90", "90+"]], args.min_score, change),
        select("preparation_status", "Hazırlık", [["", "Hepsi"], ...Object.entries(PREP)], args.preparation_status, change),
        select("application_status", "Başvuru", [["", "Atlananlar hariç"], ...Object.entries(APPLIED)], args.application_status, change))),
      card(`${num(d.total)} ilan`, d.items.length ? h("div", { class: "grid" }, d.items.map((j) => item(api, j))) : empty("Bu filtrelere uyan ilan yok."),
        d.total > 25 && h("nav", { class: "pages", "aria-label": "Sayfalar" },
          h("button", { class: "plain", disabled: at === 0, onclick: () => go({ ...args, offset: at > 25 ? at - 25 : "" }) }, "Önceki"), h("span", {}, `${num(at + 1)}-${num(Math.min(at + 25, d.total))} / ${num(d.total)}`),
          h("button", { class: "plain", disabled: at + 25 >= d.total, onclick: () => go({ ...args, offset: at + 25 }) }, "Sonraki"))),
    ];
  },
};
