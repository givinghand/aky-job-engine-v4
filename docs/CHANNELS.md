# Kanallar, platform sağlığı ve gönderim güvenliği

## Fırsat ve başvuru ayrı şeylerdir

- **İş fırsatı:** bir ilan ve onun mükerrer kayıtları (`coalesce(duplicate_of, id)`). Mükerrer ilan kaydı başvuru değildir.
- **Başvuru denemesi:** `aky.submissions` satırı. Aynı fırsata LinkedIn, kariyer.net, Indeed, Glassdoor, şirket sitesi ve ilandaki e-posta üzerinden ayrı ayrı başvurulabilir.
- **Engellenen:** aynı gerçek hedef + hesap (`target_key`), ya da aynı fırsat + aynı platform + hesap. `NOT_SENT` ve `RELEASED` yeri boşaltır.
- `target_key` başvuru sistemi numarasından (Greenhouse, Lever, Ashby, SmartRecruiters, Workable, LinkedIn, Indeed, Glassdoor, kariyer.net), yoksa izleme parametreleri atılmış adresten çıkar. Başka bir adrese yönlendiren ilanda operatör **son adresi** bildirmek zorundadır; motor adresi kendisi açmaz.
- Motorun kendi başvuruları (API, e-posta, iş bazlı köprü yolu) aynı deftere veritabanı tetikleyicisiyle yazılır.

## Operatör için ortak arayüz (sözleşme 3.0'a ek)

Her `POST` `mode`, `schema_version: "3.0"` ve `Idempotency-Key` ister. Yeni yollar yalnız DRY_RUN'da rezervasyon verir.

| İstek | Gövde | Yanıt |
|---|---|---|
| `GET /v3/platforms?mode=` | | `platforms[]`: durum, `open`, `retry_at` |
| `POST /v3/platforms/status` | `platform`, `status` | yeni durum. Serbest metin alınmaz |
| `POST /v3/submissions` | `job_id`, `target_url`, `company`, `title`, isteğe bağlı `account` | `submission_id`, `fencing_token`, imzalı `files` (SHA-256 ile). Ret: 409 `error` + `blockers[]` |
| `GET /v3/submissions/{id}/documents?mode=&fencing_token=` | | süresi dolan bağlantının yenisi |
| `POST /v3/submissions/{id}/document-problem` | `fencing_token`, `problem`: `HASH_MISMATCH`, `FILE_MISSING`, `UNSUPPORTED_FORMAT` | rezervasyon bırakılır; dosya motorun sonraki koşusunda yeniden üretilir |
| `POST /v3/submissions/{id}/submitting` | `fencing_token` | düğmeden önceki son soru. Ret gelirse **basılmaz** |
| `POST /v3/submissions/{id}/result` | `fencing_token`, `outcome`: `CONFIRMED` (+`receipt`), `UNCERTAIN`, `NOT_SENT` | son durum |

Rezervasyon 15 dakikadır. Düğmeden önce biterse yer boşalır; düğmeden sonra biterse `RECONCILIATION_REQUIRED` olur ve otomatik tekrar gönderilmez. Sahibinin kararı: `select aky.resolve_submission(<id>, null);` (gitmemiş) ya da `select aky.resolve_submission(<id>, 'makbuz');`.

## Platform sağlığı

| Düzey | Durumlar | Ne olur |
|---|---|---|
| 1 | `NETWORK_ERROR` | Üçüncü hatadan sonra artan, rastgele paylı bekleme; süre dolunca bir deneme |
| 2 | `RATE_LIMITED`, `MAINTENANCE` | Ertelenir (15 dk'dan 12 saate) |
| 3 | `SESSION_EXPIRED`, `AUTH_REQUIRED`, `MFA_REQUIRED`, `CAPTCHA_REQUIRED`, `ACCOUNT_RESTRICTED`, `ACCESS_NOT_PERMITTED` | Kendiliğinden denenmez; platform + durum başına tek görev |
| | `DISABLED` | Yalnız sahibi: `select aky.platform_report('indeed', 'DISABLED', 'owner');` Operatör açamaz |

Giriş yapıldıktan sonra sahibi panelde **Müdahaleyi tamamladım** der (ya da operatör `HEALTHY` bildirir). Görev kapanır, giriş duvarında durmuş işler (`GATE_LOGIN_REQUIRED`, `GATE_MFA`, `GATE_CAPTCHA`) yeniden kuyruğa girer. Bu bir oturum açma değildir ve oturumun operatörde geçerli olduğunu doğrulamaz. Platform şifresi hiçbir yere yazılmaz.

## Toplu iş, kanal ve ayrıntılı kodlar (0020)

- `POST /v3/batches` her öğede `channel_key` (= `channel`, `target_channel`: adresin platformu) ve `owner_answers` (sahibinin cevapladığı soruların metni, cevap değil) döner. Yanıtta `waiting_platforms` ve `recovering` vardır.
- Kapalı platformun işi listeye alınmaz; açık listedeyse `SKIPPED / PLATFORM_<durum>` olur ve platform açılınca hemen geri gelir. Diğer platformlar sürer.
- `POST /v3/submissions` isteğe bağlı `channel_key` / `target_channel` alır; adresin platformundan farklıysa `CHANNEL_MISMATCH`.
- `handoff` kodlarına eklenenler: `EXTERNAL_ATS_REDIRECT`, `ASSESSMENT_OR_VIDEO_REQUIRED`, `JOB_FORM_MISMATCH`, `FORM_CHANGED` (yeni soru varsa `questions` ile), `UNSUPPORTED_FILE_FORMAT`. Eski kodlar aynen geçerlidir.
- İş bazlı yolda düğmeye basılır basılmaz (ya da sonuç belirsiz kalınca) aynı defterde satır açılır; böylece başka kanal aynı gerçek hedefe gönderemez.

Operatör komutları: `apply-channel`, `platforms`.

## Todoist

Platform görevi tektir, metni bekleyen iş sayısıyla güncellenir, sorun çözülünce kapatılır. Bitiş saati `config/policy.yaml` → `intervention_hours` (motor takvimini okumaz). Hesap kısıtlaması en yüksek önceliktedir, günlük sınıra ve Pazar kuralına takılmaz. DRY_RUN'da gerçek Todoist'e yazılmaz.
