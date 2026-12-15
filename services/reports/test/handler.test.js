import assert from "node:assert/strict";
import { test } from "node:test";

import worker, { MAX_BODY_BYTES, newReportId } from "../src/index.js";
import { validReport } from "./helpers.js";

const URL_REPORTS = "https://reports.rcount.app/v1/reports";
const CLIENT_IP = "203.0.113.77";
const ID_PATTERN = /^RM-[2-9A-HJ-NP-Z]{8}$/;

// A tiny stand-in for D1: records every statement and its bound values.
function fakeDb({ failWith = [] } = {}) {
  const failures = [...failWith];
  const calls = [];
  return {
    calls,
    prepare(sql) {
      return {
        bind(...params) {
          return {
            async run() {
              calls.push({ sql, params });
              const failure = failures.shift();
              if (failure) throw failure;
              return { success: true };
            },
          };
        },
      };
    },
  };
}

function fakeLimiter(success = true) {
  const keys = [];
  return {
    keys,
    async limit({ key }) {
      keys.push(key);
      return { success };
    },
  };
}

function makeEnv(options = {}) {
  return { DB: options.db ?? fakeDb(), LIMITER: options.limiter ?? fakeLimiter() };
}

function post(body, headers = {}) {
  return new Request(URL_REPORTS, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      "CF-Connecting-IP": CLIENT_IP,
      ...headers,
    },
    body: typeof body === "string" || body instanceof Uint8Array ? body : JSON.stringify(body),
  });
}

async function assertJson(response, status, body) {
  assert.equal(response.status, status);
  assert.equal(response.headers.get("Content-Type"), "application/json");
  assert.equal(response.headers.get("Cache-Control"), "no-store");
  assert.equal(response.headers.get("X-Content-Type-Options"), "nosniff");
  const actual = await response.json();
  if (body !== undefined) assert.deepEqual(actual, body);
  return actual;
}

test("GET /v1/health", async () => {
  const response = await worker.fetch(new Request("https://reports.rcount.app/v1/health"), makeEnv());
  await assertJson(response, 200, { ok: true });
});

test("unknown paths are 404", async () => {
  for (const path of ["/", "/v1", "/v1/reports/", "/v1/reports/RM-ABCDEFGH", "/v2/reports", "/v1/health/"]) {
    for (const method of ["GET", "POST"]) {
      const env = makeEnv();
      const response = await worker.fetch(
        new Request(`https://reports.rcount.app${path}`, { method }),
        env,
      );
      await assertJson(response, 404, { error: "not_found" });
      assert.equal(env.LIMITER.keys.length, 0);
    }
  }
});

test("other methods on /v1/reports are 405", async () => {
  for (const method of ["GET", "PUT", "DELETE", "PATCH", "OPTIONS"]) {
    const env = makeEnv();
    const response = await worker.fetch(new Request(URL_REPORTS, { method }), env);
    await assertJson(response, 405, { error: "method_not_allowed" });
    assert.equal(response.headers.get("Allow"), "POST");
    assert.equal(env.DB.calls.length, 0);
  }
  const head = await worker.fetch(new Request(URL_REPORTS, { method: "HEAD" }), makeEnv());
  assert.equal(head.status, 405);
});

test("other methods on /v1/health are 405", async () => {
  const response = await worker.fetch(
    new Request("https://reports.rcount.app/v1/health", { method: "POST" }),
    makeEnv(),
  );
  await assertJson(response, 405, { error: "method_not_allowed" });
});

