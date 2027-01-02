// One posting as the panel shows it: its fields, its two statuses, the state of its documents and what can be done with
// them. The list and the posting's own page both read from here, so they never disagree.
import { h, icon, out, safeUrl } from "./ui.js";
import { label } from "./labels.js";

export const AREAS = {
  PROJECT_CONTROLS: "Proje kontrol", PLANNING: "Planlama", COST: "Maliyet kontrolü ve yönetimi", CONTRACTS_COMMERCIAL: "Sözleşme ve ticari yönetim",
  TENDER: "İhale ve teklif", TECHNICAL_OFFICE: "Teknik ofis", PROJECT_MANAGEMENT: "Proje yönetimi", ENGINEERING_MANAGEMENT: "Mühendislik yönetimi",
  CONSTRUCTION_MANAGEMENT: "İnşaat yönetimi", PROCUREMENT: "Satın alma ve taşeron", CONSULTANCY: "Müşavirlik", SUPERVISION: "Kontrollük",
  ASRS_AUTOMATION: "AS/RS ve otomasyon", OTHER: "Diğer",
};
export const SECTORS = {
  ASRS_INTRALOGISTICS: "AS/RS ve intralojistik", INDUSTRIAL: "Endüstriyel tesisler", LOGISTICS_WAREHOUSE: "Lojistik ve depo", EPC: "EPC", INFRASTRUCTURE: "Altyapı",
  BUILDINGS: "Bina ve üstyapı", DATA_CENTRE: "Veri merkezi", RAIL_METRO: "Demiryolu ve metro", ENERGY: "Enerji", CONSULTANCY: "Müşavirlik", OTHER: "Diğer",
};
export const SENIORITY = {
  JUNIOR: "Junior", ENGINEER: "Mühendis", SPECIALIST: "Uzman", SENIOR: "Kıdemli mühendis / uzman", LEAD_CHIEF: "Lider / Şef", SUPERVISOR: "Süpervizör",
  MANAGER: "Müdür", SENIOR_MANAGER: "Kıdemli müdür", DIRECTOR: "Direktör", EXECUTIVE: "Üst yönetim", UNKNOWN: "Belirsiz",
};
export const MODELS = { ONSITE: "Ofiste / sahada", HYBRID: "Hibrit", REMOTE: "Uzaktan" };
export const EMPLOYMENT = { FULL_TIME: "Tam zamanlı", PART_TIME: "Yarı zamanlı", CONTRACT: "Sözleşmeli", TEMPORARY: "Geçici", INTERNSHIP: "Staj" };
export const REGIONS = { TR: "Türkiye", EU: "Avrupa Birliği", UK: "Birleşik Krallık", ME: "Orta Doğu", NA: "Kuzey Amerika", ANZ: "Avustralya ve Yeni Zelanda", OTHER: "Diğer" };
export const SIDES = { EUROPE: "Avrupa yakası", ASIA: "Anadolu yakası" };
export const CHANNELS = { API: "API veya e-posta", BROWSER: "Tarayıcı", MANUAL: "Elle" };
export const CATEGORIES = { CONTROLS_OFFICE: "Proje Kontrol ve Teknik Ofis", COMMERCIAL_CONTRACTS: "Ticari ve Sözleşme",
  PROJECT_ENGINEERING: "Proje ve Mühendislik Yönetimi", CONSULTANCY_TECHNICAL: "Danışmanlık ve Diğer" };
const AREA_CATEGORY = { PROJECT_CONTROLS: "CONTROLS_OFFICE", PLANNING: "CONTROLS_OFFICE", TECHNICAL_OFFICE: "CONTROLS_OFFICE", COST: "COMMERCIAL_CONTRACTS",
  CONTRACTS_COMMERCIAL: "COMMERCIAL_CONTRACTS", TENDER: "COMMERCIAL_CONTRACTS", PROCUREMENT: "COMMERCIAL_CONTRACTS", PROJECT_MANAGEMENT: "PROJECT_ENGINEERING",
  ENGINEERING_MANAGEMENT: "PROJECT_ENGINEERING", CONSTRUCTION_MANAGEMENT: "PROJECT_ENGINEERING" };
