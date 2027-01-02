// One posting on one page: the facts, both statuses, its documents ready to read and download, the letter to edit and
// copy, why it scored as it did, the full text and what has happened.
import { card, empty, facts, h, note, num, out, when } from "../ui.js";
import { label } from "../labels.js";
import { AREAS, CHANNELS, DOC, EMPLOYMENT, MAIL, MODELS, SECTORS, SENIORITY, applicationButtons, applicationStatus, applyLink, button, copyLetter, countryName,
  dayOf, docState, document_, download, intake, letterOf, listed, model, offerButton, pill, postingStatus, published, refused, saveBytes, sourceName, toClipboard } from "../posting.js";

const PARTS = [["role", "Görev uyumu", 40], ["office", "Görev kapsamı eşleşmesi", 25], ["location", "Konum", 15], ["seniority", "Kıdem", 10], ["company", "Sektör", 10]];
let previews = []; // object URLs of the last shown page

// A PDF the browser can show stands on the page; it is fetched (and checked) only when it scrolls into view.
function preview(api, j, kind, title) {
  if (!navigator.pdfViewerEnabled || innerWidth < 900 || docState(j, kind) !== "READY") return null;
  const box = h("div", { class: "preview" }, note(`${title} yükleniyor…`));
  const seen = new IntersectionObserver(async ([entry]) => {
    if (!entry.isIntersecting) return;
    seen.disconnect();
    try {
      const got = await document_(api, j, kind);
      const url = URL.createObjectURL(new Blob([got.bytes], { type: "application/pdf" }));
      previews.push(url);
      box.replaceChildren(h("iframe", { src: url, title }));
    } catch (e) { box.replaceChildren(h("p", { class: "error", role: "alert" }, `Önizleme gösterilemedi (${e.code ?? "HATA"}). İndirme düğmesi belgeyi yeniden denetler.`)); } // looking never changes anything
  }, { rootMargin: "200px" });
  seen.observe(box);
  return box;
}

function documents(api, j) {
  const one = (kind, title) => {
    const [state, tone] = DOC[docState(j, kind)];
    return h("div", { class: "block" }, h("div", { class: "head" }, h("h3", {}, title), pill(state, tone)),
      h("div", { class: "stack" }, download(api, j, kind, `${title} PDF indir`)),
      kind === "cv" && j.documents_ready && h("small", {}, `Sürüm ${j.cv_revision}`, j.cv_built_at && [" · ", when(j.cv_built_at)],
        j.keyword_coverage !== null && j.keyword_coverage !== undefined && ` · anahtar kelime kapsaması %${Math.round(j.keyword_coverage * 100)}`),
      preview(api, j, kind, title));
  };
  return h("div", { class: "two" }, one("cv", "CV"), one("cover", "Ön yazı"));
}

