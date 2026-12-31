# Değişiklikler

## 0.6.0 (2026-12-31)

- On motor, her biri kendi anahtarı, sınırı ve çalışma kaydıyla ([docs/MOTORS.md](docs/MOTORS.md)). Migration 0013.
- Toplu operasyon: tek komutla başlar, yarıda kalırsa aynı komutla kaldığı yerden sürer. Antigravity için `aky-batch` becerisi.
- Başvuru kanalları `API`, `BROWSER`, `MANUAL`. Onaylı cevabı olmayan form sorusu sahibine gider.
- Gerçek ve simülasyon sayaçları ayrı. CV temizleme, varsayılan olarak yalnız sayar.

## 0.5.0 (2026-12-31)

- İlk public sürüm, temiz Git geçmişiyle.
- Adayın profili koddan ayrıldı: özel dosya alanından okunur, SHA-256 ve ana CV kilidiyle denetlenir ([docs/PROFILE.md](docs/PROFILE.md)).
- Aynı veritabanında tek aktif motor, ortak iş kilidi ve tek adımlı geçiş ([docs/ENGINES.md](docs/ENGINES.md)). Migration 0010.
- Uydurma örnek profil, MIT lisansı.
