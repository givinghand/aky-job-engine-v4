// Side panel of the AKY V4 Chrome Extension.
// One posting at a time: everything shown belongs to `state.bundle`, and it is thrown away as soon as another page is
// read. Before a file goes onto a page or an application is recorded, the page is compared with that posting again.

import {
  fetchDocument,
  getConfig,
  getDocuments,
  getJobBundle,
  getSession,
  intakeJob,
  matchJob,
  prepareJob,
  saveConfig,
  signIn,
  signOut,
  submitApplicationResult,
} from "./api.js";
import { detectPlatform, isRestrictedPlatform } from "./extractor.js";

const $ = (id) => document.getElementById(id);

const state = {
  seq: 0, // raised by every new page or posting; a slower, older answer is dropped
  extractedJob: null,
  detectedReceipt: null,
  bundle: null,
  previous: null, // the posting left behind by a page that matched nothing
  pageUrl: "", // the address the shown posting belongs to
  confirmedUrls: new Set(),
  usedRevision: null, // the CV revision that was really saved or attached
};

function setStatus(id, text, isError = false) {
  const el = $(id);
  if (!el) return;
  el.textContent = text || "";
  el.classList.toggle("err", Boolean(isError));
}

function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === "class") node.className = v;
    else if (k.startsWith("on") && typeof v === "function") node.addEventListener(k.slice(2), v);
    else if (v !== false && v != null) node.setAttribute(k, String(v));
  }
  for (const c of children) {
    if (c == null || c === false) continue;
    node.append(typeof c === "string" ? document.createTextNode(c) : c);
  }
  return node;
}

async function activeTab() {
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  if (!tab?.id) throw new Error("NO_ACTIVE_TAB");
  return tab;
}

// Chrome gives no right to read a page from a side panel by itself: the owner allows each site once, on first use.
async function sendToTab(message) {
  const tab = await activeTab();
  if (tab.url?.startsWith("https://")) {
    const origins = [`${new URL(tab.url).origin}/*`];
    if (!(await chrome.permissions.request({ origins }))) throw new Error("Bu site için izin verilmedi.");
  }
  await chrome.scripting.executeScript({ target: { tabId: tab.id }, files: ["src/content.js"] });
  return chrome.tabs.sendMessage(tab.id, message);
}

async function refreshHeader() {
  const cfg = await getConfig();
  const session = await getSession();
  const badge = $("mode-badge");
  badge.textContent = session?.access_token ? "BAĞLI" : "OTURUM KAPALI";
  badge.className = session?.access_token ? "badge ok" : "badge";
  $("cfg-supabase-url").value = cfg.supabaseUrl || "";
  $("cfg-publishable-key").value = cfg.publishableKey || "";
  $("auth-signed-in").classList.toggle("hidden", !session?.access_token);
  $("auth-signed-out").classList.toggle("hidden", Boolean(session?.access_token));
  $("auth-user-email").textContent = session?.email || "Owner";
}

// Forgets the shown posting completely, so that nothing of it can be used for the next one.
function reset() {
  state.seq += 1;
  state.bundle = null;
  state.pageUrl = "";
  state.usedRevision = null;
  state.confirmedUrls.clear();
  $("panel-bundle").classList.add("hidden");
  $("page-guard").classList.add("hidden");
  $("btn-keep-previous").classList.add("hidden");
  for (const id of ["docs-box", "answers-box", "contacts-box", "drafts-box", "job-tags"]) $(id).replaceChildren();
  for (const id of ["fill-status", "docs-status", "result-status-msg", "receipt-banner", "page-status"]) setStatus(id, "");
  $("result-status").value = "USER_CONFIRMED";
  $("result-receipt").value = "";
  return state.seq;
}

function renderExtractedJob() {
  const j = state.extractedJob;
  if (!j) return;
  $("page-job-box").replaceChildren(
    el("strong", {}, j.title || "Başlık algılanamadı"),
    el("p", { class: "muted" }, `${j.company || "Şirket bilinmiyor"} · ${j.location || "Konum yok"} · ${j.platform}`),
    j.restricted ? el("span", { class: "badge warn" }, "Kısıtlı platform: yalnız indirme ve kopyalama") : "",
  );
  $("page-job-actions").classList.remove("hidden");
}