export const MAIL = { QUEUED: "E-posta sırada", NEEDS_APPROVAL: "E-posta onayını bekliyor", NO_VERIFIED_CONTACT: "Doğrulanmış adres yok", NOT_ELIGIBLE: "E-posta gönderilmeyecek",
  LIMIT: "E-posta sınırı doldu, sırada", SENT: "E-posta gönderildi", BLOCKED: "E-posta gönderilemedi", UNCERTAIN: "E-posta sonucu belirsiz, Gmail'e bak" };

let regionNames;
export function countryName(code) {
  if (!code) return null;
  if (!/^[A-Z]{2}$/.test(code)) return code;
  try { return (regionNames ??= new Intl.DisplayNames(["tr"], { type: "region" })).of(code === "UK" ? "GB" : code); } catch { return code; }
}

// Where the posting was published, told from its own address. How it reached the system is a different thing (intake).
const HOSTS = [[/(^|\.)linkedin\.com$/, "LinkedIn"], [/(^|\.)kariyer\.net$/, "Kariyer.net"], [/(^|\.)indeed\./, "Indeed"], [/(^|\.)glassdoor\./, "Glassdoor"]];
export function sourceName(j) {
  let host = "";
  try { host = new URL(j.url).hostname; } catch { /* no address */ }
  const known = HOSTS.find(([re]) => re.test(host));
  if (known) return known[1];
  if (j.platform === "COMPANY_SITE" || /^(greenhouse|lever|ashby|workday|smartrecruiters|company|career)/i.test(j.source ?? "")) return "Şirket kariyer sitesi";
  return host.replace(/^www\./, "") || "Kaynak bağlantısı yok";
}
export function intake(source) {
  if (!source) return "Bilinmiyor";
  if (/^manual/i.test(source)) return "Elle eklendi";
  if (/gmail|gemini|intake/i.test(source)) return "E-posta veya dosya aktarımı";
  if (/extension/i.test(source)) return "Chrome eklentisi";
  return "Otomatik tarama";
}

// What the cleaned facts say about a posting wins over the older copy in the list of the day.
const FROM_FACTS = ["company", "title", "location", "country", "city", "region", "city_side", "work_model", "work_area", "work_area_tags", "sectors", "seniority",
  "employment_type", "published_at", "published_precision", "published_raw", "first_seen_at", "last_seen_at", "last_verified_at", "status", "status_reason",
  "source", "platform", "url", "apply_url", "channel", "score", "possible_duplicate_of"];
export function model(fact, daily) {
  const j = { ...fact, ...daily };
  for (const k of FROM_FACTS) if (fact?.[k] !== undefined && fact[k] !== null) j[k] = fact[k];
  j.job_id = Number(j.job_id);
  j.url ??= j.source_url;
  // Without the facts the list of the day holds suitable postings and applications only.
  j.status ??= "SHORTLISTED";
  if (!["SKIPPED", "SUBMITTED_UNVERIFIED", "APPLIED_CONFIRMED"].includes(j.application_status)) j.application_status = "NOT_APPLIED";
  j.category = daily?.category ?? AREA_CATEGORY[j.work_area] ?? (daily ? "CONSULTANCY_TECHNICAL" : null);
  j.areas = [...new Set([j.work_area, ...(j.work_area_tags ?? [])].filter(Boolean))];
  j.seniority ??= "UNKNOWN";
  j.sectors ??= [];
  return j;
}

export const suitable = (j) => j.status === "SHORTLISTED";
export const applied = (j) => ["APPLIED_CONFIRMED", "SUBMITTED_UNVERIFIED"].includes(j.application_status) || Boolean(j.reply) || Boolean(j.offer_at);
export const needsOwner = (j) => ["UNCERTAIN", "BLOCKED"].includes(j.followup) || j.application_status === "SUBMITTED_UNVERIFIED" || Boolean(j.reply && j.reply !== "REJECTION");

// [short name, colour, reason]. The reason is only what the engine recorded; none is made up.
export function postingStatus(j) {
  // the engine's reason starts with the status itself ("Düşük uyum: saha ağırlıklı"), which already stands next to it
  const why = (j.status_reason || (j.flags?.length ? j.flags.map(label).join(", ") : "")).replace(/^(Uygun|İnceleme bekliyor|Düşük uyum|Kapandı)(:\s*|$)/, "");
  if (j.status === "SHORTLISTED") return ["Uygun", "good", why];
  if (j.status === "REVIEW_REQUIRED") return ["İnceleme bekliyor", "warn", why];
  if (j.status === "FILTERED_OUT") return ["Düşük uyum", "none", why];
  if (j.status === "CLOSED") return ["Kapandı", "none", why];
  return ["Değerlendirme bekliyor", "wait", why];
}

