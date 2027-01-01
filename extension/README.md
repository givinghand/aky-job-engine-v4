# AKY V4 — Chrome Extension (Manifest V3)

Kullanıcı destekli ilan aktarımı, hazır V18 CV / ön yazı teslimatı, TR/EN form doldurma yardımcısı ve tekil (idempotent) başvuru sonucu aktarımı.

## Kurulum (Chrome)

1. `aky-v4-chrome-extension.zip` dosyasını bir klasöre açın (veya repo içindeki `extension/` klasörünü kullanın).
2. Chrome'da `chrome://extensions` adresini açın.
3. Sağ üstten **Geliştirici modu (Developer mode)** seçeneğini açın.
4. **Paketlenmemiş öğe yükle (Load unpacked)** düğmesine tıklayıp açtığınız `extension/` klasörünü seçin.
5. Araç çubuğundaki **AKY V4** simgesine tıklayarak Side Panel'i açın.

## Bağlantı ve Oturum

- **Ayarlar** bölümüne mevcut Dashboard `Supabase URL` ve `Publishable (Anon) Key` bilgisini girin (isteğe bağlı `Bridge URL`).
- Mevcut **Dashboard sahip e-postası ve parolası** ile giriş yapın. Kısa ömürlü JWT yalnızca `chrome.storage.session` içinde tutulur; eklentide servis secret, Gmail parolası veya `service_role` anahtarı bulunmaz.
- Çevrimdışı / yerel test için **Mock / Test modu** işaretlenebilir.

## Desteklenen Akış

- **Sayfayı Oku:** LinkedIn, Kariyer.net, Indeed, Glassdoor, Yenibiriş, Eleman.net ve şirket ATS / `schema.org JobPosting` sayfalarını tanır.
- **V18 Belgeler:** Hazır CV ve ön yazıyı tek tıkla indirir veya desteklenen formlarda kullanıcı tıklamasıyla yükler (doğrulama olmadan başarılı göstermez). Paket eksik/eski değilse gereksiz yeniden üretim tetiklemez.
- **Form Doldurma:** Desteklenen sayfalarda TR/EN alanları doldurur, kullanıcının elle değiştirdiği alanların üzerine yazmaz, parola ve hukuki rıza alanlarına dokunmaz. Kısıtlı platformlarda cevap kartları ve tek tıkla kopyalama sunar.
- **Başvuruyu Tamamladım:** `/v4/assistant/jobs/{job_id}/application-result` sözleşmesiyle `idempotency_key` üzerinden tekil sonuç bildirir.
