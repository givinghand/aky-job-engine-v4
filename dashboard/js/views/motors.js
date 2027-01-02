import { REPOSITORY } from "../config.js";
import { badge, card, empty, facts, h, note, num, out, seconds, when } from "../ui.js";
import { label } from "../labels.js";

const REMOTE_CMD = "/goal aky-batch becerisini uygula, DONE olana kadar sürdür";
const DESKTOP_CMD = "uv run --no-sync python -m operators.cli --runtime local run";

function copyBox(text) {
  const button = h("button", { class: "plain", onclick: async () => {
    try { await navigator.clipboard.writeText(text); button.textContent = "Kopyalandı"; } catch { button.textContent = "Kopyalanamadı, metni seç"; }
    setTimeout(() => { button.textContent = "Kopyala"; }, 2500);
  } }, "Kopyala");
  return h("div", { class: "copy" }, h("code", {}, text), button);
}

export default {
  path: "motorlar", title: "Motorlar", icon: "motor", live: true,
  load: (api) => api.view("motors"),
  render: ({ data: d }) => [
    card("Antigravity toplu başlangıç komutu",
      h("small", {}, "Remote (antigravity-cloud-v4)"), copyBox(REMOTE_CMD),
      h("small", {}, "Windows Desktop (antigravity-desktop-v4)"), copyBox(DESKTOP_CMD),
      note("Bu panel Antigravity'yi başlatmaz. Komutu Antigravity'de kendin çalıştırırsın, aynı komut yarım kalan işi de sürdürür."),
      d.batches.length ? h("ul", { class: "lines" }, d.batches.map((b) => h("li", {}, h("span", {}, h("b", {}, `${num(b.jobs)} işlik toplu iş`), h("small", {}, when(b.created_at), ` · kalan ${num(b.jobs_left)} · ${num(b.resumed)} kez sürdürüldü`)), badge(b.state)))) : empty("Henüz toplu iş yok.")),
    h("div", { class: "motors" }, d.motors.map((m) => h("section", { class: "card motor" },
      h("div", { class: "head" }, h("h2", {}, label(m.motor), h("small", {}, m.motor)), badge(m.effective)),
      facts(["İstenen", label(m.requested)], ["Gerçek durum", [label(m.effective), m.reason && label(m.reason) !== label(m.effective) && `, ${label(m.reason)}`]], ["Gerçek gönderim", m.last ? (m.last.dry_run ? "Gönderim kapalı" : "Gönderim açık") : "Yok"],
        ["Son çalışma", m.last ? [when(m.last.at), `, ${label(m.last.outcome)}`] : "Yok"], ["Süre", m.last ? seconds(m.last.seconds) : "Yok"], ["İşlenen kayıt", num(m.last?.items)], ["Hata sayısı", num(m.last?.errors)],
        ["Sıradaki çalışma", m.workflow ? (m.next_at ? when(m.next_at) : "Planlı değil") : "Antigravity'de sen başlatırsın"], ["Bir koşudaki sınır", m.limit ? num(m.limit) : "Yok"], ["Son 7 gün", `${num(m.runs_7d)} koşu, ${num(m.failed_7d)} hatalı`],
        ["Son hata", m.last_error ? [label(m.last_error.code), ", ", when(m.last_error.at)] : "Yok"])))),
    card("Ayar değiştirme", note("Motor açma, kapatma, günlük sınır ve LIVE onayı ", h("a", { href: "#/ayarlar" }, "Ayarlar"), " sayfasındadır."),
      h("ul", { class: "links" }, [["manual-resume", "Manual operation: motor, CV ve başvuru işlemleri"], ["discover", "Discover: ilan taraması"], ["process", "Process: puan, CV, başvuru"], ["inbox", "Inbox: gelen kutusu"], ["watchdog", "Watchdog: sistem denetimi"]]
        .map(([w, t]) => h("li", {}, out(`${REPOSITORY}/actions/workflows/${w}.yml`, t))))),
  ],
};
