# Kontrol paneli

Telefon ve bilgisayar için tek sayfa: <https://givinghand.github.io/aky-job-engine-v4/>. Motor açmaz, kip değiştirmez, başvuru göndermez, dosya silmez. Yazdığı tek şey aşağıdaki *İşlem merkezi* adımlarıdır.

| Bölüm | İçerik |
|---|---|
| Özet | DRY_RUN veya LIVE, son başarılı çalışma, ilan sayıları, gerçek ve simülasyon başvuruları ayrı sütunlarda, 14 günlük grafik |
| İlanlar | Arama, filtreler, puan gerekçeleri, başvuru, CV paketi, işlem geçmişi |
| Müdahale | Senden beklenen işler, Todoist bağlantıları, belirsiz sonuçlar, eksik onaylı cevaplar, firma e-postaları ve yanıtlar |
| Şirketler | Katalog, kariyer sayfasına erişim, bulunan ilan, hata geçmişi, ilan kaynakları |
| Motorlar | On motorun istenen ve gerçek durumu, son koşu, sınır, sıradaki çalışma, Antigravity komutu |
| CV'ler | Paketler, saklama süreleri, depolama, temizleme koşuları, 2 dakikalık belge bağlantısı |

## Günlük liste ve Gemini aktarımı

Başvurular sayfası günün hazır ilan tablosudur (`public.aky_daily`, 0028): puan, şirket, pozisyon, ilan tarihi, maaş beklentisi, gerekçe, bağlantılar, tıklama anında imzalanan CV ve ön yazı, taslak durumu, başvuru durumu, CSV indirme.

Gemini aktarımı: sahibin **kendi hesabından gönderdiği**, konusunda `[AKY-DISCOVERY-V1]` geçen e-posta (`AKY_DISCOVERY_YYYY-MM-DD.json` eki veya JSON gövdesi, şema `aky.discovery.v1`). Yalnız Gönderilmiş klasörü okunur. Yalnız LinkedIn ve Kariyer.net bağlantılı kayıtlar alınır. Aynı JSON panelden de yüklenebilir veya yapıştırılabilir. Inbox koşuları 06:41, 07:41, 09:41, 10:41, 11:41, 14:41 ve 19:41 (İstanbul) saatlerindedir; yeni kayıt gelince hazırlık aynı koşuda yapılır. 11:00'den sonra, hazır ilan varsa sahibin kendi adresine günde bir bağlantı e-postası gider; sayfadan kapatılabilir.

## İşlem merkezi (Müdahale sayfası)

| Adım | Ne yapar |
|---|---|
| Form sorusunu cevapla | Cevap veritabanında o başvuru için saklanır, iş yeniden kuyruğa girer |
| Müdahaleyi tamamladım | Platformu `HEALTHY` yapar, giriş duvarında durmuş işleri kuyruğa alır |
| Gitti, makbuzu kaydet / Gitmedi | Sonucu belirsiz başvuruyu kapatır. Simülasyonda makbuz `SIM-` ile başlar |
| Yeniden değerlendir | Sana devredilmiş işi operatör kuyruğuna geri alır |

Tümü `public.aky_owner` fonksiyonundan geçer: davetli ve oturumu açık sahip (`dashboard_allowed()`), onay penceresi (`confirm`), tekrar çalışmayan istek kimliği, `owner_actions` geçmişi ve `audit_log`. Tablolara doğrudan yazma yetkisi verilmez.

## Ayarlar sayfası

Çalışma ayarlarının varsayılanları `config/operations.yaml` içindedir, panelde değiştirilen değerler `aky.operating_settings` tablosunda durur (0023). Öncelik: güvenlik (acil durdurma, zorlanmış simülasyon, LIVE onayı), sonra panel, sonra varsayılan. GitHub değişkeni gerekmez.

| Ayar | Not |
|---|---|
| LIVE onayı / DRY_RUN | LIVE yalnız bu onayla açılır (90 günlük başvuru kapsamı). DRY_RUN'a dönmek onayı iptal eder |
| Motorlar | Açık / kapalı. E-posta ile başvuru `api_submission`, portal formları `browser` |
| Günlük üst sınır | Pilot aşaması (1, 3, 10) bunun altında kalır |
| Arama bölgeleri | Sonraki koşuda açık ilanlar yeniden puanlanır |
| Gmail bildirimleri, CV silme | İkisi de varsayılan kapalı |
| Her şeyi durdur | Bütün motorlar durur, onay iptal edilir |

