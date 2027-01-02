// Owner-authenticated API client for AKY V4 Chrome Extension.
// Aligned with docs/ASSISTANT_API.md (PR #33):
// - Reads public SUPABASE_URL & PUBLISHABLE_KEY from published Dashboard js/config.js (or user settings).
// - Authenticates via existing Dashboard owner Supabase Auth (short-lived JWT in chrome.storage.session).
// - Calls POST {SUPABASE_URL}/rest/v1/rpc/aky_assistant with { p_method, p_path, p_body }.
// - Signs private V18 document downloads via /storage/v1/object/sign/{bucket}/{path}.
// - Falls back gracefully to aky_dashboard RPC if aky_assistant is not yet deployed, and supports Mock mode.

import { ENDPOINTS, MOCK_FIXTURES } from "./contract.js";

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
    mockMode: false,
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
    ...current,
    ...partial,
    supabaseUrl: (partial.supabaseUrl ?? current.supabaseUrl ?? "").trim().replace(/\/+$/, ""),
    publishableKey: (partial.publishableKey ?? current.publishableKey ?? "").trim(),
    mockMode: Boolean(partial.mockMode ?? current.mockMode),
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

async function dashboardRpc(view, args = {}) {
  const out = await supabaseFetch("POST", "/rest/v1/rpc/aky_dashboard", { p_view: view, p_args: args });
  return out?.data ?? out;
}

async function signedStorageUrl(bucket, storagePath) {
  if (!bucket || !storagePath) return null;
  const cfg = await getConfig();
  const out = await supabaseFetch("POST", `/storage/v1/object/sign/${bucket}/${storagePath}`, { expiresIn: 120 });
  return out?.signedURL ? `${cfg.supabaseUrl}/storage/v1${out.signedURL}` : null;
}

function mapIntakeSource(platform) {
  if (platform === "linkedin" || platform === "kariyer.net" || platform === "company_site") return platform;
  return "other";
}

export async function listJobs(query = "") {
  const cfg = await getConfig();
  if (cfg.mockMode) return MOCK_FIXTURES.jobs;
  try {
    const body = query ? { q: query, limit: 25 } : { limit: 25 };
    const out = await assistantRpc("GET", ENDPOINTS.jobs(), body);
    return out?.items || [];
  } catch (err) {
    if (err.status === 404 || err.status === 405) {
      const d = await dashboardRpc("jobs", query ? { q: query } : {});
      return (d?.rows || []).map((r) => ({
        job_id: r.id,
        title: r.title,
        company: r.company,
        location: r.location,
        score: r.score,
        status: r.status,
        source: r.source,
      }));
    }
    throw err;
  }
}

// The posting of this very address, or none. A guess would put another posting's CV on the form.
export async function matchJob(url) {
  const cfg = await getConfig();
  if (cfg.mockMode) return MOCK_FIXTURES.jobs.find((j) => j.url === url || j.apply_url === url)?.job_id ?? null;
  return (await assistantRpc("GET", ENDPOINTS.match(), { url })).job_id ?? null;
}

export async function intakeJob(payload) {
  const cfg = await getConfig();
  const reqBody = {
    url: payload.url,
    title: payload.title,
    employer: payload.company || payload.employer || "Unknown",
    apply_url: payload.apply_url || payload.url,
    location: payload.location || "",
    full_text: payload.description || payload.full_text || "",
    source: mapIntakeSource(payload.platform),
    requisition_id: payload.external_id || "",
  };
  if (cfg.mockMode) {
    return { state: "ACCEPTED", intake_id: 901, job_id: 101 };
  }
  return assistantRpc("POST", ENDPOINTS.intake(), reqBody);
}

