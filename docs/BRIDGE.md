# Ortak köprü (sözleşme 3.0)

Bulut motoru ile bilgisayarınızdaki ajan arasındaki tek yol. Alanlar: [bridge.openapi.yaml](bridge.openapi.yaml). Karar: [ADR 1](adr/0001-shared-bridge.md).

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

## Durum eşlemesi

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

1. Supabase → **Edge Functions → Deploy a new function → Via Editor**, ad `bridge`. [index.ts](../supabase/functions/bridge/index.ts) içeriğini yapıştırıp dağıtın. **Verify JWT** ayarını kapatın: köprü kendi anahtarını denetler. Başka secret gerekmez.
2. Anahtar: Supabase → **SQL Editor**:
   ```sql
   select aky.issue_token('pc', '{read,intake}', 24);
   ```
   Sonuç bir kez görünür ve yalnız yerel ajanın ortam dosyasına yazılır. `{read,intake}` ile ajan yalnız kuyruğu okur ve ilan bırakır: iş alamaz, CV indiremez, sonuç yazamaz. Bunlar için sonra `{read,intake,claim,write_jd,pack,result}` verilir. Süre saat cinsindendir, en çok 744. İptal: `select aky.revoke_tokens('pc');`
3. Denetim: *Manual operation* → `bridge-check` sonucu `READY` olmalıdır. Sonra ajan `GET /v3/doctor` çağırır, `mode: DRY_RUN` görmelidir.

Gerçek başvuruların kaydı için `python -m aky_job_engine.cli bridge-mode LIVE --confirm "I APPROVE LIVE RECORDS"` ayrıca gerekir. Bu ayar hiçbir şey göndermez.

Geri alma: Edge Function'ı silin, sonra `supabase/rollback/0008_bridge.sql`.