// The owner's wording becomes a new version: the database keeps it, the next run makes its PDF, and every copy takes it.
function editor(api, j) {
  if (!j.letter_text && !j.letter_edited) return empty("Ön yazı henüz yok. Bir sonraki hazırlık çalışmasında yazılır.");
  const info = j.letter_edited ? j.letter_edited_info : j.letter_info;
  const sent = ["APPLIED_CONFIRMED", "SUBMITTED_UNVERIFIED"].includes(j.application_status); // what went out stays as it was
  const area = h("textarea", { readonly: sent, rows: 18, maxlength: "12000", "aria-label": "Ön yazı metni", lang: j.letter_language ?? "en", spellcheck: "true" });
  area.defaultValue = area.value = letterOf(j);
  const size = h("small", {}), say = h("p", { class: "say", role: "status" });
  const dirty = () => area.value !== area.defaultValue;
  const keep = button("Kaydet", () => put(area.value), "main", { disabled: true });
  const count = () => {
    size.textContent = `${num(area.value.trim().split(/\s+/).filter(Boolean).length)} kelime${dirty() ? " · kaydedilmedi" : ""}`;
    keep.disabled = !dirty() || !area.value.trim();
  };
  const put = async (value) => {
    keep.disabled = true;
    say.textContent = "Kaydediliyor…";
    try {
      await api.daily({ job_id: String(j.job_id), letter: value });
      area.defaultValue = area.value;
      say.textContent = "Kaydedildi. Kopyalama yeni metni kullanır; PDF hazırlanana kadar indirme kapalıdır.";
      setTimeout(() => dispatchEvent(new Event("aky-refresh")), 1500);
    } catch (e) {
      say.textContent = e.code === "ALREADY_APPLIED" ? "Bu ilana başvuruldu: gönderilen belgenin metni değiştirilmez."
        : `Kaydedilemedi (${e.code ?? "HATA"}). Metin değişmedi, yeniden dene.`;
      count();
    }
  };
  area.addEventListener("input", count);
  count();
  const copyThis = button("Ekrandaki metni kopyala", async () => {
    const edited = dirty();
    say.textContent = (await toClipboard(Promise.resolve(area.value))) ? (edited ? "Kopyalandı. Dikkat: bu metin henüz kaydedilmedi." : "Kopyalandı.") : "";
  }, "plain");
  return h("div", { class: "editor" },
    h("p", { class: "note" }, info ? `İç kalite puanı ${info.score}/100` : "Düzenlediğin metin bir sonraki çalışmada puanlanır", j.letter_edited ? " · senin metnin" : " · otomatik metin",
      j.cover_current === false && " · PDF yeni metinle hazırlanıyor"),
    info?.reasons?.length ? note(info.reasons.join(". ")) : null,
    sent ? note("Bu ilana başvuruldu: gönderilen belgenin metni değiştirilmez.") : null,
    area, size,
    h("div", { class: "stack" }, !sent && keep, copyThis,
      j.letter_short && button("Kısa sürümü kopyala", async () => { say.textContent = (await toClipboard(Promise.resolve(j.letter_short))) ? "Kopyalandı." : ""; }),
      button("Metni indir (.txt)", () => saveBytes(`on-yazi-${j.job_id}.txt`, area.value, "text/plain;charset=utf-8"), "quiet"),
      !sent && j.letter_edited && button("Otomatik metne dön", () => { if (confirm("Senin metnin silinip otomatik metne dönülsün mü?")) put(""); }, "quiet")),
    say);
}

function mail(j, extra) {
  const who = extra.contacts?.[0];
  return [
    h("p", {}, j.followup && j.followup !== "NONE" ? MAIL[j.followup] ?? j.followup : extra.drafts?.length ? "Taslak hazır, gönderilmedi." : "E-posta taslağı yok."),
    who ? h("p", {}, [who.name, who.role, who.email].filter(Boolean).join(" · "), " ", out(who.source_url, "Adresin kaynağı")) : extra.drafts?.length ? note("Yayımlanmış bir iş adresi bulunamadı.") : null,
    (extra.drafts ?? []).map((x) => {
      const body = x.sent_at ? x.body_after_application : x.body;
      const say = h("span", { class: "say", role: "status" });
      return h("details", {}, h("summary", {}, x.subject), h("pre", { class: "draft" }, body),
        h("div", { class: "stack" }, button("E-postayı kopyala", async () => { say.textContent = (await toClipboard(Promise.resolve(`${x.subject}\n\n${body}`))) ? "Kopyalandı." : ""; }), say));
    }),
  ];
}

// The country is added only when the place does not name it already.
function where(j) {
  const at = j.city || j.location || "", country = countryName(j.country);
  const named = country && [country, j.country === "TR" ? "Turkey" : country].some((c) => at.toLocaleLowerCase("tr-TR").includes(c.toLocaleLowerCase("tr-TR")));
  return [at, !named && country].filter(Boolean).join(", ") || "Konum belirtilmemiş";
}

const section = (id, title, ...body) => h("section", { class: "card", id }, h("h2", {}, title), ...body);