function showReceipt() {
  const receipt = state.detectedReceipt;
  if (!receipt?.detected || !state.bundle) return;
  // A sentence like "application received" alone is no receipt: only a real reference number preselects one.
  if (receipt.reference.startsWith("PAGE_CONFIRM:")) {
    setStatus("receipt-banner", "Sayfada başvuru onayı yazısı var; numara bulunamadı.");
  } else {
    setStatus("receipt-banner", `Makbuz algılandı: ${receipt.reference}`);
    $("result-status").value = "RECEIPT_CONFIRMED";
    $("result-receipt").value = receipt.reference;
  }
}

// Is the page in front still the shown posting? Another posting stops the action; an unrecognised page (the employer's
// own form) goes on only after the owner says that it belongs to this posting.
async function samePage() {
  const bundle = state.bundle;
  const seq = state.seq;
  if (!bundle) return false;
  const url = (await activeTab()).url || "";
  if ((url && url === state.pageUrl) || state.confirmedUrls.has(url)) return true;
  const id = url.startsWith("https://") ? await matchJob(url) : null;
  if (seq !== state.seq) return false;
  if (Number(id) === Number(bundle.job.job_id)) {
    state.confirmedUrls.add(url);
    return true;
  }
  const guard = $("page-guard");
  guard.classList.remove("hidden");
  const name = `#${bundle.job.job_id} ${bundle.job.company} · ${bundle.job.title}`;
  $("page-guard-text").textContent = id
    ? `Bu sayfa başka bir ilana (#${id}) ait. Gösterilen ilan ${name}. Bu sayfada kullanılmadı; "Sayfayı Oku" ile doğru ilanı açın.`
    : `Bu sayfa ${name} ilanı olarak tanınmadı. Bu ilanın başvuru formu olduğundan eminseniz onaylayıp işlemi yeniden yapın.`;
  const button = $("btn-confirm-page");
  button.classList.toggle("hidden", Boolean(id));
  button.textContent = `Evet, bu sayfa #${bundle.job.job_id} ilanının formu`;
  button.onclick = () => {
    state.confirmedUrls.add(url);
    guard.classList.add("hidden");
  };
  return false;
}

// Asks for the documents again at the moment of use: a new version replaces the shown one before anything is used.
async function currentDocuments() {
  const seq = state.seq;
  const shown = state.bundle?.documents;
  if (!shown) return null;
  const fresh = await getDocuments(state.bundle.job.job_id);
  if (seq !== state.seq) return null;
  if (!fresh || fresh.cv_revision !== shown.cv_revision || fresh.cover_current !== shown.cover_current
      || fresh.cover_letter_text !== shown.cover_letter_text) {
    state.bundle.documents = fresh;
    renderDocuments();
    setStatus("docs-status", "Belgeler yenilendi. Güncel sürüm gösteriliyor; lütfen tekrar tıklayın.", true);
    return null;
  }
  return fresh;
}

async function useDocument(kind) {
  const seq = state.seq;
  const docs = await currentDocuments();
  if (!docs) return null;
  const doc = docs[kind];
  if (!doc) throw new Error("Bu belge şu an hazır değil.");
  const file = await fetchDocument(docs.job_id, doc);
  if (seq !== state.seq) return null; // the owner moved on while the file was coming
  return { ...file, revision: docs.cv_revision };
}

async function downloadDoc(kind) {
  const file = await useDocument(kind);
  if (!file) return;
  const res = await chrome.runtime.sendMessage({
    type: "AKY_DOWNLOAD_FILE",
    url: `data:application/pdf;base64,${file.base64Data}`,
    filename: file.filename,
  });
  if (!res?.ok) throw new Error(res?.error || "DOWNLOAD_FAILED");
  state.usedRevision = file.revision;
  setStatus("docs-status", `İndirildi: ${file.filename}`);
}

async function uploadDoc(kind) {
  if (isRestrictedPlatform((await activeTab()).url || "")) {
    throw new Error("Bu platformda forma yükleme kapalı; dosyayı indirip kendiniz ekleyin.");
  }
  if (!(await samePage())) return;
  const file = await useDocument(kind);
  if (!file || !(await samePage())) return;
  const res = await sendToTab({
    type: "AKY_ATTACH_FILE",
    file: {
      filename: file.filename,
      base64Data: file.base64Data,
      mimeType: "application/pdf",
      kind: kind === "cv_pdf" ? "cv" : "cover_letter",
    },
  });
  if (res?.attached) {
    state.usedRevision = file.revision;
    setStatus("docs-status", `Doğrulandı: ${res.filename} (${res.inputName}) alanına yüklendi.`);
  } else {
    setStatus("docs-status", `Forma yüklenemedi (${res?.reason || "FALLBACK"}). İndirip kendiniz ekleyin: ${file.filename}`, true);
  }
}

