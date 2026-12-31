# Yedek ve geri yükleme

Backup workflow'u her pazar tek bir anlık görüntü alır, `BACKUP_ENCRYPTION_KEY` ile şifreler, boş bir veritabanına geri yükler ve sağlama toplamını denetler. Anahtar tanımlı değilse tatbikat geçici anahtarla yapılır ve dosya saklanmaz. Dosya Supabase'deki özel `aky-private` kovasında `backups/` altında kalır, koşu dosyası olarak yüklenmez. Yedek ile veritabanı aynı Supabase projesindedir: projenin tamamı silinirse ikisi de gider. Ayda bir kopyayı bilgisayarınıza indirin (Supabase → Storage → `aky-private` → `backups`).

Geri yükleme, yeni ve boş bir veritabanına:

```
export DATABASE_URL=...            # yeni veritabanı
export BACKUP_ENCRYPTION_KEY=...
python -m aky_job_engine.cli migrate
python -m aky_job_engine.cli restore aky.enc
python -m aky_job_engine.cli stop       # önce durdurun
python -m aky_job_engine.cli reconcile  # yedekten sonra gönderilmiş olabilecekleri denetleyin
python -m aky_job_engine.cli resume
```

Dolu bir veritabanına yükleme reddedilir. Storage'daki CV dosyaları yedekte yoktur, kayıtlardan yeniden üretilebilir. `DATA_ENCRYPTION_KEY` ayrıca saklanmalıdır, yoksa muhatap adresleri açılamaz.

Yedek, alındığı şema sürümüne geri yüklenir. Migration 0007 öncesi bir yedek için önce o günkü commit'i alın, `migrate` ve `restore` çalıştırın, sonra güncel sürüme dönüp yeniden `migrate` çalıştırın.
