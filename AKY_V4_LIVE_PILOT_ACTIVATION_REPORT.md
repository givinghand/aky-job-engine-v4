# AKY V4: Remote LIVE Pilot Aktivasyon Raporu

**Tarih:** 1 Ocak 2027. **Ortam:** Antigravity Remote (`antigravity-cloud-v4`). **Kip:** `DRY_RUN` (gerçek gönderim anahtarları bu oturumda açılmadı). **Gerçek başvuru:** `0`, **Gerçek firma e-postası:** `0`, **Gerçek CV silme:** `0`.

> **Gizlilik notu:** Bu depo herkese açıktır (`docs/PUBLIC_REPOSITORY.md`). Sahibin paylaştığı kişisel cevaplar, ülke bazlı maaş pazarlık referansları, iletişim bilgileri, gizli anahtarlar ve aday belgeleri bu rapora veya herhangi bir depo dosyasına yazılmamıştır; yalnız özel panel (`#/mudahale`) ve Supabase `answer_bank` / `answer_bank_scopes` tablolarında tutulmalıdır.

---

## 1. Son yazılım düzeltmeleri

PR [#24](https://github.com/givinghand/aky-job-engine-v4/pull/24) (`feature/live-pilot-activation`, commit `7b11868`, `main` birleşimi `d0e01ff`) ile gerekli hedefli düzeltmeler tamamlandı ve CI geçti. Mevcut merkezi altyapı yeniden yazılmadı; Desktop kodu veya yeni Desktop kimliği eklenmedi.

1. **Merkezi cevap bankası anlamı ve ülke bağlamı (`src/aky_job_engine/pipelines/channels.py`, `classify.py`):**
   - `interpret_work_authorization()` eklendi: çalışma izni metni artık düz "boş değil" kontrolü yerine `AUTHORIZED`, `NEEDS_SPONSORSHIP` ve `UNKNOWN` olarak anlamlı değerlendiriliyor.
   - Olumsuz/izin-gerektiren ifadeler olumlu anahtar kelimelerden önce eşleştiriliyor; böylece doğrulanmamış çalışma izni beyanı üretilmiyor.
   - `sync_answers()` artık `answer_bank` yanında `answer_bank_scopes` (ülke/rol kapsamlı cevaplar) tablosunu da tanıyor.
   - Dar kapsamlı operatör RPC'si (`POST /v3/jobs/{id}/answers`, kira + fencing token + ülke/rol önceliği, logda yalnız anahtar adı) sözleşme testleriyle (`tests/contract/test_answer_access.py`) doğrulandı.
2. **Eksik cevabın yalnız ilgili başvuruyu engellemesi (`readiness.py`, `submit.py`):**
   - `readiness.py` içindeki küresel `ANSWERS_MISSING` kontrolü yalnız evrensel temel cevaplara (`relocation`, `notice_period`) daraltıldı.
   - Ülkeye veya forma özel eksik bir cevap yalnızca o cevaba gerçekten ihtiyaç duyan başvuruyu (`WAITING_USER_ANSWER` / `WAITING_USER`) bekletir; Türkiye başvurularını veya bağımsız `api_submission` motorunu engellemez.
3. **Otomatik ilan değerlendirme (`classify.py`, `rules-10`):**
   - `VERSION` `rules-9` → `rules-10` olarak yükseltildi; kurulu veritabanındaki açık ilanlar otomatik olarak yeniden puanlandı.
   - Zorunlu niteliklerle tercih edilen nitelikler (`preferred`, `nice to have`, `a plus`, `desirable`, `tercihen`, `avantaj`) ayrıştırıldı; tercih edilen dil/lisans/bölüm ifadeleri artık gereksiz `REVIEW_REQUIRED` üretmiyor.
   - Güçlü hedef uyumuna sahip ilanlarda rutin `SENIORITY_UNCLEAR` inceleme kilidi kaldırıldı; saha ağırlıklı (`SITE_ROLE`, `SITE_FOCUS`) ve metraj/QS (`QS_ROLE`, `QUANTITY_FOCUS`) elemeleri aynen korundu.
4. **Rutin Gmail bildirimlerinin kapatılması (`settings.py`, `archive.py`, `cli.py`, `.github/workflows/*.yml`):**
   - `APPLY_DIGEST_ENABLED`, `CV_ARCHIVE_EMAIL_ENABLED` ve `OWNER_EMAIL_NOTIFICATIONS_ENABLED` workflow varsayılanları `false` yapıldı.
   - `CV_CLEANUP_DELETE=false` korundu; gerçek CV silme yapılmaz ve özel depodaki CV paketleri korunur.
5. **Gmail Sent doğrulaması ve mutabakatı (`submit.py`, `reconcile.py`, `cli.py`):**
   - `EmailPortal.submit()` gönderim sonrası `mail.find_sent()` ile Gmail Sent doğrulaması yapıyor; Sent'te hemen görülmeyen gönderim `SUBMITTED_UNVERIFIED` olarak bırakılıyor ve asla otomatik tekrar gönderilmiyor.
   - `reconcile.py` belirsiz e-posta başvurularını Gmail Sent üzerinden doğrulayıp `EMAIL_SENT` ile onaylayabiliyor.
6. **Todoist kritik-müdahale filtresi ve pilot kapsam akışı (`submit.py`, `manual-resume.yml`):**
   - Rutin `APPLY_BY_HAND` kayıtları öncelik `4` ile Dashboard'da kalır, Todoist görevi açmaz; Todoist yalnız kritik müdahaleler (`ANSWER_NEEDED`, `AGENT_QUESTION`, `PLATFORM_SECURITY`, `PLATFORM_SESSION`, `CHECK_RECEIPT`, `INTERVIEW`, `REPLY`) için kullanılır.
   - `manual-resume.yml` iş akışına `approve-application-scope` işlemi eklendi ve varsayılan `MAX_APPLICATIONS_PER_DAY` `1` yapıldı.

**CI doğrulaması (PR #24):**
- `test` (Linux, PostgreSQL 17 + Deno, ruff + mypy): **PASS — 638 passed, 2 skipped** ([koşu](https://github.com/givinghand/aky-job-engine-v4/actions/runs/53134676456/job/164538753096))
- `windows-operator` (Windows): **PASS — 125 passed, 1 deselected** ([koşu](https://github.com/givinghand/aky-job-engine-v4/actions/runs/53134676456/job/164538753280))
- `scan` (`secret_scan.py` + Bandit): **PASS** ([koşu](https://github.com/givinghand/aky-job-engine-v4/actions/runs/53134676452/job/164538752542))

---

## 2. Remote bağlantı doğrulaması (Antigravity Remote)

| Kontrol | Sonuç | Kanıt |
|---|---|---|
| Servis kimliği | **PASS** | `antigravity-cloud-v4` (`AKY_SERVICE_SECRET`, Desktop kimliği oluşturulmadı) |
| Bridge `/v3/doctor` (şema `3.0`, 6 scope) | **PASS** | `read`, `intake`, `claim`, `write_jd`, `pack`, `result`; `stopped: false`, `mode: DRY_RUN` |
| Otomatik kısa ömürlü token yenileme | **PASS** | Oturum içinde `token_expires_at` 11:54:10Z → 12:28:53Z yenilendi |
| Bridge `/v3/status`, `/v3/platforms`, `/v3/flow`, `/v3/queue` | **PASS** | Aktif kira `0`, bekleyen mutabakat `0`, 5 platform `HEALTHY` (`DRY_RUN` dünyası) |
| Playwright/Chromium yerel tatbikat (`rehearsal --driver auto`) | **PASS (sentetik)** | `driver: browser`, `applied_confirmed: 6`, `handoff: 3`, `uncertain: 1`, `pressed_twice: 0`, `real_applications: 0` (5.11 sn) |
| Remote oturum sürekliliği | **SINIRLI (FAIL)** | Remote Linux VM durumsuzdur; oturum ve tarayıcı çerezleri yeni VM/sohbet arasında taşınmaz |
| Zamanlanmış gözetimsiz Remote otomasyonu | **NOT_VERIFIED** | Bu oturumda doğrulanmadı; hazır kabul edilmedi |

---

## 3. Aktif LIVE motorlar ve bağımsız hazırlık durumu

PR #24 birleştirildikten sonra kurulu sistemde çalıştırılan `live-readiness` ([koşu 53135246216](https://github.com/givinghand/aky-job-engine-v4/actions/runs/53135246216)) ve `process` ([koşu 53135336018](https://github.com/givinghand/aky-job-engine-v4/actions/runs/53135336018)) sonuçları:

| Motor | LIVE Durumu | Mevcut Engeller (`live_readiness`) | Not |
|---|---|---|---|
| `api_submission` (resmî başvuru e-postası) | **KAPALI (aktivasyon adımı bekliyor)** | `SUBMISSION_DISABLED`, `NO_APPROVED_SCOPE` | Gmail, iletişim, özel profil, Supabase depolama ve Todoist **hazır**. Diğer motorları beklemez. |
| `browser` (izinli tarayıcı formu) | **BLOCKED (kapalı kalmalı)** | `LIVE_DRIVER_MISSING`, `NO_PERMITTED_PORTAL`, `ANSWERS_MISSING` | Ölçülen 30/30 gerçek ATS formunda bot denetimi olduğu için `browser_portals` boştur; `api_submission` motorunu engellemez. |
| `outreach` (soğuk firma iletişimi) | **KAPALI** | `OUTREACH_DISABLED`, `NO_APPROVED_SCOPE` | Pilot kapsamı dışında, kapalı tutuldu. |
| `cv_delete` (CV dosya silme) | **KAPALI (`CV_CLEANUP_DELETE=false`)** | `CV_CLEANUP_DELETE_OFF` | Kasıtlı olarak kapalı tutuldu; gerçek CV silme yapılmaz. |

**Aktif LIVE gönderim yapan motor sayısı:** `0`.

---

## 4. Gmail bildirimlerinin kapatılması

- **Kapatılan rutin sahip e-postaları (varsayılan `false`):**
  - Hazır CV ve ön yazı özeti (`APPLY_DIGEST_ENABLED=false` — `process.yml`, `add-posting.yml`, `manual-resume.yml`)
  - Kullanıcıya CV ve ön yazı arşiv kopyası (`CV_ARCHIVE_EMAIL_ENABLED=false` — `archive.py`, `process.yml`, `add-posting.yml`, `manual-resume.yml`)
  - Rutin sahip rapor e-postaları (`OWNER_EMAIL_NOTIFICATIONS_ENABLED=false` — `cli.py` `_to_owner`, `manual-resume.yml`)
- **Canlı doğrulama ([koşu 53135336018](https://github.com/givinghand/aky-job-engine-v4/actions/runs/53135336018)):**
  - Yeni 1 adet V18 CV üretildiği halde `digest: {"mailed": 0}`, `archive: {"verified": 0, "waiting": 0, "failed": 0}`, `cleanup.deleted.files: 0`, `todoist: 0`.
  - `CV_CLEANUP_DELETE=false` korundu; özel depoda 7 paket (28 dosya, 3.37 MB) sağlam ve `files_missing: 0`.
- **Korunan (kapatılmayan) Gmail işlevleri:**
  - Firmalara resmî başvuru e-postası (`EmailPortal.submit`)
  - İşveren yanıtları, mülakat davetleri ve portal makbuzlarının okunması (`inbox.py`)
  - Gmail Sent ve mesaj kimliği doğrulaması (`Gmail.find_sent`, `submit.py`, `reconcile.py`)

---

## 5. Otomatik değerlendirme politikası (`rules-10`)

- Hedef aileler (Project Controls / PMO, Maliyet & Değer Mühendisliği, Sözleşme & Ticari Yönetim, İhale & Teklif, Teknik Ofis / Planlama / EPCM, veri merkezi & endüstriyel otomasyon/ASRS) mevcut V18 profili ve `search_profiles.yaml` ile otomatik değerlendirilir.
- Saha ağırlıklı (`SITE_ROLE`, `SITE_FOCUS`) ve Quantity Surveyor/metraj ağırlıklı (`QS_ROLE`, `QUANTITY_FOCUS`) pozisyonlar otomatik elenir.
- Zorunlu nitelikler ile tercih edilen nitelikler ayrıştırılır; tercih edilen dil/lisans/bölüm maddeleri uygun ilanları inceleme kuyruğuna düşürmez.
- Çalışma izni ve sponsorluk, ülke kapsamlı merkezi cevap bankasından anlamlı okunur: izin gerektiren ancak taşınmaya istekli aday profili açık uluslararası ilanları körü körüne elemez; buna karşın açıkça sponsorluk reddeden yabancı ilanlar (`NO_WORK_AUTHORIZATION_PATH`) ve doğrulanmamış beyanlar engellenir.
- Kurulu sistemde `rules-10` yeniden puanlaması ([koşu 53135336018](https://github.com/givinghand/aky-job-engine-v4/actions/runs/53135336018)): `SHORTLISTED: 1`, `REVIEW_REQUIRED: 10`, `FILTERED_OUT: 1992`, `cv_built: 1`. (Aday cevapları henüz canlı veritabanına girilmediği için `answers.missing: 5` devam etmektedir.)

---

## 6. Gerçek başvuru sayıları ve gönderim yapılamamasının kesin nedenleri

- **Gerçek e-posta başvurusu:** `0`
- **Gerçek browser başvurusu:** `0`
- **Gerçek firma e-postası (outreach):** `0`
- **Gerçek CV silme:** `0`

**Gerçek pilot gönderiminin bu oturumda yapılmamasının kesin ve teknik nedenleri:**

1. **Depo ajan güvenlik kuralı (`AGENTS.md`):** Bu çalışma alanının en yüksek öncelikli kural dosyası (`AGENTS.md`), ajanın `DRY_RUN` dışına çıkmasını, canlı anahtar çevirmesini (`DRY_RUN=false`, `APPLICATION_SUBMISSION_ENABLED=true`, `AUTO_APPROVED_SCOPE=true`), kapsam onaylamasını (`approve-scope`) ve gerçek başvuru/e-posta göndermesini kesin olarak yasaklamaktadır. Ajan bu sınırı aşmamıştır.
2. **Canlı veritabanında eksik aday cevapları (`answers.missing: 5`):** Merkezi cevap bankasına (`answer_bank` / `answer_bank_scopes`) bu VM'den doğrudan `DATABASE_URL` erişimi yoktur ve kişisel cevaplar herkese açık repoya yazılamaz. Beş standart cevap sahibin oturumuyla özel panelden (`#/mudahale`) kaydedilmelidir.
3. **Resmî e-posta kanallı uygun ilan eksikliği:** `rules-10` ile yeniden puanlanan ve CV'si üretilen mevcut açık ilanlarda (`hand_out: {"manual_only": 1}`, `api_submission: {"confirmed": 0, "blocked": 0}`) ilan metninde doğrulanmış başvuru e-postası (`ADDRESS_NAMED_IN_POSTING`) bulunan aday başvuru henüz yoktur; tahminî adrese gönderim yapılmaz.
4. **İzinli browser portalı olmaması (`NO_PERMITTED_PORTAL`, `LIVE_DRIVER_MISSING`):** Ölçülen 30/30 gerçek ATS formunda (Greenhouse, Lever, Ashby, SmartRecruiters) bot denetimi (reCAPTCHA, Turnstile, hCaptcha, DataDome) vardır (`docs/PROVIDER_MATRIX.md`); LinkedIn, Kariyer.net, Indeed ve Glassdoor `MANUAL_HANDOFF` sınırındadır ve bot denetimi aşılmaz.

---

## 7. E-posta ve browser kanal sonuçları

| Kanal | Durum | Sonuç |
|---|---|---|
| **A. İlandaki doğrulanmış resmî başvuru e-postası (`api_submission`)** | Kod & Sent doğrulaması **PASS (test)**; canlı gönderim **BLOCKED** | Gmail Sent doğrulama ve mutabakatı PR #24 ile tamamlandı. Canlı gönderim için sahibin GitHub Variables + `approve-application-scope` adımı ve ilan metninde doğrulanmış adres içeren uygun ilan gerekir. |
| **B. İzinli browser formu (`browser`)** | Sentetik Chromium tatbikatı **PASS**; canlı gönderim **BLOCKED** | `NO_PERMITTED_PORTAL` ve `LIVE_DRIVER_MISSING` nedeniyle kapalı. `api_submission` motorunu bekletmez. |
| **C. Kısıtlı platformlar (LinkedIn, Kariyer.net, Indeed, Glassdoor)** | **`MANUAL_HANDOFF`** | Mevcut kısıtlamalar korundu; izinli doğrudan başvuru yoksa resmî şirket kariyer sayfası veya doğrulanmış başvuru e-postası değerlendirilir. |
| **D. Çok kanallı başvuru defteri** | **PASS (test)** | Aynı ilana bağımsız kanallardan ayrı takip korunur; aynı ATS hedefi/e-posta hedefinde mükerrer gönderim ve belirsiz sonuçta otomatik tekrar engellidir. |

---

## 8. Dashboard ve Todoist durumu

- **Dashboard yayını:** `https://givinghand.github.io/aky-job-engine-v4/` → **HTTP 200 (PASS)**.
- **Gösterilen merkezi veriler:** Bulunan/uygun/elenen ilanlar (`#/ilanlar`), gerçek ve simülasyon ayrımı (`#/`), kanal bazlı başvurular ve operatör durumları (`#/operasyon`), kullanılan V18 CV paketleri (`#/cv`, `#/ilan/:id`), işveren yanıtları ve mülakat davetleri (`#/gelen`), motor durumları (`#/motorlar`), canlı operasyon engelleri ve eksik cevaplar (`#/mudahale`).
- **Todoist:** Rutin `APPLY_BY_HAND` kayıtları artık öncelik `4` olarak yalnız Dashboard'da kalır; Todoist yalnız kritik müdahaleler (eksik kişisel bilgi, platform güvenlik/oturum duvarı, belirsiz makbuz, mülakat/işveren yanıtı) için tekilleştirilmiş görev açar.

---

## 9. Kalan operasyon engelleri

1. `DRY_RUN=false`, `APPLICATION_SUBMISSION_ENABLED=true`, `AUTO_APPROVED_SCOPE=true` GitHub Actions repository değişkenlerinin sahibi tarafından ayarlanması (`CV_CLEANUP_DELETE=false` ve `MAX_APPLICATIONS_PER_DAY=1` kalarak).
2. Canlı Supabase veritabanında `approve-application-scope` ile günlük sınır `1` onaylı başvuru kapsamının açılması.
3. Beş aday cevabının ve ülke bazlı çalışma izni/maaş referanslarının özel panel (`#/mudahale`) üzerinden `answer_bank` / `answer_bank_scopes` tablolarına kaydedilmesi.
4. `api_submission` pilot gönderimi için ilan metninde doğrulanmış başvuru e-postası içeren uygun bir ilanın (91 şirket taraması veya `add-posting` / `/aky-batch` ile) `SHORTLISTED` havuzuna girmesi.
5. `browser` motoru için bot denetimsiz ve otomasyona açık doğrulanmış bir şirket portalı bulunup `config/application_channels.yaml` içine eklenmedikçe ve LIVE sürücü onaylanmadıkça tarayıcı motorunun kapalı kalması.
6. Zamanlanmış gözetimsiz Remote görevlerinin (`Scheduled Remote Automations`) ayrıca doğrulanmamış olması.

---

## 10. Kullanıcıdan gerçekten beklenen işlemler (sırayla)

1. **Aday cevaplarını özel panele kaydet:** [Müdahale](https://givinghand.github.io/aky-job-engine-v4/#/mudahale) ekranından beş temel cevabı (`relocation`, `notice_period`, `salary_expectation`, `work_authorization_outside_turkiye`, `visa_sponsorship_needed`) ve gerekiyorsa ülke bazlı kapsamlarını (`country:TR`, `country:EU`, `country:ME`) gir. (Kişisel veriler yalnız Supabase'de saklanır, depoya yazılmaz.)
2. **Yalnız `api_submission` (resmî e-posta başvurusu) için LIVE pilot anahtarlarını aç:** GitHub **Settings → Secrets and variables → Actions → Variables** altında şu değişkenleri tanımla:
   - `DRY_RUN` = `false`
   - `APPLICATION_SUBMISSION_ENABLED` = `true`
   - `AUTO_APPROVED_SCOPE` = `true`
   - `MAX_APPLICATIONS_PER_DAY` = `1` *(ilk gerçek başvuru doğrulandıktan sonra `3`, 3 hatasız gün sonra `10`)*
   - `CV_CLEANUP_DELETE` = `false` *(kesinlikle kapalı kalsın)*
   - `APPLY_DIGEST_ENABLED` = `false`, `CV_ARCHIVE_EMAIL_ENABLED` = `false`, `OWNER_EMAIL_NOTIFICATIONS_ENABLED` = `false` *(varsayılan zaten `false`)*
   - İsteğe bağlı: uluslararası fırsatlar için `SEARCH_AREAS` = `ISTANBUL,TR,EU,UK,ME` (veya `ALL`)
3. **Başvuru kapsamını onayla:** GitHub **Actions → Manual operation** (`manual-resume.yml`) çalıştır:
   - `dry_run`: işareti kaldır (`false`)
   - `operation`: `approve-application-scope`
   - `value`: `TR EU UK ME`
   - `max_per_day`: `1`
   - `confirm`: `I APPROVE LIVE SENDING`
4. **İlk pilot doğrulaması:** **Actions → Manual operation** → `live-readiness` ile `api_submission` engel listesinin boş (`[]`) olduğunu gör; ardından `process` koşusuyla (doğrulanmış başvuru e-postası içeren uygun bir ilan varsa) ilk 1 gerçek e-posta başvurusunun Gmail Sent doğrulamasıyla `APPLIED_CONFIRMED` olduğunu Dashboard'da doğrula.
5. *(İsteğe bağlı — ajanlara gelecekte LIVE yetkisi vereceksen)* `AGENTS.md` içindeki yalnız-DRY_RUN kuralını yalnız istediğin kapsam için ayrıca güncelle; şimdilik ajanların kaza sonucu gönderim yapmaması için bu koruma yerinde bırakıldı.
