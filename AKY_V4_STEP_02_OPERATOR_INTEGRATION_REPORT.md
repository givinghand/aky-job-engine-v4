# AKY V4 — Step 02: Monorepo & Cloud Operator Integration Raporu

**Tarih (UTC):** `2026-12-31`  
**Ana Depo:** `https://github.com/givinghand/aky-job-engine-v4`  
**Feature Branch:** `feature/v4-cloud-operator`  
**Pull Request:** [PR #1 — AKY V4 Step 02 modular Cloud-First & Local operator integration](https://github.com/givinghand/aky-job-engine-v4/pull/1)  
**Kapsam:** Yalnızca Step 02 (tek repo modüler operatör entegrasyonu, Linux/Windows uyumluluğu, Cloud-First hazırlığı, Bridge V3 istemcisi, bellek içi PDF Buffer & V18 hash doğrulaması, modüler kimlik doğrulama adaptörleri, CI ve test paketi). Gerçek iş başvurusu, firma e-postası, dashboard veya Step 03 zamanlanmış bulut otomasyonları etkinleştirilmemiştir.

---

## 1. Yeni Repo Dosya Ağacı (Eklenen & Güncellenen Yapı)

```text
aky-job-engine-v4/
├── .agents/
│   └── environment.json                        # Google-managed Remote Agents otomatik kurulum dosyası
├── .env.example                                # Operatör için placeholder ortam değişkenleri (secret yok)
├── .github/
│   └── workflows/
│       ├── ci.yml                              # Linux CI (test: PG17 + Deno + 294 test) + Windows CI (windows-operator)
│       └── security.yml                        # secret_scan + bandit (src, scripts, operators) + pip-audit
├── AKY_V4_STEP_02_OPERATOR_INTEGRATION_REPORT.md
├── Makefile                                    # security-check bandit kapsamına operators/ eklendi
├── pyproject.toml                              # operators paketi, aky-operator CLI giriş noktası, mypy & pytest ayarları
├── operators/
│   ├── __init__.py
│   ├── README.md                               # Cloud-First & Local kullanım ve güvenlik kuralları
│   ├── cli.py                                  # Platform bağımsız Python 3.12 CLI (aky-operator / python -m operators.cli)
│   ├── core/                                   # Ortak platform bağımsız çekirdek
│   │   ├── __init__.py
│   │   ├── auth.py                             # Modüler AuthAdapter (OAuth2, SessionToken, Restricted MANUAL_HANDOFF, CAPTCHA/MFA durdurma, platform izolasyonu)
│   │   ├── bridge_client.py                    # V3 Bridge OpenAPI 3.0 istemcisi (tüm 10 uç nokta + pack SHA-256 indirme)
│   │   ├── config.py                           # OperatorConfig (DRY_RUN varsayılan), RuntimeTarget (cloud|local), non-PII JSON olay günlüğü
│   │   ├── locking.py                          # Platform bağımsız dosya kilidi (POSIX fcntl / Windows msvcrt, sys.platform korumalı)
│   │   ├── pdf_upload.py                       # Bellek içi Buffer PDF doğrulama, Playwright payload, multipart kodlayıcı, V18 hash doğrulaması
│   │   ├── synthetic_portal.py                 # Linux/Windows uyumlu loopback sentetik iş portalı ve onay kapısı test düzeneği
│   │   ├── tempfiles.py                        # Güvenli geçici çalışma alanı (0o700, path traversal koruması, sıfırlayarak silme)
│   │   └── workflow.py                         # Ortak iş akışı, çoğul başvuru önleme (DuplicateApplicationGuard) ve hata izolasyonu
│   ├── cloud/                                  # Google-managed Remote Agents için Cloud-First yürütücü
│   │   ├── __init__.py
│   │   ├── remote_agent_config.yaml            # Bildirimsel bulut yapılandırması (DRY_RUN, stateless, scheduling.enabled=false)
│   │   └── runner.py                           # CloudExecutor (yerel bilgisayar bağımlılığı yok, bellek içi PDF, DB lease esaslı)
│   └── local/                                  # İsteğe bağlı yerel yürütücü (Windows & Linux)
│       ├── __init__.py
│       └── runner.py                           # LocalExecutor (CrossPlatformLock + opsiyonel .env + sıfır PowerShell)
├── src/aky_job_engine/                         # DEĞİŞTİRİLMEDİ (V18 CV, Gmail, Supabase, toplayıcılar korundu)
├── supabase/                                   # DEĞİŞTİRİLMEDİ (mevcut 0001..0010 migrasyonları ve bridge Edge Function korundu)
└── tests/
    ├── ...                                     # Mevcut 256 bulut motoru testi (DEĞİŞTİRİLMEDİ)
    └── operators/                              # 38 yeni operatör testi
        ├── conftest.py                         # Yalnızca 127.0.0.1/localhost izinli loopback httpx fixture
        ├── test_auth.py                        # Kısıtlı platform MANUAL_HANDOFF, OAuth2/Session expiry, CAPTCHA/MFA, platform hata izolasyonu
        ├── test_bridge_client.py               # 10 Bridge uç noktası, 429/503 idempotent retry, 4xx hata haritası + gerçek Deno Edge Function testi
        ├── test_pdf_upload.py                  # V18 boyutunda sentetik PDF Buffer yükleme + mevcut V18 documents.cv_pdf salt-okunur SHA-256 doğrulaması
        ├── test_security_hygiene.py            # Secret/PII maskeleme, secret_scan doğrulaması, sıfır PowerShell & Cloud-First konfig kontrolü
        ├── test_synthetic_portal_e2e.py        # Sentetik portal E2E, onay kapısı, SIM- receipt, cross-platform kilit & temp temizlik, CLI selftest
        └── test_workflow_safety.py             # DRY_RUN/LIVE yalıtımı, çoğul başvuru önleme, CloudExecutor/LocalExecutor platform izolasyonu
```

---

## 2. Taşınan ve Değiştirilen Bileşenler

| Bileşen | Durum | Açıklama |
|---|---|---|
| Eski `aky-local-operator` kaynakları | Sahip onayıyla temiz V4 mimarisiyle değiştirildi | Eski private depo (`givinghand/aky-job-engine`) arşiv olduğu ve bu oturumun kapsamlı token'ı erişmediği için sahip onayıyla sıfırdan, `docs/bridge.openapi.yaml` (3.0) ile tam uyumlu modüler `operators/` paketi oluşturuldu. Eski private depoda hiçbir değişiklik yapılmadı. |
| `operators/core/`, `operators/cloud/`, `operators/local/`, `operators/cli.py` | Yeni eklendi | Ortak operatör çekirdeği, bulut yürütücüsü (`CloudExecutor`) ve isteğe bağlı yerel yürütücü (`LocalExecutor`) arasında temiz modüler ayrım kuruldu. Tek V3 Bridge sözleşmesi, tek Supabase veritabanı ve tek kuyruk kullanılır. |
| `src/aky_job_engine/` (V18 CV, Gmail, toplayıcılar, DB) | Dokunulmadı | Merkezi CV motoruna (V18), Gmail adaptörüne, Supabase şemasına ve ilan toplayıcılara hiçbir müdahale yapılmadı. |
| `supabase/functions/bridge/` ve `supabase/migrations/` | Dokunulmadı | Mevcut V3 Bridge sözleşmesi ve SQL migrasyonları aynen korundu. |
| `pyproject.toml`, `Makefile`, `.env.example` | Güncellendi | `operators` paketi, `aky-operator` CLI betiği, `requires_postgres` pytest işareti, çapraz platform `mypy_path = ["src", "."]`, Bandit `operators` taraması ve secret içermeyen ortam yer tutucuları eklendi. Yeni üçüncü parti/ücretli bağımlılık eklenmedi (`uv.lock` değişmedi). |
| `.github/workflows/ci.yml` & `security.yml` | Güncellendi | Workflow dosya sayısı 10 olarak korunarak (`tests/security/test_gates.py` uyumlu) `ci.yml` içine `windows-operator` (`windows-latest`, `shell: bash`, salt-okunur izinler, SHA-sabitli aksiyonlar) işi ve `security.yml` içine `operators` Bandit taraması eklendi. |
| `.agents/environment.json` | Yeni eklendi | Google-managed Remote Agents ortamının GitHub reposunu açtığında `uv sync --frozen --all-extras` ile doğrudan hazırlanmasını sağlar. |

---

## 3. Linux ve Windows Uyumluluğu

- **Platform Bağımsız Kilitleme (`operators/core/locking.py`):**
  - Linux / macOS üzerinde `fcntl.flock` (`PosixFcntlBackend`), Windows üzerinde `msvcrt.locking` (`WindowsMsvcrtBackend`) kullanılır; `sys.platform` korumaları sayesinde her iki işletim sisteminde de `mypy --platform linux` ve `mypy --platform win32` sıfır hata ile geçer.
  - Çoklu makine ve durumsuz bulut koşularında yetkili eşzamanlılık kilidi olarak Supabase `aky.job_leases` korunur.
- **PowerShell Bağımlılığı Kaldırıldı:**
  - `operators/` altında hiçbir `.ps1`/`.psm1` betiği veya PowerShell çağrısı bulunmaz (`test_no_powershell_dependency_and_cloud_config_is_cloud_first` ile doğrulanır).
  - Windows CI işi (`windows-operator`) dahi `shell: bash` ile PowerShell gerektirmeden çalışır.
- **Güvenli Geçici Dosya Yönetimi (`operators/core/tempfiles.py`):**
  - `SecureTempWorkspace` POSIX ortamında `0o700` dizin / `0o600` dosya izinleri uygular, path traversal girişimlerini reddeder, hata durumunda bile dosyaları sıfırlayarak (`\x00` üzerine yazma) ve Windows salt-okunur özniteliklerini açarak siler.
- **Her İki İşletim Sisteminde Doğrulama:**
  - **Linux (`ubuntu-24.04`):** `ruff`, `mypy`, `bandit`, `secret_scan.py`, `pip-audit` ve tüm **294 test** (PG17 + Deno dahil) geçti.
  - **Windows (`windows-latest`):** `ruff`, `mypy` ve **37 doğal Windows operatör testi** (gerçek `msvcrt.locking`, Windows geçici dosya temizliği, sentetik portal, bellek içi PDF Buffer yükleme, V18 hash doğrulaması) geçti.

---

## 4. Cloud Çalışma Hazırlığı (Cloud-First / Google AI Pro Remote Agents)

- **Doğrudan GitHub'dan Başlatılabilirlik:** `.agents/environment.json` ve `uv sync --frozen --all-extras` ile Google-managed Remote Agents ortamında tek adımda kurulur ve `uv run --no-sync aky-operator --runtime cloud --mode DRY_RUN ...` ile çalışır.
- **Sıfır Yerel Bilgisayar Bağımlılığı:** `CloudExecutor` yerel `.env` dosyasına, yerel Chrome'a, Remote Control'e veya kullanıcının bilgisayarının açık olmasına bağımlı değildir.
- **Bağımsız Parametreler:** `--runtime cloud|local`, `--mode DRY_RUN|LIVE`, `--operator-id` ve ortam değişkenleri (`AKY_BRIDGE_URL`, `AKY_BRIDGE_TOKEN`, `AKY_OPERATOR_MODE`, `AKY_OPERATOR_ID`) ile bulut ve yerel çalışma modları ayrıştırılmıştır.
- **Bellek İçi PDF Buffer Stratejisi:** Cloud Capability Test 01 bulgusu doğrultusunda uzak tarayıcıda disk staging (`browser_sandbox/uploads/`) kullanılmadan bellek içi `Buffer` (`to_playwright_input_file()` ve `encode_multipart_form()`) yöntemi desteklenir.
- **Sıfır Yeni Ücretli Hizmet / API:** Mevcut `pyproject.toml` bağımlılıkları ve mevcut Supabase / GitHub / Google AI Pro altyapısı dışında hiçbir ücretli API veya yeni bulut hizmeti eklenmemiştir.
- **Zamanlama Kapalı (Step 03 Sınırı):** `operators/cloud/remote_agent_config.yaml` içinde `scheduling.enabled: false` tutulmuş, gerçek zamanlanmış bulut operasyonları etkinleştirilmemiştir.

---

## 5. Test Sonuçları

### Yerel Bulut VM (Ubuntu 24.04 + Docker PostgreSQL 17 + Deno 2.9.10)
- `ruff check .` → **PASS** (`All checks passed!`)
- `ruff format --check .` → **PASS** (`124 files already formatted`)
- `mypy --platform linux` & `mypy --platform win32` → **PASS** (`Success: no issues found in 70 source files`)
- `python scripts/secret_scan.py` → **PASS** (`clean`)
- `bandit -q -r src scripts operators -s B101,B404,B603,B607,B608` → **PASS** (`0` bulgu)
- `pip-audit --disable-pip --require-hashes --ignore-vuln CVE-2026-137940` → **PASS** (`No known vulnerabilities found, 1 ignored`)
- `aky-operator --runtime cloud --mode DRY_RUN synthetic-selftest` → **PASS** (`81,521` bayt V18-eşdeğer sentetik PDF, SHA-256 eşleşti, `SIM-E6FE732C7772`, `real_application_sent: false`)
- `pytest -q` → **PASS (`294 passed` — mevcut `256` bulut motoru testi + `38` yeni operatör testi, `0 failed`, `0 skipped`)**

### GitHub Actions Canlı CI Sonuçları (PR #1 — Commit `9e03b25`)
| Workflow / İş | Ortam | Durum | Süre | Bağlantı |
|---|---|---|---|---|
| `CI / test` | `ubuntu-24.04` (PG17 + Deno + 294 test) | **PASS** | `1m 25s` | [Run 52975156200 / Job 164020471562](https://github.com/givinghand/aky-job-engine-v4/actions/runs/52975156200/job/164020471562) |
| `CI / windows-operator` | `windows-latest` (`bash`, ruff, mypy, 37 test) | **PASS** | `39s` | [Run 52975156200 / Job 164020472048](https://github.com/givinghand/aky-job-engine-v4/actions/runs/52975156200/job/164020472048) |
| `Security / scan` | `ubuntu-24.04` (`secret_scan`, `bandit`, `pip-audit`) | **PASS** | `12s` | [Run 52975156159 / Job 164020471244](https://github.com/givinghand/aky-job-engine-v4/actions/runs/52975156159/job/164020471244) |

---

## 6. GitHub Commit ve PR Bağlantıları

- **Pull Request:** https://github.com/givinghand/aky-job-engine-v4/pull/1
- **Branch:** `feature/v4-cloud-operator` (hedef: `main`)
- **Commitler:**
  1. [`24d2904`](https://github.com/givinghand/aky-job-engine-v4/commit/24d2904) — `feat(operators): integrate modular V4 cloud-first and local operators`
  2. [`9e03b25`](https://github.com/givinghand/aky-job-engine-v4/commit/9e03b25) — `fix(operators): guard fcntl/msvcrt by sys.platform for Windows mypy and use bash in Windows CI`
  3. Sonraki rapor commit'i (bu dosyanın eklenmesi) — PR #1 üzerinde yer alacaktır.

---

## 7. Kalan Blokajlar

1. **Hosted Supabase Bridge Edge Function kurulumu:** `IMPLEMENTATION_STATUS.md` uyarınca `supabase/functions/bridge/index.ts` henüz canlı Supabase projesine dağıtılmamıştır (yerel Deno + PG17 üzerinde uçtan uca doğrulanmıştır; canlı Supabase dağıtımı ve kapsamlı DRY_RUN token üretimi sahip işlemi gerektirir).
2. **Gerçek zamanlanmış bulut otomasyonu (Step 03):** Antigravity Web `/automation` zamanlaması ve iki bağımsız zamanlanmış koşu testi Step 02 kapsamı dışındadır ve Step 03'te kullanıcı tarafından yapılandırılarak test edilecektir.
3. **Kısıtlı iş portalları:** LinkedIn, Indeed, Kariyer.net ve Glassdoor için otomatik giriş/tarama/başvuru politikası kapalıdır (`MANUAL_HANDOFF`); CAPTCHA ve MFA her koşulda sert durma noktasıdır.
4. **Uzak tarayıcı disk dosya yükleme kısıtı:** Cloud Capability Test 01'de doğrulandığı üzere uzak bulut tarayıcısında disk staging dizini sağlanmadığından PDF yüklemeleri `operators/core/pdf_upload.py` üzerinden bellek içi `Buffer` ile yürütülmelidir.

---

## 8. PASS / FAIL / NOT_VERIFIED Matrisi

| # | Gereksinim / Test Alanı | Durum | Kanıt / Not |
|---|---|---|---|
| 1 | V4 mimari, Bridge API ve CV motoru analizi | **PASS** | `docs/bridge.openapi.yaml`, `docs/V4_CLOUD_FIRST_IMPLEMENTATION.md`, `supabase/functions/bridge/index.ts` incelendi; mevcut motorlara müdahale edilmedi. |
| 2 | Modüler `operators/` entegrasyonu (`core` / `local` / `cloud`) | **PASS** | Tek API sözleşmesi, tek DB, tek kuyruk; eski private repo değiştirilmedi. |
| 3 | Linux CI (`ubuntu-24.04`, 294 test) | **PASS** | GitHub Actions `CI / test` (`1m 25s`) + yerel Docker PG17/Deno (`294 passed`). |
| 4 | Windows CI (`windows-latest`, native `msvcrt` & temp temizlik) | **PASS** | GitHub Actions `CI / windows-operator` (`39s`, PowerShell olmadan `bash` ile). |
| 5 | Bridge sözleşme testleri (10 uç nokta + Deno Edge Function) | **PASS** | `tests/operators/test_bridge_client.py` (doctor, queue, status, intake, claim, heartbeat, jd, pack, result, release + 403 `SCOPE_MISSING` + 429/503 idempotent retry). |
| 6 | Sentetik portal uçtan uca testleri | **PASS** | `tests/operators/test_synthetic_portal_e2e.py` + `aky-operator synthetic-selftest`. |
| 7 | Çoğul başvuru önleme (Duplicate prevention) | **PASS** | `DuplicateApplicationGuard`, Bridge `409 LEASE_HELD` / `IDEMPOTENCY_KEY_REUSED`, sentetik portal `409 DUPLICATE_APPLICATION`. |
| 8 | DRY_RUN / LIVE yalıtımı | **PASS** | `tests/operators/test_workflow_safety.py`: DRY_RUN yalnız `SIM-`/`SIMULATED`, LIVE `SIM-` reddi, `MODE_MISMATCH`, varsayılan `DRY_RUN`. |
| 9 | Token süresi dolması / iptali (Token expiry) | **PASS** | Bridge `401 TOKEN_INVALID_OR_EXPIRED` (gerçek Deno + PG17 revoke testi) ve OAuth2/Session token expiry -> `AUTH_REQUIRED`. |
| 10 | Kimlik doğrulama hatası & güvenlik kapısı izolasyonu | **PASS** | `tests/operators/test_auth.py` & `test_workflow_safety.py`: `AUTH_REQUIRED`, CAPTCHA, MFA, 403, Passkey/WebAuthn durdurması; tek sahip bildirimi ve diğer platformun kesintisiz devamı. |
| 11 | Bellek içi Buffer PDF yükleme (V18 boyut eşdeğeri) | **PASS** | `81,521` baytlık 3 sayfalık sentetik PDF bellek içi Buffer ile yüklendi ve SHA-256 doğrulandı. |
| 12 | V18 hash doğrulaması (V18 motoruna dokunmadan) | **PASS** | `test_v18_engine_read_only_hash_verification_matches_pack` mevcut `documents.cv_pdf` çıktısını salt-okunur doğruladı. |
| 13 | Secret ve kişisel veri taraması | **PASS** | `scripts/secret_scan.py` (`clean`), `bandit` (`0` bulgu), `pip-audit` (`0` zafiyet), `tests/operators/test_security_hygiene.py`. |
| 14 | Canlı hosted Supabase Bridge uç noktası ile uçtan uca `doctor`/`intake` | **NOT_VERIFIED** | Hosted `bridge` Edge Function dağıtımı ve kapsamlı DRY_RUN token üretimi sahip işlemi beklediği için canlı uç noktaya istek atılmadı (yerel gerçek Deno Edge Function + PG17 ile doğrulandı). |
| 15 | Canlı zamanlanmış bulut otomasyonu (`/automation`) | **NOT_VERIFIED** | Step 02 kapsamı gereği bilinçli olarak etkinleştirilmedi (Step 03'te test edilecek). |

---

## 9. Kullanıcı Tarafından Yapılması Gereken İşlemler

1. **PR #1 İncelemesi ve Birleştirme:** [PR #1](https://github.com/givinghand/aky-job-engine-v4/pull/1) değişikliklerini inceleyip onayladıktan sonra `main` dalına birleştirin (tüm Linux CI, Windows CI ve Security kontrolleri yeşildir).
2. **Step 03 Öncesi Hosted Bridge Dağıtımı (İsteğe Bağlı / Hazır Olduğunuzda):** `docs/BRIDGE.md` adımlarına göre `supabase/functions/bridge/index.ts` fonksiyonunu Supabase Edge Functions'a `bridge` adıyla (**Verify JWT kapalı**) dağıtın ve `bridge-check` sonucunun `READY` olduğunu doğrulayın.
3. **Kapsamlı DRY_RUN Token Üretimi:** Supabase SQL Editor üzerinden sınırlı süreli bir DRY_RUN token'ı üretin (`select aky.issue_token('cloud-op', '{read,intake}', 24);`) ve token'ı **yalnızca** Antigravity Remote Agents ortam değişkenleri / Network Secrets alanına (`AKY_BRIDGE_URL`, `AKY_BRIDGE_TOKEN`) ekleyin; sohbet, Git veya loglara yapıştırmayın.
4. **Step 03 Zamanlama Onayı:** Step 03'e geçildiğinde Antigravity Web üzerinde `/automation` zamanlamasını ve izinlerini kendi Google hesabınızla yapılandırıp iki bağımsız DRY_RUN test koşusunu başlatın.
