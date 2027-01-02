// Side Panel controller for AKY V4 Chrome Extension.
// Coordinates page job recognition, central matching/intake, pre-built V18 CV/Cover Letter delivery,
// safe user-triggered form filling, copy cards, and idempotent application-result reporting.

import {
  getConfig,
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

const $ = (id) => document.getElementById(id);

const state = {
  tabId: null,
  extractedJob: null,
  detectedReceipt: null,
  bundle: null,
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
  state.tabId = tab.id;
  return tab;
}

async function sendToTab(message) {
  const tab = await activeTab();
  await chrome.scripting.executeScript({ target: { tabId: tab.id }, files: ["src/content.js"] });
  return chrome.tabs.sendMessage(tab.id, message);
}

async function refreshHeader() {
  const cfg = await getConfig();
  const session = await getSession();
  const badge = $("mode-badge");
  if (cfg.mockMode) {
    badge.textContent = "MOCK MODU";
    badge.className = "badge warn";
  } else if (session?.access_token) {
    badge.textContent = "BAĞLI";
    badge.className = "badge ok";
  } else {
    badge.textContent = "OTURUM KAPALI";
    badge.className = "badge";
  }
  $("cfg-supabase-url").value = cfg.supabaseUrl || "";
  $("cfg-publishable-key").value = cfg.publishableKey || "";
  $("cfg-bridge-url").value = cfg.bridgeUrl || "";
  $("cfg-mock-mode").checked = Boolean(cfg.mockMode);
  $("auth-signed-in").classList.toggle("hidden", !session?.access_token);
  $("auth-signed-out").classList.toggle("hidden", Boolean(session?.access_token));
  $("auth-user-email").textContent = session?.email || "Owner";
}

function renderExtractedJob() {
  const j = state.extractedJob;
  if (!j) return;
  const box = $("page-job-box");
  box.replaceChildren(
    el("strong", {}, j.title || "Başlık algılanamadı"),
    el("p", { class: "muted" }, `${j.company || "Şirket bilinmiyor"} · ${j.location || "Konum yok"} · ${j.platform}`),
    j.restricted && el("span", { class: "badge warn" }, "Kısıtlı platform — cevap kartları ve tek tık kopyalama modu"),
  );
  $("page-job-actions").classList.remove("hidden");
  if (state.detectedReceipt?.detected) {
    setStatus("receipt-banner", `Makbuz algılandı: ${state.detectedReceipt.reference}`);
    $("result-status").value = "RECEIPT_CONFIRMED";
    $("result-receipt").value = state.detectedReceipt.reference;
  }
}

// The file must be the open posting's own: its path carries the posting number and its bytes the recorded fingerprint.
async function checkedBytes(doc) {
  const jobId = state.bundle?.documents?.job_id;
  if (doc.path && !doc.path.startsWith(`jobs/${Number(jobId)}/`)) throw new Error("Belge bu ilana ait değil; kullanılmadı.");
  const resp = await fetch(doc.url, { cache: "no-store" });
  if (!resp.ok) throw new Error("Belge indirilemedi.");
  const bytes = new Uint8Array(await resp.arrayBuffer());
  if (doc.sha256) {
    const digest = new Uint8Array(await crypto.subtle.digest("SHA-256", bytes));
    const got = [...digest].map((b) => b.toString(16).padStart(2, "0")).join("");
    if (got !== doc.sha256) throw new Error("Bu ilanın belgesi doğrulanamadı; kullanılmadı.");
  }
  let bin = "";
  for (let i = 0; i < bytes.length; i += 0x8000) bin += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
  return btoa(bin);
}

async function downloadDoc(doc) {
  if (!doc?.url) return;
  const data = await checkedBytes(doc);
  const res = await chrome.runtime.sendMessage({
    type: "AKY_DOWNLOAD_FILE",
    url: doc.path ? `data:application/pdf;base64,${data}` : doc.url,
    filename: doc.filename || "AKY_V18_Document.pdf",
  });
  if (!res?.ok) throw new Error(res?.error || "DOWNLOAD_FAILED");
}

async function tryUploadDoc(doc, kind) {
  if (!doc?.url) return;
  setStatus("fill-status", `${doc.filename} yükleniyor...`);
  const base64Data = await checkedBytes(doc);
  const res = await sendToTab({
    type: "AKY_ATTACH_FILE",
    file: { filename: doc.filename, base64Data, mimeType: "application/pdf", kind },
  });
  if (res?.attached) {
    setStatus("fill-status", `Doğrulandı: ${res.filename} (${res.inputName}) alanına yüklendi.`);
  } else {
    setStatus("fill-status", `Doğrudan yükleme desteklenmedi (${res?.reason || "FALLBACK"}). Tek tıkla indirip yükleyin: ${doc.filename}`, true);
  }
}

function renderBundle(bundle) {
  state.bundle = bundle;
  const { job, documents, answers, contacts, drafts, backendMode } = bundle;
  $("panel-bundle").classList.remove("hidden");
  $("job-title").textContent = job.title || "İlan";
  $("job-meta").textContent = `${job.company || ""} · ${job.location || ""} · #${job.job_id}`;
  $("job-score").textContent = job.score != null ? String(job.score) : "—";

  const tags = $("job-tags");
  tags.replaceChildren(
    el("span", { class: "badge ok" }, job.status || "OPEN"),
    el("span", { class: "badge" }, backendMode || "LIVE"),
    (job.salary_expectation || job.salary_target) && el("span", { class: "badge" }, `Hedef: ${job.salary_expectation || job.salary_target}`),
  );
  $("job-research").textContent = job.company_research?.summary
    ? `${job.company_research.sector || ""}: ${job.company_research.summary}`
    : "";

  // V18 Documents: NEVER auto-trigger prepare on open; only show Prepare button if missing or stale.
  const docsBox = $("docs-box");
  const needsPrepare = !documents?.ready || documents?.stale;
  $("btn-prepare-pack").classList.toggle("hidden", !needsPrepare);
  if (needsPrepare) {
    docsBox.replaceChildren(el("p", { class: "muted" }, "V18 paketi henüz hazır veya güncel değil. Yalnız gerektiğinde 'Paketi Hazırla' düğmesine basın."));
  } else {
    const items = [];
    for (const [kind, label, doc] of [
      ["cv", "V18 CV", documents.cv_pdf],
      ["cover_letter", "Ön Yazı", documents.cover_letter_pdf],
    ]) {
      if (!doc) continue;
      items.push(
        el("div", { class: "item-box" },
          el("strong", {}, `${label}: ${doc.filename}`),
          el("div", { class: "row" },
            el("button", { type: "button", onclick: () => downloadDoc(doc).catch((e) => setStatus("fill-status", e.message, true)) }, "Tek Tık İndir"),
            !state.extractedJob?.restricted && el("button", { type: "button", class: "ghost", onclick: () => tryUploadDoc(doc, kind).catch((e) => setStatus("fill-status", e.message, true)) }, "Forma Yükle"),
          ),
        ),
      );
    }
    if (documents.cover_letter_text) {
      items.push(
        el("div", { class: "item-box" },
          el("div", { class: "row between" },
            el("strong", {}, "Ön yazı metni"),
            el("button", {
              type: "button",
              class: "ghost",
              onclick: async () => {
                await navigator.clipboard.writeText(documents.cover_letter_text);
                setStatus("fill-status", "Ön yazı kopyalandı.");
              },
            }, "Ön Yazıyı Kopyala"),
          ),
          el("pre", {}, documents.cover_letter_text),
        ),
      );
    }
    docsBox.replaceChildren(...(items.length ? items : [el("p", { class: "muted" }, "İndirilebilir belge bağlantısı yok.")]));
  }

  // Answers & Copy Cards
  const ansBox = $("answers-box");
  const ansList = answers?.answers || [];
  ansBox.replaceChildren(
    ...(ansList.length
      ? ansList.map((a) =>
          el("div", { class: "item-box" },
            el("div", { class: "row between" },
              el("strong", {}, a.label || a.key),
              el("button", {
                type: "button",
                class: "ghost",
                onclick: async () => {
                  await navigator.clipboard.writeText(String(a.value || ""));
                  setStatus("fill-status", `Kopyalandı: ${a.label || a.key}`);
                },
              }, "Kopyala"),
            ),
            el("p", { class: "muted" }, String(a.value || "")),
          ),
        )
      : [el("p", { class: "muted" }, "Bu ilan için hazır cevap kartı yok.")]),
  );

  // Contacts
  const contactsBox = $("contacts-box");
  contactsBox.replaceChildren(
    ...(contacts.length
      ? contacts.map((c) =>
          el("div", { class: "item-box" },
            el("strong", {}, `${c.name || "İşe Alım"} (${c.role || ""})`),
            el("p", { class: "muted" }, `${c.email || ""} · ${c.verification_status || ""}`),
          ),
        )
      : [el("p", { class: "muted" }, "Doğrulanmış iletişim hedefi yok.")]),
  );

  // Drafts
  const draftsBox = $("drafts-box");
  draftsBox.replaceChildren(
    ...(drafts.length
      ? drafts.map((d) =>
          el("div", { class: "item-box" },
            el("div", { class: "row between" },
              el("strong", {}, d.subject || "Taslak"),
              el("button", {
                type: "button",
                class: "ghost",
                onclick: async () => {
                  await navigator.clipboard.writeText(`${d.subject}\n\n${d.body}`);
                  setStatus("fill-status", "E-posta taslağı kopyalandı.");
                },
              }, "Taslağı Kopyala"),
            ),
            el("pre", {}, d.body || ""),
          ),
        )
      : [el("p", { class: "muted" }, "E-posta taslağı yok.")]),
  );
}

async function matchCurrentJob() {
  const url = state.extractedJob?.url || "";
  const id = url ? await matchJob(url) : null;
  if (!id) {
    setStatus("fill-status", "Bu bağlantı merkezi sistemde yok. 'Merkezi Sisteme Aktar' kullanabilirsiniz.", true);
    return;
  }
  renderBundle(await getJobBundle(id));
}

// Event bindings
$("btn-settings-toggle").addEventListener("click", () => {
  $("panel-settings").classList.toggle("hidden");
});

$("btn-save-config").addEventListener("click", async () => {
  await saveConfig({
    supabaseUrl: $("cfg-supabase-url").value,
    publishableKey: $("cfg-publishable-key").value,
    bridgeUrl: $("cfg-bridge-url").value,
    mockMode: $("cfg-mock-mode").checked,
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
  await signOut();
  await refreshHeader();
  setStatus("settings-status", "Oturum kapatıldı.");
});

$("btn-scan-tab").addEventListener("click", async () => {
  try {
    const res = await sendToTab({ type: "AKY_EXTRACT_JOB" });
    if (!res?.ok) throw new Error(res?.error || "EXTRACT_FAILED");
    state.extractedJob = res.job;
    state.detectedReceipt = res.receipt;
    renderExtractedJob();
    await matchCurrentJob().catch(() => {});
  } catch (err) {
    setStatus("fill-status", `Sayfa okunamadı: ${err.message}`, true);
  }
});

$("btn-match-job").addEventListener("click", () => {
  matchCurrentJob().catch((e) => setStatus("fill-status", e.message, true));
});

$("btn-intake-job").addEventListener("click", async () => {
  if (!state.extractedJob) return;
  try {
    const out = await intakeJob({
      url: state.extractedJob.url,
      platform: state.extractedJob.platform,
      title: state.extractedJob.title,
      company: state.extractedJob.company,
      location: state.extractedJob.location,
      description: state.extractedJob.description,
      external_id: state.extractedJob.external_id,
    });
    setStatus("fill-status", `İlan aktarıldı (#${out.job_id || "OK"}).`);
    if (out.job_id) renderBundle(await getJobBundle(out.job_id));
  } catch (err) {
    setStatus("fill-status", `Aktarım hatası: ${err.code || err.message}`, true);
  }
});

$("btn-prepare-pack").addEventListener("click", async () => {
  if (!state.bundle?.job?.job_id) return;
  try {
    await prepareJob(state.bundle.job.job_id);
    setStatus("fill-status", "V18 belge hazırlığı kuyruğa alındı.");
  } catch (err) {
    setStatus("fill-status", `Hazırlık hatası: ${err.code || err.message}`, true);
  }
});

$("btn-fill-form").addEventListener("click", async () => {
  if (!state.bundle?.answers) {
    setStatus("fill-status", "Doldurulacak onaylı cevap paketi yok.", true);
    return;
  }
  if (state.extractedJob?.restricted) {
    setStatus("fill-status", "Kısıtlı platformda otomatik form doldurma kapalıdır; yukarıdaki Kopyala düğmelerini kullanın.", true);
    return;
  }
  try {
    const res = await sendToTab({ type: "AKY_FILL_FORM", candidateData: state.bundle.answers });
    setStatus("fill-status", `${res.filled?.length || 0} alan dolduruldu, ${res.skipped?.length || 0} alan atlandı (kullanıcı düzenlemeleri korundu).`);
  } catch (err) {
    setStatus("fill-status", `Form doldurma hatası: ${err.message}`, true);
  }
});

$("btn-complete-app").addEventListener("click", async () => {
  if (!state.bundle?.job?.job_id) return;
  const status = $("result-status").value;
  const receiptVal = $("result-receipt").value.trim() || state.detectedReceipt?.reference || null;
  const jobId = state.bundle.job.job_id;
  const platform = state.extractedJob?.platform || state.bundle.job.platform || "company_site";
  const idempotencyKey = `ext:${jobId}:${platform}:${status}`;

  try {
    const out = await submitApplicationResult(jobId, {
      application_id: state.bundle.job.application_id,
      platform,
      application_url: state.extractedJob?.url || state.bundle.job.apply_url || "",
      cv_revision: state.bundle.documents?.cv_revision ?? state.bundle.job.cv_revision ?? null,
      status,
      submitted_at: new Date().toISOString(),
      confirmation_type: receiptVal ? "RECEIPT" : "MANUAL_BUTTON",
      receipt: receiptVal,
      idempotency_key: idempotencyKey,
    });
    setStatus(
      "result-status-msg",
      out.duplicate
        ? `Bu sonuç zaten kaydedildi (${idempotencyKey}); mükerrer bildirim gönderilmedi.`
        : `Başvuru sonucu kaydedildi (${out.application_status || status})${out.followup ? ` · Takip: ${out.followup}` : ""}.`,
    );
  } catch (err) {
    setStatus("result-status-msg", `Sonuç aktarımı hatası: ${err.code || err.message}`, true);
  }
});

refreshHeader().catch(() => {});
