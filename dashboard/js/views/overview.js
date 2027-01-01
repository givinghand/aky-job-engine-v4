import { bars, rows } from "../charts.js";
import { badge, card, empty, h, hour, note, num, size, when } from "../ui.js";
import { label } from "../labels.js";

const tile = (name, value, hint, href) => h(href ? "a" : "div", { class: "tile", href }, h("span", {}, name), h("b", {}, num(value)), hint && h("small", {}, hint));

const PAIRS = [
  ["ready", "Hazır başvuru", "Belgeleri hazır, henüz gitmedi"],
  ["confirmed", "Doğrulanmış başvuru", "Makbuzu veya onayı var"],
  ["unverified", "Sonucu belirsiz başvuru", "Gitti mi, bakılması gerekiyor"],
  ["actions", "Müdahale bekleyen işlem", "Senden bir adım bekliyor"],
  ["mails", "Gönderilen firma e-postası", ""],
  ["replies", "Gelen firma yanıtı", ""],
  ["interviews", "Mülakat daveti", ""],
];

export default {
  path: "", title: "Özet", icon: "home", live: true,
  load: (api) => api.view("overview"),
  render({ data: d }) {
    const dry = d.mode.last_run_dry, problems = d.health?.problems ?? [];
    const days = d.days.map((x) => ({ value: x.found, name: x.day.slice(8), full: new Date(`${x.day}T12:00:00Z`).toLocaleDateString("tr-TR", { day: "numeric", month: "long" }) }));
    return [
      h("section", { class: `mode ${dry === false ? "live" : "dry"}` },
        h("div", {}, h("strong", {}, dry === null ? "Henüz koşu yok" : dry ? "DRY_RUN açık" : "LIVE: son koşu gerçek kipteydi"),
          h("p", {}, dry === false ? "Bu kipte gerçek başvuru ve e-posta gönderilebilir." : "Simülasyon kipi. Gerçek başvuru veya firma e-postası gönderilmez.")),
        h("dl", {}, h("div", {}, h("dt", {}, "Motorlar"), h("dd", {}, badge(d.mode.global_state === "RUNNING" ? "ON" : "STOPPED"))),
          h("div", {}, h("dt", {}, "Zamanlayıcı"), h("dd", {}, badge(d.mode.scheduler ? "ON" : "OFF"))),
          h("div", {}, h("dt", {}, "Son başarılı çalışma"), h("dd", {}, d.last_ok ? [label(d.last_ok.workflow), ", ", when(d.last_ok.at)] : "Yok")))),
      problems.length > 0 && card("Dikkat gerektirenler", h("ul", { class: "alerts" }, problems.map((p) => h("li", {}, badge("BLOCKED", label(p))))), note("Son denetim: ", when(d.health.at))),
      d.safeguards && card("Canlıya geçiş", note(`Eksik aday cevabı: ${num(d.safeguards.missing_answers.length)}. Gerçek gönderime hazır motor: ${num(d.safeguards.readiness.filter((r) => r.ready && r.motor !== "cv_delete").length)}. `, h("a", { href: "#/mudahale" }, "Engelleri ve eksik cevapları aç"))),
      card("İlanlar", h("div", { class: "tiles" },
        tile("Toplam keşfedilen", d.jobs.total, "Mükerrerler hariç", "#/ilanlar"), tile("Yeni", d.jobs.new, "Son 24 saat", "#/ilanlar?days=1&sort=new"),
        tile("Uygun", d.jobs.fit, "Puanı 75 ve üstü", "#/ilanlar?status=SHORTLISTED"), tile("Elenen", d.jobs.out, "", "#/ilanlar?status=FILTERED_OUT"),
        tile("Oluşturulan CV", d.cv.packs_made, `${size(d.cv.bytes_stored)} saklanıyor`, "#/cv"))),
      card("Keşif kanalları", h("div", { class: "scroll" }, h("table", { class: "worlds" },
        h("thead", {}, h("tr", {}, ["Kanal", "İlan", "Son 24 saat", "Uygun", "İnceleme", "Sırada", "Son bulunan"].map((t, i) => h("th", { scope: "col", class: i ? "num" : null }, t)))),
        h("tbody", {}, (d.engines ?? []).map((e) => h("tr", {}, h("th", { scope: "row" }, label(e.engine)), [e.jobs, e.new, e.fit, e.review, e.waiting].map((v) => h("td", { class: "num" }, num(v))),
          h("td", { class: "num" }, e.last ? when(e.last) : "Yok"))))))),
      card("Başvuru ve iletişim", h("div", { class: "scroll" }, h("table", { class: "worlds" },
        h("thead", {}, h("tr", {}, h("th", { scope: "col" }, "Gösterge"), h("th", { scope: "col", class: "num" }, h("span", { class: "world real" }, "Gerçek")), h("th", { scope: "col", class: "num" }, h("span", { class: "world sim" }, "Simülasyon")))),
        h("tbody", {}, PAIRS.map(([k, name, hint]) => h("tr", {}, h("th", { scope: "row" }, name, hint && h("small", {}, hint)), h("td", { class: "num real" }, num(d.worlds.REAL[k])), h("td", { class: "num sim" }, num(d.worlds.SIMULATED[k]))))))),
        note("Gerçek ve simülasyon sayıları hiçbir yerde toplanmaz.")),
      h("div", { class: "two" },
        card("Günlük bulunan ilan, son 14 gün", days.some((x) => x.value) ? bars("Günlük bulunan ilan", days, "ilan") : empty("Bu dönemde ilan yok.")),
        card("Puan dağılımı", d.scores.some((x) => x.n) ? bars("Puan dağılımı", d.scores.map((x) => ({ value: x.n, name: String(x.from), full: `Puan ${x.from}-${x.from === 90 ? 100 : x.from + 9}` })), "ilan") : empty("Puanlanmış ilan yok."), note("Puanı sıfır olan ilanlar gösterilmez."))),
      h("div", { class: "two" },
        card("İlanların durumu", rows([["SHORTLISTED", d.jobs.fit], ["REVIEW_REQUIRED", d.jobs.review], ["FILTERED_OUT", d.jobs.out], ["CLOSED", d.jobs.closed], ["NORMALIZED", d.jobs.waiting]].map(([c, value]) => ({ name: label(c), value, href: `#/ilanlar?status=${c}` })))),
        card("Son koşular", d.runs.length ? h("ul", { class: "lines" }, d.runs.map((r) => h("li", {}, h("span", {}, h("b", {}, label(r.workflow)), h("small", {}, when(r.finished_at ?? r.started_at), r.next_at && [" · sıradaki ", when(r.next_at)])),
          badge(["OK", "RUNNING"].includes(r.exit_status) ? r.exit_status : "FAILED", label(r.exit_status))))) : empty("Henüz koşu yok."))),
    ];
  },
};
