# Motorlar

On motor vardır. Her birinin kendi anahtarı, kendi sınırı ve kendi çalışma kaydı olur. Biri hata verirse ötekiler çalışmaya devam eder, koşu sonunda `MOTOR_FAILED` ile kırmızı biter.

| Motor | Nerede çalışır | İşi | Bir koşudaki sınır (en çok) |
|---|---|---|---|
| `discovery` | Discover | Toplayıcı kaynakların belgelenmiş API'leri | 800 (1000) |
| `career_pages` | Discover | Şirket panoları ve kayıtlı firmaların kariyer sayfaları, sayfa başına haftada bir | 6 sayfa (20) |
| `scoring` | Process | Elle eklenen ilanlar, tam metin, eleme ve puan | yok |
| `cv` | Process | V18 üzerine ilana özel CV ve ön yazı ([kurallar](CV_RULES.md)) | 15 (50) |
| `api_submission` | Process | İzinli API veya ilanın verdiği başvuru e-postası | 10 (10) |
| `browser` | Antigravity | İzinli portallarda toplu form operasyonu | 50 (50) |
| `outreach` | Outreach | Onaylı başvurudan sonra firmaya tek e-posta | günlük sınır politikadadır |
| `inbox` | Inbox | İlan uyarıları, yanıtlar ve makbuzlar | yok |
| `cleanup` | Process | CV arşivi, saklama süresi, silme ve ölçüm | 100 (500) |
| `audit` | Watchdog | Sağlık denetimi ve uyarılar, genel durdurmada da çalışır | yok |

## İstenen ve gerçek durum

`requested` sahibin istediğidir: `ON` veya `OFF`. `effective` motorun gerçekte ne yaptığıdır:

`READY` henüz çalışmadı · `ON` son koşusu iyi bitti · `RUNNING` şu an çalışıyor · `BLOCKED` bir izin veya bağlantı eksik, nedeni `reason` alanında · `FAILING` son koşusu hata verdi veya yarıda kaldı · `OFF` kapatıldı · `STOPPED` genel durdurma açık

Motoru açmak canlı gönderimi açmaz. `DRY_RUN`, onaylı kapsamlar ve genel durdurma ayrı kapılardır.

## Komutlar

GitHub'da **Actions → Manual operation**: `motor-status`, `motor-on`, `motor-off`, `motor-run` ve `motor-limit`. Motoru `motor` alanından seçin, sınırı `value` alanına yazın. Aynısı komut satırında:

```bash
python -m aky_job_engine.cli motor status
python -m aky_job_engine.cli motor off outreach
python -m aky_job_engine.cli motor on outreach
python -m aky_job_engine.cli motor limit cv --limit 5   # 0 varsayılana döner
python -m aky_job_engine.cli motor run scoring          # yalnız bu motor, bir kez
```

`browser` motoru burada çalıştırılmaz, Antigravity'de çalışır. Anahtarı ve sınırı orada da geçerlidir: kapalıyken köprü iş vermez ve gönder düğmesinden önceki son soruya hayır der.

## Başvuru kanalları

Her başvurunun tek bir kanalı vardır. Kararı motor verir, kural `config/application_channels.yaml` dosyasındadır.

| Kanal | Ne zaman |
|---|---|
| `API` | İlan başvuru için bir e-posta adresi veriyor veya aday için açık bir gönderim API'si var |
| `BROWSER` | Portal izinli listede: koşulları okundu, otomasyon yasak değil, giriş ve bot denetimi yok |
| `MANUAL` | Geri kalan her şey. CV ve bağlantı hazırdır, başvuruyu sahibi yapar |

İzinli liste şu anda boştur, çünkü ölçülen 30 gerçek formun hepsinde bot denetimi vardı ([matris](PROVIDER_MATRIX.md)). Yolda çıkan CAPTCHA, giriş veya ret, işi kalıcı olarak `MANUAL` yapar (`GATE_…`).

## Form soruları

Operatör yalnız onaylı cevapların adlarını bilir, metinlerini görmez. Zorunlu bir sorunun onaylı cevabı yoksa form gönderilmez, soru sahibine düşer (`AGENT_QUESTION`). Cevap özel profile eklenince iş kendiliğinden sıraya döner. Sağlık, köken, sabıka, askerlik, onay ve rıza soruları her zaman sahibine gider.

## CV temizleme

Kurallar, süreler ve işlemler [CV_LIFECYCLE.md](CV_LIFECYCLE.md) içindedir. Dosya silmek ayrıca `CV_CLEANUP_DELETE=true` onayını ister; DRY_RUN açıkken hiçbir dosya silinmez.

## İki keşif kanalı

| Kanal | Kim | Ne yapar |
|---|---|---|
| **Motor A: şirket siteleri** | GitHub Actions, Python | 91 hedef şirketin kendi portalları ([kaynak dosyası](SOURCE_IMPORT.md)), puanlama, V18 CV ve ön yazı, izinli başvuru, sonuç takibi. Web araştırması yapmaz |
| **Motor B: platform ajanı** | Antigravity (`/aky-batch`) | İzinli yoldan ilan toplar, Bridge'e toplu verir, belge ister, paketleri teslim alır, izinli portallarda işlem yapar. CV üretmez |
| Tamamlayıcı | `inbox`, `discovery` | Gelen e-postalar (makbuz, firma yanıtı, mülakat, varsa ilan uyarısı), toplayıcı kaynaklar, elle eklenen ilan. İş alarmı kurmak zorunlu değildir |

LinkedIn, Kariyer.net, Indeed ve Glassdoor otomatik okunmaz ve bu sitelerde otomatik başvuru yapılmaz. Bu ilanlarda sahibin verdiği içerikle CV hazırlanır, başvuruyu sahibi yapar.

İlanın durumu ayrı bir yerde tutulmaz, `GET /v3/flow` mevcut kayıtlardan okur: `DISCOVERED` → `JD_READY` → `SCORED` → `CV_REQUESTED` → `CV_GENERATING` → `PACKAGE_READY` → `APPLICATION_READY` → `APPLIED_CONFIRMED` veya `MANUAL_HANDOFF`. Ayrıca `SUBMITTED_UNVERIFIED` ve `CLOSED`.

Ajan ilan verince köprü *Process* koşusunu hemen ister (`request_run`, yeni zamanlayıcı değildir, yalnız Supabase zamanlayıcısı açıkken).
