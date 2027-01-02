# AKY V4 — Chrome Extension (Manifest V3)

Açık sayfadaki ilanı tanır; o ilanın CV'sini ve ön yazısını verir, formu doldurmaya yardım eder, başvuru sonucunu kaydeder.
Hiçbir başvuruyu kendisi göndermez.

## Kurulum (Chrome)

1. https://givinghand.github.io/aky-job-engine-v4/aky-extension.zip dosyasını bir klasöre açın.
2. Chrome'da `chrome://extensions` adresini açın, sağ üstten **Geliştirici modu**nu açın.
3. **Paketlenmemiş öğe yükle** ile o klasörü seçin. Eski sürüm yüklüyse önce kaldırın.
4. Araç çubuğundaki **AKY V4** simgesi yan paneli açar. **Ayarlar**'dan panel e-postanız ve şifrenizle giriş yapın
   (adres ve açık anahtar panelden kendiliğinden okunur).

## Kullanım

- İlan sayfasında **Sayfayı Oku**. Chrome o site için bir kez izin sorar.
- Gösterilen her şey tek ilana aittir; yeni sayfa okununca tamamen temizlenir. Sayfa tek bir ilanı göstermiyorsa ilan
  gösterilmez.
- **İndir / Forma Yükle / Ön Yazıyı Kopyala** her tıklamada güncel sürümü yeniden sorar; dosya ilan numarası ve
  SHA-256 ile doğrulanır.
- Şirketin kendi formu tanınmayan bir adresse, yüklemeden ve kaydetmeden önce onayınızı ister. Başka bir ilanın
  sayfasındaysa işlemi durdurur.
- LinkedIn, Kariyer.net, Indeed ve Glassdoor'da forma dokunmaz; indirme ve kopyalama kullanılır.
