// What the signed-in owner may do from here: answer a form question, say that a session is back, say what happened to an
// unclear submission, ask for a new look. One narrow function of the database, each step confirmed. Nothing is sent.
import { card, empty, h, note, num, out, when } from "../ui.js";
import { label } from "../labels.js";

const ERRORS = {
  BAD_VALUE: "Geçersiz değer.", BAD_AREA: "Bölge adı geçersiz.", STOPPED_RESUME_FIRST: "Önce acil durdurmayı kaldır.", NO_COUNTRY_IN_SEARCH_AREA: "Arama bölgelerinde ülke yok.",
  BAD_RECEIPT: "Makbuz numarası geçersiz. Simülasyonda SIM- ile başlamalı, gerçek başvuruda SIM- ile başlamamalı.",
  BAD_ANSWER: "Cevap boş veya çok uzun.", BAD_SCOPE: "Kapsam geçersiz (default, country:TR veya role:...).", ALREADY_ANSWERED: "Bu soru zaten cevaplanmış.", RESULT_UNCERTAIN: "Önce başvurunun sonucunu kaydet.",
  BAD_DECISION: "Geçersiz inceleme kararı.", FULL_TEXT_NEEDED: "Onaylamak için ilanın tam metni (en az 400 karakter) gerekli.", JOB_NOT_OVERRIDABLE: "Bu ilan artık inceleme beklemiyor.",
  NOT_WAITING_FOR_A_VERDICT: "Bu kayıt artık sonuç beklemiyor.", NOT_WAITING_FOR_A_NEW_LOOK: "Bu iş artık yeniden değerlendirme beklemiyor.",
  PLATFORM_DISABLED: "Bu platform kapatılmış; panelden açılamaz.", OFFLINE: "Sunucuya ulaşılamadı. Yeniden dene; işlem iki kez yapılmaz.",
};
const DONE = { FOLLOWUP_APPROVED: "Onay kaydedildi.", FOLLOWUP_REVOKED: "Onay kapatıldı.", LIVE_APPROVED: "LIVE onayı kaydedildi. Bir sonraki koşudan itibaren geçerli.", SETTING_SAVED: "Ayar kaydedildi.", STOPPED: "Her şey durduruldu.", RUNNING: "Motorlar yeniden çalışıyor.", ON: "Motor açıldı.", OFF: "Motor kapatıldı.", SAVED: "Cevap merkezi cevap bankasına kaydedildi.", QUEUED_AGAIN: "İş yeniden kuyrukta.", MORE_QUESTIONS: "Cevap kaydedildi, başka soru var.", HEALTHY: "Platform açıldı.", CONFIRMED: "Başvuru doğrulandı olarak kaydedildi.", NOT_SENT: "Gönderilmedi olarak kaydedildi.", SHORTLISTED: "İlan uygun olarak onaylandı ve CV kuyruğuna alındı.", FILTERED_OUT: "İlan elendi olarak işaretlendi." };

// A button or a small form. The request id stays the same until the step has worked, so a retry never does it twice.
export function step(api, { action, args, question, button, fields = [] }) {
  let id = crypto.randomUUID(), sent = "";
  const say = h("p", { class: "error", role: "alert" }), go = h("button", { class: "plain" }, button);
  return h("form", { class: "act", onsubmit: async (e) => {
    e.preventDefault();
    const all = { ...args, ...Object.fromEntries(new FormData(e.target)) };
    if (!confirm(question)) return;
    if (sent && sent !== JSON.stringify(all)) id = crypto.randomUUID(); // changed input is a new request
    sent = JSON.stringify(all);
    go.disabled = true;
    say.textContent = "";
    try {
      const answer = await api.act(action, { ...all, confirm: true }, id);
      say.textContent = DONE[answer.state] ?? "Kaydedildi.";
      setTimeout(() => dispatchEvent(new Event("aky-refresh")), 1200);
    } catch (x) {
      say.textContent = ERRORS[x.code] ?? `İşlem tamamlanamadı (${x.code ?? "HATA"}).`;
      go.disabled = false;
    }
  } }, fields, go, say);
}

const field = (title, el) => h("label", { class: "field" }, h("span", {}, title), el);
const about = (r) => [h("b", {}, r.title), h("small", {}, `${r.company} · ${r.platform ?? ""}`), out(r.url, "İlanı aç")];
const list = (rows, draw, none) => (rows.length ? h("ul", { class: "lines stack" }, rows.map((r) => h("li", {}, draw(r)))) : empty(none));

