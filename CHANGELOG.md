# Değişiklikler

## 0.12.0 (2027-01-01): canlıya geçiş güvenceleri

- Platform sağlığı DRY_RUN ve LIVE için ayrı tutulur. Panelden kapatılan (`DISABLED`) platform ikisinde de kapalıdır.
- CV dosyası silmek ayrı bir onaya bağlı: `CV_CLEANUP_DELETE=true` (varsayılan kapalı) ve DRY_RUN kapalı. DRY_RUN'ı kapatmak tek başına hiçbir dosyayı silmez.
- `apply-channel` adresi ilan kayıtlarından alır (`GET /v3/jobs/{id}/channels`); elle adres verilmez.
- Üç kez tamamlanamayan iş hatasının türüne göre ertelenir veya sahibine devredilir.
- Sahibin panelde verdiği standart cevaplar merkezi cevap bankasında saklanır.
- LIVE öncesi motor başına hazırlık kontrolü; hazır olmayan motor gerçek gönderim yapmaz. `live-readiness` ve `safeguards-check` işlemleri.
- GitHub koşuları `queue: max` ile sıraya girer; bekleyen koşu yenisi gelince iptal olmaz. Migration 0021.

## 0.9.0 (2027-01-01)

- Kayıtlı hedef firmaların kariyer sayfasından okunabilir bir ilan listesi bulunursa kaynak kendiliğinden eklenir; yalnız veritabanında durur.
- Yeni okuyucular: Recruitee, Personio, Workable, Teamtailor ve şirketin kendi sitesi (site haritası ve `JobPosting` verisi). robots.txt ve site retleri geçerlidir.
- İki hafta görülmeyen ilan ve altı haftadan eski uyarı ilanı kapanır. Her ilana başvuru kanalı yazılır.
- Panelde firma başına kaynak durumu, okuma sonucu, başvurulabilir ilan ve kanal. Migration 0017.
- Indeed ve Glassdoor uyarı bağlantıları. `survey` işlemi: kayıttaki firmaları saklamadan ölçer.

## 0.8.0 (2026-12-31)

- Salt okunur kontrol paneli: GitHub Pages, Supabase Auth, telefon ve bilgisayar ([docs/DASHBOARD.md](docs/DASHBOARD.md)). Migration 0016.
- Davet edilmeyen adrese hesap açılmaz. `dashboard-invite`, `dashboard-revoke`, `dashboard-check` işlemleri.
- Kaynak ve kariyer sayfası durum değişiklikleri artık geçmişiyle tutulur.

## 0.7.0 (2026-12-31)

- CV paketlerinin yaşam döngüsü: kayıt, arşiv kopyası, saklama süreleri, otomatik silme, yeniden üretim, ölçüm ([docs/CV_LIFECYCLE.md](docs/CV_LIFECYCLE.md)). Migration 0014.
- `CV_CLEANUP_DELETE` kalktı. DRY_RUN açıkken hiçbir dosya silinmez. Eski paketler sahibi bırakana kadar tutulur.
- Sahibinin elediği ilanın açık başvurusu da kapanır.

## 0.6.0 (2026-12-31)

- On motor, her biri kendi anahtarı, sınırı ve çalışma kaydıyla ([docs/MOTORS.md](docs/MOTORS.md)). Migration 0013.
- Toplu operasyon: tek komutla başlar, yarıda kalırsa aynı komutla kaldığı yerden sürer. Antigravity için `aky-batch` becerisi.
- Başvuru kanalları `API`, `BROWSER`, `MANUAL`. Onaylı cevabı olmayan form sorusu sahibine gider.
- Gerçek ve simülasyon sayaçları ayrı. CV temizleme, varsayılan olarak yalnız sayar.

## 0.5.0 (2026-12-31)

- İlk public sürüm, temiz Git geçmişiyle.
- Adayın profili koddan ayrıldı: özel dosya alanından okunur, SHA-256 ve ana CV kilidiyle denetlenir ([docs/PROFILE.md](docs/PROFILE.md)).
- Aynı veritabanında tek aktif motor, ortak iş kilidi ve tek adımlı geçiş ([docs/ENGINES.md](docs/ENGINES.md)). Migration 0010.
- Uydurma örnek profil, MIT lisansı.
