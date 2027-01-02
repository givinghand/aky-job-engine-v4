// Session and data. The only place that talks to the network. Data stays in memory; nothing but the session is ever stored.
import { PUBLISHABLE_KEY, SUPABASE_URL } from "./config.js";

const KEY = "aky-panel-session";
const IDLE_MS = 30 * 60_000;
const LINK_SECONDS = 120;
let session = null;
let refreshing = null;
let lastTouch = Date.now();

export class ApiError extends Error {
  constructor(code, status = 0) { super(code); this.code = code; this.status = status; }
}

function read() {
  for (const store of [sessionStorage, localStorage]) {
    try {
      const s = JSON.parse(store.getItem(KEY));
      if (s?.access_token && s.refresh_token) return { ...s, keep: store === localStorage };
    } catch { /* damaged entry: sign in again */ }
  }
  return null;
}
function save(answer, keep) {
  session = { access_token: answer.access_token, refresh_token: answer.refresh_token, expires_at: Date.now() + answer.expires_in * 1000, keep };
  const { keep: _, ...stored } = session;
  (keep ? sessionStorage : localStorage).removeItem(KEY);
  (keep ? localStorage : sessionStorage).setItem(KEY, JSON.stringify(stored));
}
function forget() {
  session = null;
  sessionStorage.removeItem(KEY);
  localStorage.removeItem(KEY);
}

async function call(method, path, body, token) {
  let r;
  try {
    r = await fetch(SUPABASE_URL + path, {
      method,
      headers: { apikey: PUBLISHABLE_KEY, "content-type": "application/json", ...(token ? { authorization: `Bearer ${token}` } : {}) },
      body: body === undefined ? undefined : JSON.stringify(body),
      cache: "no-store", credentials: "omit", referrerPolicy: "no-referrer", signal: AbortSignal.timeout(20_000),
    });
  } catch { throw new ApiError("OFFLINE"); }
  const text = await r.text();
  let out = null;
  try { out = text ? JSON.parse(text) : null; } catch { /* a gateway page, not an answer */ }
  if (!r.ok) throw new ApiError(out?.error_code || out?.message || `HTTP_${r.status}`, r.status);
  return out;
}

export const signedIn = () => Boolean((session = read()));
export const touch = () => { lastTouch = Date.now(); };
export const idle = () => signedIn() && !session.keep && Date.now() - lastTouch > IDLE_MS;

export async function signIn(email, password, keep) {
  save(await call("POST", "/auth/v1/token?grant_type=password", { email, password }), keep);
  touch();
}

// First sign-in or a forgotten password: the one-time code of the mailed link opens a session, then the person sets the password.
export async function acceptInvite(code) {
  save(await call("POST", "/auth/v1/verify", { token_hash: code, type: "recovery" }), false);
  touch();
}
export async function setPassword(password) {
  await call("PUT", "/auth/v1/user", { password }, await token());
}

export async function signOut() {
  const old = session ?? read();
  forget();
  if (old) await call("POST", "/auth/v1/logout?scope=local", undefined, old.access_token).catch(() => {}); // gone here in any case
}

async function token(force = false) {
  session = read(); // another tab may have renewed it
  if (!session) throw new ApiError("SIGNED_OUT", 401);
  if (!force && session.expires_at - Date.now() > 60_000) return session.access_token;
  refreshing ??= (async () => {
    const { refresh_token, keep } = session;
    try {
      save(await call("POST", "/auth/v1/token?grant_type=refresh_token", { refresh_token }), keep);
    } catch (e) {
      if (e.code === "OFFLINE" || e.status >= 500 || e.status === 429) throw e;
      forget();
      throw new ApiError("SIGNED_OUT", 401);
    } finally { refreshing = null; }
  })();
  await refreshing;
  return session.access_token;
}

async function withSession(method, path, body) {
  try {
    return await call(method, path, body, await token());
  } catch (e) {
    if (e.status !== 401 || e.code === "SIGNED_OUT") throw e;
    return call(method, path, body, await token(true));
  }
}

export async function view(name, args = {}) {
  const { at, data } = await withSession("POST", "/rest/v1/rpc/aky_dashboard", { p_view: name, p_args: args });
  return { at: new Date(at), data };
}

export function act(name, args = {}, request = null) {
  return withSession("POST", "/rest/v1/rpc/aky_owner", { p_action: name, p_args: args, p_request: request });
}

export async function fileLink(path) {
  if (!/^jobs\/\d+\/v\d+\/[A-Za-z0-9_]+\.(pdf|docx)$/.test(path)) throw new ApiError("BAD_PATH");
  const { signedURL } = await withSession("POST", `/storage/v1/object/sign/aky-private/${path}`, { expiresIn: LINK_SECONDS });
  return SUPABASE_URL + "/storage/v1" + signedURL + "&download=" + encodeURIComponent(path.split("/").pop());
}

// A document is handed out only after it is proven to be this posting's: it lies under the posting's own number, its
// bytes carry the recorded fingerprint and it starts like a PDF. Anything else stops here; nothing stands in for it.
export async function checkedFile(jobId, path, sha256) {
  if (!String(path).startsWith(`jobs/${Number(jobId)}/`)) throw new ApiError("NOT_THIS_POSTING");
  if (!/^[0-9a-f]{64}$/.test(sha256 ?? "")) throw new ApiError("NO_FINGERPRINT");
  const url = await fileLink(path);
  let bytes;
  try {
    const r = await fetch(url, { cache: "no-store", credentials: "omit", referrerPolicy: "no-referrer", signal: AbortSignal.timeout(30_000) });
    if (!r.ok) throw new ApiError("FILE_MISSING", r.status);
    bytes = await r.arrayBuffer();
  } catch (e) { throw e instanceof ApiError ? e : new ApiError("OFFLINE"); }
  const got = [...new Uint8Array(await crypto.subtle.digest("SHA-256", bytes))].map((b) => b.toString(16).padStart(2, "0")).join("");
  if (got !== sha256) throw new ApiError("FINGERPRINT_MISMATCH");
  if (path.endsWith(".pdf") && new TextDecoder().decode(bytes.slice(0, 5)) !== "%PDF-") throw new ApiError("NOT_A_PDF");
  return { name: path.split("/").pop(), bytes };
}

// A function that a database has not got yet is not an error: the panel shows what it can without it.
async function newer(name, args) {
  try { return await withSession("POST", `/rest/v1/rpc/${name}`, args); } catch (e) { if (e.status === 404) return null; throw e; }
}
// The cleaned fields of every posting, and the text and current documents of one.
export const facts = () => newer("aky_job_facts", {});
export const posting = (id) => newer("aky_posting", { p_job: Number(id) });

// The stated salary, the company's own address and the offers the owner has noted; and noting or taking back one.
export const portal = () => newer("aky_portal", {});
export const offer = (id, on) => withSession("POST", "/rest/v1/rpc/aky_offer", { p_job: Number(id), p_offer: on });

// The list of the day; {notify} switches the one daily notice.
export const daily = (args = {}) => withSession("POST", "/rest/v1/rpc/aky_daily", { p_args: args });

// The same door the Chrome extension uses (docs/ASSISTANT_API.md).
export async function assist(method, path, body = {}) {
  const out = await withSession("POST", "/rest/v1/rpc/aky_assistant", { p_method: method, p_path: path, p_body: body });
  if (out.status >= 300) throw new ApiError(out.body?.error ?? `HTTP_${out.status}`, out.status);
  return out.body;
}
