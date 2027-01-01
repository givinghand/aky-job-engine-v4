# AKY V4: Canlı Operasyon Raporu

**Tarih:** 1 Ocak 2027. **Ana dal:** `main` (`5d82287`, PR [#28](https://github.com/givinghand/aky-job-engine-v4/pull/28)). **Gerçek başvuru:** 0. Önceki sürümdeki "GitHub değişkeni ekle" adımları artık geçersizdir.

> Bu depo herkese açıktır. Kişisel cevaplar, maaş rakamları ve iletişim bilgileri bu rapora yazılmaz.

## 1. Cevap bankasına kaydedilen kategoriler — PASS

Taşınma, ihbar süresi / işe başlama, çalışma izni, vize sponsorluğu, ücret beklentisi (genel, TR, EU, UK, ME, NA, ANZ) ve ücret politikası. Kurulu sistem: `approved 8, missing 0` ([koşu](https://github.com/givinghand/aky-job-engine-v4/actions/runs/53145348788)). Değerler şifreli gönderildi ([koşu](https://github.com/givinghand/aky-job-engine-v4/actions/runs/53145275973)); kayıtta yalnız anahtar adları görünür ve tek kullanımlık özel anahtar silindi.

Çalışma izni ve sponsorluk için kesin evet/hayır kaydedilmedi. İkili cevap isteyen bir form gerçek durum bilinmeden doldurulmaz.

## 2. Maaş politikaları — PASS (kayıt), ilan eleme yalnız net ve açık aralıkta

Türkiye ve yurt dışı ayrı kapsamlardadır. `rules-11`, yalnız aynı para birimi, dönem ve net/brüt temelinde üst sınırı minimumun altında kalan ilanı eler. Döviz çevirimi yapılmaz. Panelde başvuru başına kullanılan ücret cevabı gösterilmez (yapılmadı).

## 3. Yapılandırma — PASS

Varsayılanlar `config/operations.yaml`, değişiklikler panelde (migration 0023). GitHub değişkeni gerekmez; daha önce eklenen işletim değişkenleri artık okunmaz. `SEND_KILL_SWITCH` ve Todoist proje değişkenleri isteğe bağlı kalır.

Kurulu durum ([koşu](https://github.com/givinghand/aky-job-engine-v4/actions/runs/53145991337)): hedef `LIVE`, sahip onayı **yok**, bu yüzden her koşu DRY_RUN; günlük sınır 1; bölgeler ISTANBUL, TR, EU, UK, ME; Gmail bildirimleri ve CV silme kapalı.

## 4. Aktif motorlar

| Motor | LIVE |
|---|---|
| Keşif, puanlama, V18 CV, gelen kutusu | Çalışıyor |
| E-postayla başvuru | **BLOCKED:** yalnız sahip onayı eksik (`NO_APPROVED_SCOPE`) |
| Tarayıcı | **BLOCKED:** `LIVE_DRIVER_MISSING`, `NO_PERMITTED_PORTAL` |
| Firma e-postası | Kapalı |

## 5–6. İlanlar ve CV

Son koşuda yeniden puanlananlar: 134 uygun, 43 inceleme, 589 elenen; 15 yeni V18 CV, hata 0.

## 7–9. Gerçek gönderim

E-posta 0, tarayıcı 0. Gmail Sent doğrulaması testlerde **PASS**, canlıda **NOT_VERIFIED**. Son koşuda hazırlanan 15 başvurunun hepsi elle başvuru kanalındadır; başvuru e-postası veren uygun ilan çıkmadan onaydan sonra da e-posta gitmez.

Kurulu denetimler: [güvenlik 26/26](https://github.com/givinghand/aky-job-engine-v4/actions/runs/53145663106), [panel 29 denetim](https://github.com/givinghand/aky-job-engine-v4/actions/runs/53145751688), [köprü zinciri 8/8](https://github.com/givinghand/aky-job-engine-v4/actions/runs/53145812484), `real_applications: 0`.

## 10. Gmail rutin bildirimleri — PASS (kapalı)

## 11. Kalan engeller

1. Sahip LIVE onayı.
2. Başvuru e-postası veren uygun ilan.
3. Tarayıcı motoru: izinli portal ve LIVE sürücü yok; CAPTCHA ve bot denetimi aşılmaz.
4. Antigravity operatörü simülasyon kipinde kalır (servis kimliği yalnız DRY_RUN). Zamanlanmış Remote görevi **NOT_VERIFIED**.

## 12. Sahibin yapacağı tek işlem

Panel → [Ayarlar](https://givinghand.github.io/aky-job-engine-v4/#/ayarlar) → **LIVE başvuruyu onayla**.
