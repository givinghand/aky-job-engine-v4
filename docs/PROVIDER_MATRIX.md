# Sağlayıcı matrisi

| Sağlayıcı | İlan okuma | Otomatik başvuru | Sınıf | Neden |
|---|---|---|---|---|
| Greenhouse | Var | Yok | ASSISTED | Gönderim için işverenin API anahtarı gerekir |
| Lever | Var | Yok | ASSISTED | Gönderim için işverenin verdiği anahtar gerekir |
| Ashby | Var | Yok | ASSISTED | `applicationForm.submit` işveren anahtarı ister |
| SmartRecruiters | Var, Türkiye filtresiyle | Yok | ASSISTED | Gönderim için işverenin anahtarı gerekir |
| Jobicy | Var | Yok | MANUAL_ONLY | Toplayıcı, işveren sitesine yönlendirir |
| Adzuna | Anahtar gerekli | Yok | MANUAL_ONLY | Toplayıcı, işveren sitesine yönlendirir |
| RSS | Kod hazır, kayıtlı akış yok | Yok | MANUAL_ONLY | Yalnız akış |
| LinkedIn, Indeed, kariyer.net | Taranmaz | Yok | UNSUPPORTED | Site açılmaz. Uyarı e-postasındaki ilan bağlantısı okunur, metin elle eklenir |

**Sonuç: hiçbir portal AUTO_SUPPORTED değil.** Motor CV'yi, ön yazıyı, cevapları ve bağlantıyı hazırlar, son gönderimi insan yapar.

Bir portal ancak şu üçü birlikte varsa `API_SUPPORTED` olur: belgelenmiş ve adaya açık gönderim API'si, kullanım koşullarında izin, makbuz döndüren test edilmiş bağdaştırıcı. Ayar dosyasına yazmak tek başına yetmez, kod bağdaştırıcı yoksa `MANUAL_ONLY` sayar.

Yeni şirket panosu eklemek: `config/source_registry.yaml` içine bir satır. Pano adı ilan bağlantısındadır: `jobs.lever.co/<ad>/…`.

## Ölçülen başvuru formları (31 Aralık 2026)

GitHub Actions içinden 30 gerçek form açıldı, hiçbir alan doldurulmadı.

| Sistem | Form | Bot denetimi |
|---|---:|---|
| Greenhouse | 12 | reCAPTCHA ve Turnstile, 12/12 |
| Lever | 6 | hCaptcha ve reCAPTCHA, 6/6 |
| Ashby | 6 | reCAPTCHA, 6/6 |
| SmartRecruiters | 6 | DataDome, 6/6 ve form 403 ile kapalı |

Bu denetimler aşılmaz. Bu ilanlarda CV ve bağlantı sahibine e-postayla gider, firmaya ayrıca ancak başvuru onaylandıktan sonra yazılır. İlan metni başvuru için tek bir e-posta adresi veriyorsa başvuru o adrese gider.

Workday, SuccessFactors, Phenom, iCIMS, Oracle ve Taleo gibi sistemlerin belgelenmiş açık ilan listesi yoktur: elle veya yerel ajanla. İlan listesini okuyabilmek başvuru izni değildir.