test("a valid report is stored and gets an id", async () => {
  const env = makeEnv();
  const before = Date.now();
  const response = await worker.fetch(post(validReport()), env);
  const { id } = await assertJson(response, 201);
  assert.match(id, ID_PATTERN);

  assert.equal(env.DB.calls.length, 1);
  const { sql, params } = env.DB.calls[0];
  assert.match(sql, /^INSERT INTO reports \(id, received_at, schema, mode, model, firmware, app_version, payload\)/);
  assert.equal((sql.match(/\?/g) ?? []).length, 8);
  assert.equal(params.length, 8);

  const [boundId, receivedAt, schema, mode, model, firmware, appVersion, payload] = params;
  assert.equal(boundId, id);
  assert.match(receivedAt, /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z$/);
  assert.ok(Date.parse(receivedAt) >= before && Date.parse(receivedAt) <= Date.now());
  assert.equal(schema, 1);
  assert.equal(mode, "supported");
  assert.equal(model, "Canon EOS R5");
  assert.equal(firmware, "2.2.0");
  assert.equal(appVersion, "1.4.0");
  assert.deepEqual(JSON.parse(payload), validReport());
});

test("the SQL text holds no report values", async () => {
  const env = makeEnv();
  const report = validReport();
  report.comment = "'); DROP TABLE reports;--";
  report.camera.model = "R5' OR '1'='1";
  await assertJson(await worker.fetch(post(report), env), 201);
  const { sql, params } = env.DB.calls[0];
  assert.ok(!sql.includes("DROP"));
  assert.ok(!sql.includes("R5"));
  assert.equal(params[4], "R5' OR '1'='1");
  assert.equal(JSON.parse(params[7]).comment, "'); DROP TABLE reports;--");
});

test("Content-Type parameters and case are accepted", async () => {
  const response = await worker.fetch(
    post(validReport(), { "Content-Type": "Application/JSON; charset=utf-8" }),
    makeEnv(),
  );
  await assertJson(response, 201);
});

test("other content types are 415 and nothing is stored", async () => {
  for (const type of ["text/plain", "application/x-www-form-urlencoded", "application/jsonx"]) {
    const env = makeEnv();
    const response = await worker.fetch(post(validReport(), { "Content-Type": type }), env);
    await assertJson(response, 415, { error: "unsupported_media_type" });
    assert.equal(env.DB.calls.length, 0);
  }
});

test("the IP is the limiter key and never reaches the DB or the log", async (t) => {
  const logged = [];
  for (const method of ["log", "info", "warn", "error", "debug"]) {
    t.mock.method(console, method, (...args) => logged.push(args.join(" ")));
  }
  const forwarded = "198.51.100.9";
  const run = async (env, body) => {
    const response = await worker.fetch(
      post(body, { "X-Forwarded-For": forwarded, "X-Real-IP": forwarded }),
      env,
    );
    return [response.status, await response.text()];
  };

  const okEnv = makeEnv();
  const failEnv = makeEnv({ db: fakeDb({ failWith: [new Error("D1_ERROR: boom")] }) });
  const results = [
    await run(okEnv, validReport()),
    await run(failEnv, validReport()),
    await run(makeEnv(), "{nope"),
    await run(makeEnv({ limiter: fakeLimiter(false) }), validReport()),
  ];
  assert.deepEqual(results.map(([status]) => status), [201, 500, 400, 429]);

  assert.deepEqual(okEnv.LIMITER.keys, [CLIENT_IP]);
  const everything = JSON.stringify([okEnv.DB.calls, failEnv.DB.calls, logged, results]);
  assert.ok(!everything.includes(CLIENT_IP));
  assert.ok(!everything.includes(forwarded));
  assert.equal(okEnv.DB.calls[0].params.length, 8);
});

test("a rate-limited request is 429 and its body is never read", async () => {
  const env = makeEnv({ limiter: fakeLimiter(false) });
  const request = post(validReport());
  const response = await worker.fetch(request, env);
  await assertJson(response, 429, { error: "rate_limited" });
  assert.equal(request.bodyUsed, false);
  assert.equal(env.DB.calls.length, 0);
});

test("a missing CF-Connecting-IP header still rate limits", async () => {
  const env = makeEnv();
  const request = new Request(URL_REPORTS, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(validReport()),
  });
  await assertJson(await worker.fetch(request, env), 201);
  assert.deepEqual(env.LIMITER.keys, ["unknown"]);
});