// When the clipboard is closed to the panel, the text is shown selected for a copy by hand.
async function copyText(text, statusId, done) {
  try {
    await navigator.clipboard.writeText(text);
    setStatus(statusId, done);
  } catch {
    const box = el("textarea", { class: "copy-box", rows: "8", readonly: "readonly", "aria-label": "Kopyalanacak metin" });
    box.value = text;
    $(statusId).after(box);
    box.focus();
    box.select();
    setStatus(statusId, "Otomatik kopyalanamadı. Seçili metni Ctrl+C ile kopyalayın.", true);
  }
}

async function copyLetter() {
  const docs = await currentDocuments();
  if (docs?.cover_letter_text) await copyText(docs.cover_letter_text, "docs-status", "Ön yazı kopyalandı.");
}

const act = (fn) => () => {
  $("docs-box").parentElement.querySelectorAll(".copy-box").forEach((n) => n.remove());
  fn().catch((e) => setStatus("docs-status", e.code || e.message, true));
};

function applied() {
  return ["APPLIED_CONFIRMED", "SUBMITTED_UNVERIFIED"].includes(state.bundle?.job?.application_status);
}

function renderDocuments() {
  const docs = state.bundle.documents;
  const box = $("docs-box");
  $("btn-prepare-pack").classList.toggle("hidden", Boolean(docs?.cv_pdf));
  if (!docs?.cv_pdf) {
    box.replaceChildren(el("p", { class: "muted" }, "Belgeler henüz hazır değil. 'Paketi Hazırla' ile sıraya alın."));
    return;
  }
  const items = [];
  for (const [kind, label] of [["cv_pdf", "CV"], ["cover_letter_pdf", "Ön yazı"]]) {
    const doc = docs[kind];
    if (!doc) continue;
    items.push(
      el("div", { class: "item-box" },
        el("strong", {}, `${label}: ${doc.name} (sürüm ${docs.cv_revision})`),
        el("div", { class: "row" },
          el("button", { type: "button", "data-act": `download-${kind}`, onclick: act(() => downloadDoc(kind)) }, "İndir"),
          el("button", { type: "button", class: "ghost", "data-act": `upload-${kind}`, disabled: applied() ? "disabled" : false,
            onclick: act(() => uploadDoc(kind)) }, "Forma Yükle"),
        ),
      ),
    );
  }
  if (!docs.cover_current) {
    items.push(el("p", { class: "status err" }, "Düzenlenen ön yazının PDF'i hazırlanıyor. Eski PDF kullanılmaz."));
  }
  if (docs.cover_letter_text) {
    items.push(
      el("div", { class: "item-box" },
        el("div", { class: "row between" },
          el("strong", {}, "Ön yazı metni"),
          el("button", { type: "button", "data-act": "copy-letter", onclick: act(copyLetter) }, "Ön Yazıyı Kopyala"),
        ),
        el("pre", {}, docs.cover_letter_text),
      ),
    );
  }
  box.replaceChildren(...items);
}

function renderBundle(bundle, pageUrl) {
  state.bundle = bundle;
  state.pageUrl = pageUrl;
  const { job, answers, contacts, drafts } = bundle;
  $("panel-bundle").classList.remove("hidden");
  $("job-title").textContent = job.title || "İlan";
  $("job-meta").textContent = `${job.company || ""} · ${job.location || ""} · #${job.job_id}`;
  $("job-score").textContent = job.score != null ? String(job.score) : "—";
  $("job-tags").replaceChildren(
    el("span", { class: "badge ok" }, job.status || "OPEN"),
    applied() ? el("span", { class: "badge warn" }, `Bu ilana başvuru kayıtlı (${job.application_status}). Tekrar başvurmayın.`) : "",
    job.salary_expectation ? el("span", { class: "badge" }, `Hedef: ${job.salary_expectation}`) : "",
  );
  $("btn-fill-form").disabled = applied();
  $("btn-complete-app").disabled = job.application_status === "APPLIED_CONFIRMED";
  renderDocuments();

  const answersList = answers?.answers || [];
  $("answers-box").replaceChildren(
    ...(answersList.length
      ? answersList.map((a) =>
          el("div", { class: "item-box" },
            el("div", { class: "row between" },
              el("strong", {}, a.label || a.key),
              el("button", { type: "button", class: "ghost",
                onclick: () => copyText(String(a.value || ""), "fill-status", `Kopyalandı: ${a.label || a.key}`) }, "Kopyala"),
            ),
            el("p", { class: "muted" }, String(a.value || "")),
          ),
        )
      : [el("p", { class: "muted" }, "Bu ilan için hazır cevap kartı yok.")]),
  );
  $("contacts-box").replaceChildren(
    ...(contacts.length
      ? contacts.map((c) =>
          el("div", { class: "item-box" },
            el("strong", {}, `${c.name || "İşe Alım"} (${c.role || ""})`),
            el("p", { class: "muted" }, c.email || ""),
          ),
        )
      : [el("p", { class: "muted" }, "Doğrulanmış iletişim hedefi yok.")]),
  );
  $("drafts-box").replaceChildren(
    ...(drafts.length
      ? drafts.map((d) =>
          el("div", { class: "item-box" },
            el("div", { class: "row between" },
              el("strong", {}, d.subject || "Taslak"),
              el("button", { type: "button", class: "ghost",
                onclick: () => copyText(`${d.subject}\n\n${d.body}`, "fill-status", "E-posta taslağı kopyalandı.") }, "Taslağı Kopyala"),
            ),
            el("pre", {}, d.body || ""),
          ),
        )
      : [el("p", { class: "muted" }, "E-posta taslağı yok.")]),
  );
  showReceipt();
}

