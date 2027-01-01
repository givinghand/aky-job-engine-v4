# CV paketlerinin yaşam döngüsü

Bir paket, bir ilan için üretilen CV ve ön yazıdır (PDF ve Word, dört dosya). Yalnız özel `aky-private` alanında `jobs/<ilan>/v<sürüm>/` altında durur. Kaynak koda, Actions çıktılarına ve loglara girmez.

1. **Üretim:** V18 üzerine ([CV kuralları](CV_RULES.md)). Zaman, sürüm, V18 parmak izi, dosya parmak izleri, boyut, ilan bağlantısı ve üretim girdisi kaydedilir.
2. **Kullanım:** Başvuru açıkken dosyalara dokunulmaz.
3. **Arşiv:** Gerçek başvuru doğrulanınca kullanılan dört dosya sahibinin kendi Gmail adresine gider. Kopya, Gönderilmiş klasöründe görülünce `VERIFIED` olur. En çok beş deneme, sonra `FAILED` ve sağlık uyarısı.
4. **Bekleme:** Süre ancak bundan sonra işler.
5. **Silme:** `cleanup` motoru dosyaları siler, silindiklerini listeden denetler, sonra kaydı kapatır. Kayıtlar kalır.
6. **Yeniden üretim:** Aynı girdi aynı PDF'yi bayt bayt verir. Metin farklı çıkacaksa hiçbir şey saklanmaz, nedeni söylenir.

## Saklama süreleri

[`config/cv_retention.yaml`](../config/cv_retention.yaml) içinde değişir, veritabanı alt sınırı zorlar.

| Politika | Ne zaman başlar | Süre | En az |
|---|---|---|---|
| `APPLIED` | Gerçek başvuru doğrulandı ve arşiv kopyası görüldü | 48 saat | 48 saat |
| `SIMULATED` | DRY_RUN başvurusu doğrulandı | 7 gün | 24 saat |
| `CANCELLED` | İlan kapandı veya sahibi eledi | 7 gün | 24 saat |
| `REPLACED` | Aynı ilan için yeni sürüm üretildi, eskisi kullanılmadı | 2 gün | 24 saat |
| `UNUSED` | Üretildi, hiçbir başvuru kullanmadı | 14 gün | 24 saat |

## Silinmeyenler

| `protected_by` | Neden |
|---|---|
| `HELD` | Sahibi tutuyor, veya paket bu kurallardan önce üretildi |
| `APPLICATION_ACTIVE` | Başvuru veya iş kirası açık |
| `MANUAL_HANDOFF` | Başvuruyu sahibi yapacak |
| `WAITING_FOR_OWNER` | Sahibinden cevap veya işlem bekleniyor |
| `RESULT_UNCERTAIN` | Sonuç bilinmiyor |
| `MAIL_IN_PROGRESS` | Firma e-postası gidiyor |
| `ARCHIVE_PENDING`, `ARCHIVE_FAILED` | Arşiv kopyası görülmedi |

Kaydı olup depoda bulunmayan dosya `files_missing` sayısında görünür, saklanan sayılmaz.

V18, profil ve yedekler motorun erişebildiği yerde değildir: yalnız paketin kendi klasöründeki dosya silinebilir.

Motor varsayılan olarak silinecekleri sayar (`WOULD_DELETE`) ve hiçbir dosya silmez. Gerçek silme için iki şart birden gerekir: depo değişkeni `CV_CLEANUP_DELETE=true` (ayrı, açık onay; varsayılan kapalı) ve `DRY_RUN` kapalı. Yalnız LIVE'a geçmek hiçbir dosyayı silmez. Motor `motor-off` ile tek başına kapanır ([motorlar](MOTORS.md)).

## İşlemler

**Actions → Manual operation**, ilan numarası `id` alanına:

`cv-status` sayılar · `cv-check` her paket yeniden üretilebilir mi, bellekte dener · `cv-storage-test` gerçek alanda tek bir uydurma dosyayla yazma ve silme denemesi · `cv-restore` silinen dosyaları geri getirir · `cv-hold`, `cv-release` paketi tutar, bırakır · `cv-archive-again` başarısız arşivi yeniden dener

## Dashboard için hazır veriler

`aky.cv_packs` paket başına bir satır ve silme kararının tek yeri · `aky.cv_lifecycle_totals` toplamlar · `aky.cleanup_history` motorun her koşusu · `aky.storage_samples` alan ölçümleri
