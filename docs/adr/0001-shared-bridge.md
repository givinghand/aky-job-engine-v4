# ADR 1: Ortak köprü nerede çalışır

Tarih: 31 Aralık 2026. Durum: kabul edildi, henüz kurulmadı.

**Karar.** Bütün kurallar tek SQL fonksiyonunda, `aky.bridge()` içinde. Önünde yalnız isteği taşıyan ve dosya bağlantısını imzalayan tek dosyalık bir Supabase Edge Function var.

| Seçenek | Neden seçilmedi / seçildi |
|---|---|
| Kurallar Edge Function içinde (TypeScript) | Aynı durum kuralları iki dilde yazılırdı. Kilit ve tek sefer garantisi zaten veritabanında gerekiyor |
| Supabase Data API ile RPC | `aky` şemasını internete açmak ve yerel ajana Supabase anahtarı vermek gerekirdi |
| Ayrı sunucu | Aylık ücret ve bakım |
| **SQL + ince Edge Function** | Atomik, PostgreSQL üzerinde test edilebilir, ücretsiz kotada, dışarıya tek fonksiyon açık |

**Sonuçları.**
- Edge Function `aky_bridge` rolüyle çalışır. Bu rol tek bir fonksiyonu çağırabilir, hiçbir tabloyu okuyamaz.
- Yerel ajan veritabanı, `service_role` veya Gmail bilgisi almaz. Elindeki tek şey kapsamı dar, süresi kısa bir köprü anahtarıdır. Veritabanı anahtarın yalnız özetini tutar.
- Puanlama ve CV üretimi Python motorunda kalır. Köprüden gelen ilan veya metin bir sonraki motor koşusunda işlenir, anında değil.
- Köprünün durum adları mevcut tablolardan hesaplanır, ikinci bir durum saklanmaz.