async function openJob(jobId, pageUrl, seq) {
  const bundle = await getJobBundle(jobId);
  if (seq === state.seq) renderBundle(bundle, pageUrl);
}

// Looks up the posting of this address. No match shows no posting; the one left behind can be taken back by hand.
async function matchCurrentJob(url, seq) {
  const id = url ? await matchJob(url) : null;
  if (seq !== state.seq) return;
  if (id) return openJob(id, url, seq);
  setStatus("page-status", "Bu bağlantı merkezi sistemde yok. 'Merkezi Sisteme Aktar' kullanabilirsiniz.", true);
  if (state.previous) {
    const button = $("btn-keep-previous");
    button.textContent = `Önceki ilanla devam et: #${state.previous.id} ${state.previous.title}`;
    button.classList.remove("hidden");
  }
}

const pageError = (e) => setStatus("page-status", e.code || e.message, true);

// Event bindings
$("btn-settings-toggle").addEventListener("click", () => {
  $("panel-settings").classList.toggle("hidden");
});

$("btn-save-config").addEventListener("click", async () => {
  await saveConfig({
    supabaseUrl: $("cfg-supabase-url").value,
    publishableKey: $("cfg-publishable-key").value,
  });
  await refreshHeader();
  setStatus("settings-status", "Ayarlar kaydedildi.");
});

$("btn-sign-in").addEventListener("click", async () => {
  try {
    await signIn($("auth-email").value.trim(), $("auth-password").value);
    $("auth-password").value = "";
    await refreshHeader();
    setStatus("settings-status", "Oturum açıldı.");
  } catch (err) {
    setStatus("settings-status", `Giriş hatası: ${err.code || err.message}`, true);
  }
});

$("btn-sign-out").addEventListener("click", async () => {
  reset();
  state.previous = null;
  await signOut();
  await refreshHeader();
  setStatus("settings-status", "Oturum kapatıldı.");
});

function remember() {
  if (state.bundle) {
    state.previous = { id: state.bundle.job.job_id, title: state.bundle.job.title };
  }
}

$("btn-scan-tab").addEventListener("click", async () => {
  remember();
  const seq = reset();
  state.extractedJob = null;
  state.detectedReceipt = null;
  $("page-job-actions").classList.add("hidden");
  $("page-job-box").replaceChildren("Sayfa okunuyor…");
  try {
    const res = await sendToTab({ type: "AKY_EXTRACT_JOB" });
    if (!res?.ok) throw new Error(res?.error || "EXTRACT_FAILED");
    if (seq !== state.seq) return;
    state.extractedJob = res.job;
    state.detectedReceipt = res.receipt;
    renderExtractedJob();
    await matchCurrentJob(res.job.url, seq);
  } catch (err) {
    if (seq !== state.seq) return;
    $("page-job-box").replaceChildren("Sayfa okunamadı.");
    pageError(err);
  }
});

$("btn-match-job").addEventListener("click", () => {
  remember();
  const seq = reset();
  matchCurrentJob(state.extractedJob?.url || "", seq).catch(pageError);
});

$("btn-keep-previous").addEventListener("click", () => {
  if (!state.previous) return;
  const { id } = state.previous;
  const receipt = state.detectedReceipt;
  const seq = reset();
  state.detectedReceipt = receipt;
  // its page is not this one: every action on a page asks for confirmation first
  openJob(id, "", seq).catch(pageError);
});

