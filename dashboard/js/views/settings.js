// The owner's switches for the running system: LIVE approval, mode, limit, areas, motors, notices, CV deletion, stop.
// Everything goes through the one narrow function `aky_owner`, each step confirmed. Nothing is sent from here.
import { card, empty, facts, h, note, num, when } from "../ui.js";
import { label } from "../labels.js";
import { step } from "./actions.js";

const AREAS = "ISTANBUL,TR,EU,UK,ME";
const yes = (v) => v === true;

export function settings(d, api) {
  const o = d?.operations;
  if (!o) return [card("Ayarlar", empty("Ayarlar henüz veritabanında yok."))];
  const s = o.settings ?? {}, auth = o.authorization;
  const mode = s.mode ?? "LIVE", areas = (s.search_areas ?? AREAS.split(",")).join(",");
  const limit = s.daily_limit ?? 10, mail = yes(s.gmail_notices), remove = yes(s.cv_cleanup_delete);
  const set = (key, value, button, question) => step(api, { action: "setting", args: { key, value: String(value) }, button, question });
  const typed = (key, value, button, question, title) => step(api, { action: "setting", args: { key }, button, question,
    fields: h("label", { class: "field" }, h("span", {}, title), h("input", { name: "value", required: true, value, maxlength: 80 })) });
  return [
    card("Gerçek başvuru",
      facts(["Durum", o.stopped ? "Acil durdurma açık" : o.live ? "Gerçek gönderim onaylı" : "Gerçek gönderim kapalı"], ["Bugünkü sınır", `${num(Math.min(limit, o.stage))} gerçek başvuru (pilot aşaması ${num(o.stage)}, üst sınır ${num(limit)})`],
        ["Onay", auth ? [when(auth.at), ", bitiş ", when(auth.expires_at), `, ${auth.countries.join(" ")}`] : "Yok"]),
      !o.live && !o.stopped && step(api, { action: "go_live", args: { statement: "I APPROVE LIVE SENDING" }, button: "LIVE başvuruyu onayla",
        question: `Gerçek iş başvuruları açılsın mı? Arama bölgeleri: ${areas}. Önce günde 1 başvuru; ilki doğrulanınca 3; üç hatasız günden sonra 10. Onay 90 gün geçerlidir.` }),
      o.live && set("mode", "DRY_RUN", "Gerçek gönderimi kapat", "Gerçek gönderim kapatılsın mı? Yeniden açmak için yeni onay gerekir."),
      note("Hazır olmayan motor onaydan sonra da gönderim yapmaz. Değişiklikler bir sonraki koşuda geçerli olur. ", h("a", { href: "#/mudahale" }, "Engelleri gör"))),
    card("Motorlar", h("ul", { class: "lines stack" }, (o.motors ?? []).map((m) => h("li", {}, h("div", {}, h("b", {}, label(m.motor)), h("small", {}, m.requested === "ON" ? "Açık" : "Kapalı")),
      step(api, { action: "motor", args: { motor: m.motor, value: m.requested === "ON" ? "OFF" : "ON" }, button: m.requested === "ON" ? "Kapat" : "Aç",
        question: `${label(m.motor)} motoru ${m.requested === "ON" ? "kapatılsın" : "açılsın"} mı?` })))),
      note("E-posta ile başvuru \"API ile başvuru\" motorudur; portal formları tarayıcı motorudur.")),
    card("Sınır ve arama bölgeleri",
      typed("daily_limit", limit, "Üst sınırı kaydet", "Günlük üst sınır kaydedilsin mi? Pilot aşaması bunun altında kalabilir.", "Günlük üst sınır (1-10)"),
      typed("search_areas", areas, "Bölgeleri kaydet", "Arama bölgeleri kaydedilsin ve açık ilanlar yeniden puanlansın mı?", "Bölgeler (ISTANBUL, TR, EU, UK, ME, NA, ANZ, REMOTE, ALL)"),
      auth && note(`Onayın kapsadığı ülkeler: ${auth.countries.join(" ")}. Yeni bölge eklersen gerçek gönderimi kapatıp yeniden onay ver.`)),
    card("Bildirimler ve dosyalar",
      facts(["Gmail bildirimleri", mail ? "Açık" : "Kapalı"], ["CV silme", remove ? "Açık" : "Kapalı"]),
      set("gmail_notices", !mail, mail ? "Bildirimleri kapat" : "Bildirimleri aç", mail ? "Sana giden sistem e-postaları kapatılsın mı?" : "Sana özet ve CV arşivi e-postaları gönderilsin mi?"),
      set("cv_cleanup_delete", !remove, remove ? "CV silmeyi kapat" : "CV silmeyi aç", remove ? "CV silme kapatılsın mı?" : "Doğrulanmış ve arşivi Gmail'ine ulaşmış başvuruların CV dosyaları 48 saat sonra silinsin mi? Silinen dosya geri gelmez."),
      note("CV silme ancak arşiv kopyası Gmail'e ulaşınca çalışır; bildirimler kapalıyken hiçbir dosya silinmez.")),
    card("Acil durdurma",
      o.stopped ? step(api, { action: "resume", args: {}, button: "Motorları yeniden çalıştır", question: "Durdurma kaldırılsın mı? Gerçek gönderim kapalı kalır." })
        : step(api, { action: "stop", args: {}, button: "Her şeyi durdur", question: "Bütün motorlar durdurulsun ve gerçek gönderim onayı iptal edilsin mi?" })),
    card(`Kayıtlı aday cevapları (${num(o.answers?.length ?? 0)})`, o.answers?.length
      ? h("ul", { class: "lines stack" }, o.answers.map((a) => h("li", {}, h("span", {}, h("b", {}, label(a.key)), h("small", {}, a.scope === "default" ? "Genel" : a.scope)))))
      : empty("Henüz kayıtlı cevap yok.")),
  ];
}

export default {
  path: "ayarlar", title: "Ayarlar", icon: "motor",
  load: async (api) => ({ at: new Date(), data: await api.act("list") }),
  render: ({ data }, _, api) => settings(data, api),
};
