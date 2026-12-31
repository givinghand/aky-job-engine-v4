# Aday profili

Kod kime ait olduğunu bilmez. Kişiye ait her şey bir profil klasöründedir:

| Dosya | İçerik |
|---|---|
| `career_profile.json`, `achievements.json` | Ana CV'nin metni, her cümle bir `fact_id` ile |
| `cover.pdf` | Ana CV'nin kapak sayfası, telefon ve e-posta olmadan |
| `writing.json` | Ön yazı ve e-posta cümleleri, dosya adı, yasak iddialar |
| `approved_answer_bank.json` | Adayın kendi verdiği cevaplar. `null` bilinmiyor demektir, motor tahmin etmez |
| `search_profiles.yaml`, `ats_terms.yaml` | Rol tercihleri, arama alanı, ATS sözlüğü |
| `company_registry.json`, `registry_verification.json` | Hedef firmalar |
| `archive/` | Kilitli ana PDF ve eski notlar. Normal koşu indirmez |

Biçim için `examples/profile` klasörüne bakın.

## Nereden okunur

- **Supabase'e bağlı koşu:** yalnız özel `aky-private` kovasındaki `profile/`. Dosyalar koşunun geçici klasörüne iner, iş bitince silinir. Loga metin yazılmaz.
- **Yerel deneme ve testler:** `examples/profile`, ya da `AKY_PROFILE_DIR` ile gösterilen klasör.

Supabase'e bağlı bir koşu örnek profile asla dönmez. Şu durumlarda iş yapmadan durur: `PROFILE_MISSING`, `PROFILE_INCOMPLETE`, `PROFILE_FILE_CHANGED` (SHA-256 tutmadı), `MASTER_TEXT_CHANGED`, `MASTER_COVER_CHANGED` (ana CV [kilidiyle](../config/profile_lock.yaml) uyuşmuyor).

## Değiştirme

`python -m aky_job_engine.cli upload-profile <klasör>` önce dosyaları, en son listeyi yükler. Yarım kalan yükleme eski profili bozmaz. Ana CV değişiyorsa `config/profile_lock.yaml` da değişmelidir. Klasörü depoya koymayın, `private/` ve `profile/` Git tarafından yok sayılır.

*Manual operation* → `check-profile` her rol ailesi için bir CV üretir, ana metni ve PDF'yi kilitle karşılaştırır, yalnız parmak izi yazar.
