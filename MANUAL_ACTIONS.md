# Yalnız sizin yapabileceğiniz işlemler

Sistem şu an DRY_RUN modunda çalışır ve bu adımların hiçbirini beklemez. Aşağıdakiler gerçek hesaplara bağlanmak içindir.
Şifreleri ve anahtarları sohbete, koda veya issue'ya yazmayın. Hepsi GitHub Secrets'a girer.

**Her adımdan sonra denetim:** [Actions → Manual operation](https://github.com/givinghand/aky-job-engine-v4/actions/workflows/manual-resume.yml) → *Run workflow* → `doctor`. Sonuç tablosu hangi adımın `DONE`, `TODO` veya `FAIL` olduğunu gösterir, değerleri göstermez.

**Secret ekleme sayfası:** <https://github.com/givinghand/aky-job-engine-v4/settings/secrets/actions/new>. *Name* alanına adı, *Secret* alanına değeri yazıp **Add secret** deyin. Hiçbir adımda komut satırı gerekmez.

| Adım | İş | Süre |
|---|---|---|
| 1 | Supabase veritabanı | 3 dk |
| 2 | CV iletişim bilgileri ve şifreleme anahtarları | 3 dk |
| 3 | Supabase dosya deposu ve özel profil | 3 dk |
| 4 | Gmail izni | 10 dk |
| 5 | İlan uyarıları | 5 dk |
| 6 | Todoist | 2 dk |
| 7 | Canlıya geçiş | 5 dk |
| 8 | Hunter, yurt dışı cevapları, Adzuna | 5'er dk |
| 9 | Zamanlayıcı ve köprü | 10 dk |

GitHub harcama sınırını 0 USD bırakın. Public depoda standart runner dakikaları ücretsizdir.

## 1. Supabase veritabanı

`DATABASE_URL`: Supabase → **Connect → Direct → Connection Method: Session pooler** adresini kopyalayın, `[YOUR-PASSWORD]` yerine şifreyi yazın, secret olarak girin.

## 2. CV iletişim bilgileri ve şifreleme anahtarları

| Name | Secret |
|---|---|
| `CANDIDATE_PHONE` | CV'deki telefon, `+90 5xx xxx xx xx` biçiminde |
| `CANDIDATE_EMAIL` | CV'deki e-posta |
| `BACKUP_ENCRYPTION_KEY` | <https://bitwarden.com/password-generator/> ile üretilmiş, 40 karakterlik rastgele şifre |
| `DATA_ENCRYPTION_KEY` | Aynı sayfada üretilmiş, farklı bir 40 karakterlik şifre |

İki şifreyi kendi şifre yöneticinizde saklayın. `BACKUP_ENCRYPTION_KEY` kaybolursa yedekler açılamaz.

## 3. Supabase dosya deposu

`SUPABASE_PUBLISHABLE_KEY`: Supabase → **Settings → API Keys → Publishable key**, kontrol paneli için. Ayrıca GitHub'da **Settings → Pages → Source: GitHub Actions**.

`SUPABASE_STORAGE_CREDENTIAL`: Supabase → **Settings → API Keys → Secret key**. Sonra *Manual operation* → `init-storage` özel `aky-private` kovasını açar. Proje adresini motor `DATABASE_URL` içinden bulur, `SUPABASE_URL` gerekmez. Kendi profilinizi yükleme: [docs/PROFILE.md](docs/PROFILE.md).

## 4. Gmail

Google uygulama şifresi kullanılır. Süresi dolmaz, yalnız Google hesabınızın şifresini değiştirirseniz yenilenir.

1. <https://myaccount.google.com/signinoptions/twosv> → 2 Adımlı Doğrulama açık olsun.
2. <https://myaccount.google.com/apppasswords> → ad `aky-job-engine` → **Oluştur** → 16 harflik şifre → `GMAIL_APP_PASSWORD`. Adres olarak `CANDIDATE_EMAIL` kullanılır.

Bu şifre posta kutusunun tamamına erişebilir. Motor yalnız ilan uyarılarını, canlıya geçilince yanıtları okur ve klasörleri salt okunur açar. İptal etmek için aynı sayfada şifreyi silin.

## 5. İlan uyarıları (isteğe bağlı)

İki keşif kanalı e-posta uyarısı olmadan da çalışır ([docs/MOTORS.md](docs/MOTORS.md)). Uyarılar yalnız ek bir kaynaktır.

Motor LinkedIn ve kariyer.net sayfalarını açmaz. İlan uyarısı e-postalarını okur, uygun ilanlar için CV hazırlar (varsayılan kapalıdır; panelde *Ayarlar → Gmail bildirimleri* ile açılır). İki sitede kendi aramalarınıza e-posta uyarısı kurun. Uyarılar 4. adımdaki Gmail adresine gelmeli.

## 6. Todoist

<https://app.todoist.com/app/settings/integrations/developer> → **Copy API token** → `TODOIST_API_TOKEN`. Görevlerin düşeceği proje profildeki `todoist_project_id` alanıdır, `TODOIST_PROJECT_ID` değişkeni onu geçersiz kılar.

Motor yalnız yeni görev ekler. Mevcut görevleri düzenleyen, kapatan veya tarihini değiştiren kodu yoktur. Pazar günü görev açmaz.

## 7. Canlıya geçiş

GitHub değişkeni gerekmez. Her şey panelde, [Ayarlar](https://givinghand.github.io/aky-job-engine-v4/#/ayarlar) sayfasındadır.

1. **LIVE başvuruyu onayla.** Onay 90 gün geçerlidir, arama bölgelerindeki ülkeleri kapsar. Onay yokken her koşu simülasyondur.
2. Günlük sınır pilot aşamasıyla ilerler: ilk doğrulanan başvuruya kadar 1, sonra 3, üç hatasız günden sonra 10. Panelden daha düşük bir üst sınır verilebilir.
3. Hazır olmayan motor onaydan sonra da gönderim yapmaz; engeller **Müdahale** sayfasında görünür.
4. Firma e-postası (outreach) kapalıdır. Ayrı bir onay ister ve bu sayfadan açılmaz.

**Acil durdurma:** *Ayarlar → Her şeyi durdur* (ya da *Manual operation* → `stop`). Onay iptal edilir.

## 8. Sonraya kalabilecekler

- **Hunter** (firma yetkilisinin doğrulanmış e-postası): <https://hunter.io/api-keys> → `HUNTER_API_KEY`. Olmadan yalnız firmanın kendi sitesinde yayımladığı adres kullanılır.
- **Yurt dışı cevapları:** çalışma izni, sponsorluk, maaş, taşınma, ihbar süresi. Motor bunları tahmin etmez.
- **Adzuna** (İngiltere, Almanya, Hollanda): <https://developer.adzuna.com/> → `ADZUNA_APP_ID`, `ADZUNA_APP_KEY`. Türkiye ilanı vermez.

## 9. Zamanlayıcı ve köprü

1. **Zamanlayıcı:** [docs/SCHEDULER.md](docs/SCHEDULER.md#açma)
2. **Köprü, yerel ajan hazır olunca:** [docs/BRIDGE.md](docs/BRIDGE.md#kurulum)
3. **Başka bir depodan geçiş:** [docs/ENGINES.md](docs/ENGINES.md)

Geri alma: `supabase/rollback` içindeki dosyalar, en yeni numaradan başlayarak.
