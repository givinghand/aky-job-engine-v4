# Aynı anda tek motor

Bir depodan ötekine geçerken ikisi aynı veritabanını görür. `aky.engines` tablosu hangisinin çalıştığını söyler:

| Rol | Ne yapabilir |
|---|---|
| `ACTIVE` | Her şey. Tek bir depo bu rolde olabilir, bunu veritabanı zorlar |
| `CANDIDATE` | Yalnız elle başlatılan DRY_RUN koşusu. Zamanlanmış veya canlı koşu `NOT_THE_ACTIVE_ENGINE` yazıp iş yapmadan biter |
| `ARCHIVED` | Hiçbir şey |

Rolden bağımsız olarak her koşu önce ortak iş kilidini alır (`pg_try_advisory_lock`). İki depo aynı anda çalışamaz, bekleyen en çok 10 dakika bekler. Koşu çökerse kilit bağlantıyla birlikte kendiliğinden kalkar. Kilit için adres *Session pooler* olmalıdır.

**Geçiş:** yeni depoda *Manual operation* → `engine-switch`, onay kutusuna `MAKE THIS REPOSITORY ACTIVE`. Tek işlemde eski depo arşivlenir, yenisi aktif olur, Supabase zamanlayıcısı yeni depoya yönelir. Durum: `engine-status`.
**Geri dönüş:** aynı işlem veritabanında `select aky.engine_lock(); select aky.engine_switch('<sahip>/<depo>');`.

Boş bir veritabanına ilk bağlanan depo kendiliğinden `ACTIVE` olur.
