# CV kuralları

## Değişmeyen taban

Ana CV'nin kapağı ve iki gövde sayfasındaki her cümle, başlık, tarih ve unvan olduğu gibi kullanılır. Hiçbir şey silinmez, düzeltilmez, yeniden yazılmaz. `validate.master_errors` her CV'de bunu denetler, eksik veya değişmiş tek kelime belgeyi durdurur. Metnin, kapağın ve ana PDF'nin parmak izleri `config/profile_lock.yaml` içindedir.

## İlana göre değişenler

1. **Rol türü** (`pipelines/strategy.py`): planlama, proje kontrol, maliyet, sözleşme, ihale, endüstriyel/otomasyon, saha uygulama, proje yönetimi, danışmanlık. Başlık ve görev metninden belirlenir.
2. **Özetin başı:** o rol türüne ve ilanın beklentilerine en yakın iki kayıtlı deneyim ve ilanın adını andığı araçlar, onaylı özetin üstüne yazılır. Onaylı özet kelimesi kelimesine altında kalır. Sayfa sınırı aşılırsa eklenen satırlar kısalır.
3. **Sıra:** yetkinlik grupları, grup içindeki başlıklar, etki maddeleri ve her işin içindeki maddeler ilana göre sıralanır. İşlerin sırası değişmez.
4. **Unvan ve ATS terimleri:** ilandaki unvan eklenir. `ats_terms.yaml` terimlerinden eksik olanlar ilgili gruba, deneyim kaydı olmayanlar "Role Focus & Development Areas" satırına yazılır.
5. **MASTER ibaresi:** ilana özel dosyanın kapak altlığından ve sayfa altlığından kaldırılır. Ana CV dosyasına dokunulmaz.

## Biçim

Kapak ve iki gövde sayfası. Inter 10 punto, uzun terim listesinde en az 9,5. Dosya adı `[Ad]_[Şirket]_[Unvan]_J[ilan no]_CV.pdf` ve `..._Cover_Letter.pdf`. Panel ve eklenti bir dosyayı kaydetmeden önce yolunun o ilana ait olduğunu ve parmak izini denetler. Word kopyası yalnız gövdeyi içerir ve sadece portal Word isterse kullanılır. Kelime sınırı uyarı olarak izlenir (`over_word_budget`).

Aynı tür iki ilan aynı sırayı almasın diye, gerçek kayıtların sırasında ilanın kendi metniyle ortak kelimeler ve (yönetici ilanlarında) ekip yönetilen işler de sayılır; ön yazı ilanın yerini adıyla anar. Hiçbir iddia eklenmez. Metni aynı olan ilanların belgesi aynı kalabilir.
