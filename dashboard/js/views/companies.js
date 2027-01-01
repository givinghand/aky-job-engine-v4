import { access, badge, card, empty, facts, h, note, num, out, select, table, when } from "../ui.js";
import { label } from "../labels.js";

const lower = (s) => (s ?? "").toLocaleLowerCase("tr-TR");
const channels = (r) => [["API", r.by_api], ["Tarayıcı", r.by_browser], ["Elle", r.by_hand]].filter(([, n]) => n).map(([name, n]) => `${name} ${n}`).join(", ") || "Yok";
const parsed = (r) => (r.opened == null ? "Henüz okunmadı" : `${num(r.opened - (r.unparsed ?? 0))} / ${num(r.opened)}`);
const uniq = (list) => [...new Set(list.filter(Boolean))].sort((a, b) => a.localeCompare(b, "tr"));

export const companies = {
  path: "sirketler", title: "Şirketler", icon: "building",
  load: (api) => api.view("companies"),
  render({ data: d }) {
    const wanted = { q: "", sector: "", priority: "", access: "", sort: "" }, list = h("div", {}), head = h("h2", {});
    const columns = [
      { head: "Şirket", cell: (r) => r.name }, { head: "Sektör", cell: (r) => r.sector }, { head: "Öncelik", wide: true, cell: (r) => r.priority }, { head: "Kaynak erişimi", cell: (r) => access(r.access) },
      { head: "Son başarılı tarama", cell: (r) => when(r.last_ok) }, { head: "İlan", num: true, cell: (r) => num(r.jobs) }, { head: "Uygun", num: true, cell: (r) => num(r.fit) },
      { head: "Başvurulabilir", num: true, wide: true, cell: (r) => num(r.applicable) }, { head: "Başvuru kanalı", wide: true, cell: (r) => channels(r) }, { head: "Hata", num: true, wide: true, cell: (r) => num(r.errors) },
      { head: "Gerçek başvuru", num: true, wide: true, cell: (r) => num(r.applied_real) }, { head: "Simülasyon", num: true, wide: true, cell: (r) => num(r.applied_simulated) },
    ];
    const draw = () => {
      const hits = d.companies.filter((c) => (!wanted.q || lower(c.name).includes(lower(wanted.q))) && ["sector", "priority", "access"].every((k) => !wanted[k] || c[k] === wanted[k]));
      if (wanted.sort) hits.sort((a, b) => b[wanted.sort] - a[wanted.sort] || a.name.localeCompare(b.name, "tr"));
      head.replaceChildren(`${num(hits.length)} şirket`);
      list.replaceChildren(table(columns, hits, { link: (r) => `#/sirket/${encodeURIComponent(r.id)}`, none: d.companies.length ? "Bu filtrelere uyan şirket yok." : "Şirket kataloğu henüz yüklenmedi." }));
    };
    const change = (e) => { wanted[e.target.name] = e.target.value; draw(); };
    draw();
    return [
      card(null, h("input", { type: "search", name: "q", placeholder: "Şirket ara", "aria-label": "Şirket ara", oninput: change }), h("details", { class: "filters" }, h("summary", {}, "Filtreler"), h("div", { class: "fields" },
        select("sector", "Sektör", [["", "Hepsi"], ...uniq(d.companies.map((c) => c.sector)).map((x) => [x, x])], "", change),
        select("priority", "Öncelik", [["", "Hepsi"], ...uniq(d.companies.map((c) => c.priority)).map((x) => [x, x])], "", change),
        select("access", "Kaynak erişimi", [["", "Hepsi"], ...uniq(d.companies.map((c) => c.access)).map((x) => [x, x === "OK" ? "Erişiliyor" : label(x)])], "", change),
        select("sort", "Sıralama", [["", "Önceliğe göre"], ["jobs", "İlan sayısına göre"], ["fit", "Uygun ilana göre"]], "", change)))),
      h("section", { class: "card" }, head, list),
      card("İlan kaynakları", table([
        { head: "Kaynak", cell: (r) => r.id }, { head: "Durum", cell: (r) => access(r.health) }, { head: "Son hata", cell: (r) => (r.code ? label(r.code) : "Yok") }, { head: "Son başarılı tarama", cell: (r) => when(r.last_success) }, { head: "İlan", num: true, cell: (r) => num(r.jobs) },
        { head: "Son durum değişikliği", wide: true, cell: (r) => (r.history[0] ? h("span", {}, label(r.history[0].status), ", ", when(r.history[0].at)) : "Yok") },
      ], d.sources, { none: "Kaynak kaydı yok." })),
    ];
  },
};

export const company = {
  path: "sirket", title: "Şirket", parent: "sirketler",
  load: (api, args) => api.view("company", { id: args.id }),
  render({ data: d }) {
    if (!d) return [card(null, empty("Bu şirket bulunamadı."))];
    return [
      card(null, h("h1", {}, d.name), h("p", { class: "tags" }, access(d.access), out(d.careers_url, "Kariyer sayfası"), out(d.source_url, "İlan kaynağı"), out(d.terms_url, "Kullanım koşulları"), h("a", { href: `#/ilanlar?q=${encodeURIComponent(d.name)}` }, "İlanlarda ara")),
        facts(["Sektör", d.sector], ["Öncelik", d.priority], ["Erişim nedeni", d.reason ? label(d.reason) : "Yok"], ["Son kontrol", when(d.checked_at)], ["Son başarılı tarama", when(d.last_ok)],
          ["Bulunan ilan", num(d.jobs)], ["Uygun ilan", num(d.fit)], ["Başvurulabilir ilan", num(d.applicable)], ["Başvuru kanalı", channels(d)],
          ["Okuma yöntemi", d.adapter || "Yok"], ["Başvuru sistemi", d.systems || "Tanınmadı"], ["Kaynakta listelenen", d.listed == null ? "Bilinmiyor" : num(d.listed)], ["Ayrıştırılan / açılan", parsed(d)],
          ["Yeniden kontrol", d.every_minutes ? `${num(d.every_minutes / 60)} saatte bir` : "Haftada bir"], ["Gerçek başvuru", num(d.applied_real)], ["Simülasyon başvurusu", num(d.applied_simulated)], ["E-postayla CV", d.email_policy === "NO_CV_BY_EMAIL" ? "Şirket kabul etmiyor" : "Engel yok"])),
      card("Kaynak geçmişi", d.history?.length ? h("ol", { class: "history" }, d.history.map((x) => h("li", {}, when(x.at), h("span", {}, access(x.status), x.code && h("small", {}, label(x.code)))))) : empty("Bu şirketin sayfası motor tarafından henüz taranmadı."),
        note("Kayıt yalnız durum değişince eklenir. Geçmiş 31 Aralık 2026'da başlar.")),
    ];
  },
};