export function applicationStatus(j) {
  if (j.offer_at) return ["Teklif alındı", "good"]; // only ever the owner's own word
  if (j.reply === "INTERVIEW") return ["Görüşme aşamasında", "good"];
  if (j.reply === "REJECTION") return ["Olumsuz sonuçlandı", "none"];
  if (j.reply) return ["Yanıt geldi", "warn"];
  if (j.application_status === "SKIPPED") return ["Atlandı", "none"];
  if (j.application_status === "SUBMITTED_UNVERIFIED") return ["Başvuru sonucu belirsiz", "warn"];
  if (j.application_status === "APPLIED_CONFIRMED") {
    if (["UNCERTAIN", "BLOCKED"].includes(j.followup)) return [MAIL[j.followup], "bad"];
    return j.followup === "SENT" ? ["Geri dönüş bekleniyor", "good"] : ["Başvuruldu", "good"];
  }
  if (docState(j, "cv") === "READY" && docState(j, "cover") === "READY") return ["Belgeler hazır", "good"];
  if (suitable(j) && j.preparation_status !== "NEEDS_TEXT") return ["Belgeler hazırlanıyor", "wait"];
  return ["Başvurulmadı", "none"];
}

export const DOC = { READY: ["Hazır", "good"], WORKING: ["Hazırlanıyor", "wait"], REBUILDING: ["Yeniden üretiliyor", "wait"], UNVERIFIED: ["Doğrulanamadı", "bad"], NONE: ["Mevcut değil", "none"] };
export const failed = new Set(); // documents that did not pass the check at a click, until the page is loaded again
const PRINT = /^[0-9a-f]{64}$/;
export function docState(j, kind) {
  if (failed.has(`${j.job_id}:${kind}`)) return "UNVERIFIED";
  if (j.documents_ready) {
    if (kind === "cover" && j.cover_current === false) return "WORKING";
    const [path, print] = kind === "cv" ? [j.cv_path, j.cv_sha256] : [j.cover_path, j.cover_sha256];
    if (!path) return "NONE";
    return PRINT.test(print ?? "") ? "READY" : "UNVERIFIED";
  }
  if (j.rebuilding) return "REBUILDING";
  return suitable(j) && j.preparation_status !== "NEEDS_TEXT" ? "WORKING" : "NONE";
}
export const letterOf = (j) => j.letter_edited ?? j.letter_text ?? "";

// Dates. A date the source only gave roughly is shown roughly, and a missing one is never filled with the day it was found.
const date = new Intl.DateTimeFormat("tr-TR", { timeZone: "Europe/Istanbul", day: "numeric", month: "short", year: "numeric" });
export function age(t) {
  const days = Math.max(0, Math.floor((Date.now() - Date.parse(t)) / 86_400_000));
  if (days < 1) return "bugün";
  if (days < 14) return `${days} gün önce`;
  if (days < 60) return `${Math.round(days / 7)} hafta önce`;
  return days < 365 ? `${Math.round(days / 30)} ay önce` : `${Math.floor(days / 365)} yıl önce`;
}
export function published(j) {
  if (!j.published_at) return j.published_raw || "Bilinmiyor";
  return j.published_precision === "APPROXIMATE" ? `yaklaşık ${age(j.published_at)}` : date.format(new Date(j.published_at));
}
export const dayOf = (t) => (t ? date.format(new Date(t)) : "Bilinmiyor");

export const button = (name, onclick, cls = "plain", attrs = {}) => h("button", { class: cls, type: "button", onclick, ...attrs }, name);
export const pill = (name, tone) => h("span", { class: `badge ${tone}` }, icon(tone), name);

const BROKEN = ["NOT_THIS_POSTING", "NO_FINGERPRINT", "FINGERPRINT_MISMATCH", "FILE_MISSING", "NOT_A_PDF"];

export function saveBytes(name, content, type) {
  const a = h("a", {});
  a.setAttribute("href", URL.createObjectURL(new Blob([content], { type })));
  a.setAttribute("download", name);
  document.body.append(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(a.href), 1000);
}

