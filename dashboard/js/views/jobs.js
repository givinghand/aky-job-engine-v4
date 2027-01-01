import { badge, card, day, empty, facts, h, note, num, out, select, table, when, world } from "../ui.js";
import { label, options } from "../labels.js";
import { packCard } from "./cvs.js";
import { importer } from "./import.js";

const FILTERS = ["q", "status", "min", "days", "source", "channel", "application", "world", "sort", "offset"];
const go = (args) => { location.hash = "#/ilanlar?" + new URLSearchParams(Object.entries(args).filter(([, v]) => v)); };

export const jobs = {
  path: "ilanlar", title: "İlanlar", icon: "list",
  load: (api, args) => api.view("jobs", Object.fromEntries(FILTERS.filter((k) => args[k]).map((k) => [k, args[k]]))),
  render({ data: d }, args, api) {
    const change = (e) => go({ ...args, [e.target.name]: e.target.value, offset: "" });
    const at = Number(args.offset) || 0, active = FILTERS.filter((k) => !["sort", "offset", "q"].includes(k) && args[k]).length;
    return [
      importer(api),
      card(null,
        h("form", { class: "search", onsubmit: (e) => { e.preventDefault(); go({ ...args, q: e.target.q.value.trim(), offset: "" }); } },
          h("input", { type: "search", name: "q", placeholder: "Şirket veya pozisyon ara", "aria-label": "Şirket veya pozisyon ara", value: args.q ?? "", maxlength: "80" }), h("button", { class: "plain" }, "Ara")),
        h("details", { class: "filters", open: active > 0 }, h("summary", {}, active ? `Filtreler (${active})` : "Filtreler"), h("div", { class: "fields" },
          select("status", "İlan durumu", options(["SHORTLISTED", "REVIEW_REQUIRED", "FILTERED_OUT", "NORMALIZED", "CLOSED"], "Hepsi"), args.status, change),
          select("min", "En az puan", [["", "Hepsi"], ["60", "60"], ["75", "75"], ["80", "80"], ["90", "90"]], args.min, change),
          select("days", "Bulunma tarihi", [["", "Hepsi"], ["1", "Son 24 saat"], ["7", "Son 7 gün"], ["30", "Son 30 gün"]], args.days, change),
          select("source", "Kaynak", [["", "Hepsi"], ...d.sources.map((s) => [s, s])], args.source, change),
          select("channel", "Başvuru kanalı", options(["API", "BROWSER", "MANUAL"], "Hepsi"), args.channel, change),
          select("application", "Başvuru durumu", options(["DOCUMENTS_READY", "WAITING_USER_ANSWER", "SUBMIT_READY", "MANUAL_ONLY", "SUBMITTED_UNVERIFIED", "APPLIED_CONFIRMED", "SUBMISSION_FAILED", "DOCUMENTS_FAILED", "CLOSED"], "Hepsi"), args.application, change),
          select("world", "Tür", [["", "Hepsi"], ["REAL", "Gerçek"], ["SIMULATED", "Simülasyon"]], args.world, change),
          select("sort", "Sıralama", [["", "Puana göre"], ["new", "Yeniye göre"]], args.sort, change)),
          active > 0 && h("a", { href: "#/ilanlar" }, "Filtreleri temizle"))),
      card(`${num(d.total)} ilan`,
        table([
          { head: "Pozisyon", cell: (r) => r.title }, { head: "Şirket", cell: (r) => r.company }, { head: "Konum", cell: (r) => r.location || "Belirtilmemiş" },
          { head: "Puan", num: true, cell: (r) => num(r.score) }, { head: "İlan", cell: (r) => badge(r.status) },
          { head: "Başvuru", cell: (r) => (r.application ? h("span", { class: "stack" }, badge(r.application), world(r.world)) : "Yok") },
          { head: "Kaynak", wide: true, cell: (r) => r.source }, { head: "Bulunma", wide: true, cell: (r) => day(r.first_seen_at) },
        ], d.rows, { link: (r) => `#/ilan/${r.id}`, none: "Bu filtrelere uyan ilan yok." }),
        d.total > 25 && h("nav", { class: "pages", "aria-label": "Sayfalar" },
          h("button", { class: "plain", disabled: at === 0, onclick: () => go({ ...args, offset: at > 25 ? at - 25 : "" }) }, "Önceki"), h("span", {}, `${num(at + 1)}-${num(Math.min(at + 25, d.total))} / ${num(d.total)}`),
          h("button", { class: "plain", disabled: at + 25 >= d.total, onclick: () => go({ ...args, offset: at + 25 }) }, "Sonraki"))),
    ];
  },
};

