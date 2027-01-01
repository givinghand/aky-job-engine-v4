# Şirket kaynak kayıt dosyası

91 hedef şirketin kariyer kaynaklarını dış araştırma verir. Motor web araştırması yapmaz, bu tek dosyayı okur.

**Yer:** `aky-private` kovası → `sources/verified_sources.json`. Dosya şirket adı taşır, depoya konmaz.
**Ne zaman okunur:** her *Discover* koşusunda. Hemen okumak için *Manual operation* → `source-import`.

**Göndermek:** Supabase → Storage → `aky-private` → `sources/` içine yüklemek yeter. Erişimi olmayan bir gönderen
`source-key` ile açık anahtar alır, dosyayı `source_delivery.seal` ile şifreler ve `source-upload` işlemine `value`
olarak verir. Koşu kaydında okunabilir hiçbir şey görünmez.

## Okunan alanlar

`companies[]` içinde: `id` (kayıttaki katalog kimliği), `priority`, `verification_status`, `official_careers_page`,
`direct_job_listings_url`, `turkey_careers_page`, `subsidiary_career_portals[]`, `ats_provider`,
`listing_visibility_evidence.sample_job_url`. Kaydın tamamı `career_checks.research` içinde özel veritabanında saklanır.

## Kurallar

- Her portal (ana, Türkiye, iştirak) ayrı kaynaktır. Aynı pano veya aynı sitedeki adresler tek kaynağa iner.
- Belgelenmiş listesi olan sistemler (Greenhouse, Lever, Ashby, SmartRecruiters, Recruitee, Personio, Workable) ve
  Teamtailor RSS kendi okuyucusuyla, diğer her şey web sitesi olarak okunur. Dosyadaki uç noktalar API sayılmaz.
- Çalışan kaynağa dokunulmaz, boş alan dolu alanın üzerine yazmaz, aynı dosya ikinci kez hiçbir şey eklemez.
- Tekil ilan adresi (`SINGLE_POSTING`) ve LinkedIn, Kariyer.net, Indeed, Glassdoor (`RESTRICTED_PLATFORM`) alınmaz.
- `verified_blocked_or_restricted` olan şirkete kaynak açılmaz.
- robots.txt veya bot denetimi reddederse okuma durur. Okunabilen bir liste otomatik başvuru izni değildir.