// The pack of this posting as it is at the moment of the click, not as it was when the page was loaded.
async function current(api, j) {
  const fresh = await api.posting(j.job_id);
  if (fresh && Number(fresh.job_id) !== j.job_id) throw Object.assign(new Error("NOT_THIS_POSTING"), { code: "NOT_THIS_POSTING" });
  return fresh ?? { ...j, letter: letterOf(j), cover_current: j.cover_current };
}
const fail = (code) => Object.assign(new Error(code), { code });

// The checked bytes of one document of one posting, or an error; nothing stands in for a file that does not prove to be right.
export async function document_(api, j, kind) {
  const now = await current(api, j);
  if (kind === "cover" && now.cover_current === false) throw fail("BEING_PREPARED");
  const [path, print] = kind === "cv" ? [now.cv_path, now.cv_sha256] : [now.cover_path, now.cover_sha256];
  if (!path) throw fail("NOT_READY");
  return api.checkedFile(j.job_id, path, print);
}
export async function refused(api, j, kind, e) {
  if (e.code === "BEING_PREPARED") return "PDF yeni metinle hazırlanıyor.";
  if (e.code === "NOT_READY") return "Bu belge şu an hazır değil.";
  if (!BROKEN.includes(e.code)) return `İndirilemedi (${e.code ?? "HATA"}). Yeniden dene.`;
  failed.add(`${j.job_id}:${kind}`);
  try {
    await api.daily({ rebuild: String(j.job_id) });
    return "Bu ilanın belgesi doğrulanamadı. Yeniden hazırlanıyor.";
  } catch { return `Bu ilanın belgesi doğrulanamadı (${e.code}).`; }
}

export function download(api, j, kind, name, attrs = {}) {
  const say = h("span", { class: "say error", role: "alert" });
  const b = button(name, async () => {
    b.disabled = true;
    say.textContent = "";
    try {
      const got = await document_(api, j, kind);
      saveBytes(got.name, got.bytes, "application/pdf");
    } catch (e) { say.textContent = await refused(api, j, kind, e); }
    b.disabled = false;
  }, "plain", { disabled: !["READY", "UNVERIFIED"].includes(docState(j, kind)), ...attrs });
  return [b, say];
}

// When the browser refuses the clipboard the text is shown ready selected, for the person to copy by hand.
function byHand(value) {
  const area = h("textarea", { rows: 12, readonly: true, "aria-label": "Kopyalanacak metin" });
  area.value = value;
  const box = h("dialog", { class: "sheet" }, h("h2", {}, "Metni kopyala"), h("p", {}, "Tarayıcı panoya izin vermedi. Metin seçili: kopyala komutunu kullan."),
    area, h("div", { class: "stack" }, button("Tümünü seç", () => area.select()), button("Kapat", () => box.close(), "main")));
  box.addEventListener("close", () => box.remove());
  document.body.append(box);
  box.showModal();
  area.select();
}

// `text` is a promise: Safari allows the clipboard only when it is asked for inside the tap itself.
export async function toClipboard(text) {
  try {
    if (navigator.clipboard?.write && globalThis.ClipboardItem) {
      await navigator.clipboard.write([new ClipboardItem({ "text/plain": text.then((t) => new Blob([t], { type: "text/plain" })) })]);
    } else await navigator.clipboard.writeText(await text);
    return true;
  } catch {
    byHand(await text); // rejects when there is no text at all, and the caller says so
    return false;
  }
}

export function copyLetter(api, j, name, attrs = {}) {
  const say = h("span", { class: "say", role: "status" });
  const b = button(name, async () => {
    b.disabled = true;
    say.textContent = "";
    const text = current(api, j).then((now) => { if (!now.letter) throw fail("NO_LETTER"); return now.letter; });
    try { say.textContent = (await toClipboard(text)) ? "Kopyalandı" : ""; } catch (e) {
      say.textContent = e.code === "NO_LETTER" ? "Bu ilanın güncel ön yazısı yok. Yeniden hazırlanıyor." : `Kopyalanamadı (${e.code ?? "HATA"}).`;
    }
    b.disabled = false;
    setTimeout(() => { say.textContent = ""; }, 4000);
  }, "plain", { disabled: !letterOf(j), ...attrs });
  return [b, say];
}