test("a limiter that throws does not block the report", async () => {
  const env = makeEnv({
    limiter: {
      async limit() {
        throw new Error("limiter down");
      },
    },
  });
  await assertJson(await worker.fetch(post(validReport()), env), 201);
});

test("a body of exactly the limit is read and parsed", async () => {
  const body = `{"pad":"${"x".repeat(MAX_BODY_BYTES - 10)}"}`;
  assert.equal(body.length, MAX_BODY_BYTES);
  const response = await worker.fetch(post(body), makeEnv());
  await assertJson(response, 400, { error: "unknown_key:pad" });
});

test("an oversize Content-Length is 413 without reading or parsing", async (t) => {
  const parse = t.mock.method(JSON, "parse");
  const env = makeEnv();
  let pulled = false;
  // A stand-in request: Node will not let a test declare a false Content-Length.
  const request = {
    method: "POST",
    url: URL_REPORTS,
    headers: new Headers({
      "Content-Type": "application/json",
      "Content-Length": String(MAX_BODY_BYTES + 1),
      "CF-Connecting-IP": CLIENT_IP,
    }),
    body: new ReadableStream(
      {
        pull() {
          pulled = true;
          throw new Error("body must not be read");
        },
      },
      { highWaterMark: 0 }, // no read-ahead: pull runs only when the body is read
    ),
  };
  const response = await worker.fetch(request, env);
  assert.equal(parse.mock.callCount(), 0);
  await assertJson(response, 413, { error: "too_large" });
  assert.equal(pulled, false);
  assert.equal(env.DB.calls.length, 0);
});

test("a malformed Content-Length is 413", async () => {
  const request = {
    method: "POST",
    url: URL_REPORTS,
    headers: new Headers({ "Content-Type": "application/json", "Content-Length": "lots" }),
    body: null,
  };
  await assertJson(await worker.fetch(request, makeEnv()), 413, { error: "too_large" });
});

test("an oversize body is 413 without parsing, whatever Content-Length says", async (t) => {
  const parse = t.mock.method(JSON, "parse");
  const env = makeEnv();
  const report = validReport();
  report.comment = "x".repeat(MAX_BODY_BYTES);
  const response = await worker.fetch(post(report), env);
  assert.equal(parse.mock.callCount(), 0);
  await assertJson(response, 413, { error: "too_large" });
  assert.equal(env.DB.calls.length, 0);
});

test("a streamed oversize body stops being read once over the limit", async (t) => {
  const parse = t.mock.method(JSON, "parse");
  let chunksSent = 0;
  let cancelled = false;
  const body = new ReadableStream(
    {
      pull(controller) {
        chunksSent += 1;
        controller.enqueue(new Uint8Array(1024).fill(0x20));
      },
      cancel() {
        cancelled = true;
      },
    },
    { highWaterMark: 0 },
  );
  const request = new Request(URL_REPORTS, {
    method: "POST",
    headers: { "Content-Type": "application/json", "CF-Connecting-IP": CLIENT_IP },
    body,
    duplex: "half",
  });
  const response = await worker.fetch(request, makeEnv());
  assert.equal(parse.mock.callCount(), 0);
  await assertJson(response, 413, { error: "too_large" });
  assert.equal(cancelled, true);
  assert.ok(chunksSent <= 10, `read ${chunksSent} chunks`);
});

test("size is counted in bytes, not characters", async () => {
  const report = validReport();
  report.comment = "佳".repeat(1000); // 3000 bytes
  await assertJson(await worker.fetch(post(report), makeEnv()), 201);
  const big = `{"pad":"${"佳".repeat(3000)}"}`; // 3000 characters, 9000 bytes
  assert.ok(big.length < MAX_BODY_BYTES);
  await assertJson(await worker.fetch(post(big), makeEnv()), 413, { error: "too_large" });
});

