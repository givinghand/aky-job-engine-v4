# Uygulama durumu

Durumlar: `DONE`, `TESTED_DRY_RUN`, `LIVE_VERIFIED`, `BLOCKED_BY_USER`, `BLOCKED_BY_PROVIDER`, `NOT_STARTED`.
`LIVE_VERIFIED` yalnız gerçek dış sistemle çalıştığı görülen parça için kullanılır. "Önceki depo" yazan kanıt, bu kodun taşındığı özel arşivdedir.

| Modül | Durum | Kanıt ve eksik |
|---|---|---|
| Veritabanı şeması, RLS, roller | TESTED_DRY_RUN | PostgreSQL 17, `tests/security/test_gates.py` |
| Supabase veritabanı ve özel dosya alanı | LIVE_VERIFIED | 31 Aralık 2026, [doctor](https://github.com/givinghand/aky-job-engine-v4/actions/runs/52966313914) |
| Özel profil, ana CV kilidi | LIVE_VERIFIED | Özel alandan okundu, ana metin ve PDF kilitle aynı, 5 CV üretildi: [koşu](https://github.com/givinghand/aky-job-engine-v4/actions/runs/52966240385) |
| Tek aktif motor, geçiş | LIVE_VERIFIED | Aday depo planlı işi [yapmadı](https://github.com/givinghand/aky-job-engine-v4/actions/runs/52966531512), [geçiş](https://github.com/givinghand/aky-job-engine-v4/actions/runs/52967078073) sonrası önceki depo iş yapmadan bitti |
| Greenhouse, Lever, Ashby, SmartRecruiters, Jobicy | LIVE_VERIFIED | 23 kaynak, 1026 ilan okundu: [koşu](https://github.com/givinghand/aky-job-engine-v4/actions/runs/52966681192) |
| Recruitee, Personio, Workable, Teamtailor okuyucuları | TESTED_DRY_RUN | `tests/unit/test_site_readers.py` |
| Şirket sitesi okuyucusu, kayıttan kaynak ekleme | LIVE_VERIFIED, yalnız DRY_RUN | 1 Ocak 2027: kayıtlı firmaların tamamı işlendi, 16 firmadan ilan okundu, 9 firmada sayfa ayrıştırılamadı: [rapor koşusu](https://github.com/givinghand/aky-job-engine-v4/actions/runs/53091032249) |
| Adzuna, Hunter | BLOCKED_BY_USER | Anahtar yok |
| kariyer.net ve LinkedIn uyarı e-postaları | BLOCKED_BY_USER | Ayrıştırıcı yapay örnekle test edildi. 1 Ocak 2027: son 30 günde gelen 3 kariyer.net e-postasında ilan bağlantısı yok (bilgilendirme), LinkedIn uyarısı yok |
| Filtre, puanlama, arama alanı | TESTED_DRY_RUN | `rules-10`: zorunlu/tercih ayrımı, anlamlı ve ülke bağlamlı çalışma izni değerlendirmesi, `tests/unit/test_classify.py` |
| Merkezi çalışma ayarları, panelden LIVE onayı, pilot sınırı | TESTED_DRY_RUN | 0023, `config/operations.yaml`, `tests/integration/test_operating_settings.py`, `tests/dashboard/test_owner.py`; kurulu sistemde `operations` ve `live-readiness` [koşusu](https://github.com/givinghand/aky-job-engine-v4/actions/runs/53145348788), LIVE onayı verilmedi |
| İlana özel CV ve ön yazı | TESTED_DRY_RUN | Rol türüne göre özet, sıra ve mektup; ilan numaralı dosya adı; indirmeden önce parmak izi denetimi. [docs/CV_RULES.md](docs/CV_RULES.md), `rules-13`, 0030 |
| Chrome eklentisi 0.3.0, ön yazı sürümleri | TESTED_DRY_RUN | `tests/dashboard/test_extension_panel.py` (gerçek veritabanı işlevleri ve dosyalar, Chrome API taklidi), ZIP Chromium'da hatasız yüklendi. Sahibin cihazında ve gerçek ilan sayfasında denenmedi |
| Otomatik portal başvurusu | BLOCKED_BY_PROVIDER | Adaya açık gönderim API'si olan portal yok, [matris](docs/PROVIDER_MATRIX.md) |
| E-postayla başvuru, firma e-postası | TESTED_DRY_RUN | Gmail Sent doğrulama ve mutabakatı eklendi (`tests/integration/test_live_pilot_activation.py`), rutin sahip e-posta bildirimleri varsayılan kapalı, `CV_CLEANUP_DELETE=false`; gerçek gönderim yapılmadı |
| Gmail bağlantısı ve okuma | LIVE_VERIFIED | [Gelen kutusu](https://github.com/givinghand/aky-job-engine-v4/actions/runs/52966798463). Firmaya gönderim yapılmadı |
| Todoist | TESTED_DRY_RUN | Proje okunuyor, rutin `APPLY_BY_HAND` (öncelik 4) panele ayrıldı, Todoist kritik müdahaleler için; gerçek görev açılmadı |
| Ortak köprü (SQL ve Edge Function) | LIVE_VERIFIED, yalnız DRY_RUN | 31 Aralık 2026: `quick-responder` adıyla kurulu, [28 canlı denetim](https://github.com/givinghand/aky-job-engine-v4/actions/runs/52976886357) geçti. `intake`, `jd` ve `result` için başarılı yazma yalnız `tests/contract` içinde denendi |
| Kalıcı makine kimliği, kendini yenileyen token | LIVE_VERIFIED, yalnız DRY_RUN | 31 Aralık 2026: kurulu köprüde geçici bir kimlikle [21 denetim](https://github.com/givinghand/aky-job-engine-v4/actions/runs/52985243027) geçti |
| On motor, ayrı anahtar ve kayıt | LIVE_VERIFIED, yalnız DRY_RUN | 31 Aralık 2026: dokuz motor çalıştı ve [kaydını yazdı](https://github.com/givinghand/aky-job-engine-v4/actions/runs/53011258614). Kapatılan motor [iş yapmadı](https://github.com/givinghand/aky-job-engine-v4/actions/runs/53010702624). `browser` motoru Antigravity'den henüz çalışmadı |
| Toplu iş, kaldığı yerden devam | LIVE_VERIFIED, yalnız DRY_RUN | Kurulu köprüde makine değiştirerek [16 denetim](https://github.com/givinghand/aky-job-engine-v4/actions/runs/53009917417). Gönder işareti ve sonuç yalnız `tests/contract` içinde yapay portalla denendi |
| Tarayıcı sürücüsü | TESTED_DRY_RUN | Gerçek Chrome, yapay portal, 10 başvuru: `python -m operators.cli rehearsal`. İzinli gerçek portal yok |
| Başvuru kanalları, soru devri | TESTED_DRY_RUN | `tests/integration/test_motors.py`, `tests/contract/test_batches.py` |
| Şirket kariyer sayfası takibi | LIVE_VERIFIED | İlk 6 sayfadan 4'ü okundu, 2'si hata verdi: [koşu](https://github.com/givinghand/aky-job-engine-v4/actions/runs/53010332906) |
| CV yaşam döngüsü: kayıt, politika, ölçüm | LIVE_VERIFIED, yalnız DRY_RUN | 31 Aralık 2026: [motor koşusu](https://github.com/givinghand/aky-job-engine-v4/actions/runs/53017566146), silinen dosya 0 |
| Özel alanda silme | LIVE_VERIFIED, uydurma tek dosyayla | [Yazma, silme, tekrar silme](https://github.com/givinghand/aky-job-engine-v4/actions/runs/53016425078). Gerçek paket silinmedi |
| CV'nin yeniden üretimi | LIVE_VERIFIED | Canlıdaki 6 paketin metni aynı, 2'sinin PDF'si bayt bayt aynı: [koşu](https://github.com/givinghand/aky-job-engine-v4/actions/runs/53016508069) |
| Başvuru sonrası arşiv e-postası | TESTED_DRY_RUN | Gerçek başvuru olmadığı için Gmail ile denenmedi |
| Bulut operatörü (`operators/`) | LIVE_VERIFIED, yalnız DRY_RUN | 1 Ocak 2027: Antigravity Remote ortamından `antigravity-cloud-v4` kimliğiyle canlı köprüye bağlandı (`doctor`, `status`, `platforms`, `flow`, `queue` PASS, otomatik token yenileme aktif) ve Playwright/Chromium `rehearsal --driver auto` PASS (`real_applications: 0`). Zamanlanmış gözetimsiz Remote otomasyonu NOT_VERIFIED |
| Supabase Cron zamanlayıcısı | LIVE_VERIFIED | 31 Aralık 2026: iki ayrı planlı sıra (08:17 ve 13:17 UTC) kendiliğinden başladı ve bitti. Bu depoda: [ilan toplama](https://github.com/givinghand/aky-job-engine-v4/actions/runs/52971930048), [gelen kutusu](https://github.com/givinghand/aky-job-engine-v4/actions/runs/52972657203), [firma iletişimi, gönderim yok](https://github.com/givinghand/aky-job-engine-v4/actions/runs/52973356864) |
| Şifreli yedek ve geri yükleme | LIVE_VERIFIED | Yedek alındı, boş veritabanına geri yüklendi, sağlama toplamı tuttu: [koşu](https://github.com/givinghand/aky-job-engine-v4/actions/runs/52966877319) |
| Çok kanallı başvuru defteri, gönderim öncesi denetimler | TESTED_DRY_RUN | `tests/contract/test_channels.py`, [docs/CHANNELS.md](docs/CHANNELS.md). operatör `apply-channel` ile çağırır, Antigravity ortamında henüz çalışmadı |
| Platform sağlığı, oturum müdahalesi, CV dosyası kurtarma | TESTED_DRY_RUN | Aynı testler. Gerçek platformdan durum bildirimi ve gerçek Todoist görevi denenmedi |
| Gerçek başvuru ve gerçek e-posta pilotu | BLOCKED_BY_USER | Sahibin açık onayı gerekir |
| Kontrol paneli: yayın, kilitler, davet | LIVE_VERIFIED | 31 Aralık 2026: [yayın](https://github.com/givinghand/aky-job-engine-v4/actions/runs/53028358258), canlı projede [güvenlik denetimi](https://github.com/givinghand/aky-job-engine-v4/actions/runs/53027786009), [davet](https://github.com/givinghand/aky-job-engine-v4/actions/runs/53028493690). [docs/DASHBOARD.md](docs/DASHBOARD.md) |
| Yeni panel: ilan tablosu, filtreler, ilan sayfası (0033) | TESTED_DRY_RUN | `tests/dashboard/test_portal.py`: uydurma ilanlar, Chromium, 360, 390, 430, 768 ve 1366 px. Gerçek telefon ve Safari denenmedi |
| Panel: ilandaki maaş, şirket sitesi, sorumluluk ve nitelik listeleri, "Teklif alındı" (0035) | TESTED_DRY_RUN | `tests/dashboard/test_portal.py`: uydurma ilanlar, Chromium. Canlı ilan metinleriyle denenmedi |
| Kontrol paneli: ekranlar | TESTED_DRY_RUN | `tests/dashboard`, gerçek tarayıcı ve uydurma proje. Sahibin canlı girişi henüz görülmedi |
| İki keşif kanalı: toplu ilan alma, belge isteme, akış durumu, paket teslimi | LIVE_VERIFIED, yalnız DRY_RUN | 1 Ocak 2027: kurulu köprüde uydurma ilanla [8 denetim](https://github.com/givinghand/aky-job-engine-v4/actions/runs/53100188802) geçti (alma, puanlama, V18 belgeleri, teslim). Antigravity ortamından henüz denenmedi |
| 91 şirket kaynak dosyasının içe aktarılması | LIVE_VERIFIED, yalnız DRY_RUN | 1 Ocak 2027: [içe aktarma](https://github.com/givinghand/aky-job-engine-v4/actions/runs/53098556337), [tarama sonrası rapor](https://github.com/givinghand/aky-job-engine-v4/actions/runs/53102309707): 26 şirketten ilan var. Okunamayan ve erişime kapalı kaynaklar sürüyor |
| Operatör entegrasyonu: platform durumu, kanal bilgisi, ayrıntılı devir kodları, panelden müdahale | TESTED_DRY_RUN | `tests/contract/test_end_to_end.py` (yerelde çalışan köprü ve yapay portal), `tests/dashboard/test_owner.py`. Yeni platform bekletme, kanal ve devir kodu yolları kurulu sistemde denenmedi. Gerçek platformda oturum kalıcılığı ve otomatik yeniden giriş doğrulanmadı |
| 0020 migration'ı, mevcut toplu iş yolları ve panel yazma fonksiyonunun kilitleri | LIVE_VERIFIED, yalnız DRY_RUN | 1 Ocak 2027: [panel denetimi](https://github.com/givinghand/aky-job-engine-v4/actions/runs/53106322789) 0020'yi uyguladı ve 26 denetim geçti; [toplu iş](https://github.com/givinghand/aky-job-engine-v4/actions/runs/53106530121) 16, [zincir](https://github.com/givinghand/aky-job-engine-v4/actions/runs/53106567733) 8 denetim geçti. Panelden gerçek bir müdahale işlemi yapılmadı |
| Canlıya geçiş güvenceleri (0021): iki dünyalı platform sağlığı, ayrı silme onayı, kayıttan kanal, hata türü, cevap bankası, LIVE kontrolü | LIVE_VERIFIED (DRY_RUN); gerçek gönderim ve silme denenmedi | `tests/contract/test_safeguards.py`; kurulu sistem 26/26 (run 53111603773), panel denetimi (run 53112411159) |
| Windows Desktop operatör (`--runtime local`, `LocalExecutor` + `BatchOperator`, `msvcrt` kilidi, `antigravity-desktop-v4`, Windows Credential Manager/DPAPI, Chrome+Edge kalıcı/izole profil, MFA sonrası devam) | TESTED_DRY_RUN | `tests/operators/test_desktop_operator.py` (gerçek Windows `msvcrt` çoklu süreç + ani kapanma, gerçek DPAPI + Credential Manager, gerçek Chrome/Edge kalıcı profil ve manuel MFA devamı). Canlı Supabase'de `antigravity-desktop-v4` kaydı sahip adımı bekliyor |
| Kaynak kalitesi ve 7 sınıflı teşhis (Lödige, SSI Schäfer, Fichtner) | LIVE_VERIFIED, yalnız DRY_RUN | 1 Ocak 2027: kurulu sistemde 31 şirketten ilan (önce 26); Fichtner ilan veriyor, SSI kısmen, Lödige 43 bağlantı listeliyor ama uyan başlık yok. `AKY_V4_FINAL_PRODUCTION_READINESS_REPORT.md` |
| Migration 0022: operatör görünürlüğü, kapsamlı cevap bankası, `review_job`, kiraya bağlı cevap yolu | LIVE_VERIFIED, yalnız DRY_RUN | 1 Ocak 2027: [uygulama ve 26 denetim](https://github.com/givinghand/aky-job-engine-v4/actions/runs/53117927415). Cevap yolu yalnız testte denendi (`tests/contract/test_answer_access.py`) |

## Assisted applications (migration 0025)

Tested locally with invented data only. Not LIVE_VERIFIED: extension against a real portal, real follow-up mail, real reply matching.

## JSON import on the panel (migration 0026)

Tested with invented postings only (`tests/dashboard/test_import.py`: RPC, intake, CV, file and paste in a browser). Not yet
verified with a real discovery file on the hosted project.


## Daily intake and list of the day (migration 0028)

Hosted, 2 January 2027: migration applied, the account's own sent mail and its attachments are readable (`gmail-check`),
the inbox run reads the intake and reports the list (141 open, 48 with documents, 44 with a draft).
Tested with contract-shaped invented data only: no real Gemini delivery seen yet, so the import is not LIVE_VERIFIED.
Not verified: the daily notice mail on the hosted project, the extension against a real posting page.

## Application centre (2027-01-02)

- Documents are prepared for every shortlisted posting; the three-per-company share now bounds only what the engine would submit itself (`security/policy.py`).
- Detailed cover letter with an internal quality score (`pipelines/letters.py`), category and seniority (`pipelines/enrich.py`), owner editing, panel page `#/basvuru` with filters and horizontal tables. Migration 0029.
- Turkish letters need the owner's Turkish sentences (`letter-upload`, sealed like `answers-upload`); without them a Turkish posting gets an English letter and the score says so.
- Tested with the example profile and a local stand-in of the hosted project. Not yet verified on the hosted engine.

## Posting data, facts and clean-up (migration 0031, rules-15)

- LIVE_VERIFIED 2027-01-02: `data-clean` on the hosted database after a sealed backup ([run](https://github.com/givinghand/aky-job-engine-v4/actions/runs/53297218333)) and a second audit after re-scoring ([run](https://github.com/givinghand/aky-job-engine-v4/actions/runs/53299724705)): no test or simulated record left, 2,463 real postings.
- Not verified: category, country and rank of single postings were not read one by one, links were not opened, 52 possible duplicates are left unmerged. The panel's `jobs_audit.json` download is not built here.
- LIVE_VERIFIED 2027-01-02: `link-check` opened the links of 218 open postings ([run](https://github.com/givinghand/aky-job-engine-v4/actions/runs/53302625632)): 202 answered, 3 gone (410), 13 unknown. Possible duplicates: 52 postings in 21 groups, in `reports/possible_duplicates.json` of the private bucket.
