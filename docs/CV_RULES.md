# CV kuralları

## Değişmeyen taban

Ana CV'nin kapağı ve iki gövde sayfasındaki her cümle, başlık, tarih ve unvan olduğu gibi kullanılır. Hiçbir şey silinmez, düzeltilmez, yeniden yazılmaz. `validate.master_errors` her CV'de bunu denetler, eksik veya değişmiş tek kelime belgeyi durdurur. Metnin, kapağın ve ana PDF'nin parmak izleri `config/profile_lock.yaml` içindedir.

## İlana göre değişenler

1. **Unvan:** ilandaki unvan, ana alt başlığın önüne ve özetin ilk cümlesine ("Target role: …") yazılır. Zaten geçiyorsa tekrarlanmaz.
2. **ATS terimleri:** profildeki `ats_terms.yaml` sözlüğü ilanda aranır. İlanın kullandığı ama ana CV'nin aynı yazımla içermediği terimler eklenir. Türkçe ilanda Türkçe karşılığı da yazılır, örneğin "Progress Payments (Hakediş)". En çok 14 terim, ilanda en çok geçenler önce.
   - Ana CV'nin desteklediği terim ilgili yetkinlik grubunun sonuna eklenir.
   - Kayıtlı deneyim olmayan terim **"Role Focus & Development Areas"** satırına yazılır. Bu satır deneyim iddia etmez.
   - Lisans, sertifika, derece, güvenlik izni ve dil seviyesi eklenmez. Bunlar doğrulanabilir bilgidir, başvuru kaydında eksik olarak görünürler.
3. **Sıra:** ilana en yakın yetkinlik grubu, etki maddesi ve her işin içindeki maddeler öne alınır. İşlerin sırası değişmez.
4. **Kapak şeridi:** dört uzmanlık ifadesinden ilana yakın olan başa geçer. Hiçbiri çıkarılmaz.

## Biçim

Kapak ve iki gövde sayfası. Inter 10 punto, uzun terim listesinde en az 9,5. Dosya adı `[Ad]_[Şirket]_[Unvan]_[Yıl].pdf`. Word kopyası yalnız gövdeyi içerir ve sadece portal Word isterse kullanılır. Kelime sınırı uyarı olarak izlenir (`over_word_budget`).
