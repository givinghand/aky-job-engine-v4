import { rows } from "../charts.js";
import { badge, card, empty, facts, h, note, num, size, table, when } from "../ui.js";
import { label } from "../labels.js";

const LIMIT = 1_000_000_000; // Supabase Free: 1 GB of files

// Each file is fetched and checked against its recorded fingerprint before it is saved.
function opener(p, api) {
  if (p.quarantined) return empty("Bu paket karantinada: yerine yenisi hazırlanıyor.");
  const there = p.files.filter((f) => f.there && f.path.endsWith(".pdf"));
  if (!there.length) return empty(p.delete_state === "DELETED" ? "Dosyalar silindi. Manual operation içindeki cv-restore ile yeniden üretilebilir." : "Dosyalar depoda yok.");
  const say = h("small", { class: "error", role: "alert" });
  return h("div", { class: "files" }, there.map((f) => h("button", { class: "plain", type: "button", onclick: async (e) => {
    const b = e.target;
    b.disabled = true;
    try {
      const got = await api.checkedFile(p.job_id, f.path, f.sha256);
      const a = h("a", {});
      a.setAttribute("href", URL.createObjectURL(new Blob([got.bytes], { type: "application/pdf" })));
      a.setAttribute("download", got.name);
      document.body.append(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(a.href), 1000);
      say.textContent = "";
    } catch (x) { say.textContent = x.code === "OFFLINE" ? "Bağlantı yok." : `Bu belge doğrulanamadı (${x.code ?? "HATA"}).`; }
    b.disabled = false;
  } }, `${label(f.kind)}, ${size(f.bytes)}`)), say);
}

const real = (p) => p.world !== "SIMULATED";

export const packCard = (p, api, title = true) => h("article", { class: "block" },
  title && h("h3", {}, h("a", { href: `#/ilan/${p.job_id}` }, p.title), h("small", {}, p.company)),
  h("p", { class: "tags" }, badge(p.delete_state)),
  facts(["CV sürümü", `${p.master}, paket ${p.version}`], ["Oluşturulma", when(p.created_at)], ["Boyut", size(p.bytes)], ["Arşiv", p.archived_at ? [label(p.archive), ", ", when(p.archived_at)] : label(p.archive)], ["Saklama grubu", label(p.policy)],
    ["Koruma", p.protected_by ? label(p.protected_by) : p.held ? label("HELD") : "Yok"], ["Beklenen temizleme", p.deleted_at ? ["Silindi, ", when(p.deleted_at)] : p.due_at ? when(p.due_at) : "Planlı değil"], ["Yeniden üretilebilir", p.can_be_made_again ? "Evet" : "Hayır"]),
  opener(p, api));

export default {
  path: "cv", title: "CV'ler", icon: "file",
  load: (api) => api.view("cvs"),
  render({ data: d }, _args, api) {
    const t = d.totals, used = d.storage.reduce((n, s) => n + s.bytes, 0);
    const lastCleanup = d.cleanups[0];
    const deleting = lastCleanup?.mode === "DELETE" && lastCleanup?.dry_run === false;
    const bannerTitle = deleting
      ? "CV silme onayı açık (LIVE + CV_CLEANUP_DELETE)"
      : lastCleanup?.dry_run === false
        ? "LIVE kip, ancak CV_CLEANUP_DELETE kapalı: hiçbir dosya silinmez"
        : "Gerçek gönderim kapalı: hiçbir dosya silinmez";
    const bannerText = deleting
      ? "Süresi dolan ve arşivlenmiş paketlerin dosyaları silinebilir. Ana V18 CV ve profil korunur."
      : "Süresi dolan paketler yalnız sayılır. Gerçek silme için CV_CLEANUP_DELETE ayrıca açılmalıdır.";
    return [
      h("section", { class: `mode ${deleting ? "live" : "dry"}` }, h("div", {}, h("strong", {}, bannerTitle), h("p", {}, bannerText))),
      card("Paketler", h("div", { class: "tiles" }, [["Üretilen", t.packs_made], ["Dosyası saklanan", t.packs_stored], ["Korunan", t.packs_protected], ["Süresi dolan", t.packs_due], ["Dosyası silinen", t.packs_deleted], ["Arşivlenen", t.packs_archived]].map(([n, v]) => h("div", { class: "tile" }, h("span", {}, n), h("b", {}, num(v)))))),
      h("div", { class: "two" },
        card("Depolama", d.storage.length ? [rows(d.storage.map((s) => ({ name: `${label(s.area)} (${num(s.files)})`, value: s.bytes })), size), note(`Toplam ${size(used)}. 1 GB ücretsiz sınıra göre doluluk %${new Intl.NumberFormat("tr-TR", { maximumFractionDigits: 1 }).format((used / LIMIT) * 100)}. Ölçüm: `, when(d.storage[0].measured_at))] : empty("Henüz ölçüm yok.")),
        card("Saklama süreleri", d.keep_hours ? h("ul", { class: "parts" }, Object.entries(d.keep_hours).map(([k, v]) => h("li", {}, h("span", {}, label(k)), h("b", {}, v < 72 ? `${v} saat` : `${num(v / 24)} gün`)))) : empty("Kayıt yok."), note("Başvurulan paket, arşiv kopyası Gmail'de görüldükten sonra saymaya başlar."))),
      card("CV paketleri", d.packs.some(real) ? h("div", { class: "grid" }, d.packs.filter(real).map((p) => packCard(p, api))) : empty("Henüz CV üretilmedi.")),
      card("Temizleme koşuları", table([{ head: "Zaman", cell: (r) => when(r.started_at) }, { head: "Gönderim", cell: (r) => (r.dry_run ? "Kapalı" : "Açık") }, { head: "Sonuç", cell: (r) => badge(r.outcome) }, { head: "Süresi dolan paket", num: true, cell: (r) => num(r.due?.packs ?? 0) }, { head: "Silinen dosya", num: true, cell: (r) => num(r.deleted?.files ?? 0) }], d.cleanups, { none: "Temizleme henüz çalışmadı." })),
    ];
  },
};
