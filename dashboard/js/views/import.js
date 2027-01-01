// Postings found outside, as a JSON file or pasted text. The database checks and stores them; nothing here sends anything.
import { card, h, note, num } from "../ui.js";

const PER_CALL = 25;
const CALL_CHARS = 800_000;
const MAX_CHARS = 5_000_000;
const MAX_JOBS = 1000;
const SHOWN = [["total", "Dosyadaki ilan"], ["new", "Yeni eklenen"], ["duplicate", "Mükerrer"], ["updated", "Güncellenen"],
  ["needs_text", "Açıklaması eksik"], ["invalid", "Geçersiz"], ["expired", "Süresi geçmiş"], ["queued", "Hazırlık kuyruğuna alınan"]];
const WHY = { NOT_AN_OBJECT: "ilan kaydı değil", BAD_TITLE: "unvan yok veya geçersiz", BAD_EMPLOYER: "şirket yok veya geçersiz", BAD_URL: "geçerli ilan bağlantısı yok", TEXT_TOO_LONG: "ilan metni çok uzun" };

// A plain list, or an object with `jobs` and optionally `metadata`. A code fence around the JSON is ignored.
export function parse(text) {
  if (text.length > MAX_CHARS) throw new Error("Dosya çok büyük (en çok 5 MB).");
  const raw = text.replace(/^\uFEFF/, "").trim().replace(/^```[a-z]*\s*/i, "").replace(/\s*```$/, "");
  let data;
  try { data = JSON.parse(raw); } catch { throw new Error("Metin geçerli bir JSON değil."); }
  const jobs = Array.isArray(data) ? data : data?.jobs;
  if (!Array.isArray(jobs) || !jobs.length) throw new Error("İlan listesi bulunamadı: bir dizi veya \"jobs\" alanı olmalı.");
  if (jobs.length > MAX_JOBS) throw new Error(`Bir seferde en çok ${MAX_JOBS} ilan aktarılabilir.`);
  if (data.schema_version && data.schema_version !== "aky.discovery.v1") throw new Error("Bu dosya sürümü desteklenmiyor (aky.discovery.v1 bekleniyor).");
  const meta = data.metadata ?? {};
  const batch = data.batch_id ? { batch_id: String(data.batch_id), schema_version: data.schema_version, source_agent: data.source_agent,
    scanned_at: data.scanned_at, window_hours: data.window_hours, via: "panel" } : null;
  return { jobs, batch, channel: String(meta.channel ?? meta.platform ?? meta.source ?? "").slice(0, 40) };
}

function parts(jobs) {
  const out = [[]];
  let chars = 0;
  for (const job of jobs) {
    const n = JSON.stringify(job).length;
    if (out.at(-1).length && (out.at(-1).length >= PER_CALL || chars + n > CALL_CHARS)) { out.push([]); chars = 0; }
    out.at(-1).push(job);
    chars += n;
  }
  return out;
}

async function send(api, { jobs, channel, batch }, progress) {
  const sum = Object.fromEntries(SHOWN.map(([k]) => [k, 0]));
  sum.errors = [];
  let offset = 0;
  const all = parts(jobs);
  for (const [i, items] of all.entries()) {
    progress(`Aktarılıyor: ${num(offset)} / ${num(jobs.length)}`);
    let r;
    try {
      r = await api.act("import_discovery_json", { items, channel, offset, batch, run: i === all.length - 1, confirm: true }, crypto.randomUUID());
    } catch (e) {
      e.done = offset;
      throw e;
    }
    for (const [k] of SHOWN) sum[k] += r[k] ?? 0;
    sum.errors.push(...r.errors);
    sum.run = r.run;
    offset += items.length;
  }
  return sum;
}

const result = (r) => [
  h("h3", {}, "Aktarım sonucu"),
  h("div", { class: "tiles" }, SHOWN.map(([k, name]) => h("div", { class: "tile" }, h("span", {}, name), h("b", {}, num(r[k]))))),
  r.errors.length > 0 && h("details", {}, h("summary", {}, "Geçersiz kayıtlar"), h("ul", {}, r.errors.slice(0, 50).map((x) => h("li", {}, `${x.n}. kayıt: ${WHY[x.code] ?? x.code}`)))),
  note(r.queued ? (r.run === "REQUESTED" ? "Hazırlık çalışması istendi. Puanlama ve CV'ler birkaç dakika içinde listeye düşer." : "İlanlar kuyrukta. Bir sonraki hazırlık çalışmasında puanlanır.")
    : "Kuyruğa yeni iş eklenmedi."),
  note("Puanı AKY verir. Hiçbir başvuru veya e-posta gönderilmez."),
];

export function importer(api) {
  const out = h("div", {}), say = h("p", { class: "error", role: "alert" });
  const file = h("input", { type: "file", name: "file", accept: ".json,application/json,text/plain" });
  const text = h("textarea", { name: "json", rows: 8, placeholder: "[{\"title\": \"…\", \"employer\": \"…\", \"url\": \"…\"}]", spellcheck: "false" });
  const go = h("button", { class: "plain" }, "İçe aktar");
  const form = h("form", { class: "act", hidden: true, onsubmit: async (e) => {
    e.preventDefault();
    go.disabled = true;
    say.textContent = "";
    out.replaceChildren();
    try {
      const source = file.files[0] ? await file.files[0].text() : text.value;
      if (!source.trim()) throw new Error("Bir JSON dosyası seç veya metni yapıştır.");
      const r = await send(api, parse(source), (t) => { say.textContent = t; });
      say.textContent = "";
      out.replaceChildren(...result(r).filter(Boolean));
      file.value = "";
      text.value = "";
    } catch (x) {
      say.textContent = x.code ? `Aktarılamadı (${x.code}). ${x.done ? `İlk ${x.done} kayıt alındı; ` : ""}yeniden deneyebilirsin, aynı ilan iki kez eklenmez.` : x.message;
    } finally { go.disabled = false; }
  } }, h("label", { class: "field" }, h("span", {}, "JSON dosyası"), file), h("label", { class: "field" }, h("span", {}, "veya JSON metnini yapıştır"), text), go, say, out);
  const open = h("button", { class: "plain", type: "button", "aria-expanded": "false", onclick: () => {
    form.hidden = !form.hidden;
    open.setAttribute("aria-expanded", String(!form.hidden));
  } }, "İlanları İçe Aktar");
  return card(null, open, form);
}
