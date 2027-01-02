// Owner-authenticated API client of the AKY V4 Chrome Extension (docs/ASSISTANT_API.md).
// There is no fallback source and no sample data: a document either is the open posting's current, unchanged file or
// it is not used at all.

import { ENDPOINTS } from "./contract.js";

const CONFIG_KEY = "aky_ext_config";
const SESSION_KEY = "aky_ext_session";
const RESULTS_LOG_KEY = "aky_ext_submitted_results";
const DASHBOARD_CONFIG_URL = "https://givinghand.github.io/aky-job-engine-v4/js/config.js";

export class AssistantApiError extends Error {
  constructor(code, status = 0) {
    super(code);
    this.code = code;
    this.status = status;
  }
}

export async function fetchPublishedConfig() {
  const r = await fetch(DASHBOARD_CONFIG_URL, { cache: "no-store", credentials: "omit" });
  if (!r.ok) throw new AssistantApiError(`CONFIG_HTTP_${r.status}`, r.status);
  const text = await r.text();
  const urlMatch = text.match(/SUPABASE_URL\s*=\s*["'](https:\/\/[^"']+)["']/);
  const keyMatch = text.match(/PUBLISHABLE_KEY\s*=\s*["']([^"']+)["']/);
  if (!urlMatch || !keyMatch) throw new AssistantApiError("CONFIG_PARSE_FAILED");
  return { supabaseUrl: urlMatch[1].replace(/\/+$/, ""), publishableKey: keyMatch[1] };
}

export async function getConfig() {
  const res = await chrome.storage.local.get(CONFIG_KEY);
  const cfg = {
    supabaseUrl: "",
    publishableKey: "",
    ...(res[CONFIG_KEY] || {}),
  };
  if (!cfg.supabaseUrl || !cfg.publishableKey) {
    try {
      const pub = await fetchPublishedConfig();
      const merged = { ...cfg, ...pub };
      await chrome.storage.local.set({ [CONFIG_KEY]: merged });
      return merged;
    } catch {
      /* offline or custom deployment: user can enter settings manually */
    }
  }
  return cfg;
}

export async function saveConfig(partial) {
  const current = await getConfig();
  const next = {
    supabaseUrl: (partial.supabaseUrl ?? current.supabaseUrl ?? "").trim().replace(/\/+$/, ""),
    publishableKey: (partial.publishableKey ?? current.publishableKey ?? "").trim(),
  };
  await chrome.storage.local.set({ [CONFIG_KEY]: next });
  return next;
}

export async function getSession() {
  const res = await chrome.storage.session.get(SESSION_KEY);
  return res[SESSION_KEY] || null;
}

async function saveSession(data) {
  const session = {
    access_token: data.access_token,
    refresh_token: data.refresh_token,
    expires_at: Date.now() + Number(data.expires_in || 3600) * 1000,
    email: data.user?.email || "",
  };
  await chrome.storage.session.set({ [SESSION_KEY]: session });
  return session;
}

export async function signOut() {
  const cfg = await getConfig();
  const session = await getSession();
  await chrome.storage.session.remove(SESSION_KEY);
  if (session?.access_token && cfg.supabaseUrl && cfg.publishableKey) {
    await fetch(`${cfg.supabaseUrl}/auth/v1/logout?scope=local`, {
      method: "POST",
      headers: {
        apikey: cfg.publishableKey,
        authorization: `Bearer ${session.access_token}`,
      },
      cache: "no-store",
      credentials: "omit",
    }).catch(() => {});
  }
}

export async function signIn(email, password) {
  const cfg = await getConfig();
  if (!cfg.supabaseUrl || !cfg.publishableKey) {
    throw new AssistantApiError("CONFIG_REQUIRED");
  }
  const r = await fetch(`${cfg.supabaseUrl}/auth/v1/token?grant_type=password`, {
    method: "POST",
    headers: { apikey: cfg.publishableKey, "content-type": "application/json" },
    body: JSON.stringify({ email, password }),
    cache: "no-store",
    credentials: "omit",
    referrerPolicy: "no-referrer",
  });
  const payload = await r.json().catch(() => ({}));
  if (!r.ok) {
    throw new AssistantApiError(payload?.error_code || payload?.msg || `HTTP_${r.status}`, r.status);
  }
  return saveSession(payload);
}