export function actions(d, api) {
  if (!d) return [card("İşlem merkezi", empty("İşlem merkezi henüz veritabanında yok."))];
  const dry = d.mode === "DRY_RUN";
  const missing = d.missing_answers ?? [], readiness = d.readiness ?? [], reviews = d.review_jobs ?? [];
  return [
    card(`Eksik aday cevapları (${num(missing.length)})`, list(missing, (key) => [h("b", {}, label(key)),
      step(api, { action: "answer_question", args: { key }, button: "Bankaya kaydet", question: `"${label(key)}" cevabı merkezi cevap bankasına kaydedilsin ve bundan sonraki başvurularda kullanılsın mı?`,
        fields: [
          field("Standart cevabın", h("textarea", { name: "answer", required: true, maxlength: 2000, rows: 2 })),
          field("Kapsam (isteğe bağlı: default, country:TR, country:EU, country:ME)", h("input", { name: "scope", value: "default", maxlength: 48 })),
        ] })], "Eksik standart cevap yok."),
      missing.length > 0 && note("Kaydettiğin cevap panelde bir daha gösterilmez ve operatöre yalnız adı gider.")),
    card("Ülke veya rol kapsamlı cevap ekle / güncelle",
      step(api, { action: "answer_question", args: {}, button: "Kapsamı kaydet", question: "Seçilen ülke/rol kapsamındaki aday cevabı merkezi cevap bankasına kaydedilsin mi?",
        fields: [
          field("Cevap anahtarı", h("select", { name: "key", required: true },
            ["salary_expectation", "work_authorization_outside_turkiye", "visa_sponsorship_needed", "relocation", "notice_period"]
              .map((k) => h("option", { value: k }, label(k))))),
          field("Ülke / rol kapsamı", h("input", { name: "scope", value: "country:TR", required: true, maxlength: 48, placeholder: "country:TR, country:EU, country:UK, country:ME" })),
          field("Kapsamlı cevap", h("textarea", { name: "answer", required: true, maxlength: 2000, rows: 2 })),
        ] }),
      note("Genel (default) cevaptan ayrı olarak Türkiye (country:TR) veya bölge bazlı maaş / çalışma izni politikalarını buradan kaydedebilirsin.")),
    card("Gerçek operasyon engelleri", list(readiness, (r) => [h("b", {}, label(r.motor)),
      h("small", {}, r.ready ? "Hazır" : r.blockers.map(label).join(" · ")), h("small", {}, ["Son kontrol: ", when(r.at)])], "Henüz kontrol edilmedi. Bu durumda hiçbir motor gerçek gönderime hazır sayılmaz."),
      note("Hazır olmayan motor gerçek gönderim yapmaz; diğer motorlar etkilenmez. Platform oturumunun operatörde kalıcı olduğu doğrulanmış değildir.")),
    card(`İnceleme bekleyen ilanlar (${num(reviews.length)})`, list(reviews, (j) => [h("b", {}, h("a", { href: `#/ilan/${j.id}` }, j.title)),
      h("small", {}, `${j.company} · ${j.location || "Konum belirsiz"} · Puan: ${num(j.score)}`), out(j.url, "İlanı aç"),
      step(api, { action: "review_job", args: { id: j.id, decision: "SHORTLISTED" }, button: "Uygun (CV üret)", question: `"${j.title}" ilanı uygun olarak onaylansın ve V18 CV kuyruğuna alınsın mı?` }),
      step(api, { action: "review_job", args: { id: j.id, decision: "FILTERED_OUT" }, button: "Ele", question: `"${j.title}" ilanı elensin mi?` })], "İnceleme bekleyen ilan yok.")),
    card(`Form soruları (${num(d.questions.length)})`, list(d.questions, (q) => [h("p", {}, q.question), about(q),
      step(api, { action: "answer_question", args: { id: q.id }, button: "Cevabı kaydet", question: "Bu cevap bu başvuru için kaydedilsin ve iş yeniden kuyruğa alınsın mı?",
        fields: field("Cevabın", h("textarea", { name: "answer", required: true, maxlength: 2000, rows: 2 })) })], "Cevap bekleyen soru yok.")),
    card(`Platform oturumları (${num(d.platforms.length)})`, list(d.platforms, (p) => [h("b", {}, p.platform), h("small", {}, `${label(p.status)} · bekleyen iş: ${num(p.waiting)}`), h("small", {}, when(p.since)),
      step(api, { action: "platform_ready", args: { platform: p.platform }, button: "Müdahaleyi tamamladım", question: `${p.platform} için giriş veya doğrulama tamamlandı mı? Bekleyen işler yeniden denenecek.` })], "Müdahale bekleyen platform yok."),
      d.platforms.length > 0 && note("Bu düğme oturum açmaz, yalnız senin tamamladığını kaydeder. Oturumun operatörde geçerli olduğu doğrulanmış değildir.")),
    card(`Sonucu belirsiz başvurular (${num(d.uncertain.length)})`, list(d.uncertain, (r) => [about(r), h("small", {}, when(r.at)),
      step(api, { action: "reconcile", args: { id: r.submission_id, verdict: "SENT" }, button: "Gitti, makbuzu kaydet", question: "Başvurunun gittiğini portalda veya e-postanda gördün mü?",
        fields: field(dry ? "Makbuz numarası (simülasyon: SIM-…)" : "Makbuz numarası", h("input", { name: "receipt", required: true, minlength: 3, maxlength: 300 })) }),
      step(api, { action: "reconcile", args: { id: r.submission_id, verdict: "NOT_SENT" }, button: "Gitmedi", question: "Başvurunun GİTMEDİĞİNDEN emin misin? İş yeniden başvurulabilir hale gelir." })], "Belirsiz sonuç yok."),
      d.uncertain.length > 0 && note("Emin olmadan \"Gitmedi\" deme.")),
    card(`Yeniden değerlendirme (${num(d.handoffs.length)})`, list(d.handoffs, (r) => [about(r), h("small", {}, label(r.reason)),
      step(api, { action: "requeue", args: { id: r.application_id }, button: "Yeniden değerlendir", question: "Bu iş yeniden operatör kuyruğuna alınsın mı?" })], "Sana devredilmiş iş yok.")),
    d.history.length > 0 && card("Panelden yaptıkların", h("ul", { class: "plainlist" }, d.history.map((x) => h("li", {}, `${x.action === "import_discovery_json" ? label(x.action) : x.action} ${x.target}: ${x.state ?? ""} · `, when(x.at))))),
  ];
}
