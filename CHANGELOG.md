# Değişiklikler

## facts-4, rules-16

- A sample of open postings read against their full text showed wrong or missing fields: procurement buyer, project engineer, BMS/SCADA, co-ordinator, student placement, part-time offered only as an option, country named in the title, work model stated as "Work pattern" or "Telework type", "AI infrastructure" read as infrastructure.
- Student placements in other languages and paralegal posts no longer reach the shortlist.

## Panel: salary, company site, posting's own lists, offers (migration 0035)

- The salary is the sentence of the posting that states a pay figure, shown as written and filterable; otherwise it says it is not stated.
- The posting page links the company's recorded site or careers page (none is guessed), lists what stands under the posting's own responsibility and requirement headings, and says when the link check found the posting removed.
- "Teklif alındı": the owner notes an offer on an application that went out and can take it back.
- 0035 adds the empty table `aky.job_offers` and the functions `public.aky_portal()` (read only) and `public.aky_offer()`; no existing row changes.

## Extension tied to one posting, letter versions (0.3.0, migration 0032)

- The side panel shows one posting at a time and clears it on every page read; a late answer is dropped; form filling, upload and result recording stop on another posting's page and need a confirmation on an unrecognised one.
- Documents are asked again at the click and used only with the posting's path and recorded SHA-256. No sample data or dashboard fallback remains. Chrome asks once per site for the right to read it.
- An edited (or restored) letter is a new pack version with its own files; the old letter PDF is not offered meanwhile, and a sent letter cannot be edited. Rewrites no longer replace the files of the owner's wording.
- The extension is told which posting a page is only when the address names exactly one.

## Panel redesign (migration 0033)

- The front page is one table of every posting (cards below 1200 px) with views, category tabs and filters that work on the whole list; each posting has its own page with documents, letter editor, score, full text and history.
- Copy and download ask the database for the posting's current pack at the click; a file that does not carry the recorded fingerprint is not saved.
- No simulation wording or figures on the panel. `jobs_audit.json` can be downloaded from the front page.
- 0033 adds `public.aky_posting()` (read only) and a "being made again" mark to the list of the day.

## Posting data (migration 0031)

- Work area, industry, level, country, city, work model, employment type and publication-date precision for every posting (`pipelines/facts.py`), read by the panel through `public.aky_job_facts()`.
- Manual operation `data-audit` (read only, counts) and `data-clean` (sealed backup first; test and simulated records out, certain duplicates marked). Rows are written to the private bucket as `reports/jobs_audit.json`.
- Scoring rules-14: duties named in the text replace the words "office/hybrid/remote"; a posting without full text scores at most 70; site and quantity titles with clear commercial or controls duties are judged by the duties.

## Daily intake (migration 0028)

- Gemini batches (`aky.discovery.v1`) are read from the owner's own sent mail or uploaded on the panel, and prepared in the same run.
- The Başvurular page is the list of the day with CSV export; one daily notice to the owner; the extension matches a posting by its link only.

## Requested runs start again (migration 0027)

- A run asked for after new CVs, an extension request, an import, an application result or an approval failed with `NOT_A_SLOT`. It now starts without a slot.

## Assisted applications

- JSON import of postings on the panel (file or paste), through the usual intake and preparation chain; nothing is sent (migration 0026).
- The owner applies with the Chrome extension (`extension/`, API `docs/ASSISTANT_API.md`). Unattended submission is off (`assisted: true` in `config/operations.yaml`).
- Drafts are prepared before the application; one mail follows only a confirmed application and the owner's approval on the panel (migration 0025).

## 0.13.0 (2027-01-01): Windows Desktop operatör ve üretime hazırlık