$("btn-intake-job").addEventListener("click", async () => {
  const job = state.extractedJob;
  if (!job) return;
  remember();
  const seq = reset();
  try {
    const out = await intakeJob({
      url: job.url,
      platform: job.platform,
      title: job.title,
      company: job.company,
      location: job.location,
      description: job.description,
      external_id: job.external_id,
    });
    if (seq !== state.seq) return;
    setStatus("page-status", out.job_id ? `İlan sistemde: #${out.job_id}` : "İlan aktarıldı; bir sonraki çalışmada işlenecek.");
    if (out.job_id) await openJob(out.job_id, job.url, seq);
  } catch (err) {
    pageError(err);
  }
});

$("btn-prepare-pack").addEventListener("click", async () => {
  if (!state.bundle) return;
  try {
    await prepareJob(state.bundle.job.job_id);
    setStatus("docs-status", "Belge hazırlığı sıraya alındı. Birkaç dakika sonra sayfayı yeniden okuyun.");
  } catch (err) {
    setStatus("docs-status", `Hazırlık hatası: ${err.code || err.message}`, true);
  }
});

$("btn-fill-form").addEventListener("click", async () => {
  if (!state.bundle?.answers) {
    setStatus("fill-status", "Doldurulacak onaylı cevap paketi yok.", true);
    return;
  }
  try {
    if (isRestrictedPlatform((await activeTab()).url || "")) {
      setStatus("fill-status", "Kısıtlı platformda form doldurma kapalı; Kopyala düğmelerini kullanın.", true);
      return;
    }
    if (!(await samePage())) return;
    const res = await sendToTab({ type: "AKY_FILL_FORM", candidateData: state.bundle.answers });
    setStatus("fill-status", `${res.filled?.length || 0} alan dolduruldu, ${res.skipped?.length || 0} alan atlandı (sizin yazdıklarınız korundu).`);
  } catch (err) {
    setStatus("fill-status", `Form doldurma hatası: ${err.code || err.message}`, true);
  }
});

$("btn-complete-app").addEventListener("click", async () => {
  if (!state.bundle) return;
  const { job, documents } = state.bundle;
  const seq = state.seq;
  const status = $("result-status").value;
  const receipt = $("result-receipt").value.trim() || null;
  try {
    if (!(await samePage())) {
      setStatus("result-status-msg", "Kaydedilmedi: önce yukarıdaki sayfa uyarısına bakın.", true);
      return;
    }
    const url = (await activeTab()).url || "";
    const platform = detectPlatform(url);
    const out = await submitApplicationResult(job.job_id, {
      platform,
      application_url: url,
      cv_revision: state.usedRevision ?? documents?.cv_revision ?? job.cv_revision ?? null,
      status,
      submitted_at: new Date().toISOString(),
      receipt,
      idempotency_key: `ext:${job.job_id}:${platform}:${status}`,
    });
    if (seq !== state.seq) return;
    setStatus(
      "result-status-msg",
      out.duplicate
        ? "Bu sonuç zaten kaydedilmişti; ikinci kez gönderilmedi."
        : `#${job.job_id} için sonuç kaydedildi (${out.application_status || status})${out.followup ? ` · Takip: ${out.followup}` : ""}.`,
    );
    if (["USER_CONFIRMED", "RECEIPT_CONFIRMED", "SUBMITTED_UNVERIFIED"].includes(status)) {
      job.application_status = out.application_status || status;
      $("btn-fill-form").disabled = true;
      renderDocuments();
    }
  } catch (err) {
    if (seq === state.seq) setStatus("result-status-msg", `Sonuç kaydedilemedi: ${err.code || err.message}`, true);
  }
});

// Another tab or another address in front: say so before the owner uses the shown posting there.
async function pageChanged() {
  if (!state.bundle) return;
  const url = (await activeTab().catch(() => null))?.url || "";
  $("page-guard").classList.add("hidden");
  if (url !== state.pageUrl && !state.confirmedUrls.has(url)) {
    setStatus("page-status", `Sayfa değişti. Aşağıdaki belgeler #${state.bundle.job.job_id} ilanınındır; yeni ilan için "Sayfayı Oku".`, true);
  } else {
    setStatus("page-status", "");
  }
}
chrome.tabs.onActivated.addListener(() => pageChanged());
chrome.tabs.onUpdated.addListener((_id, change, tab) => {
  if (change.url && tab.active) pageChanged();
});

refreshHeader().catch(() => {});
