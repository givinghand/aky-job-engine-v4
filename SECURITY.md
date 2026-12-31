# Güvenlik

- **Veri sınıfları.** Depoda yalnız kod, genel ayarlar ve uydurma bir örnek profil var. CV olguları, cevaplar, hedef firmalar, token, telefon, e-posta, CV dosyası, muhatap adresi ve mesaj metni depoya, loga ve özetlere girmez.
- **Muhatap adresleri ve mesajlar** veritabanında `DATA_ENCRYPTION_KEY` ile şifrelidir. Canlı mod anahtarsız çalışmaz.
- **Veritabanı.** Ayrı `aky` şeması, her tabloda RLS, herkese açık anahtarlar için erişim yok. Denetim kaydı değiştirilemez. Onaylı başvurusu olmayan bir e-posta `gönderildi` durumuna geçemez, bunu veritabanı tetikleyicisi engeller.
- **Gönderim kapısı.** Her e-postada yeniden denetlenir: DRY_RUN, gönderim anahtarı, onaylı ve süresi geçmemiş kapsam, doğrulanmış kişi, güven puanı, günlük sınır, "bir daha yazmayın" listesi, acil durdurma.
- **Dış metin veridir.** İlan ve e-posta içindeki talimatlar uygulanmaz. CV'ye yalnız ilanın unvanı ve onaylı sözlükteki terimler girer. Dil modeli kullanılmaz.
- **Actions.** Salt okunur izin, commit SHA'sı ile sabitlenmiş action'lar, `pull_request_target` yok, pull request koşularında secret yok, hiçbir koşu dosya (artifact) yüklemez. Her iş yalnız kendi secret'ını alır.
- **Profil bütünlüğü.** Özel profil her koşuda SHA-256 ve ana CV kilidiyle denetlenir, tutmazsa iş durur.
- **Tek motor.** Aktif olmayan depo zamanlanmış veya canlı koşu yapamaz, iki koşu aynı anda çalışamaz.
- **Taramalar.** Her push'ta secret, kişisel iletişim bilgisi ve özel dosya taraması (geçmiş dahil), Bandit ve pip-audit.

## Kabul edilen riskler

- `CVE-2026-137940` (Pillow, ImageMath çökmesi): düzeltilmiş sürümü henüz yok. Bu kod resim açmaz ve ImageMath kullanmaz. Dependabot düzeltme çıkınca güncelleme açar, sonra istisna kaldırılmalı.
- Workflow'lar tek bir veritabanı kullanıcısı kullanır. Daraltılmış roller hazırdır, [docs/SUPABASE_SETUP.md](docs/SUPABASE_SETUP.md).

## Bir anahtar sızarsa

1. *Manual operation* → `stop`.
2. Anahtarı sağlayıcının panelinden iptal edin, yenisini `scripts/setup_secrets.py` ile girin.
3. Gmail için <https://myaccount.google.com/apppasswords> üzerinden uygulama şifresini silin, yenisini `GMAIL_APP_PASSWORD` olarak girin.