test("bad JSON is 400 invalid_json", async () => {
  const bodies = ["", "{", "not json", '{"schema":1,}', new Uint8Array([0x7b, 0xff, 0x7d])];
  for (const body of bodies) {
    const env = makeEnv();
    const response = await worker.fetch(post(body), env);
    await assertJson(response, 400, { error: "invalid_json" });
    assert.equal(env.DB.calls.length, 0);
  }
});

test("a POST with no body is 400 invalid_json", async () => {
  const request = new Request(URL_REPORTS, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
  });
  await assertJson(await worker.fetch(request, makeEnv()), 400, { error: "invalid_json" });
});

test("valid JSON that fails validation is 400 naming the field", async () => {
  const cases = [
    ["null", "invalid:body"],
    ["[]", "invalid:body"],
    ['"text"', "invalid:body"],
    [{ ...validReport(), language: "fr" }, "invalid:language"],
    [{ ...validReport(), serial: "0123456789" }, "unknown_key:serial"],
    [{ ...validReport(), comment: "a\u0000b" }, "invalid:comment"],
  ];
  for (const [body, error] of cases) {
    const env = makeEnv();
    const response = await worker.fetch(post(body), env);
    await assertJson(response, 400, { error });
    assert.equal(env.DB.calls.length, 0);
  }
});

test("a storage failure is 500 storage with no detail", async (t) => {
  const error = t.mock.method(console, "error", () => {});
  const env = makeEnv({ db: fakeDb({ failWith: [new Error("D1_ERROR: no such table: reports")] }) });
  const response = await worker.fetch(post(validReport()), env);
  await assertJson(response, 500, { error: "storage" });
  assert.equal(env.DB.calls.length, 1);
  assert.deepEqual(error.mock.calls.map((call) => call.arguments), [["rmod-reports: storage failure"]]);
});

test("an id collision is retried with a fresh id", async () => {
  const collision = new Error("D1_ERROR: UNIQUE constraint failed: reports.id: SQLITE_CONSTRAINT");
  const env = makeEnv({ db: fakeDb({ failWith: [collision] }) });
  const response = await worker.fetch(post(validReport()), env);
  const { id } = await assertJson(response, 201);
  assert.equal(env.DB.calls.length, 2);
  assert.notEqual(env.DB.calls[0].params[0], env.DB.calls[1].params[0]);
  assert.equal(env.DB.calls[1].params[0], id);
});

test("repeated id collisions give up with 500", async (t) => {
  t.mock.method(console, "error", () => {});
  const collision = () => new Error("UNIQUE constraint failed: reports.id");
  const env = makeEnv({ db: fakeDb({ failWith: [collision(), collision(), collision()] }) });
  await assertJson(await worker.fetch(post(validReport()), env), 500, { error: "storage" });
  assert.equal(env.DB.calls.length, 3);
});

test("ids use crypto.getRandomValues and the unambiguous alphabet", (t) => {
  const random = t.mock.method(crypto, "getRandomValues");
  const ids = new Set();
  for (let i = 0; i < 2000; i += 1) {
    const id = newReportId();
    assert.match(id, ID_PATTERN);
    ids.add(id);
  }
  assert.equal(random.mock.callCount(), 2000);
  assert.equal(ids.size, 2000);
  const seen = new Set([...ids].flatMap((id) => [...id.slice(3)]));
  assert.equal(seen.size, 32);
  for (const ch of "0O1I") assert.ok(!seen.has(ch));
});

test("every byte value maps to an alphabet character", (t) => {
  let next = 0;
  t.mock.method(crypto, "getRandomValues", (array) => {
    for (let i = 0; i < array.length; i += 1) array[i] = next++ & 0xff;
    return array;
  });
  for (let i = 0; i < 32; i += 1) assert.match(newReportId(), ID_PATTERN);
});