async function validToken(forceRefresh = false) {
  const cfg = await getConfig();
  const session = await getSession();
  if (!session?.access_token) throw new AssistantApiError("SIGNED_OUT", 401);
  if (!forceRefresh && session.expires_at - Date.now() > 60_000) {
    return session.access_token;
  }
  const r = await fetch(`${cfg.supabaseUrl}/auth/v1/token?grant_type=refresh_token`, {
    method: "POST",
    headers: { apikey: cfg.publishableKey, "content-type": "application/json" },
    body: JSON.stringify({ refresh_token: session.refresh_token }),
    cache: "no-store",
    credentials: "omit",
  });
  const payload = await r.json().catch(() => ({}));
  if (!r.ok) {
    await chrome.storage.session.remove(SESSION_KEY);
    throw new AssistantApiError("SIGNED_OUT", 401);
  }
  const refreshed = await saveSession(payload);
  return refreshed.access_token;
}

async function supabaseFetch(method, path, body) {
  const cfg = await getConfig();
  if (!cfg.supabaseUrl || !cfg.publishableKey) throw new AssistantApiError("CONFIG_REQUIRED");

  const exec = async (token) => {
    const r = await fetch(`${cfg.supabaseUrl}${path}`, {
      method,
      headers: {
        apikey: cfg.publishableKey,
        "content-type": "application/json",
        authorization: `Bearer ${token}`,
      },
      body: body === undefined ? undefined : JSON.stringify(body),
      cache: "no-store",
      credentials: "omit",
      referrerPolicy: "no-referrer",
      signal: AbortSignal.timeout(20_000),
    });
    const text = await r.text();
    let json = null;
    try {
      json = text ? JSON.parse(text) : null;
    } catch {
      /* non-JSON response */
    }
    if (!r.ok) {
      throw new AssistantApiError(json?.error || json?.error_code || json?.message || `HTTP_${r.status}`, r.status);
    }
    return json;
  };

  try {
    return await exec(await validToken(false));
  } catch (err) {
    if (err?.status === 401 && err?.code !== "SIGNED_OUT") {
      return exec(await validToken(true));
    }
    throw err;
  }
}

// Primary contract RPC from docs/ASSISTANT_API.md: POST /rest/v1/rpc/aky_assistant
export async function assistantRpc(method, path, body = {}) {
  const envelope = await supabaseFetch("POST", "/rest/v1/rpc/aky_assistant", {
    p_method: method,
    p_path: path,
    p_body: body,
  });
  const status = Number(envelope?.status ?? 200);
  if (status >= 400) {
    throw new AssistantApiError(envelope?.body?.error || `HTTP_${status}`, status);
  }
  return envelope?.body ?? envelope;
}

async function signedStorageUrl(bucket, storagePath) {
  const cfg = await getConfig();
  const out = await supabaseFetch("POST", `/storage/v1/object/sign/${bucket}/${storagePath}`, { expiresIn: 120 });
  return out?.signedURL ? `${cfg.supabaseUrl}/storage/v1${out.signedURL}` : null;
}

function mapIntakeSource(platform) {
  if (platform === "linkedin" || platform === "kariyer.net" || platform === "company_site") return platform;
  return "other";
}

// The posting of this very address, or none. A guess would put another posting's CV on the form.
export async function matchJob(url) {
  return (await assistantRpc("GET", ENDPOINTS.match(), { url })).job_id ?? null;
}

export async function intakeJob(payload) {
  return assistantRpc("POST", ENDPOINTS.intake(), {
    url: payload.url,
    title: payload.title,
    employer: payload.company || payload.employer || "Unknown",
    apply_url: payload.apply_url || payload.url,
    location: payload.location || "",
    full_text: payload.description || payload.full_text || "",
    source: mapIntakeSource(payload.platform),
    requisition_id: payload.external_id || "",
  });
}

const NOT_VERIFIED = "Bu ilanın belgesi doğrulanamadı; kullanılmadı.";

// The current documents of one posting. An answer about another posting is refused.
export async function getDocuments(jobId) {
  let out;
  try {
    out = await assistantRpc("GET", ENDPOINTS.documents(jobId));
  } catch (err) {
    if (err.code === "NOT_READY") return null;
    throw err;
  }
  if (Number(out.job_id) !== Number(jobId)) throw new AssistantApiError(NOT_VERIFIED);
  const pick = (kind) => (out.documents || []).find((d) => d.kind === kind) || null;
  return {
    job_id: Number(jobId),
    cv_revision: out.cv_revision,
    cv_pdf: pick("cv_pdf"),
    cover_letter_pdf: pick("cover_letter_pdf"),
    cover_letter_text: out.cover_letter_text || "",
    // false while the PDF of an edited letter is still being made
    cover_current: out.cover_current !== false,
  };
}

