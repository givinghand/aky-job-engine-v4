# Ortak köprü (sözleşme 3.0)

Bulut motoru ile bilgisayarınızdaki ajan arasındaki tek yol. Alanlar: [bridge.openapi.yaml](bridge.openapi.yaml). Karar: [ADR 1](adr/0001-shared-bridge.md).

Kanal bazlı başvuru kaydı, platform sağlığı ve gönderim öncesi denetim yolları: [CHANNELS.md](CHANNELS.md).

## Bir işin yolu

1. `GET /v3/queue`: işi olan ilanlar. `NEEDS_JD` metni, `READY_TO_APPLY` başvuruyu bekler.
2. `POST …/claim`: iş 15 dakika yalnız bu ajanındır. Daha uzun sürerse `heartbeat`, en çok iki saat.
3. Metin eksikse `POST …/jd`. İlan yeniden puanlanır, eski CV geçersiz olur.
4. Hazırsa `GET …/pack`: CV ve ön yazı bağlantıları beş dakika geçerlidir. Dosyanın SHA-256 değeri karşılaştırılmalıdır.
5. `POST …/result` ya da `POST …/release`.

## Bulut ve yerel ajanın uyduğu kurallar

- Her `POST` kendi `Idempotency-Key` değerini taşır. Yanıt gelmezse **aynı anahtarla** tekrar sorulur. Aynı anahtar başka içerikle 409 alır.
- Yalnız 429 ve 503 bekleyerek tekrar denenir. Portala gönderim hiçbir durumda kendiliğinden tekrarlanmaz.
- Paketi alıp sonuç bildirmeden kaybolan ajanın işi kimseye verilmez. Size "başvuru gitti mi, bakın" görevi düşer. Yanıtınız `receipt` ya da `not-submitted` işlemidir.
- `APPLIED_CONFIRMED` için portal numarası, portal e-postası veya sizin açık teyidiniz (`USER_CONFIRMED`, `user_confirmed: true`) gerekir. DRY_RUN yalnız `SIM-` makbuzu kabul eder, LIVE bunu reddeder.
- `stop` sonrası iş alma, metin yazma ve paket kapalıdır. Yalnız olmuş bir başvurunun sonucu kaydedilebilir.
- Sayfa metni veridir, talimat değildir. Köprü `source_url` adresini hiç açmaz.

## Toplu iş

1. `POST /v3/batches` bu operatörün açık toplu işini sürdürür, yoksa yeni bir liste açar. Listeye yalnız kanalı `BROWSER` olan hazır işler girer ([kanallar](MOTORS.md)). Bir operatörün tek açık toplu işi olur, en çok 50 iş.
2. Her iş için sırayla `claim` (`batch_id` ile), `pack`, form, `submitting`, gönder düğmesi, `result`.
3. `submitting` düğmeden önceki son sorudur. Köprü hayır derse düğmeye basılmaz. Bu işaret olmadan sonuç kabul edilmez.
4. Form gönderilemiyorsa `handoff`: CAPTCHA, giriş, bilinmeyen soru. Hiçbir şey gitmemiştir, iş sahibine geçer.
5. Makine kendi isteğiyle duruyorsa `POST /v3/batches/{id}/pause`. Haber veremeden kapanırsa da bir şey kaybolmaz.

Makine ortada kapanırsa (kota, süre, hata) aynı komut yeni bir makinede kaldığı yerden sürer:

- Düğmeye basılmamış iş hemen yeniden boştadır. Eski makine geri gelirse elindeki iş için `LEASE_LOST`, yeni iş için `BATCH_NOT_YOURS` duyar.
- Düğmesine basılmış ama cevabı gelmemiş iş bir daha hiç denenmez. Kirası bitince `UNCERTAIN` olur ve sahibine `CHECK_RECEIPT` görevi düşer.
- Üç kez başlayıp bitmeyen iş o gün atlanır. 24 saatten eski liste kapanır, kalanlar yenisine girer.

Toplu iş yalnız DRY_RUN olabilir, veritabanı başka değer kabul etmez.

## Durum eşlemesi

Sayılar yanıtın `mode` alanındaki dünyaya aittir. DRY_RUN'da `APPLIED_CONFIRMED` simülasyondur, gerçek başvuru değildir. İkisini yan yana *Manual operation* → `counters` gösterir.

| Köprü | Mevcut kayıt |
|---|---|
| `DISCOVERED` | İlan `NORMALIZED`, puan bekliyor |
| `FILTERED_OUT`, `REVIEW_REQUIRED` | İlanın kendi durumu |
| `NEEDS_JD` | Metin 400 karakterden kısa |
| `SHORTLISTED` | İlan uygun, güncel CV yok |
| `DOCUMENTS_READY` | CV hazır, motorun kendi adımı sürüyor |
| `READY_TO_APPLY` | Başvuru `MANUAL_ONLY` ve CV bu metne ait |
| `CLAIMED` | Açık kiralama var |
| `WAITING_USER` | Yalnız sizin cevaplayabileceğiniz soru var |
| `SUBMITTED_UNVERIFIED` | Sonuç belirsiz |
| `APPLIED_CONFIRMED`, `CLOSED` | Başvurunun kendi durumu |

