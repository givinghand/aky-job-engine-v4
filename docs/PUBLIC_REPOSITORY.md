# Public depo kuralları

Yalnız kod değil, Actions koşularının logları, özetleri ve ekli dosyaları da herkese açıktır.

| Nerede | Herkes görür | Görünmez |
|---|---|---|
| Depo | Kod, genel ayarlar, testler, uydurma örnek profil | CV, kapak, kariyer bilgisi, cevaplar, hedef firmalar, telefon, e-posta, yedek, anahtar |
| Koşu kaydı | İş adları, sayılar, kaynak sağlığı, hata kodları, parmak izleri | İlan, şirket, puan, başvuru ve kişi adları |
| Koşu dosyaları | Yalnız kontrol panelinin boş kabuğu (`Dashboard`), zaten yayımlanan sayfanın aynısı | CV'ler, profil ve yedekler özel `aky-private` kovasında |

## Kurallar

- Elle girilen değerler (ilan metni, makbuz numarası) olay dosyasından okunur. `env` içine yazılan değer logda görünür.
- `queue` ve `alert-shapes` listesi sahibin kendi e-postasına gider, logda yalnız sayı kalır.
- Dış pull request yalnız CI ve Security çalıştırır. İkisinde de secret yoktur ve izin salt okunurdur. Secret kullanan workflow'lar yalnız zamanlayıcı veya yazma yetkisi olan kişi tarafından başlatılır. `pull_request_target`, `workflow_run` ve kendi sunucunuzda çalışan runner kullanılmaz.
- Birleştirilen kod üretim yetkisiyle çalışır. Bu yüzden dış katkı ancak satır satır okunduktan sonra birleştirilir.
- `Dashboard` workflow'u yalnız `main` dalındaki birleştirilmiş kodu yayımlar. Sayfada proje adresi ve herkese açık anahtar vardır, veri yoktur ([DASHBOARD.md](DASHBOARD.md)).
- `tests/security` bu kuralları her pull request'te denetler.

Public olmuş bir verinin kopyası geri alınamaz. Depoyu yeniden private yapmak bunu çözmez.

## Bilinen sınırlar

- Koşu kayıtlarında toplam sayılar kalır (üretilen CV, simüle başvuru, onaylı başvuru).
- GitHub, 60 gün hareket olmayan public depoda zamanlanmış workflow'ları kapatır. Asıl zamanlayıcı Supabase'dedir ve etkilenmez.
