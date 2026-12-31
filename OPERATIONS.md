# İşletim

## Zamanlama (İstanbul saati)

| Workflow | Zaman | İş |
|---|---|---|
| Discover jobs | Pzt-Cmt 06:17, 11:17, 16:17, 21:17 | İlanları toplar |
| Score, tailor, submit | Her gün 07:23, 12:23, 17:23, 22:23 | Puanlar, CV üretir, başvuruyu yönlendirir |
| Outreach | Hafta içi 10:37, 15:37 | E-posta hazırlar, izin varsa gönderir |
| Inbox | Her gün 09:41, 14:41, 19:41 | Yanıt, ret, mülakat ve portal onayı okur |
| Watchdog | Her gün 08:53, 20:53 | Sağlık denetimi, kritik sorunda kırmızı olur ve GitHub e-posta atar |
| Backup | Pazar 03:31 | Şifreli yedek ve geri yükleme tatbikatı |

`outreach` yalnız onaylanmış başvurudan sonra yazar. Asıl başlatıcı ve kapatma: [docs/SCHEDULER.md](docs/SCHEDULER.md).

Kaçan bir koşu sorun değildir, sonraki koşu kaldığı yerden devam eder. Koşular aynı anda çalışmaz.

## Haftalık 5 dakika

1. *Manual operation* → `queue`: sizi bekleyen işlerin listesi kendi e-postanıza gelir. Koşu kaydında yalnız sayı görünür.
2. Hazır CV'ler *Score, tailor, submit* koşusundan sonra e-postanıza gelir.
3. Karar bekleyen bir ilanı almak için `shortlist`, elemek için `reject` (ilan numarası ve kısa neden).

## CV dosyaları

İlan eklemek: [Add a posting](https://github.com/givinghand/aky-job-engine-v4/actions/workflows/add-posting.yml) → *Run workflow*, unvan, şirket, bağlantı ve ilan metni. CV birkaç dakika içinde e-postanıza gelir. Girdiğiniz metin koşu kaydına yazılmaz.
Arama alanını değiştirmek: **Settings → Secrets and variables → Actions → Variables** → `SEARCH_AREAS`, örneğin `ISTANBUL,TR` ya da `ALL`. Sonraki koşu açık ilanları yeniden puanlar.

Supabase'deki özel `aky-private` kovasında. Koşu sayfasına hiçbir belge eklenmez. Yerelde: `python -m aky_job_engine.cli export-files --out private/cv --job 12`.

## Sorun giderme

| Belirti | Anlamı ve çözüm |
|---|---|
| `HTTP_404` olan kaynak | Şirket ilan panosunu taşımış. `config/source_registry.yaml` satırını kaldırın veya değiştirin |
| `DATABASE_URL_MISSING`, bağlantı hatası | Supabase projesi uykuda olabilir, panelden *Restore*. Adres *Session pooler* olmalı |
| `GMAIL_PASSWORD_REFUSED` | Uygulama şifresi silinmiş. MANUAL_ACTIONS adım 4 |
| `SIDE_EFFECT_UNCERTAIN` | Bir gönderimin sonucu bilinmiyor. Motor tekrar göndermez. `reconcile` çalıştırın, sonra kendiniz kontrol edin |
| `RECEIPT_WAITING_4H` | Başvuru onayı gelmedi. Portaldan bakıp `receipt` girin |
| `LEASE_UNCERTAIN` | Yerel ajan CV'yi alıp sonuç bildirmedi. Portala bakın: gittiyse `receipt` ya da `receipt-seen-by-me`, gitmediyse `not-submitted` |
| `SCHEDULE_SLOT_FAILED` | Bir planlı iş üç denemede tamamlanmadı. `schedule_slots.last_error`: `GITHUB_401` ve `GITHUB_403` anahtar sorunudur |
| `SCHEDULER_SILENT` | Supabase Cron 30 dakikadır çalışmıyor. Proje uykuda olabilir |
| `FULL_TEXT_NEEDED` | İlanın tam metni yok. *Add a posting* ile ekleyin |
| `PILOT_STATE_HAS_LIVE_ROWS` | `DRY_RUN=false` ama Supabase bağlı değil |
| `NOT_THE_ACTIVE_ENGINE` | Bu depo aktif motor değil, iş yapılmadı. [docs/ENGINES.md](docs/ENGINES.md) |
| `ENGINE_BUSY` | Başka bir koşu 10 dakikadan uzun sürdü. Sonraki koşu devam eder |
| `PROFILE_…`, `MASTER_…` | Özel profil eksik ya da değişmiş. [docs/PROFILE.md](docs/PROFILE.md) |
| `WORK_DEAD` | Bir iş tekrar tekrar hata verdi. Koşu logundaki `error_code` |

Kapatma: *Manual operation* → `stop`, açma → `resume`. Durdurma onaylı gönderim kapsamlarını da iptal eder.
