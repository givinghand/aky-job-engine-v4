import { badge, card, empty, facts, h, note, num, table, when, world } from "../ui.js";
import { label } from "../labels.js";

const TROUBLE = { 1: "Kendiliğinden düzelmesi bekleniyor", 2: "Ertelendi", 3: "Senden adım bekliyor" };

export default {
  path: "operasyon", title: "Operasyon", icon: "warn", live: true,
  load: (api) => api.view("overview"),
  render({ data }) {
    const d = data.operations;
    if (!d) return [card("Operasyon", empty("Veri tabanı henüz güncellenmedi."))];
    return [
      card("Fırsat ve başvuru", facts(["Benzersiz iş fırsatı", num(d.opportunities)], ["Bekleyen CV paketi", num(d.packs_waiting)], ["Bozuk veya kayıp CV paketi", num(d.packs_damaged)],
        ["Kendiliğinden düzelen, 7 gün", num(d.recovered_7d)], ["Ertelenen işlem", num(d.postponed)], ["Senden bekleyen işlem", num(d.for_owner)], ["Sonucu belirsiz başvuru", num(d.uncertain)]),
        note("Son veri güncellemesi: ", when(d.at))),
      card("Kanal bazlı başvurular", table([
        { head: "Kanal", cell: (r) => r.platform }, { head: "Dünya", cell: (r) => world(r.world) }, { head: "Doğrulanan", num: true, cell: (r) => num(r.confirmed) },
        { head: "Belirsiz", num: true, cell: (r) => num(r.unclear) }, { head: "Fırsat", num: true, cell: (r) => num(r.opportunities) },
      ], d.applications, { none: "Henüz başvuru yok." }), note("Aynı fırsata birden çok kanaldan başvurulabilir: başvuru sayısı fırsat sayısından büyük olabilir.")),
      card("Platform sağlığı", table([
        { head: "Platform", cell: (r) => r.platform }, { head: "Durum", cell: (r) => badge(r.status) }, { head: "Ne oluyor", cell: (r) => TROUBLE[r.level] ?? "" },
        { head: "Bekleyen", num: true, cell: (r) => num(r.waiting) }, { head: "Son başarılı", cell: (r) => when(r.last_ok_at) },
        { head: "Son hata", cell: (r) => (r.last_error ? [label(r.last_error), ", ", when(r.last_error_at)] : "Yok") },
        { head: "Son kontrol", cell: (r) => when(r.checked_at) }, { head: "Sonraki izinli zaman", cell: (r) => when(r.retry_at) },
      ], d.platforms ?? []), note("Hiç kontrol edilmemiş platformun durumu doğrulanmış sayılmaz. Bekleme (cooldown) süresindeki platform diğer kanalları durdurmaz.")),
      card("Operatör durumları (Remote ve Desktop)", table([
        { head: "Operatör", cell: (r) => r.operator_id }, { head: "Ortam", cell: (r) => label(r.runtime) }, { head: "Kip", cell: (r) => badge(r.mode) },
        { head: "Son toplu iş", cell: (r) => when(r.last_batch_at) }, { head: "Açık iş", num: true, cell: (r) => num(r.open_batches) },
        { head: "Aktif kira", num: true, cell: (r) => num(r.active_leases) }, { head: "Toplam", num: true, cell: (r) => num(r.total_batches) },
      ], d.operators ?? [], { none: "Henüz kayıtlı operatör yok." }), note("Remote (antigravity-cloud-v4) ve Desktop (antigravity-desktop-v4) kimlikleri ayrıdır.")),
      card("Müdahale bekleyenler", note(h("a", { href: "#/mudahale" }, "İşlem listesini aç"))),
    ];
  },
};
