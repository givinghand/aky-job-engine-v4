# Zamanlayıcı

GitHub'ın kendi zamanlayıcısı güvenilir değildir, koşuları atlayabilir. Bu yüzden asıl başlatıcı Supabase Cron'dur, GitHub yedek kalır.

## Nasıl çalışır

- Beş dakikada bir `aky.scheduler_tick()` çalışır. Zamanı gelen her iş için bir satır açar: iş adı ve UTC saati birlikte tektir. Hangi zamanlayıcı önce davranırsa işi o alır, ikincisi `SLOT_TAKEN` yazıp biter.
- GitHub'a istek gider, yanıttaki koşu numarası saklanır. Yanıtın 204 veya 200 olması iş bitti demek değildir. Satırı yalnız koşunun kendisi `DONE` yapar.
- 40 dakikada başlamayan veya düşen iş artan beklemeyle en çok üç kez denenir. 401, 403, 404 ve 422 tekrar denenmez.
- Önce iki okuma işi çalışır: `discover` ve `watchdog`. İkisinden toplam iki koşu tamamlanınca diğer dördü kendiliğinden başlar.
- İstek her zaman `dry_run: true` taşır. Bu zamanlayıcı canlı koşu başlatamaz.
- `stop` sonrası hiçbir koşu başlamaz.

## Açma

1. <https://github.com/settings/personal-access-tokens/new>: **Only select repositories** → bu depo, **Repository permissions → Actions: Read and write**. Başka izin vermeyin.
2. Supabase → **Integrations → Vault → Secrets → Add new secret**: ad `aky_github_dispatch`, değer bu anahtar.
3. [Manual operation](https://github.com/givinghand/aky-job-engine-v4/actions/workflows/manual-resume.yml) → `scheduler-on`. Kapatma `scheduler-off`, son koşular `scheduler-status`.

`last_error` değeri `GITHUB_404` ise anahtar bu depoyu görmüyor, `GITHUB_403` ise Actions yazma izni yok, `GITHUB_401` ise anahtar yanlış ya da süresi dolmuş. İlk ikisi <https://github.com/settings/personal-access-tokens> sayfasında anahtar düzenlenerek çözülür, değer değişmez. Sonra yeniden `scheduler-on`: reddedilen son koşu tekrar denenir.

Görme: `select workflow, slot at time zone 'Europe/Istanbul' as saat, state, origin, attempts, last_error from aky.schedule_slots order by slot desc limit 20;`

## Bilinen riskler

- **Anahtar kuyrukta kısa süre okunabilir.** pg_net isteği gönderilene kadar başlıklarıyla birlikte veritabanında durur ([Supabase notu](https://supabase.com/docs/guides/functions/schedule-functions)). Veritabanına yalnız siz ve motor giriyorsunuz. Anahtar bir tek bu deponun koşularını başlatabilir.
- **Supabase ücretsiz projeyi kullanılmayınca durdurabilir.** Durursa zamanlayıcı da durur, GitHub yedeği ve kırmızı koşu kalır. Projeyi ayakta tutmak için yapay istek eklenmedi.
- **GitHub dakikası artmaz.** Saat başına tek iş kuralı aynı kaldığı için koşu sayısı [COST_MODEL](../COST_MODEL.md) ile aynıdır. İkinci zamanlayıcının boşa başlattığı koşu en çok bir dakika sürer.

`LIVE_VERIFIED` için birbirinden bağımsız iki planlı koşunun `DONE` olması gerekir.
