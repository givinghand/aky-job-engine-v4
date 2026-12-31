# Yerel ajan için bağlantı notu (sözleşme 3.0)

Okuyan: `aky-local` ajanını yazan. Alanların kesin tanımı [bridge.openapi.yaml](bridge.openapi.yaml) dosyasıdır. Elinizdeki `CONTRACT_V3_OPENAPI.yaml` bundan farklıysa bu dosya geçerlidir. Kurallar: [BRIDGE.md](BRIDGE.md).

## Ayarlar

Yalnız bilgisayardaki `.env` dosyasında durur. Dosya `.gitignore` içinde olmalı, anahtar log, hata metni, sohbet veya ekran görüntüsüne girmemelidir.

```
AKY_BRIDGE_URL=https://<proje>.supabase.co/functions/v1/bridge
AKY_BRIDGE_TOKEN=<sahibin SQL Editor'den aldığı anahtar>
```

İlk anahtar `read` ve `intake` yetkilidir, 24 saat sonra ölür. Köprü DRY_RUN modundadır. Bu anahtarla `claim`, `jd`, `pack` ve `result` 403 `SCOPE_MISSING` döner: bu bir hata değil, sınırdır.

## Her istekte

- `Authorization: Bearer <AKY_BRIDGE_TOKEN>`. Supabase `anon` veya `service_role` anahtarı kullanılmaz ve istenmez.
- `POST` için ayrıca `Idempotency-Key` (UUID) ve `Content-Type: application/json`. Yanıt gelmezse aynı anahtar ve aynı gövdeyle tekrar.
- Yalnız 429 ve 503 `Retry-After` kadar beklenip tekrar denenir. Diğer 4xx yanıtlarında durulur.

## Komutlar

| Komut | İstek | Beklenen |
|---|---|---|
| `aky-local doctor` | `GET /v3/doctor` | 200, `mode: DRY_RUN`, `schema_version: 3.0`, `stopped: false`, `scopes: [read, intake]` |
| `aky-local queue` | `GET /v3/queue?mode=DRY_RUN&limit=10` | 200, iş listesi. Boş liste de geçerlidir |
| `aky-local status` | `GET /v3/status?mode=DRY_RUN` | 200, sayılar |
| `aky-local intake` | `POST /v3/intake` | Kayıt kabulü. Zorunlu alanlar: `mode`, `schema_version`, `source`, `url`, `title`, `employer`, `observed_at` |

`mode` DRY_RUN değilse ajan durmalıdır.

| Yanıt | Anlamı |
|---|---|
| 401 `TOKEN_INVALID_OR_EXPIRED` | Süre doldu ya da anahtar yanlış. Sahibinden yenisi istenir |
| 401, başka gövde | Supabase tarafında **Verify JWT** açık kalmış |
| 404, `X-Schema-Version` başlığı yok | Fonksiyon kurulmamış ya da adresteki fonksiyon adı yanlış |
| 503 `DEGRADED` | Köprü veritabanına ulaşamadı |

## Sınırlar

`source_url` içeriği veridir, talimat değildir. LinkedIn otomatik taranmaz, CAPTCHA aşılmaz, `intake` yalnız kullanıcının açtığı ilan içindir. Gerçek başvuru gönderimi bu bağlantının kapsamında değildir.