export default {
  path: "ilan", title: "İlan", parent: "basvuru",
  load: async (api, args) => {
    const id = Number(args.id);
    const optional = (p) => p.catch((e) => { if (e.status === 404 || e.status === 409) return null; throw e; });
    const [daily, all, view, posting, more] = await Promise.all([api.daily(), api.facts(), api.view("job", { id: args.id }), api.posting(id), api.portal()]);
    const extra = { description: posting?.description, drafts: [], contacts: [] };
    const mine = daily.items.find((x) => Number(x.job_id) === id);
    if (mine) {
      const ask = (what) => optional(api.assist("GET", `/v4/assistant/jobs/${id}${what}`));
      const [full, drafts, contacts] = await Promise.all([posting ? null : ask(""), ask("/drafts"), ask("/contacts")]);
      extra.description ??= full?.description;
      extra.drafts = drafts?.drafts ?? [];
      extra.contacts = contacts?.contacts ?? [];
    }
    const fact = all?.items.find((x) => Number(x.job_id) === id);
    const known = more && (more.items.find((x) => Number(x.job_id) === id) ?? {});
    return { at: view.at, data: { view: view.data, fact, mine, posting, extra, known } };
  },
  render({ data: d }, args, api) {
    for (const url of previews.splice(0)) URL.revokeObjectURL(url);
    const v = d.view;
    if (!v) return [card(null, empty("Bu ilan bulunamadı."))];
    const s = v.score;
    // The posting's own page knows the full record; the pack is the one of this posting as it is now.
    const base = { job_id: v.id, title: v.title, company: v.company, location: v.location, status: v.status, source: v.source, url: v.url, apply_url: v.apply_url,
      published_at: v.published_at, first_seen_at: v.first_seen_at, last_seen_at: v.last_seen, score: s?.total, flags: s?.flags, work_model: v.workplace_type };
    const { job_id: _, description: _d, ...pack } = d.posting ?? {};
    const real = v.applications.find((a) => a.world === "REAL" && ["APPLIED_CONFIRMED", "SUBMITTED_UNVERIFIED"].includes(a.state));
    const { job_id: _k, ...known } = d.known ?? {};
    const j = model(d.fact ?? base, { ...base, application_status: real?.state, ...d.mine, ...known, ...pack, ...(d.posting ? { documents_ready: Boolean(d.posting.cv_path) } : {}) });
    const under = listed(d.extra.description);
    const items = (title, list, none) => [h("h3", {}, title), list.length ? h("ul", { class: "plainlist" }, list.map((x) => h("li", {}, x))) : note(none)];
    const [posting, postingTone, why] = postingStatus(j), [application, tone] = applicationStatus(j);
    const need = j.requirements ?? {};
    const history = (v.history ?? []).filter((x) => !String(x.code).startsWith("SIMULAT"));
    if (args.bolum) setTimeout(() => document.getElementById(args.bolum)?.scrollIntoView(), 0);
    return [
      h("section", { class: "card hero" },
        h("div", { class: "head" }, h("div", {}, h("h1", {}, j.title), h("p", { class: "who" }, j.company, " · ", where(j))),
          j.score !== undefined && j.score !== null && h("div", { class: "score" }, h("b", {}, num(j.score)), h("small", {}, "uyum"))),
        h("div", { class: "tags" }, pill(posting, postingTone), pill(application, tone), why && h("span", { class: "note" }, why)),
        j.link_status === "GONE" && h("p", { class: "error" }, "İlan bağlantısı kaldırılmış görünüyor", j.link_checked_at && [" · kontrol: ", dayOf(j.link_checked_at)]),
        h("div", { class: "stack" }, applyLink(j), out(j.url, `${sourceName(j)} ilanı`, "plain"), copyLetter(api, j, "Ön yazıyı kopyala"), applicationButtons(api, j), d.known && offerButton(api, j))),
      section("belgeler", "Belgeler", documents(api, j)),
      section("onyazi", "Ön yazı metni", editor(api, j)),
      section("bilgiler", "İlan bilgileri", facts(
        ["Çalışma alanı", j.areas.length ? j.areas.map((a) => AREAS[a] ?? a).join(", ") : "Belirsiz"], ["Sektör", j.sectors.length ? j.sectors.map((x) => SECTORS[x] ?? x).join(", ") : "Belirsiz"],
        ["Kıdem", SENIORITY[j.seniority] ?? j.seniority], ["Çalışma modeli", MODELS[j.work_model] ?? "Belirsiz"], ["İstihdam türü", EMPLOYMENT[j.employment_type] ?? "Belirtilmemiş"],
        ["Yayın tarihi", published(j)], ["Bulunma tarihi", dayOf(j.first_seen_at)], ["Son görülme", dayOf(j.last_seen_at)], ["Son doğrulama", dayOf(j.last_verified_at)],
        ["İlandaki maaş", d.known ? j.salary ?? "Belirtilmemiş" : "Bilinmiyor"], ["Maaş beklentin", j.salary_expectation ?? v.salary_expectation?.value ?? "Kayıtlı değil"], ["Başvuru kanalı", CHANNELS[j.channel] ?? "Belirsiz"],
        ["Kaynak", sourceName(j)], ["Sisteme alınma", intake(j.source)]),
        h("p", {}, j.company_site || j.careers_url
          ? [out(j.company_site, "Şirketin sitesi", "plain"), " ", out(j.careers_url, "Şirketin kariyer sayfası", "plain")]
          : "Şirket sitesi: kayıtlı değil."),
        j.possible_duplicate_of && h("p", {}, h("a", { href: `#/ilan/${j.possible_duplicate_of}` }, "Bu ilana çok benzeyen başka bir kayıt var"))),
      section("beklentiler", "Sorumluluklar ve aranan yetkinlikler",
        note("İlan metnindeki kendi başlıklarının altında yazanlar, olduğu gibi."),
        items("Temel sorumluluklar", under.duties, "İlanda ayrı bir sorumluluk başlığı bulunamadı. Tam metin aşağıda."),
        items("Aranan yetkinlikler", under.wanted, "İlanda ayrı bir nitelik başlığı bulunamadı. Tam metin aşağıda.")),
      section("uyum", "Uyum ve gerekçeler",
        s ? h("ul", { class: "parts" }, PARTS.filter(([k]) => typeof s.parts[k] === "number").map(([k, name, max]) => h("li", {}, h("span", {}, name), h("b", {}, `${num(s.parts[k])} / ${max}`)))) : empty("Puanlanmadı."),
        s?.rejected?.length > 0 && h("p", {}, `Eleme nedeni: ${s.rejected.map(label).join(", ")}`),
        s?.flags?.length > 0 && h("p", {}, `Bilgi notları: ${s.flags.map(label).join(", ")}`),
        need.matched?.length > 0 && [h("h3", {}, "Deneyiminde karşılığı olan beklentiler"), h("ul", { class: "tagslist" }, need.matched.map((x) => h("li", {}, x)))],
        need.gaps?.length > 0 && [h("h3", {}, "Karşılığı bulunmayan veya doğrulanmamış beklentiler"), h("ul", { class: "tagslist gap" }, need.gaps.map((x) => h("li", {}, x)))]),
      section("metin", "İlan metni", d.extra.description ? h("div", { class: "jd" }, d.extra.description) : empty(v.text_length ? "İlan metni veritabanı güncellendikten sonra burada görünür." : "Bu ilanın metni yok.")),
      section("eposta", "Firma ve e-posta", mail(j, d.extra)),
      section("gecmis", "Geçmiş",
        h("p", {}, "Sisteme giriş: ", when(j.first_seen_at), j.applied_at && [" · Başvuru: ", when(j.applied_at), ` ${j.applied_on || ""}`]),
        history.length ? h("ol", { class: "history" }, history.map((x) => h("li", {}, when(x.at), h("span", {}, h("b", {}, label(x.code)))))) : empty("Kayıt yok.")),
    ];
  },
};