const change = (m) => (m?.from && m?.to ? `${label(m.from)}, sonra ${label(m.to)}` : m?.status ? `${label(m.status)}${m.score !== undefined ? `, puan ${m.score}` : ""}` : m?.reasons ? m.reasons.map(label).join(", ") : "");

export const job = {
  path: "ilan", title: "İlan", parent: "ilanlar",
  load: (api, args) => api.view("job", { id: args.id }),
  render({ data: d }, args, api) {
    if (!d) return [card(null, empty("Bu ilan bulunamadı."))];
    const open = d.actions.filter((a) => !a.resolved_at), s = d.score;
    const wall = d.applications.find((a) => a.state !== "CLOSED" && a.state !== "APPLIED_CONFIRMED" && a.channel === "MANUAL" && a.reason !== "NOT_CLASSIFIED");
    return [
      card(null, h("div", { class: "head" }, h("div", {}, h("h1", {}, d.title), h("p", {}, d.company, " · ", d.location || "Konum belirtilmemiş")), s && h("div", { class: "score" }, h("b", {}, num(s.total)), h("small", {}, "puan"))),
        h("p", { class: "tags" }, badge(d.status), out(d.url, "Orijinal ilan"), d.apply_url !== d.url && out(d.apply_url, "Başvuru sayfası")),
        facts(["Kaynak", d.source], ["İlan tarihi", day(d.published_at)], ["Bulunma", when(d.first_seen_at)], ["Kaynakta son görülme", when(d.last_seen)], ["İlan metni", d.text_length ? `${num(d.text_length)} karakter` : "Yok"])),
      card("Senden beklenen işlem", open.length ? h("ul", { class: "lines" }, open.map((a) => h("li", {}, h("span", {}, h("b", {}, label(a.reason)), " ", world(a.world), h("details", {}, h("summary", {}, "Sistemin notu"), h("p", {}, a.text))), taskLink(a.task)))) : empty("Bekleyen işlem yok."),
        d.questions.length > 0 && [h("h3", {}, "Cevap bekleyen form soruları"), h("ul", {}, d.questions.map((q) => h("li", {}, q)))]),
      card("Başvuru", d.applications.length ? d.applications.map((a) => h("div", { class: "block" }, h("p", { class: "tags" }, world(a.world), badge(a.state)),
        facts(["Kanal", label(a.channel)], ["Kanal nedeni", label(a.reason)],
          d.salary_expectation?.value && ["Maaş beklentisi", `${d.salary_expectation.value} (${d.salary_expectation.scope})`],
          s?.parts?.salary_target && ["İlan aralığı hedefi", s.parts.salary_target],
          s?.parts?.fx_date && ["Kur referansı", `${s.parts.fx_date} · ${s.parts.fx_source ?? "ECB"}`],
          a.submitted_at && ["Gönderim", when(a.submitted_at)], a.confirmed_by && ["Doğrulama", label(a.confirmed_by)], ["Son değişiklik", when(a.updated_at)]))) : empty("Bu ilan için başvuru kaydı yok."),
        (d.errors.length > 0 || wall) && [h("h3", {}, "Son hata veya engel"), d.errors.length ? h("p", {}, label(d.errors[0].last_error), ", ", when(d.errors[0].at)) : h("p", {}, label(wall.reason))]),
      s && card("Puan gerekçeleri", h("ul", { class: "parts" }, Object.entries(s.parts).filter(([, v]) => typeof v === "number").map(([k, v]) => h("li", {}, h("span", {}, label(k)), h("b", {}, num(v))))),
        facts(["Alan", label(s.family)], s.rejected.length > 0 && ["Eleme nedeni", s.rejected.map(label).join(", ")], s.flags.length > 0 && ["İşaretler", s.flags.map(label).join(", ")], ["Puanlama", when(s.at)])),
      card("CV paketi", d.packs.length ? d.packs.map((p) => packCard(p, api, false)) : empty("Bu ilan için CV üretilmedi.")),
      card("İşlem geçmişi", d.history.length ? h("ol", { class: "history" }, d.history.map((x) => h("li", {}, when(x.at), h("span", {}, h("b", {}, label(x.code)), change(x.meta) && h("small", {}, change(x.meta)))))) : empty("Kayıt yok."), d.history.length === 40 && note("Son 40 kayıt gösteriliyor.")),
    ];
  },
};

export const taskLink = (id) => (!id ? h("small", {}, "Todoist görevi yok") : /^[A-Za-z0-9]+$/.test(id) ? out(`https://app.todoist.com/app/task/${id}`, "Todoist görevi") : h("small", {}, "Simülasyon görevi, Todoist'e yazılmadı"));
