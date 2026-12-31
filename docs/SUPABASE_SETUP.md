# Supabase ayrıntıları

## Kurulum

`config/hosted_database.yaml` içinde `approved: false` durduğu sürece hiçbir koşu Supabase'de bir şey oluşturmaz. Secret'lar girilmiş olsa da motor deneme veritabanını kullanır. `DATABASE_URL` girildiyse yalnız bağlantı denenir (`select 1`, salt okunur) ve koşu kaydına `OK` ya da `FAILED` yazılır.

`approved: true` ile Supabase'de olanlar:

1. `supabase/migrations/` içindeki dosyalar `aky` adlı ayrı bir şema kurar: ilan, puan, başvuru, belge, e-posta kuyruğu ve denetim kaydı tabloları. `public` şemasına yalnız panelin okuma fonksiyonu `aky_dashboard` eklenir.
2. Her tabloda Row Level Security açılır. `anon` ve `authenticated` rollerine izin verilmez, publishable key ile veri okunamaz. Ayrıca `aky_ingest`, `aky_generate` ve `aky_send` adlı dar yetkili üç grup rolü oluşur.
3. Belgeler için `aky-private` adlı özel bir Storage kovası açılır.
4. Zamanlanmış koşular verilerini oraya yazar. `DRY_RUN` açık kalır, başvuru ve e-posta gönderilmez.

Yapılmayacaklar: Next.js veya başka bir web uygulaması, örnek `todos` tablosu, Auth, Realtime, Edge Functions, Supabase CLI ve eklenti kurulumu. Motor Python ile yazılıdır ve doğrudan Postgres bağlantısı kullanır.
Geri alma: `drop schema aky cascade` ve kovanın silinmesi projeyi ilk haline döndürür.

Kurulum adımları [MANUAL_ACTIONS.md](../MANUAL_ACTIONS.md) 1. bölümdedir. Bu sayfa isteğe bağlı sıkılaştırma içindir.

Migration'lar üç dar yetkili grup rolü kurar: `aky_ingest` (yalnız ilanlar), `aky_generate` (puan ve belge), `aky_send` (e-posta, kapsam onaylayamaz). Bunları kullanmak için SQL Editor'de:

```sql
create role aky_ingest_login login password 'UZUN_RASTGELE_ŞİFRE' in role aky_ingest;
```

Bağlantı adresinde kullanıcı adı `aky_ingest_login.<proje-ref>` olur. Migration'lar sahip kullanıcı ister, bu yüzden workflow'lar bugün tek `DATABASE_URL` kullanır. Rollere geçmek için migration adımını ayırmak gerekir. Yetki sınırları testlidir, workflow'lara bağlı değildir.

`aky` şemasını **Settings → Data API → Exposed schemas** listesine eklemeyin.
Free plan düşük etkinlikte projeyi duraklatabilir. Düzenli koşular bunu büyük ölçüde önler, garanti etmez.