export async function getJobBundle(jobId) {
  const cfg = await getConfig();
  if (cfg.mockMode) {
    const job = MOCK_FIXTURES.jobs.find((j) => String(j.job_id) === String(jobId)) || MOCK_FIXTURES.jobs[0];
    return {
      job,
      documents: MOCK_FIXTURES.documents[job.job_id] || null,
      answers: MOCK_FIXTURES.answers[job.job_id] || null,
      contacts: MOCK_FIXTURES.contacts[job.job_id] || [],
      drafts: MOCK_FIXTURES.drafts[job.job_id] || [],
      backendMode: "MOCK",
    };
  }
  try {
    const [job, rawDocs, rawAnswers, rawContacts, rawDrafts] = await Promise.all([
      assistantRpc("GET", ENDPOINTS.job(jobId)),
      assistantRpc("GET", ENDPOINTS.documents(jobId)).catch(() => null),
      assistantRpc("GET", ENDPOINTS.answers(jobId)).catch(() => null),
      assistantRpc("GET", ENDPOINTS.contacts(jobId)).catch(() => ({ contacts: [] })),
      assistantRpc("GET", ENDPOINTS.drafts(jobId)).catch(() => ({ drafts: [] })),
    ]);

    // Resolve short-lived signed URLs for each document in rawDocs.documents
    let documents = { job_id: jobId, ready: false, stale: true };
    if (rawDocs?.documents?.length) {
      const resolved = await Promise.all(
        rawDocs.documents.map(async (d) => ({
          ...d,
          filename: d.name || d.path?.split("/").pop(),
          url: await signedStorageUrl(d.bucket || "aky-private", d.path).catch(() => null),
        })),
      );
      const pdfs = resolved.filter((d) => (d.path || d.name || "").endsWith(".pdf"));
      const cvDoc = pdfs.find((d) => d.kind === "cv_pdf") || pdfs[0] || resolved[0];
      const clDoc = pdfs.find((d) => d.kind === "cover_letter_pdf") || null;
      documents = {
        job_id: jobId,
        cv_revision: rawDocs.cv_revision ?? job?.cv_revision ?? null,
        ready: Boolean(job?.documents_ready ?? resolved.length > 0),
        stale: job?.preparation_status === "NEEDS_TEXT",
        cv_pdf: cvDoc || null,
        cover_letter_pdf: clDoc || null,
        cover_letter_text: rawDocs.cover_letter_text || "",
      };
    }

    // Normalize { salary_expectation, answers: { key: value } } into card list
    const answerEntries = Object.entries(rawAnswers?.answers || {}).map(([key, value]) => ({
      key,
      label: key.replace(/_/g, " "),
      value,
    }));
    if (rawAnswers?.salary_expectation && !rawAnswers?.answers?.salary_expectation) {
      answerEntries.unshift({
        key: "salary_expectation",
        label: "Maaş beklentisi",
        value: rawAnswers.salary_expectation,
      });
    }

    return {
      job,
      documents,
      answers: { job_id: jobId, profile: rawAnswers?.profile || {}, answers: answerEntries },
      contacts: rawContacts?.contacts || [],
      drafts: rawDrafts?.drafts || [],
      backendMode: "AKY_ASSISTANT_V4",
    };
  } catch (err) {
    if (err.status !== 404 && err.status !== 405) throw err;
    const d = await dashboardRpc("job", { id: Number(jobId) });
    if (!d) throw new AssistantApiError("JOB_NOT_FOUND", 404);
    const latestPack = (d.packs || [])[0] || null;
    const cvUrl = latestPack?.cv_pdf ? await signedStorageUrl("aky-private", latestPack.cv_pdf).catch(() => null) : null;
    const clUrl = latestPack?.cover_letter_pdf
      ? await signedStorageUrl("aky-private", latestPack.cover_letter_pdf).catch(() => null)
      : null;
    return {
      job: {
        job_id: d.id,
        application_id: d.applications?.[0]?.id ?? null,
        title: d.title,
        company: d.company,
        location: d.location,
        url: d.url,
        apply_url: d.apply_url,
        score: d.score?.total ?? null,
        status: d.status,
        documents_ready: Boolean(latestPack),
        cv_revision: latestPack?.version ?? null,
        salary_target: d.score?.parts?.salary_target ?? null,
      },
      documents: latestPack
        ? {
            job_id: d.id,
            cv_revision: latestPack.version,
            ready: true,
            stale: false,
            cv_pdf: cvUrl ? { filename: latestPack.cv_pdf.split("/").pop(), url: cvUrl } : null,
            cover_letter_pdf: clUrl ? { filename: latestPack.cover_letter_pdf.split("/").pop(), url: clUrl } : null,
          }
        : { job_id: d.id, ready: false, stale: true },
      answers: d.salary_expectation
        ? {
            job_id: d.id,
            profile: {},
            answers: [
              {
                key: "salary_expectation",
                label: `Maaş beklentisi (${d.salary_expectation.scope})`,
                value: d.salary_expectation.value,
              },
            ],
          }
        : null,
      contacts: [],
      drafts: [],
      backendMode: "DASHBOARD_RPC_FALLBACK",
    };
  }
}

export async function prepareJob(jobId) {
  const cfg = await getConfig();
  if (cfg.mockMode) return { state: "QUEUED", job_id: jobId };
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

  let response;
  if (cfg.mockMode) {
    response = { application_status: payload.result, followup: "NONE", mode: "MOCK" };
  } else {
    response = await assistantRpc("POST", ENDPOINTS.applicationResult(jobId), payload);
  }
  sentMap[payload.idempotency_key] = response;
  await chrome.storage.session.set({ [RESULTS_LOG_KEY]: sentMap });
  return response;
}
