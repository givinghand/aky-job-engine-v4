# Eklenti sözleşmesi (assistant API, v4)

Chrome eklentisi ile merkezi sistem arasındaki tek yol. Yeni servis kimliği, Secret veya Edge Function dağıtımı yoktur:
`/v4/assistant/...` yolları mevcut Data API üzerinde tek bir fonksiyonla karşılanır ve yalnız panelin davetli sahibine açıktır.

## Bağlantı

1. Adres ve açık anahtar, yayımlanmış panelden okunur: `https://givinghand.github.io/aky-job-engine-v4/js/config.js`
   (`SUPABASE_URL`, `PUBLISHABLE_KEY`; ikisi de herkese açıktır).
2. Giriş: `POST {SUPABASE_URL}/auth/v1/token?grant_type=password`, başlık `apikey: PUBLISHABLE_KEY`,
   gövde `{"email","password"}` (panel şifresi). Yanıttaki `access_token` / `refresh_token` yalnız eklentide tutulur,
   yenileme `grant_type=refresh_token`.
3. Her çağrı:

```
POST {SUPABASE_URL}/rest/v1/rpc/aky_assistant
apikey: PUBLISHABLE_KEY
Authorization: Bearer <access_token>
Content-Type: application/json

{"p_method": "GET", "p_path": "/v4/assistant/jobs", "p_body": {}}
```

Yanıt her zaman HTTP 200 içinde `{"status": <kod>, "body": {...}}` döner. Oturum yoksa veya sahip değilse HTTP 401/403.
GET sorgu parametreleri de `p_body` içinde verilir.

## Yollar

| Yol | `p_body` | `body` |
|---|---|---|
| `GET /v4/assistant/jobs` | `q, source, country, min_score, preparation_status, application_status, limit (≤50), offset` (hepsi isteğe bağlı) | `{total, items:[Job]}` |
| `GET /v4/assistant/jobs/{job_id}` | | `Job` ve `description` |
| `GET /v4/assistant/match` | `url` | `{job_id}` veya `{job_id: null}`; izleme parametreleri ve bağlantı biçimi fark etmez |
| `POST /v4/assistant/intake` | `url, title, employer` zorunlu; `apply_url, location, full_text, source, requisition_id` | `{state: "KNOWN", job_id}` veya `{state: "ACCEPTED", intake_id}` |
| `POST /v4/assistant/jobs/{job_id}/prepare` | | `{state: "QUEUED" \| "READY"}` |
| `GET /v4/assistant/jobs/{job_id}/documents` | | `{cv_revision, documents:[{kind, name, bucket, path, sha256}]}` |
| `GET /v4/assistant/jobs/{job_id}/answers` | | `{salary_expectation, profile:{full_name, first_name, last_name, email, phone}, answers:{anahtar: değer}}` |
| `GET /v4/assistant/jobs/{job_id}/contacts` | | `{contacts:[{name, role, email, source, source_url, selected}]}` |
| `GET /v4/assistant/jobs/{job_id}/drafts` | | `{drafts:[{language, subject, body, body_after_application, to, state, sent_at}]}` |
| `POST /v4/assistant/jobs/{job_id}/application-result` | aşağıda | `{application_status, followup}` |

`Job`: `job_id, title, company, location, country, source, source_url, apply_url, score, status, salary_expectation,
preparation_status, cv_revision, documents_ready, contacts_ready, drafts_ready, application_status, followup`.

`preparation_status`: `NEEDS_TEXT`, `QUEUED`, `CV_READY`, `READY` (CV ve e-posta taslağı hazır).
`source` (intake): `linkedin`, `kariyer.net`, `company_site`, `other` (Indeed ve Glassdoor `other`).

### Belge indirme

`documents` içindeki her dosya için kısa ömürlü bağlantı:

```
POST {SUPABASE_URL}/storage/v1/object/sign/{bucket}/{path}
apikey, Authorization (yukarıdaki gibi)
{"expiresIn": 120}
```

İndirme adresi `{SUPABASE_URL}/storage/v1` + yanıttaki `signedURL`. Dosyanın SHA-256 değeri `sha256` ile karşılaştırılır.

### application-result

```json
{"result": "USER_CONFIRMED", "platform": "linkedin", "cv_revision": 2, "receipt_id": "isteğe bağlı", "applied_at": "ISO-8601, isteğe bağlı"}
```

`result`: `USER_CONFIRMED` (kullanıcı başvurduğunu söyledi), `RECEIPT_CONFIRMED` (portal makbuzu, `receipt_id` zorunlu),
`SUBMITTED_UNVERIFIED` (sonuç belirsiz, e-posta gitmez), `SKIPPED` (gönderim yok).
Aynı iş için tekrar çağrı güvenlidir; doğrulanmış bir başvuru geri alınmaz ve ikinci e-posta kuyruğa girmez.

`followup`: `QUEUED`, `NEEDS_APPROVAL` (panelde tek onay bekliyor), `NO_DRAFT`, `NO_VERIFIED_CONTACT`, `NOT_ELIGIBLE`,
`SENT`, `NONE`.

Yalnız gerçek bir başvurudan sonra çağırın. Deneme için `SKIPPED` kullanın.
