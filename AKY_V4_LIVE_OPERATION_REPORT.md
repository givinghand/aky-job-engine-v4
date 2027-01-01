# AKY V4: Canlı Operasyon Raporu

**Tarih:** 1 Ocak 2027. **Ortam:** Antigravity Remote (`antigravity-cloud-v4`). **Ana dal:** `main` (`a5bba49`, PR [#24](https://github.com/givinghand/aky-job-engine-v4/pull/24), [#25](https://github.com/givinghand/aky-job-engine-v4/pull/25), [#26](https://github.com/givinghand/aky-job-engine-v4/pull/26) birleştirildi; 639 Linux testi, 125 Windows testi ve güvenlik taraması `PASS`).

> **Gizlilik kuralı:** Bu depo herkese açıktır (`docs/PUBLIC_REPOSITORY.md`). Kişisel cevap metinleri, özel maaş rakamları, iletişim bilgileri, gizli anahtarlar ve aday belgeleri bu rapora yazılmamıştır.

---

## 1. Cevap bankasına kaydedilen tercih kategorileri

- **Durum:** **KISMEN PASS (`approved: 7 / 8`, `missing: 1`)** — kurulu sistem `process` koşusu ([53141681779](https://github.com/givinghand/aky-job-engine-v4/actions/runs/53141681779)).
- **Kayıt yetkisi sınırı:** Antigravity Remote VM'de özel Supabase veritabanına doğrudan yazma kimliği (`DATABASE_URL` veya sahip JWT oturumu) bulunmadığı için ajan `answer_bank` / `answer_bank_scopes` tablolarına doğrudan yazamaz; kişisel cevaplar yalnızca sahibin özel panel oturumu (`#/mudahale`) ile kaydedilir.
- **Doğrulanan kategori durumu:**
  - Evrensel temel cevap kategorileri (`relocation`, `notice_period`) canlı sistemde onaylıdır; `live_readiness` çıktısında `browser` motorundaki `ANSWERS_MISSING` engeli kalkmıştır.
  - Toplam 8 standart kategoriden 7'si onaylı, 1'i henüz eksiktir (`answers: {"approved": 7, "missing": 1}`).
  - Kişisel cevapların ülke/rol kapsamıyla (`country:TR`, `country:EU`, `country:UK`, `country:ME`) panelden eklenip güncellenebilmesi için [Müdahale](https://givinghand.github.io/aky-job-engine-v4/#/mudahale) ekranına kapsamlı cevap kartı eklendi ve yayımlandı (PR [#26](https://github.com/givinghand/aky-job-engine-v4/pull/26), [Dashboard koşusu 53141656070](https://github.com/givinghand/aky-job-engine-v4/actions/runs/53141656070): **PASS**).

## 2. Türkiye ve yurt dışı maaş politikalarının doğrulanması

- **Motor ve kural doğrulaması (`rules-11`):** **PASS (birim ve sözleşme testleri)** — `channels.parse_salary_floor()` ve `channels.posting_salary_below_floor()` (`src/aky_job_engine/pipelines/channels.py`, `classify.py`) ile ülke kapsamlı (`country:TR` vs uluslararası `default`) maaş alt sınırı kontrolü eklendi.
  - Maaş belirtilmemiş ilanlar elenmez.
  - Net/brüt ve aylık/yıllık ayrımı korunur; yalnızca para birimi, dönem ve net/brüt temeli eşleşen doğrulanmış üst sınır adayın minimum beklentisinin altındaysa `BELOW_SALARY_FLOOR` ile elenir.
  - Kişisel maaş tutarları kodda veya depoda tutulmaz; çalışma zamanında özel `answer_bank` / `answer_bank_scopes` kayıtlarından okunur.
- **Canlı veritabanında `country:TR` ve uluslararası kapsam kaydı:** **NOT_VERIFIED (sahip adımı gerekli)** — özel panelden `salary_expectation` için `country:TR` ve genel (`default`) kayıtlarının girilip doğrulanması gerekir.

## 3. GitHub LIVE yapılandırma durumu

- **Ajan tarafından ayarlanan güvenli (gönderim açmayan) GitHub Actions değişkenleri (`PASS`):**
  - `SEARCH_AREAS` = `ISTANBUL,TR,EU,UK,ME`
  - `MAX_APPLICATIONS_PER_DAY` = `1`
  - `CV_CLEANUP_DELETE` = `false`
  - `APPLY_DIGEST_ENABLED` = `false`
  - `CV_ARCHIVE_EMAIL_ENABLED` = `false`
  - `OWNER_EMAIL_NOTIFICATIONS_ENABLED` = `false`
- **Henüz açılmamış LIVE gönderim anahtarları (`BLOCKED — sahip işlemi bekliyor`):**
  - `DRY_RUN` (hâlâ varsayılan `true`)
  - `APPLICATION_SUBMISSION_ENABLED` (hâlâ varsayılan `false`)
  - `AUTO_APPROVED_SCOPE` (hâlâ varsayılan `false`)
  - Merkezi `approved_scope` kaydı (`approve-application-scope`, günlük sınır `1`) henüz oluşturulmadı.
  - Soğuk firma iletişimi (`OUTREACH_SENDING_ENABLED`) kasıtlı olarak `false` bırakıldı.
- **Gerekçe:** `AGENTS.md` kuralı ajanın `DRY_RUN` dışına çıkmasını, canlı gönderim anahtarı çevirmesini ve kapsam onaylamasını yasakladığı için bu 4 adım tek seferlik sahip işlemine bırakılmıştır.

## 4. Aktif motorlar

| Motor | Çalışma Durumu (`DRY_RUN`) | LIVE Gönderim Durumu | Kanıt / Engel |
|---|---|---|---|
| `discovery` / `career_pages` (Motor A) | **PASS** | — (salt okuma) | Planlı GitHub Actions taraması aktif |
| `scoring` (`rules-11`) & `cv` (V18) | **PASS** | — (belge üretimi) | [koşu 53141681779](https://github.com/givinghand/aky-job-engine-v4/actions/runs/53141681779): 129 `SHORTLISTED`, 15 yeni V18 CV |
| `inbox` (yanıt / mülakat / makbuz) | **PASS** | Hazır | Gmail IMAP okuma canlı doğrulandı |
| `cleanup` (`CV_CLEANUP_DELETE=false`) | **PASS** | Silme kapalı (`CV_CLEANUP_DELETE_OFF`) | `deleted.files: 0`, 22 paket (88 dosya) sağlam |
| `api_submission` (resmî e-posta başvurusu) | **PASS (`DRY_RUN`)** | **BLOCKED** | `SUBMISSION_DISABLED`, `NO_APPROVED_SCOPE` (diğer motorları beklemez) |
| `browser` (Motor B — Antigravity Remote) | **PASS (`DRY_RUN`, `antigravity-cloud-v4`)** | **BLOCKED** | `LIVE_DRIVER_MISSING`, `NO_PERMITTED_PORTAL` (18 hazır ilanın 10'u bot denetimli, 6'sı doğrulanmamış portal, 2'si kısıtlı platform) |
| `outreach` (soğuk firma iletişimi) | **KAPALI** | **BLOCKED** | Kasıtlı olarak kapalı (`OUTREACH_DISABLED`, `NO_APPROVED_SCOPE`) |

- **Remote oturum sürekliliği:** **FAIL (durumsuz VM)** — oturum/çerez VM'ler arasında taşınmaz.
- **Zamanlanmış gözetimsiz Remote otomasyonu:** **NOT_VERIFIED**.

## 5. Bulunan uygun ilanlar

`SEARCH_AREAS=ISTANBUL,TR,EU,UK,ME` ve `rules-11` ile çalıştırılan Motor A koşusu ([53141681779](https://github.com/givinghand/aky-job-engine-v4/actions/runs/53141681779)) ve canlı Bridge `/v3/status` sonucu:

- **Toplam yeniden puanlanan:** `2.003` (`SHORTLISTED: 129`, `REVIEW_REQUIRED: 45`, `FILTERED_OUT: 1.829`).
- **Güncel Bridge durumu:** `READY_TO_APPLY: 18` (V18 belgeleri hazır), `SHORTLISTED: 113` (sıradaki planlı `process` koşularında V18 CV üretimi bekliyor), `REVIEW_REQUIRED: 43`, `NEEDS_JD: 1`, `CLOSED: 17`, `FILTERED_OUT: 1.827`.
- **Motor B (`/aky-batch`) teslimatı (`DRY_RUN`):** 2 adet V18 belge paketi (8 dosya, SHA-256 ve revision doğrulamalı, `failed: []`) canlı Bridge üzerinden teslim alındı.

## 6. Üretilen CV sayısı

- **Son koşuda üretilen yeni V18 CV:** `15` (`cv_failed: 0`, `errors: 0`).
- **Toplam üretilen V18 CV paketi (`packs_made`):** `26` (`packs_stored: 22`, `files_stored: 88`, `files_missing: 0`, depolama kullanımı `%1.38`).

## 7. Gerçek e-posta başvurusu sayısı

- **Gerçek e-posta başvurusu:** `0` (`REAL.confirmed: 0`, `REAL.unverified: 0`).
- **Simüle (`DRY_RUN`) başvuru:** `2` (gerçek gönderim değildir, ayrı sayılır).

## 8. Gerçek browser başvurusu sayısı

- **Gerçek browser başvurusu:** `0` (`real_applications: 0`).

## 9. Gönderim doğrulaması

- **Gmail Sent doğrulaması ve mutabakat kodu (`EmailPortal.submit` + `reconcile.py`):** **PASS (entegrasyon testleri)**.
- **Canlı gerçek gönderim doğrulaması:** **NOT_VERIFIED / BLOCKED** — `DRY_RUN=true`, `SUBMISSION_DISABLED`, `NO_APPROVED_SCOPE` nedeniyle henüz gerçek gönderim yapılmadı; ayrıca hazır `18` başvurunun tamamı `MANUAL` kanalındadır (`BOT_CHECK_ON_FORM: 10`, `PORTAL_NOT_CHECKED: 6`, `PLATFORM_FORBIDS_AUTOMATION: 2`), ilan metninde doğrulanmış resmî başvuru e-postası (`ADDRESS_NAMED_IN_POSTING`) bulunan açık ilan henüz `0` adettir.

## 10. Gmail rutin bildirim durumu

- **Durum:** **PASS (kapalı doğrulandı)** — [koşu 53141681779](https://github.com/givinghand/aky-job-engine-v4/actions/runs/53141681779) içinde 15 yeni V18 CV üretilmesine rağmen:
  - `APPLY_DIGEST_ENABLED=false` → `digest: {"mailed": 0}`
  - `CV_ARCHIVE_EMAIL_ENABLED=false` → `archive: {"verified": 0, "waiting": 0, "failed": 0}`
  - `OWNER_EMAIL_NOTIFICATIONS_ENABLED=false` → rutin sahip e-postaları kapalı
  - `todoist: 0` (rutin `APPLY_BY_HAND` kayıtları Dashboard'da kalır)
  - `CV_CLEANUP_DELETE=false` → `cleanup.deleted.files: 0` (gerçek CV silme kapalı)
- **Korunan Gmail işlevleri:** Firmaya resmî başvuru e-postası, gelen kutusu yanıt/mülakat/makbuz okuma ve Gmail Sent doğrulaması açık bırakıldı.

## 11. Kalan gerçek engeller

1. **`SUBMISSION_DISABLED` ve `NO_APPROVED_SCOPE` (`DRY_RUN=true`):** Canlı e-posta gönderimi için sahip tarafından 3 GitHub değişkeninin ve `approve-application-scope` işleminin açılması gerekiyor.
2. **Eksik 1 aday cevabı (`answers.missing: 1`) ve `country:TR` maaş kapsamı:** Özel panelde kalan 1 eksik cevabın ve Türkiye (`country:TR`) / uluslararası (`default`) maaş kapsamlarının tamamlanması gerekiyor.
3. **E-posta kanallı uygun ilan eksikliği:** Mevcut 18 hazır başvurunun tamamı bot denetimli/doğrulanmamış form veya kısıtlı platformdur; resmî başvuru e-postası içeren uygun bir ilan keşfedildiğinde veya `add-posting` ile eklendiğinde `api_submission` doğrudan gönderebilir.
4. **Browser motoru (`LIVE_DRIVER_MISSING`, `NO_PERMITTED_PORTAL`):** Ölçülen 30/30 gerçek ATS formunda bot denetimi bulunduğundan `browser_portals` boştur ve CAPTCHA/bot denetimi aşılmaz; `browser` motoru bağımsız olarak `BLOCKED` kalır, `api_submission` motorunu engellemez.
5. **Zamanlanmış gözetimsiz Remote otomasyonu:** **NOT_VERIFIED**.

## 12. Kullanıcının yapması zorunlu işlemler (tek liste)

Aşağıdaki 3 kısa işlem dışında kalan tüm kod, test, Dashboard yayını ve güvenli değişken yapılandırması tamamlanmıştır:

1. **Eksik 1 cevabı ve ülke kapsamlı maaş/çalışma izni tercihini özel panele kaydet:**
   - Ekran: https://givinghand.github.io/aky-job-engine-v4/#/mudahale
   - Üstteki **"Eksik aday cevapları"** kartında görünen son 1 eksik cevabı kaydet.
   - Hemen altındaki **"Ülke veya rol kapsamlı cevap ekle / güncelle"** kartında:
     - `Cevap anahtarı`: `Ücret beklentisi` (`salary_expectation`), `Ülke / rol kapsamı`: `country:TR`, `Kapsamlı cevap`: Türkiye minimum/hedef net USD politikan.
     - (Gerekirse aynı karttan `country:EU`, `country:UK`, `country:ME` için çalışma izni / sponsorluk kapsamlarını ekle.)
2. **Canlı gönderim anahtarlarını aç (`api_submission`, günlük sınır `1`):**
   - Ekran: https://github.com/givinghand/aky-job-engine-v4/settings/variables/actions
   - Aşağıdaki 3 değişkeni ekle (diğer 6 değişken ajan tarafından ayarlandı; `CV_CLEANUP_DELETE=false` ve bildirim kapatma değişkenleri yerinde):
     - `DRY_RUN` = `false`
     - `APPLICATION_SUBMISSION_ENABLED` = `true`
     - `AUTO_APPROVED_SCOPE` = `true`
3. **Başvuru kapsamını onayla ve ilk pilotu doğrula:**
   - Ekran: https://github.com/givinghand/aky-job-engine-v4/actions/workflows/manual-resume.yml → **Run workflow**
   - `dry_run`: işareti kaldır (`false`)
   - `operation`: `approve-application-scope`
   - `value`: `TR EU UK ME`
   - `max_per_day`: `1` *(ilk gerçek başvuru doğrulandıktan sonra `MAX_APPLICATIONS_PER_DAY=3`, 3 hatasız gün sonra `10` yapılır)*
   - `confirm`: `I APPROVE LIVE SENDING`
   - Ardından aynı sayfada `live-readiness` (`dry_run: false`) ile `api_submission` engel listesinin `[]` olduğunu doğrula.