Köprünün kendi kipi (`bridge_mode`) bu onaydan etkilenmez; Antigravity operatörü simülasyon dünyasında bağlı kalır. Değişiklikler bir sonraki koşuda geçerli olur.

## İlk giriş

*Manual operation* içinden `dashboard-invite` çalışır. `CANDIDATE_EMAIL` adresine tek kullanımlık bir bağlantı gelir, orada şifre belirlenir. Şifre unutulursa aynı işlem yeniden çalıştırılır. Telefonda tarayıcının **Ana ekrana ekle** seçeneği paneli uygulama gibi açar.

- `dashboard-revoke`: bütün açık oturumların erişimini bir sonraki istekte keser. Yeni davet tekrar açar.
- `dashboard-check`: kilitleri canlı projede dener (anonim, davetsiz, davetli, iptal edilmiş, çıkış yapmış). Uydurma bir hesap açar ve siler.

## Güvenlik

Sayfanın kendisi herkese açıktır ve veri taşımaz. Veri şu kapılardan geçer:

1. Supabase Auth hesabı. `auth.users` üstündeki tetikleyici, davet edilmemiş hiçbir adrese hesap açtırmaz.
2. `public.aky_dashboard(görünüm, filtre)`: okuma fonksiyonu, anonime kapalı (yazan tek fonksiyon `aky_owner`, yukarıda). Yalnız okuma yetkisi olan `aky_dashboard` rolüyle çalışır.
3. Her tabloda satır kuralı. Davetli kullanıcı kimliğini, iptal edilmediğini ve oturumun hâlâ açık olduğunu yeniden sorar.
4. E-posta adresleri, mektup metinleri, token ve onay tabloları bu role hiç verilmez.
5. Özel alanda yalnız `jobs/<ilan>/v<sürüm>/` altındaki PDF ve DOCX dosyaları imzalanabilir. Profil ve yedekler imzalanamaz.

Tarayıcıda yalnız oturum saklanır: sekme kapanınca biter, "oturumu açık tut" seçilirse cihazda kalır. İlan, şirket ve CV verisi yalnız bellektedir, uygulama önbelleğine sadece boş kabuk girer. 30 dakika işlem yapılmazsa oturum kapanır. İçerik kuralı (CSP) yabancı betiği ve adresi engeller, metin hiçbir yerde HTML olarak yazılmaz.

**Bilinen sınır:** aynı GitHub hesabının bütün Pages siteleri tek bir tarayıcı kökenini (`<hesap>.github.io`) paylaşır. O hesapta yayımlanan başka bir site, aynı tarayıcıda "oturumu açık tut" ile saklanan oturumu okuyabilir. Güvenmediğiniz bir sayfayı bu hesapta yayımlamayın.

## Yayın

`dashboard/` değişip `main` dalına girince `Dashboard` workflow'u yayımlar. `SUPABASE_PUBLISHABLE_KEY` secret'ı gerekir. `scripts/build_dashboard.py` herkese açık türde olmayan bir anahtarı veya gizli bilgiye benzeyen metni görürse durur. Derleme aracı ve dış kütüphane yoktur.

## Yeni sayfa veya işlem eklemek

- Sayfa: veritabanında yeni bir `panel_*` fonksiyonu ve `aky_dashboard` içinde bir satır, `dashboard/js/views/` altında `{path, title, icon, load, render}`, `app.js` içindeki `PAGES` listesinde bir giriş.
- Yetkili işlem: okuma kapısı genişletilmez. Ayrı bir fonksiyon yazılır, kendi rolü, `dashboard_allowed()` denetimi, onay metni ve `audit_log` kaydı olur. LIVE geçişi ve gerçek gönderim için sahibin ayrı onayı gerekir.

## JSON import (İlanlar, "İlanları İçe Aktar")

A file or pasted text: a plain array, or an object with `jobs` (and optionally `metadata.source`/`channel`). Fields per posting:
`url`/`original_url`, `title`, `employer`/`company` (these three are required), `channel`, `external_id`/`job_id`, `location`,
`published_at`/`publish_date`, `full_text`/`job_description`, `mandatory_qualifications`, `preferred_qualifications`,
`salary_info`, `work_model`, `fit_score`, `fit_rationale`.

The panel calls `aky_owner` with `import_discovery_json` (25 postings a call). The postings go into `intake_inbox` and the
usual chain scores and prepares them. `fit_score` and `salary_info` are only kept in the inbox record. A posting without its
full text is kept and completed when the same link is imported again with the text. Nothing is sent.
