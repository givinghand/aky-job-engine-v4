# Mimari

```
discover ──► job_postings ──► classify ──► work_queue ──► tailor ──► submit ──► outreach ──► inbox
 (API'ler)   (tekilleştirme)  (kurallar)   (kiralama)     (CV+yazı)  (yönlendirme)  (kapı)     (yanıt)
                                                             │            │
                                                          Storage    manual_actions ──► Todoist
```

- **Hesaplama** GitHub Actions'ta, **durum** PostgreSQL'dedir. Runner'da kalıcı hiçbir şey tutulmaz.
- **Profil** özel dosya alanından gelir ve kilitle denetlenir: [PROFILE.md](PROFILE.md). **Tek aktif motor:** [ENGINES.md](ENGINES.md).
- **Supabase olmadan.** `DATABASE_URL` yoksa runner içinde boş ve geçici bir PostgreSQL açılır. Koşu bitince silinir, hiçbir durum dosyası yüklenmez.
- **Tek sefer garantisi.** Her dış işlem önce `outbox` tablosuna `IN_FLIGHT` yazılır. Yanıt gelmezse `UNCERTAIN` olur, `reconcile` sağlayıcıya sorar. Sonuç bilinmeden tekrar edilmez.
- **Kuyruk.** `FOR UPDATE SKIP LOCKED` ve süreli kiralama: runner ölürse iş süre dolunca geri döner.
- **Puan (100).** Rol 40, ofis 25, konum 15, kıdem 10, sektör 10. 75+ uygun, 60-74 karar bekler. Kurallar profildeki `search_profiles.yaml` içinde, LLM kullanılmaz.
- **CV.** Her cümle bir `fact_id` taşır. Doğrulama; sayı, tarih, unvan, işveren ve araçları kaynakla karşılaştırır, sonra PDF ve DOCX metnini geri okur. Ana CV değişmez.
- **Başvuru durumu.** `APPLIED_CONFIRMED` ancak makbuzla olur. Benzetim kayıtlarının makbuzu `SIM-` ile başlar ve gerçek sayılara girmez.
