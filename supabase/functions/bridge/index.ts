// The HTTP side of the shared bridge, contract 3.0 (docs/bridge.openapi.yaml).
// It carries a request to aky.bridge() and signs file links. Every rule lives in that SQL function.
// Deploy as function name `bridge` with "Verify JWT" off: callers hold the bridge's own short-lived tokens, not Supabase users.
import postgres from "npm:postgres@3.4.7";

const BUCKET = "aky-private";
const LINK_SECONDS = 300;
const MAX_BODY = 200_000;

type File = { kind: string; path: string; name: string; sha256: string };
type Answer = { status: number; body: Record<string, unknown> & { _files?: File[] } };

const env = (name: string) => Deno.env.get(name) ?? "";
let sql: ReturnType<typeof postgres> | undefined;
const db = () => sql ??= postgres(env("SUPABASE_DB_URL"), { max: 1, prepare: false, idle_timeout: 20, connect_timeout: 10 });

function reply(status: number, body: unknown): Response {
  const headers: Record<string, string> = {
    "content-type": "application/json",
    "cache-control": "no-store",
    "x-schema-version": "3.0",
  };
  if (status === 429 || status === 503) headers["retry-after"] = "60";
  return new Response(JSON.stringify(body), { status, headers });
}

function storageHeaders(): Record<string, string> {
  let key = "";
  try {
    key = JSON.parse(env("SUPABASE_SECRET_KEYS"))["default"] ?? "";
  } catch { /* older projects have only the legacy key */ }
  key ||= env("SUPABASE_SERVICE_ROLE_KEY");
  return { apikey: key, "content-type": "application/json", ...(key.startsWith("eyJ") ? { authorization: `Bearer ${key}` } : {}) };
}

async function sign(file: File): Promise<Record<string, unknown>> {
  if (!/^jobs\/\d+\/v\d+\/[A-Za-z0-9_]+\.(pdf|docx)$/.test(file.path)) throw new Error("BAD_PATH");
  const base = env("SUPABASE_URL") + "/storage/v1";
  const r = await fetch(`${base}/object/sign/${BUCKET}/${file.path}`, {
    method: "POST",
    headers: storageHeaders(),
    body: JSON.stringify({ expiresIn: LINK_SECONDS }),
    signal: AbortSignal.timeout(10_000),
  });
  if (!r.ok) {
    await r.body?.cancel();
    throw new Error("SIGN_FAILED");
  }
  const { signedURL } = await r.json();
  return { kind: file.kind, name: file.name, sha256: file.sha256, url: base + signedURL };
}

export async function handle(req: Request): Promise<Response> {
  const url = new URL(req.url);
  const at = url.pathname.indexOf("/v3/");
  if (at < 0 || !["GET", "POST"].includes(req.method)) return reply(404, { error: "UNKNOWN_PATH" });
  const path = url.pathname.slice(at);
  const token = /^Bearer (aky_[0-9a-f]{64})$/.exec(req.headers.get("authorization") ?? "")?.[1];
  if (!token) return reply(401, { error: "TOKEN_INVALID_OR_EXPIRED" });

  let body: unknown = {};
  if (req.method === "POST") {
    if (Number(req.headers.get("content-length") ?? "0") > MAX_BODY) return reply(422, { error: "BODY_TOO_LARGE" });
    const text = await req.text();
    if (text.length > MAX_BODY) return reply(422, { error: "BODY_TOO_LARGE" });
    try {
      body = JSON.parse(text);
    } catch {
      return reply(422, { error: "BODY_NOT_JSON" });
    }
    // PostgreSQL text cannot hold this character.
    if (text.includes("\\u0000")) return reply(422, { error: "BODY_NOT_JSON" });
  }
  const query = Object.fromEntries(url.searchParams);
  const started = Date.now();
  let status = 503;
  try {
    const answer = await db().begin(async (tx) => {
      await tx`set local statement_timeout = '15s'`;
      await tx`set local role aky_bridge`;
      const [row] = await tx`select aky.bridge(${token}, ${req.method}, ${path}, ${tx.json(query)}, ${
        tx.json(body as never)
      }, ${req.headers.get("idempotency-key")}) as answer`;
      return row.answer as Answer;
    });
    status = answer.status;
    const { _files, ...out } = answer.body;
    if (_files) {
      out.files = await Promise.all(_files.map(sign));
      out.expires_at = new Date(started + LINK_SECONDS * 1000).toISOString();
    }
    return reply(status, out);
  } catch {
    status = 503;
    return reply(503, { error: "DEGRADED" });
  } finally {
    // Counts and codes only: no token, address, title or text.
    console.log(JSON.stringify({ operation: path.replace(/\d+/, ":id").slice(0, 60), status, duration_ms: Date.now() - started }));
  }
}

if (import.meta.main) Deno.serve({ port: Number(env("PORT") || 8000) }, handle);
