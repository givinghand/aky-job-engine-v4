# AKY Job Engine

İş ilanlarını bulan, puanlayan, her uygun ilana ayrı CV ve ön yazı hazırlayan ve başvuruyu takip eden motor.
GitHub Actions üzerinde çalışır, durumu PostgreSQL'de (Supabase) tutar. **Varsayılan DRY_RUN:** ilanlar gerçektir, hiçbir şirkete başvuru veya e-posta gitmez.

Adayın CV'si, cevapları ve hedefleri bu depoda **yoktur**. Motor onları her koşuda sahibin özel dosya alanından okur ve parmak izini denetler: [docs/PROFILE.md](docs/PROFILE.md). Depodaki `examples/profile` uydurma bir kişidir.

- **Kontrol paneli:** <https://givinghand.github.io/aky-job-engine-v4/>, yalnız sahibin hesabıyla açılır: [docs/DASHBOARD.md](docs/DASHBOARD.md)
- Kurulum: [MANUAL_ACTIONS.md](MANUAL_ACTIONS.md)
- Neyin gerçekten çalıştığı: [IMPLEMENTATION_STATUS.md](IMPLEMENTATION_STATUS.md)
- Herkese açık depoda ne görünür, ne görünmez: [docs/PUBLIC_REPOSITORY.md](docs/PUBLIC_REPOSITORY.md)
- Günlük kullanım ve sorun giderme: [OPERATIONS.md](OPERATIONS.md)
- [Mimari](docs/ARCHITECTURE.md), [motorlar](docs/MOTORS.md), [CV yaşam döngüsü](docs/CV_LIFECYCLE.md), [CV kuralları](docs/CV_RULES.md), [portal matrisi](docs/PROVIDER_MATRIX.md), [sınırlar](docs/ASSUMPTIONS_AND_LIMITS.md), [güvenlik](SECURITY.md), [maliyet](COST_MODEL.md), [yedek](docs/BACKUP_RECOVERY.md), [V4 planı](docs/V4_CLOUD_FIRST_IMPLEMENTATION.md)

## Yerelde çalıştırma

`make bootstrap db`, sonra `make smoke` (yapay ilanlar) veya `make run-local` (gerçek ilanlar, DRY_RUN, örnek profil). Testler: `make lint test security-check`.

## Lisans

MIT. Yazı tipleri ve kapsam dışı içerik: [NOTICE.md](NOTICE.md).