// The extension reports the same way. A mail can only follow a confirmed application.
export function report(api, j, result, name, question, cls = "plain") {
  const say = h("span", { class: "say", role: "status" });
  const b = button(name, async () => {
    if (!confirm(question)) return;
    b.disabled = true;
    try {
      const r = await api.assist("POST", `/v4/assistant/jobs/${j.job_id}/application-result`, { result, platform: "panel", cv_revision: j.cv_revision ?? null });
      say.textContent = `Kaydedildi. ${MAIL[r.followup] ?? ""}`;
      setTimeout(() => dispatchEvent(new Event("aky-refresh")), 1200);
    } catch (e) { say.textContent = `Kaydedilemedi (${e.code ?? "HATA"}).`; b.disabled = false; }
  }, cls);
  return [b, say];
}

export function applicationButtons(api, j) {
  const open = ["NOT_APPLIED", "SUBMITTED_UNVERIFIED"].includes(j.application_status);
  return [
    open && report(api, j, "USER_CONFIRMED", "Başvurdum", `"${j.title}" (${j.company}) için başvuruyu tamamladın mı? E-posta onayı açıksa firmaya tek e-posta gider.`),
    j.application_status === "NOT_APPLIED" && report(api, j, "SKIPPED", "Atla", `"${j.title}" (${j.company}) atlansın mı?`, "quiet"),
  ];
}

// An offer is noted by hand, on an application that went out, and can be taken back.
export function offerButton(api, j) {
  if (!applied(j)) return null;
  const on = !j.offer_at, say = h("span", { class: "say", role: "status" });
  const b = button(on ? "Teklif aldım" : "Teklif işaretini kaldır", async () => {
    if (!confirm(on ? `"${j.title}" (${j.company}) için teklif aldın mı?` : `"${j.title}" (${j.company}) için teklif işareti kaldırılsın mı?`)) return;
    b.disabled = true;
    try {
      await api.offer(j.job_id, on);
      dispatchEvent(new Event("aky-refresh"));
    } catch (e) { say.textContent = `Kaydedilemedi (${e.code ?? "HATA"}).`; b.disabled = false; }
  }, "quiet");
  return [b, say];
}

// What stands under the posting's own headings, line by line and unchanged. A text without such a heading has no list:
// nothing is picked out of running prose.
const HEADINGS = {
  duties: /^((key |main |your |primary |core |principal )?(responsibilities|duties)( and (duties|accountabilities|responsibilities))?|(key )?accountabilities|what you('|’)?(ll| will) (do|be doing)|your (role|tasks)|(temel )?(sorumluluklar(ınız)?|görev ve sorumluluklar|iş tanımı))$/i,
  wanted: /^((key |minimum |preferred |required |desired |essential |job )?(requirements|qualifications|skills( and (experience|competencies|qualifications))?|competencies)|qualifications (and|&) (experience|skills)|(skills|experience) (and|&) (qualifications|experience)|what (we('|’)?re looking for|you('|’)?(ll| will) (need|bring))|who you are|about you|(aranan )?(nitelikler|yetkinlikler|özellikler)|genel nitelikler)$/i,
};
const OTHER_HEADING = /^(benefits|what we offer|we offer|why (join|us).*|about (us|the (company|role|team|project))|company (description|profile)|how to apply|location|additional information|hakkımızda|yan haklar|sunduklarımız|şirket hakkında|başvuru)$/i;
const BULLET = /^([•·▪●◦‣*–-]|\d{1,2}[.)])\s*/;
export function listed(description) {
  const found = { duties: [], wanted: [] };
  let open = null;
  for (const raw of String(description ?? "").split("\n")) {
    const line = raw.trim().replace(BULLET, "");
    if (!line) continue;
    const head = line.replace(/\s*[:：]\s*$/, "").trim();
    const kind = head.length <= 60 && Object.keys(HEADINGS).find((k) => HEADINGS[k].test(head));
    if (kind) { open = kind; continue; }
    // any other heading, or a long paragraph, ends the list
    if ((head.length <= 60 && (OTHER_HEADING.test(head) || head !== line)) || line.length > 400) { open = null; continue; }
    if (open && found[open].length < 40) found[open].push(line);
  }
  return found;
}

export const applyLink = (j, text = "İlana git", cls = "main") => {
  const url = safeUrl(j.apply_url) ?? safeUrl(j.url);
  return url ? out(url, text, cls) : null;
};
