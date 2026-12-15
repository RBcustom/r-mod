// rmod-reports: receives volunteer test reports from R Mod Assistant and
// stores them in D1.
//
// The caller's IP address (CF-Connecting-IP) is used for one thing only: as
// the rate limiter key. It is never written to the database and never logged.

import { validateReport } from "./validate.js";

export const MAX_BODY_BYTES = 8192;

const ID_ALPHABET = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"; // 32 chars: no 0, O, 1, I
const ID_LENGTH = 8;
const INSERT_ATTEMPTS = 3;

const INSERT_SQL =
  "INSERT INTO reports (id, received_at, schema, mode, model, firmware, app_version, payload) " +
  "VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8)";

function json(status, body, extraHeaders) {
  return new Response(JSON.stringify(body), {
    status,
    headers: {
      "Content-Type": "application/json",
      "Cache-Control": "no-store",
      "X-Content-Type-Options": "nosniff",
      ...extraHeaders,
    },
  });
}

function methodNotAllowed(allow) {
  return json(405, { error: "method_not_allowed" }, { Allow: allow });
}

export function newReportId() {
  const bytes = crypto.getRandomValues(new Uint8Array(ID_LENGTH));
  let id = "RM-";
  // 256 is a multiple of 32, so `& 31` picks each character without bias.
  for (const byte of bytes) id += ID_ALPHABET[byte & 31];
  return id;
}

function isJsonContentType(request) {
  const header = request.headers.get("Content-Type") ?? "";
  return header.split(";")[0].trim().toLowerCase() === "application/json";
}

// Reads the body, giving up as soon as it is known to be too large.
// Returns the bytes, or null when the body is over the limit.
async function readBody(request) {
  const declared = request.headers.get("Content-Length");
  if (declared !== null && !(Number(declared) <= MAX_BODY_BYTES)) return null;
  if (!request.body) return new Uint8Array(0);

  const reader = request.body.getReader();
  const chunks = [];
  let total = 0;
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    total += value.byteLength;
    if (total > MAX_BODY_BYTES) {
      await reader.cancel().catch(() => {});
      return null;
    }
    chunks.push(value);
  }
  const bytes = new Uint8Array(total);
  let offset = 0;
  for (const chunk of chunks) {
    bytes.set(chunk, offset);
    offset += chunk.byteLength;
  }
  return bytes;
}

function parseJson(bytes) {
  try {
    const text = new TextDecoder("utf-8", { fatal: true, ignoreBOM: true }).decode(bytes);
    return { ok: true, value: JSON.parse(text) };
  } catch {
    return { ok: false };
  }
}

async function isRateLimited(request, env) {
  const key = request.headers.get("CF-Connecting-IP") ?? "unknown";
  try {
    const { success } = await env.LIMITER.limit({ key });
    return !success;
  } catch {
    // A broken limiter must not block reports; size and validation limits still apply.
    return false;
  }
}

// Returns the new report id, or null when the insert failed.
async function store(env, report) {
  const payload = JSON.stringify(report);
  const receivedAt = new Date().toISOString();
  for (let attempt = 0; attempt < INSERT_ATTEMPTS; attempt += 1) {
    const id = newReportId();
    try {
      await env.DB.prepare(INSERT_SQL)
        .bind(
          id,
          receivedAt,
          report.schema,
          report.mode,
          report.camera.model,
          report.camera.firmware,
          report.app_version,
          payload,
        )
        .run();
      return id;
    } catch (err) {
      // Only an id collision is worth another try with a fresh id.
      if (!/UNIQUE constraint/i.test(String(err?.message))) break;
    }
  }
  // Fixed text only: nothing from the request goes to the log.
  console.error("rmod-reports: storage failure");
  return null;
}

async function handleReport(request, env) {
  if (await isRateLimited(request, env)) return json(429, { error: "rate_limited" });
  if (!isJsonContentType(request)) return json(415, { error: "unsupported_media_type" });

  const bytes = await readBody(request);
  if (bytes === null) return json(413, { error: "too_large" });

  const parsed = parseJson(bytes);
  if (!parsed.ok) return json(400, { error: "invalid_json" });

  const result = validateReport(parsed.value);
  if (!result.ok) return json(400, { error: result.error });

  const id = await store(env, result.value);
  if (id === null) return json(500, { error: "storage" });
  return json(201, { id });
}

export default {
  async fetch(request, env) {
    const { pathname } = new URL(request.url);

    if (pathname === "/v1/health") {
      if (request.method !== "GET") return methodNotAllowed("GET");
      return json(200, { ok: true });
    }
    if (pathname === "/v1/reports") {
      if (request.method !== "POST") return methodNotAllowed("POST");
      return handleReport(request, env);
    }
    return json(404, { error: "not_found" });
  },
};