- `operators/cli.py --runtime local` artık doğrudan `LocalExecutor` ve güncel `BatchOperator` üzerinden çalışır; yerel işlemler Windows `msvcrt` (Linux'ta `fcntl`) süreç kilidiyle tekilleştirilir.
- Ayrı Desktop servis kimliği (`antigravity-desktop-v4`, `operators/local/desktop_config.yaml`), ayrı oturum dosyası ve Windows Credential Manager + DPAPI tabanlı güvenli gizli saklama (`operators/local/secret_store.py`, `credentials` alt komutu).
- Yerel tarayıcı sürücüsünde Chrome ve Microsoft Edge desteği, repo/OneDrive/kişisel profil dışında izole kalıcı profil modu (`--profile`) ve manuel giriş/MFA sonrası yeniden doğrulamalı devam mekanizması.
- Tüm 11 platform sağlık durumu (`RATE_LIMITED`, `MAINTENANCE`, `ACCOUNT_RESTRICTED`, `SESSION_EXPIRED` dahil) için Seviye 1/2/3 ayrımı.
- Şirket kariyer sitesi okuyucusu (`site.py`, `sources.py`, `discover.py`): çok dilli site haritası önceliklendirme, şablon site haritasında başlangıç sayfası link keşfi (Fichtner ve Lödige düzeltmesi) ve 7 sınıflı kaynak teşhisi.
- Resmî başvuru e-postaları için gerçek gönderim yapmadan V18 SHA-256 doğrulamalı `DRY_RUN` önizlemesi (`EmailPortal.preview`).
- Dashboard ve migration `0022_desktop_and_dashboard_readiness` (+ geri alma): Remote/Desktop operatör durumları, ülke/rol kapsamlı cevap bankası (`answer_bank_scopes`), panelden `REVIEW_REQUIRED` ilan inceleme kararı (`review_job`), ve `CV_CLEANUP_DELETE` kapalı banner düzeltmesi.
- Merkezi cevap bankası artık puanlamada ve başvuru sıralamasında okunur (`rules-9`); yeni çalışma izni cevabı yurt dışı ilanlarını yeniden puanlar.
- Operatör, yalnız kirasını tuttuğu iş için en çok 5 cevabın değerini isteyebilir (`POST /v3/jobs/{id}/answers`); toplu işler DRY_RUN'da yer tutucu yazmaya devam eder.
- Devralma düzeltmeleri: Linux mypy hatası, `0022` geri alma dosyası, sorgu parametreli ilan adreslerinin kaybolması, tamamı okunan ve uygun başlığı olmayan listelerin "okunamadı" sayılması, `LOCK_BUSY` çıktısı.

## 0.12.0 (2027-01-01): canlıya geçiş güvenceleri

- Platform sağlığı DRY_RUN ve LIVE için ayrı tutulur. Panelden kapatılan (`DISABLED`) platform ikisinde de kapalıdır.
- CV dosyası silmek ayrı bir onaya bağlı: `CV_CLEANUP_DELETE=true` (varsayılan kapalı) ve DRY_RUN kapalı. DRY_RUN'ı kapatmak tek başına hiçbir dosyayı silmez.
- `apply-channel` adresi ilan kayıtlarından alır (`GET /v3/jobs/{id}/channels`); elle adres verilmez.
- Üç kez tamamlanamayan iş hatasının türüne göre ertelenir veya sahibine devredilir.
- Sahibin panelde verdiği standart cevaplar merkezi cevap bankasında saklanır.
- LIVE öncesi motor başına hazırlık kontrolü; hazır olmayan motor gerçek gönderim yapmaz. `live-readiness` ve `safeguards-check` işlemleri.
- GitHub koşuları `queue: max` ile sıraya girer; bekleyen koşu yenisi gelince iptal olmaz. Migration 0021.

## 0.9.0 (2027-01-01)

- Kayıtlı hedef firmaların kariyer sayfasından okunabilir bir ilan listesi bulunursa kaynak kendiliğinden eklenir; yalnız veritabanında durur.
- Yeni okuyucular: Recruitee, Personio, Workable, Teamtailor ve şirketin kendi sitesi (site haritası ve `JobPosting` verisi). robots.txt ve site retleri geçerlidir.
- İki hafta görülmeyen ilan ve altı haftadan eski uyarı ilanı kapanır. Her ilana başvuru kanalı yazılır.
- Panelde firma başına kaynak durumu, okuma sonucu, başvurulabilir ilan ve kanal. Migration 0017.
- Indeed ve Glassdoor uyarı bağlantıları. `survey` işlemi: kayıttaki firmaları saklamadan ölçer.

## 0.8.0 (2026-12-31)

- Salt okunur kontrol paneli: GitHub Pages, Supabase Auth, telefon ve bilgisayar ([docs/DASHBOARD.md](docs/DASHBOARD.md)). Migration 0016.
- Davet edilmeyen adrese hesap açılmaz. `dashboard-invite`, `dashboard-revoke`, `dashboard-check` işlemleri.
- Kaynak ve kariyer sayfası durum değişiklikleri artık geçmişiyle tutulur.

## 0.7.0 (2026-12-31)

- CV paketlerinin yaşam döngüsü: kayıt, arşiv kopyası, saklama süreleri, otomatik silme, yeniden üretim, ölçüm ([docs/CV_LIFECYCLE.md](docs/CV_LIFECYCLE.md)). Migration 0014.
- `CV_CLEANUP_DELETE` kalktı. DRY_RUN açıkken hiçbir dosya silinmez. Eski paketler sahibi bırakana kadar tutulur.
- Sahibinin elediği ilanın açık başvurusu da kapanır.

## 0.6.0 (2026-12-31)

- On motor, her biri kendi anahtarı, sınırı ve çalışma kaydıyla ([docs/MOTORS.md](docs/MOTORS.md)). Migration 0013.
- Toplu operasyon: tek komutla başlar, yarıda kalırsa aynı komutla kaldığı yerden sürer. Antigravity için `aky-batch` becerisi.
- Başvuru kanalları `API`, `BROWSER`, `MANUAL`. Onaylı cevabı olmayan form sorusu sahibine gider.
- Gerçek ve simülasyon sayaçları ayrı. CV temizleme, varsayılan olarak yalnız sayar.

## 0.5.0 (2026-12-31)

- İlk public sürüm, temiz Git geçmişiyle.
- Adayın profili koddan ayrıldı: özel dosya alanından okunur, SHA-256 ve ana CV kilidiyle denetlenir ([docs/PROFILE.md](docs/PROFILE.md)).
- Aynı veritabanında tek aktif motor, ortak iş kilidi ve tek adımlı geçiş ([docs/ENGINES.md](docs/ENGINES.md)). Migration 0010.
- Uydurma örnek profil, MIT lisansı.
