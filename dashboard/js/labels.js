// The engine's codes in Turkish. A code without an entry is shown as it is, so nothing is hidden by an old release of the panel.
const TEXT = {
  // discovery channels
  COMPANY: "Motor A: şirket siteleri", PLATFORM_AGENT: "Motor B: platform ajanı", OTHER: "Tamamlayıcı: e-posta, toplayıcı, elle", IMPORTED: "Kaynak teslim edildi, henüz okunmadı",
  // postings
  DISCOVERED: "Bulundu", NORMALIZED: "Puan bekliyor", SCORED: "Puanlandı", FILTERED_OUT: "Elendi", REVIEW_REQUIRED: "İnceleme bekliyor", SHORTLISTED: "Uygun", CLOSED: "Kapandı", DUPLICATE: "Mükerrer",
  LETTER_WRITTEN: "Ön yazı yazıldı", OFFER_RECORDED: "Teklif aldığını not ettin", OFFER_REMOVED: "Teklif işaretini kaldırdın",
  // applications
  TAILORING: "CV hazırlanıyor", DOCUMENTS_READY: "Belgeler hazır", DOCUMENTS_FAILED: "Belge üretilemedi", WAITING_USER_ANSWER: "Cevabını bekliyor", SUBMIT_READY: "Gönderime hazır", SUBMITTING: "Gönderiliyor",
  SUBMITTED_UNVERIFIED: "Sonucu belirsiz", APPLIED_CONFIRMED: "Başvuru doğrulandı", SUBMISSION_FAILED: "Gönderim başarısız", MANUAL_ONLY: "Elle başvuru bekliyor",
  API: "API veya e-posta", BROWSER: "Tarayıcı (Antigravity)", MANUAL: "Elle",
  PORTAL_ID: "Portal makbuzu", PORTAL_EMAIL: "Portal e-postası", PROVIDER_API: "API yanıtı", EMAIL_SENT: "Gönderilen e-posta", USER_CONFIRMED: "Senin onayın",
  // why this channel, and the walls
  ADDRESS_NAMED_IN_POSTING: "İlan başvuru e-postası veriyor", AUTHORISED_API: "İzinli API", PORTAL_CHECKED: "İzinli portal", PLATFORM_FORBIDS_AUTOMATION: "Platform otomasyonu yasaklıyor", BOT_CHECK_ON_FORM: "Formda bot denetimi (CAPTCHA) var",
  PORTAL_NOT_CHECKED: "Portal izinli listede değil", NOT_CLASSIFIED: "Kanal belirlenmedi", ACCOUNT_REQUIRED: "Başvuru için portalda hesap gerekiyor", GATE_CAPTCHA: "CAPTCHA çıktı", GATE_MFA: "İki adımlı doğrulama istendi", GATE_LOGIN_REQUIRED: "Oturum açmak gerekiyor", GATE_ACCESS_DENIED: "Erişim reddedildi",
  GATE_UNSUPPORTED_AUTH: "Desteklenmeyen giriş yöntemi", GATE_FORM_NOT_UNDERSTOOD: "Form anlaşılamadı", GATE_ALREADY_APPLIED: "Portal başvuru zaten var diyor",
  GATE_EXTERNAL_ATS_REDIRECT: "Başka bir başvuru sistemine yönlendiriyor", GATE_ASSESSMENT_OR_VIDEO_REQUIRED: "Sınav, video veya kimlik doğrulama istiyor", GATE_JOB_FORM_MISMATCH: "Form başka bir ilana ait", GATE_FORM_CHANGED: "Form değişti", GATE_UNSUPPORTED_FILE_FORMAT: "Form PDF kabul etmiyor",
  EXTERNAL_ATS_REDIRECT: "Başka bir başvuru sistemine yönlendiriyor", ASSESSMENT_OR_VIDEO_REQUIRED: "Sınav, video veya kimlik doğrulama istiyor", JOB_FORM_MISMATCH: "Form başka bir ilana ait", FORM_CHANGED: "Form değişti", UNSUPPORTED_FILE_FORMAT: "Form PDF kabul etmiyor",
  RESUMED_AFTER_INTERVENTION: "Müdahaleden sonra yeniden kuyrukta", REQUEUED_BY_OWNER: "Sen yeniden kuyruğa aldın",
  // what waits for the owner
  APPLY_BY_HAND: "Elle başvuru yap", ANSWER_NEEDED: "Form cevabı eksik", AGENT_QUESTION: "Formda onaylı cevabı olmayan soru", CHECK_RECEIPT: "Başvurunun gittiğini kontrol et", GMAIL_REAUTHORISE: "Gmail bağlantısını yenile",
  FULL_TEXT_NEEDED: "İlanın tam metni gerekli", INTERVIEW: "Mülakat daveti", INBOX_INTERVIEW: "Mülakat daveti", INBOX_REPLY: "Firmadan yanıt", INBOX_REJECTION: "Ret yanıtı",
  // score
  role: "Görev uyumu", office: "Ofis ağırlığı", location: "Konum", seniority: "Kıdem", company: "Şirket",
  PROJECT_CONTROLS_PMO: "Proje kontrol ve PMO", COST_VALUE_ENGINEERING: "Maliyet ve değer mühendisliği", CONTRACTS_COMMERCIAL: "Sözleşme ve ticari yönetim", TENDER_BID_MANAGEMENT: "İhale ve teklif yönetimi", TECHNICAL_ADVISORY_EPCM: "Teknik danışmanlık ve EPCM",
  LOW_SCORE: "Puan düşük", UNRELATED_TITLE: "Unvan ilgisiz", UNRELATED_FUNCTION: "İş alanı ilgisiz", OUT_OF_DOMAIN: "Sektör dışı", SITE_ROLE: "Saha görevi", QS_ROLE: "Metraj görevi", SITE_FOCUS: "Saha ağırlıklı", QUANTITY_FOCUS: "Metraj ağırlıklı",
  OUTSIDE_SEARCH_AREA: "Arama alanı dışında", NO_WORK_AUTHORIZATION_PATH: "Çalışma izni yolu yok", BELOW_SALARY_FLOOR: "Maaş aralığı minimum beklentinin altında", NEEDS_JD: "Tam metin eksik", SITE_SHARE_UNCLEAR: "Saha payı belirsiz", LANGUAGE_REQUIREMENT: "Dil şartı var", UNKNOWN_LOCATION: "Konum belirsiz",
  WORK_AUTHORIZATION_UNCLEAR: "Çalışma izni belirsiz", WORK_AUTHORIZATION_QUESTION: "Çalışma izni sorusu", LICENCE_REQUIRED: "Lisans veya belge şartı", SENIORITY_UNCLEAR: "Kıdem belirsiz", POSSIBLE_DUPLICATE: "Mükerrer olabilir",
  NO_SPONSORSHIP_STATED: "Sponsorluk verilmiyor", TITLE_JUDGED_BY_DUTIES: "Unvana değil görevlere bakıldı", OTHER_DISCIPLINE: "Başka uzmanlık alanı",
  // platforms
  HEALTHY: "Sağlıklı", AUTH_REQUIRED: "Giriş gerekli", MFA_REQUIRED: "İki adımlı doğrulama gerekli", CAPTCHA_REQUIRED: "CAPTCHA çözülmeli", RATE_LIMITED: "İstek sınırı", ACCOUNT_RESTRICTED: "Hesap kısıtlı",
  ACCESS_NOT_PERMITTED: "Erişime izin yok", MAINTENANCE: "Bakımda", SESSION_EXPIRED: "Oturum süresi doldu", PLATFORM_SESSION: "Platform oturumu", PLATFORM_SECURITY: "Hesap güvenliği", CV_PACK_PROBLEM: "CV paketi sorunu",
  // motors
  discovery: "İlan keşfi", career_pages: "Kariyer sayfaları", scoring: "Puanlama", cv: "CV üretimi", api_submission: "API ile başvuru", browser: "Tarayıcı operasyonu", outreach: "Firma iletişimi", inbox: "Gelen kutusu", cleanup: "CV temizleme", audit: "Sistem denetimi",
  discover: "Keşif", process: "Puan, CV, başvuru", watchdog: "Denetim", backup: "Yedek", reconcile: "Mutabakat",
  ON: "Açık", OFF: "Kapalı", READY: "Henüz çalışmadı", RUNNING: "Çalışıyor", BLOCKED: "Engelli", FAILING: "Hata veriyor", STOPPED: "Durduruldu", OK: "Başarılı", FAILED: "Başarısız", INTERRUPTED: "Yarıda kaldı", SKIPPED: "Atlandı", OPEN: "Sürüyor", DONE: "Bitti", EXPIRED: "Süresi doldu",
  SWITCHED_OFF: "Sen kapattın", GLOBAL_STOP: "Genel durdurma açık", NOT_RUN_YET: "Henüz çalışmadı", RUN_LOST: "Koşu yarıda kaldı", NO_JOB_ON_A_PERMITTED_PORTAL: "İzinli portalda bekleyen iş yok", MACHINE_ENDED: "Makine kapandı", GMAIL_NOT_CONFIGURED: "Gmail bağlı değil",
  GMAIL_PASSWORD_REFUSED: "Gmail şifresi reddedildi", GMAIL_NETWORK: "Gmail'e ulaşılamadı", ALL_SOURCES_FAILED: "Hiçbir kaynak yanıt vermedi", TAILORING_FAILED: "CV üretilemedi", CLEANUP_INCOMPLETE: "Temizlik tamamlanamadı", TIME_LIMIT: "Süre sınırı", QUOTA: "Kota bitti", BRIDGE_ERROR: "Köprü hatası",
  // sources
  DEGRADED: "Kısmen çalışıyor", UNKNOWN: "Bilinmiyor", DISABLED: "Kapalı", NO_JOBS: "Açık ilan yok", ERROR: "Hata", POLICY_BLOCKED: "Site izin vermiyor", UNVERIFIED: "Doğrulanmadı", MISSING: "Adres yok", ROBOTS_TXT: "robots.txt izin vermiyor", BOT_CHECK: "Bot denetimi var",
  LISTED_DETAILS_UNREAD: "İlan listesi var, detay okunamadı", NO_MATCHING_JOB_DETAILS: "Uygun başlık detayı bulunamadı", EMPTY_LIST: "Açık ilan yok", PARSE_ERROR: "Ayrıştırma hatası", INVALID_SOURCE_URL: "Geçersiz kaynak adresi", TRANSIENT_OUTAGE: "Geçici servis kesintisi",
  desktop: "Windows Desktop", remote: "Antigravity Remote",
  RESTRICTED_PLATFORM: "Otomasyonu yasaklayan platform", PAGE_NOT_READABLE: "Sayfa okunamadı", UNREAD: "Sayfa açılıyor, ilan listesi okunamıyor", NO_JOB_PAGES_LISTED: "Sitede okunabilir ilan listesi yok", NO_LIST_FOUND: "İlan listesi bulunamadı", NO_JOBPOSTING_DATA: "İlan sayfası ayrıştırılamadı", HTTP_403: "Site reddetti (403)", HTTP_429: "İstek sınırı (429)", NETWORK_ERROR: "Siteye ulaşılamadı", CONNECTERROR: "Siteye bağlanılamadı", REMOTEPROTOCOLERROR: "Site bağlantıyı kapattı", CLOSED_AS_STALE: "Uzun süredir görülmediği için kapandı", SOURCE_ADDED: "Kaynak eklendi", NO_OFFICIAL_ENTRY: "Resmi kariyer adresi yok", NO_CAREERS_PAGE_FOUND: "Kariyer sayfası bulunamadı", KEY_MISSING: "Anahtar tanımlı değil",
  // CV packs
  APPLIED: "Başvuruldu", CANCELLED: "Elendi veya iptal", REPLACED: "Yenisi üretildi", UNUSED: "Kullanılmadı", IN_USE: "Kullanımda", PROTECTED: "Korunuyor", SCHEDULED: "Silinmesi planlı", DUE: "Süresi doldu", DELETED: "Silindi", NO_FILES: "Dosyası depoda yok",
  HELD: "Sen bırakana kadar tutuluyor", RESULT_UNCERTAIN: "Sonuç belirsiz", APPLICATION_ACTIVE: "Başvuru sürüyor", WAITING_FOR_OWNER: "Senden işlem bekliyor", MANUAL_HANDOFF: "Sana devredildi", MAIL_IN_PROGRESS: "E-posta sürüyor", ARCHIVE_FAILED: "Arşiv başarısız", ARCHIVE_PENDING: "Arşiv bekleniyor",
  NOT_NEEDED: "Gerekmiyor", PENDING: "Bekliyor", SENDING: "Gönderiliyor", SENT: "Gönderildi, doğrulanmadı", VERIFIED: "Arşivde", WOULD_DELETE: "Yalnız sayıldı",
  cv_pdf: "CV (PDF)", cv_docx: "CV (Word)", cover_letter_pdf: "Ön yazı (PDF)", cover_letter_docx: "Ön yazı (Word)", jobs: "CV paketleri", profile: "Profil", backups: "Yedekler", other: "Diğer",
  // mail
  OUTREACH_READY: "Hazır, gönderilmedi", OUTREACH_SENT: "Gönderildi", SEND_UNCERTAIN: "Gönderim belirsiz", RESPONSE_RECEIVED: "Yanıt geldi", FOLLOWUP_DUE: "Hatırlatma zamanı", REPLY: "Yanıt", REJECTION: "Ret", OPT_OUT: "Yazılmasını istemiyor", AUTO_REPLY: "Otomatik yanıt", BOUNCE: "Ulaşmadı", APPLICATION_RECEIPT: "Başvuru makbuzu",
  // before LIVE
  cv_delete: "CV dosyası silme", GATE_REPEATED_FAILURE: "Üç denemede de tamamlanamadı", REPEATED_FAILURE: "Üç denemede de tamamlanamadı", SUBMISSION_DISABLED: "Gerçek başvuru anahtarı kapalı", OUTREACH_DISABLED: "Firma e-postası anahtarı kapalı", NO_APPROVED_SCOPE: "Onaylı gönderim kapsamı yok",
  MAIL_NOT_CONFIGURED: "Gmail bağlı değil", CANDIDATE_CONTACT_MISSING: "İletişim bilgisi eksik", DATA_KEY_MISSING: "Veri şifreleme anahtarı yok", HOSTED_STORAGE_MISSING: "Dosya deposu bağlı değil", PRIVATE_PROFILE_MISSING: "Özel profil yüklü değil", OWNER_TASKS_MISSING: "Todoist bağlı değil", MOTOR_OFF: "Motor kapalı",
  LIVE_DRIVER_MISSING: "Gerçek form dolduran sürücü henüz yok", NO_PERMITTED_PORTAL: "İzinli portal listesi boş", ANSWERS_MISSING: "Standart aday cevapları eksik", ANSWERS_NOT_READ: "Cevap bankası henüz okunmadı", CV_CLEANUP_DELETE_OFF: "Silme onayı kapalı (CV_CLEANUP_DELETE)",
  // answers
  current_location: "Yaşadığın yer", languages: "Diller", notice_period: "İhbar süresi", relocation: "Taşınma", salary_expectation: "Ücret beklentisi", visa_sponsorship_needed: "Vize sponsorluğu", work_authorization_outside_turkiye: "Türkiye dışında çalışma izni", work_mode_preference: "Çalışma şekli tercihi",
  // history
  STATE: "Durum değişti", CV_BUILT: "CV üretildi", FILES_DELETED: "Dosyalar silindi", FILES_MADE_AGAIN: "Dosyalar yeniden üretildi", CV_HELD: "CV tutuldu", CV_RELEASED: "CV bırakıldı", MANUAL_OVERRIDE: "Kararı sen değiştirdin", CLOSED_AT_SOURCE: "Kaynakta kapandı", RECEIPT_RECORDED: "Makbuz kaydedildi",
  NOT_SUBMITTED: "Gönderilmediği doğrulandı", SUBMIT_BLOCKED: "Gönderim engellendi", FULL_TEXT_SEARCHED: "Tam metin arandı", LEASE_EXPIRED: "Operatörün süresi doldu", BRIDGE_CLAIM: "Operatör işi aldı", BRIDGE_PACK: "Operatör belgeleri aldı", BRIDGE_RESULT: "Operatör sonuç bildirdi", BRIDGE_RELEASE: "Operatör işi bıraktı", BRIDGE_HANDOFF: "Operatör işi sana devretti",
  import_discovery_json: "JSON ile ilan aktarımı",
  // health
  DISCOVER_STALE: "36 saattir ilan taraması yok", ALL_SOURCES_FAILING: "Hiçbir kaynak çalışmıyor", SOURCE_FAILED: "Çalışmayan kaynak var", WORK_OLDER_THAN_24H: "24 saatten eski bekleyen iş var", WORK_DEAD: "Tekrarı biten iş var", RECEIPT_WAITING_4H: "Makbuz 4 saattir bekleniyor", SIDE_EFFECT_UNCERTAIN: "Sonucu belirsiz işlem var",
  GMAIL_REAUTH_NEEDED: "Gmail bağlantısı yenilenmeli", SCHEDULE_SLOT_FAILED: "Planlı bir koşu başarısız oldu", SCHEDULER_SILENT: "Zamanlayıcı sessiz", LEASE_UNCERTAIN: "Operatörün sonucu belirsiz", MOTOR_FAILING: "Hata veren motor var", BATCH_WAITING_2H: "Toplu iş 2 saattir bekliyor", CV_ARCHIVE_FAILED: "CV arşivi başarısız", CV_ARCHIVE_LATE: "CV arşivi gecikti",
  STORAGE_OVER_80_PERCENT: "Depolama %80'i geçti", KILL_SWITCH_ON: "Genel durdurma açık", DB_OVER_70_PERCENT: "Veritabanı %70'i geçti", DB_OVER_85_PERCENT: "Veritabanı %85'i geçti",
};
const GOOD = "HEALTHY SHORTLISTED APPLIED_CONFIRMED ON OK DONE VERIFIED OUTREACH_SENT RESPONSE_RECEIVED INTERVIEW REPLY APPLICATION_RECEIPT PROTECTED".split(" ");
const WARN = "AUTH_REQUIRED MFA_REQUIRED CAPTCHA_REQUIRED RATE_LIMITED NETWORK_ERROR MAINTENANCE SESSION_EXPIRED ACCESS_NOT_PERMITTED REVIEW_REQUIRED WAITING_USER_ANSWER MANUAL_ONLY BLOCKED DEGRADED INTERRUPTED POLICY_BLOCKED UNVERIFIED MISSING DUE FOLLOWUP_DUE SENT STOPPED NO_FILES".split(" ");
const BAD = "ACCOUNT_RESTRICTED SUBMITTED_UNVERIFIED SUBMITTING SUBMISSION_FAILED DOCUMENTS_FAILED FAILING FAILED ERROR SEND_UNCERTAIN BOUNCE ARCHIVE_FAILED".split(" ");
const WAIT = "DISCOVERED NORMALIZED SCORED TAILORING DOCUMENTS_READY SUBMIT_READY RUNNING READY OPEN SCHEDULED PENDING SENDING OUTREACH_READY".split(" ");

export const label = (code) => TEXT[code] ?? (code ? String(code).replaceAll("_", " ") : "Yok");
export const tone = (code) => (GOOD.includes(code) ? "good" : WARN.includes(code) ? "warn" : BAD.includes(code) ? "bad" : WAIT.includes(code) ? "wait" : "none");
export const options = (codes, all) => [["", all], ...codes.map((c) => [c, label(c)])];