// The bytes of one document, only when they are this posting's file and carry the recorded fingerprint.
export async function fetchDocument(jobId, doc) {
  const path = String(doc?.path || "");
  if (!path.startsWith(`jobs/${Number(jobId)}/`) || !path.endsWith(".pdf") || path.includes("..") || !doc.sha256) {
    throw new AssistantApiError(NOT_VERIFIED);
  }
  const url = await signedStorageUrl(doc.bucket || "aky-private", path);
  if (!url) throw new AssistantApiError("Belge indirilemedi.");
  const resp = await fetch(url, { cache: "no-store", credentials: "omit" });
  if (!resp.ok) throw new AssistantApiError("Belge indirilemedi.", resp.status);
  const bytes = new Uint8Array(await resp.arrayBuffer());
  const digest = new Uint8Array(await crypto.subtle.digest("SHA-256", bytes));
  const got = [...digest].map((b) => b.toString(16).padStart(2, "0")).join("");
  if (got !== doc.sha256 || String.fromCharCode(...bytes.subarray(0, 5)) !== "%PDF-") {
    throw new AssistantApiError(NOT_VERIFIED);
  }
  let bin = "";
  for (let i = 0; i < bytes.length; i += 0x8000) bin += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
  return { filename: path.split("/").pop(), base64Data: btoa(bin) };
}

export async function getJobBundle(jobId) {
  const [job, documents, rawAnswers, rawContacts, rawDrafts] = await Promise.all([
    assistantRpc("GET", ENDPOINTS.job(jobId)),
    getDocuments(jobId),
    assistantRpc("GET", ENDPOINTS.answers(jobId)).catch(() => null),
    assistantRpc("GET", ENDPOINTS.contacts(jobId)).catch(() => ({ contacts: [] })),
    assistantRpc("GET", ENDPOINTS.drafts(jobId)).catch(() => ({ drafts: [] })),
  ]);
  if (Number(job.job_id) !== Number(jobId)) throw new AssistantApiError(NOT_VERIFIED);

  // Normalize { salary_expectation, answers: { key: value } } into a card list
  const answers = Object.entries(rawAnswers?.answers || {}).map(([key, value]) => ({
    key,
    label: key.replace(/_/g, " "),
    value,
  }));
  if (rawAnswers?.salary_expectation && !rawAnswers?.answers?.salary_expectation) {
    answers.unshift({ key: "salary_expectation", label: "Maaş beklentisi", value: rawAnswers.salary_expectation });
  }
  return {
    job,
    documents,
    answers: { job_id: Number(jobId), profile: rawAnswers?.profile || {}, answers },
    contacts: rawContacts?.contacts || [],
    drafts: rawDrafts?.drafts || [],
  };
}

export async function prepareJob(jobId) {
  return assistantRpc("POST", ENDPOINTS.prepare(jobId), {});
}

export async function submitApplicationResult(jobId, result) {
  const cfg = await getConfig();
  const payload = {
    // Claude's docs/ASSISTANT_API.md contract fields:
    result: result.status,
    platform: result.platform || "company_site",
    cv_revision: result.cv_revision ?? null,
    receipt_id: result.receipt || null,
    applied_at: result.submitted_at || new Date().toISOString(),
    // Extended metadata fields:
    job_id: Number(jobId),
    application_id: result.application_id ?? null,
    application_url: result.application_url || "",
    confirmation_type: result.confirmation_type || (result.receipt ? "RECEIPT" : "MANUAL_BUTTON"),
    idempotency_key: result.idempotency_key,
  };

  const stored = await chrome.storage.session.get(RESULTS_LOG_KEY);
  const sentMap = stored[RESULTS_LOG_KEY] || {};
  if (sentMap[payload.idempotency_key]) {
    return { duplicate: true, ...sentMap[payload.idempotency_key] };
  }

  const response = await assistantRpc("POST", ENDPOINTS.applicationResult(jobId), payload);
  sentMap[payload.idempotency_key] = response;
  await chrome.storage.session.set({ [RESULTS_LOG_KEY]: sentMap });
  return response;
}