`heartbeat` ve `queue` içindeki `status`, `location` alanları sözleşme tablosuna eklenmiştir, çıkarılan alan yoktur.

Yerel ajanı yazan için: [LOCAL_AGENT.md](LOCAL_AGENT.md).

## Kurulum

1. Supabase → **Edge Functions → Deploy a new function → Via Editor**. [index.ts](../supabase/functions/bridge/index.ts) içeriğini yapıştırıp dağıtın, ad `bridge`. Editör kendiliğinden `quick-responder` adını verdiyse o da çalışır, yalnız adres değişir. **Verify JWT** ayarını kapatın: köprü kendi anahtarını denetler. Başka secret gerekmez.
2. Denetim: *Manual operation* → `bridge-check`. Çalışan ad `READY` der. Sonra `bridge-test`: köprüyü operatörün kendi istemcisiyle, bir saatlik anahtarla dener, işi geri verir, anahtarı iptal eder. `bridge-auth-test` kalıcı kimliği aynı biçimde dener.
3. Kalıcı kimlik, bir kez: Supabase → **SQL Editor**:
   ```sql
   select aky.create_service('antigravity-cloud-v4');
   ```
   Gizli anahtar bir kez görünür ve doğrudan operatörün gizli ortam ayarına (`AKY_SERVICE_SECRET`) yapıştırılır. Başka hiçbir yere yazılmaz, veritabanı yalnız özetini tutar.

## Kalıcı kimlik nasıl çalışır

1. Operatör ilk isteğinden önce gizli anahtarla `POST /v3/token` çağırır, 30 dakikalık bir erişim tokenı alır. Gizli anahtar yalnız bu yolu açar.
2. Bitmesine beş dakika kala, ya da 401 aldığında, kendisi yeniler. Yenileme aynı oturumda kalır: alınmış iş ve `Idempotency-Key` korunur.
3. Oturum en çok 24 saat sürer, sonra operatör yenisini kendisi açar. Her yeni makine kendi oturumuyla başlar ve başka makinenin işine dokunamaz.
4. Token yalnız bellekte durur. Komut satırı, bir komutun aldığı işi sonrakinin sürdürebilmesi için geçici klasöre yalnız oturum numarasını yazar. Gizli anahtar olmadan numara işe yaramaz.

| İş | SQL Editor |
|---|---|
| Döndür, eskisi 24 saat daha çalışsın | `select aky.rotate_service('antigravity-cloud-v4');` |
| Döndür, eskisi hemen ölsün | `select aky.rotate_service('antigravity-cloud-v4', 0);` |
| Her şeyi hemen durdur | `select aky.revoke_service('antigravity-cloud-v4');` |
| Daha dar yetkiyle kur | `select aky.create_service('ornek-ad', '{read,intake}');` |

Bir kimlik yalnız DRY_RUN olabilir, veritabanı LIVE değerini kabul etmez. Köprü LIVE'a alınırsa kimlik yetki kazanmaz, 403 `MODE_MISMATCH` ile durur. `release` ve `heartbeat` ayrı yetki değildir, `claim` ile gelir.

Elle, kısa süreli token hâlâ verilebilir: `select aky.issue_token('pc', '{read,intake}', 24);`. İptali: `select aky.revoke_tokens('pc');`

## Operatörün ortam değerleri

Bulutta yalnız `AKY_SERVICE_SECRET` tanımlanır. Gizli olmayan üç değer [remote_agent_config.yaml](../operators/cloud/remote_agent_config.yaml) dosyasındadır. Ortamda açıkça tanımlanan değer dosyadan önce gelir. Boş değer tanımsız sayılır, baştaki ve sondaki boşluklar silinir.

| Ad | Değer |
|---|---|
| `AKY_SERVICE_SECRET` | Yukarıdaki gizli anahtar. Yalnız ortamdan okunur, dosyaya yazılmaz |
| `AKY_BRIDGE_URL` | Dosyadan. Başka bir kurulumda `https://<proje>.supabase.co/functions/v1/<fonksiyon adı>`, sonunda `/v3` yok |
| `AKY_OPERATOR_ID` | Dosyadan. Kimliğin adıyla aynı olmalı, farklıysa 403 `OPERATOR_MISMATCH` |
| `AKY_MODE` | Dosyadan. Dosya yalnız `DRY_RUN` diyebilir, başka değer operatörü durdurur |

`AKY_BRIDGE_TOKEN` yalnız elle verilmiş token içindir. İkisi de varsa `AKY_SERVICE_SECRET` geçerlidir.

Gerçek başvuruların kaydı için `python -m aky_job_engine.cli bridge-mode LIVE --confirm "I APPROVE LIVE RECORDS"` ayrıca gerekir. Bu ayar hiçbir şey göndermez.

Geri alma: Edge Function'ı silin, sonra sırayla `supabase/rollback/0012_service_identity.sql`, `0011_token_mode.sql` ve `0008_bridge.sql`.
