# Maliyet

Bugüne kadarki gerçek harcama: 0 USD, ücretli hizmet yok.

## GitHub Actions

İlk gün ölçülen iş süreleri 31-51 saniye. GitHub her işi dakikaya yuvarlar.

| Workflow | Aylık koşu | Dakika |
|---|---:|---:|
| Discover | 104 | 104 |
| Process | 120 | 120 |
| Outreach | 44 | 44 |
| Inbox | 90 | 90 |
| Watchdog | 60 | 60 |
| Backup, Security | 9 | 9 |
| **Zamanlanmış toplam** | **427** | **~430** |
| CI (push başına) | 20 varsayım | ~60 |

Yaklaşık **490 dakika/ay**. Plandaki 1.410 dakikalık tahminin üçte biri. İlan sayısı arttıkça süre uzar, kesin tutar için <https://github.com/settings/billing> geçerlidir. Bütçeyi 0 USD'de tutun (MANUAL_ACTIONS).

Artifact kullanılmaz. Public depoda standart runner dakikaları ücretsizdir ([GitHub](https://docs.github.com/en/billing/concepts/product-billing/github-actions)).

## Diğer

| Hizmet | Beklenen | Sınır |
|---|---|---|
| Supabase Free | 0 USD | 500 MB veritabanı, 1 GB dosya. Watchdog %70 ve %85'te uyarır. İlk 930 ilandan sonra 13 MB |
| Hunter, Adzuna | Ücretsiz kota | Kota bitince kaynak atlanır, ücretli plana geçilmez |

Ölçülen süre her koşunun özetinde "Süre ve maliyet" başlığındadır.

## V3 ile gelen yük

| Parça | Aylık | Ücretsiz sınır |
|---|---:|---|
| Supabase Cron, beş dakikada bir | ~8.900 kısa SQL çağrısı | Veritabanı içinde, ayrı ücret yok |
| Edge Function, günde 200 istek varsayımı | ~6.000 çağrı | 500.000 ([Supabase fiyatları](https://supabase.com/pricing)) |
| GitHub koşuları | Değişmez, saat başına tek iş | 2.000 dakika |

Ek beklenen harcama: 0 USD.
