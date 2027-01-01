import { REPOSITORY } from "../config.js";
import { badge, card, empty, h, note, num, out, table, when, world } from "../ui.js";
import { label } from "../labels.js";
import { taskLink } from "./jobs.js";
import { actions } from "./actions.js";

const about = (r) => (r.job_id ? [h("a", { href: `#/ilan/${r.job_id}` }, r.title), h("small", {}, r.company)] : "İlana bağlı değil");
const both = (list, draw, none) => (list.length ? h("ul", { class: "lines" }, list.map((r) => h("li", {}, draw(r)))) : empty(none));

export default {
  path: "mudahale", title: "Müdahale", icon: "hand", live: true,
  load: async (api) => {
    const [answer, todo] = await Promise.all([api.view("inbox"), api.act("list").catch((e) => { if (e.status === 404) return null; throw e; })]);
    return { ...answer, todo };
  },
  render({ data: d, todo }, _args, api) {
    const real = d.actions.filter((a) => a.world === "REAL"), sim = d.actions.filter((a) => a.world !== "REAL");
    const action = (a) => [h("span", {}, h("b", {}, label(a.reason)), about(a), a.channel_reason && a.channel_reason !== "NOT_CLASSIFIED" && h("small", {}, label(a.channel_reason)), h("details", {}, h("summary", {}, "Sistemin notu"), h("p", {}, a.text))),
      h("span", { class: "side" }, out(a.url, "İlanı aç"), taskLink(a.task), h("small", {}, when(a.created_at)))];
    const interviews = d.replies.filter((r) => r.kind === "INTERVIEW");
    return [
      ...actions(todo, api),
      card(`Sonucu belirsiz işlemler (${num(d.uncertain.length)})`, both(d.uncertain, (r) => [h("span", {}, about(r), h("small", {}, when(r.at))), h("span", { class: "side" }, world(r.world), badge(r.state))], "Belirsiz sonuç yok."),
        d.uncertain.length > 0 && note("Başvurunun gidip gitmediğini portalda kontrol et. Öncesinde yeniden başvurma.")),
      card(`Senden beklenen gerçek işlemler (${num(real.length)})`, both(real, action, "Gerçek kipte bekleyen işlem yok.")),
      card(`Simülasyon işlemleri (${num(sim.length)})`, sim.length > 0 && note("Bunlar DRY_RUN kayıtlarıdır. Todoist'e görev yazılmadı."), both(sim, action, "Simülasyonda bekleyen işlem yok.")),
      h("div", { class: "two" },
        card(`Eksik onaylı cevaplar (${num(d.answers.length)})`, d.answers.length ? h("ul", { class: "plainlist" }, d.answers.map((k) => h("li", {}, label(k)))) : empty("Eksik cevap yok."), d.answers.length > 0 && note("Cevap metinleri panelde gösterilmez, yalnız adları vardır."),
          d.questions.length > 0 && [h("h3", {}, "Formların sorduğu"), h("ul", { class: "plainlist" }, d.questions.map((q) => h("li", {}, h("a", { href: `#/ilan/${q.job_id}` }, q.question))))]),
        card("Güvenlik ve izin engelleri", both(d.walls, (w) => [h("span", {}, label(w.reason)), h("span", { class: "side" }, world(w.world), h("b", {}, num(w.n)))], "Kayıtlı engel yok."), note("Bu engeller aşılmaz. İş, CV'si hazır olarak sana devredilir."))),
      card(`Mülakat bildirimleri (${num(interviews.length)})`, both(interviews, (r) => [h("span", {}, about(r), h("small", {}, when(r.at))), world(r.world)], "Mülakat bildirimi yok.")),
      card("Gelen yanıtlar", table([{ head: "Tür", cell: (r) => badge(r.kind) }, { head: "İlan", cell: about }, { head: "Kayıt türü", cell: (r) => world(r.world) }, { head: "Zaman", cell: (r) => when(r.at) }], d.replies, { none: "Firmadan yanıt yok." }), note("E-posta metinleri panelde tutulmaz, Gmail'de okunur.")),
      card("Firma e-postaları", table([{ head: "Şirket", cell: (r) => r.company }, { head: "İlan", cell: (r) => h("a", { href: `#/ilan/${r.job_id}` }, r.title) }, { head: "Kime", cell: (r) => r.role || "Genel posta kutusu" }, { head: "Durum", cell: (r) => badge(r.state) }, { head: "Kayıt türü", cell: (r) => world(r.world) }, { head: "Gönderim", cell: (r) => when(r.sent_at) }], d.mails, { none: "Firma e-postası yok." })),
      card("İşlem yapma", h("ul", { class: "links" }, h("li", {}, out(`${REPOSITORY}/actions/workflows/manual-resume.yml`, "Manual operation: makbuz girme, ilan eleme, gönderilmedi bildirme")), h("li", {}, out(`${REPOSITORY}/actions/workflows/add-posting.yml`, "Add posting: elle ilan ekleme")))),
    ];
  },
};
