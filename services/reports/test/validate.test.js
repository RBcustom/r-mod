import assert from "node:assert/strict";
import { test } from "node:test";

import { validateReport } from "../src/validate.js";
import { validReport } from "./helpers.js";

// Returns a valid report after `change` has edited it.
function withChange(change) {
  const report = validReport();
  change(report);
  return report;
}

function accepts(change) {
  const result = validateReport(withChange(change));
  assert.deepEqual(result.ok, true, `expected ok, got ${JSON.stringify(result)}`);
  return result.value;
}

function rejects(change, error) {
  assert.deepEqual(validateReport(withChange(change)), { ok: false, error });
}

test("accepts a valid report and returns it unchanged", () => {
  const result = validateReport(validReport());
  assert.deepEqual(result, { ok: true, value: validReport() });
});

test("returns a fresh object with a fixed key order", () => {
  const input = validReport();
  const shuffled = Object.fromEntries(Object.entries(input).reverse());
  const { value } = validateReport(shuffled);
  assert.notEqual(value, shuffled);
  assert.equal(JSON.stringify(value), JSON.stringify(input));
});

test("strings are stored as given, without trimming", () => {
  const value = accepts((r) => {
    r.os = "  macOS 15  ";
    r.comment = "\n padded \t";
  });
  assert.equal(value.os, "  macOS 15  ");
  assert.equal(value.comment, "\n padded \t");
});

test("rejects bodies that are not objects", () => {
  for (const body of [null, undefined, 1, "x", true, [], [validReport()]]) {
    assert.deepEqual(validateReport(body), { ok: false, error: "invalid:body" });
  }
});

test("rejects unknown keys at every level", () => {
  rejects((r) => (r.serial = "123"), "unknown_key:serial");
  rejects((r) => (r.camera.serial = "123"), "unknown_key:camera.serial");
  rejects((r) => (r.steps.extra = "ok"), "unknown_key:steps.extra");
  rejects((r) => (r.answers.email = "a@b.c"), "unknown_key:answers.email");
});

test("does not echo odd unknown key names", () => {
  rejects((r) => (r["<script>"] = 1), "unknown_key:body");
  rejects((r) => (r.camera["x".repeat(41)] = 1), "unknown_key:camera");
  const parsed = JSON.parse(JSON.stringify(validReport()).replace("{", '{"__proto__":{},'));
  assert.deepEqual(validateReport(parsed), { ok: false, error: "unknown_key:__proto__" });
});

test("rejects every missing key", () => {
  for (const key of Object.keys(validReport())) {
    rejects((r) => delete r[key], `missing:${key}`);
  }
  for (const [parent, keys] of [
    ["camera", ["model", "firmware"]],
    ["steps", ["rom", "bootdisk", "build", "card", "test"]],
    ["answers", ["camera_started", "steps_worked", "froze", "error_shown"]],
  ]) {
    for (const key of keys) {
      rejects((r) => delete r[parent][key], `missing:${parent}.${key}`);
    }
  }
});

test("schema must be the number 1", () => {
  for (const schema of [0, 2, "1", 1.5, null, true]) {
    rejects((r) => (r.schema = schema), "invalid:schema");
  }
});

test("string bounds", () => {
  const cases = [
    ["app_version", (r, v) => (r.app_version = v), 1, 32],
    ["os", (r, v) => (r.os = v), 1, 64],
    ["camera.model", (r, v) => (r.camera.model = v), 1, 40],
    ["camera.firmware", (r, v) => (r.camera.firmware = v), 0, 20],
    ["camera_reported", (r, v) => (r.camera_reported = v), 0, 80],
    ["comment", (r, v) => (r.comment = v), 0, 1000],
  ];
  for (const [path, set, min, max] of cases) {
    accepts((r) => set(r, "x".repeat(min)));
    accepts((r) => set(r, "x".repeat(max)));
    rejects((r) => set(r, "x".repeat(max + 1)), `invalid:${path}`);
    if (min > 0) rejects((r) => set(r, "x".repeat(min - 1)), `invalid:${path}`);
    for (const wrong of [5, true, ["x"], { a: 1 }]) {
      rejects((r) => set(r, wrong), `invalid:${path}`);
    }
  }
});

test("string length is counted in code points", () => {
  accepts((r) => (r.comment = "\u{1F4F7}".repeat(1000)));
  rejects((r) => (r.comment = "\u{1F4F7}".repeat(1001)), "invalid:comment");
  accepts((r) => (r.camera.model = "佳能".repeat(20)));
});

test("required strings cannot be null", () => {
  rejects((r) => (r.app_version = null), "invalid:app_version");
  rejects((r) => (r.os = null), "invalid:os");
  rejects((r) => (r.camera.model = null), "invalid:camera.model");
  rejects((r) => (r.camera.firmware = null), "invalid:camera.firmware");
});

test("nullable fields accept null", () => {
  const value = accepts((r) => {
    r.rom_sha256 = null;
    r.rom_size = null;
    r.camera_reported = null;
    r.build_sha256 = null;
    r.comment = null;
  });
  assert.equal(value.rom_sha256, null);
  assert.equal(value.rom_size, null);
  assert.equal(value.camera_reported, null);
  assert.equal(value.build_sha256, null);
  assert.equal(value.comment, null);
});

test("control characters are rejected in every string", () => {
  const setters = {
    app_version: (r, v) => (r.app_version = v),
    os: (r, v) => (r.os = v),
    "camera.model": (r, v) => (r.camera.model = v),
    "camera.firmware": (r, v) => (r.camera.firmware = v),
    camera_reported: (r, v) => (r.camera_reported = v),
  };
  for (const [path, set] of Object.entries(setters)) {
    for (const ch of ["\u0000", "\n", "\t", "\r", "\u001b", "\u007f", "\u0085", "\u009f"]) {
      rejects((r) => set(r, `a${ch}b`), `invalid:${path}`);
    }
  }
});

test("comment allows newline and tab but no other control characters", () => {
  accepts((r) => (r.comment = "line one\nline two\tend"));
  for (const ch of ["\u0000", "\r", "\u0008", "\u001f", "\u007f", "\u0080", "\u009f"]) {
    rejects((r) => (r.comment = `a${ch}b`), "invalid:comment");
  }
  accepts((r) => (r.comment = "a b c"));
});

test("lone surrogates are rejected", () => {
  rejects((r) => (r.comment = "a\ud800b"), "invalid:comment");
  rejects((r) => (r.os = "\udc00"), "invalid:os");
});

test("language", () => {
  for (const ok of ["en", "es", "zh_CN"]) accepts((r) => (r.language = ok));
  for (const wrong of ["EN", "zh_cn", "fr", "", null, 1]) {
    rejects((r) => (r.language = wrong), "invalid:language");
  }
});

test("mode", () => {
  for (const ok of ["supported", "test"]) accepts((r) => (r.mode = ok));
  for (const wrong of ["Supported", "prod", "", null, 0]) {
    rejects((r) => (r.mode = wrong), "invalid:mode");
  }
});

test("camera, steps and answers must be objects", () => {
  for (const key of ["camera", "steps", "answers"]) {
    for (const wrong of [null, "x", 1, []]) {
      rejects((r) => (r[key] = wrong), `invalid:${key}`);
    }
  }
});

test("steps", () => {
  for (const name of ["rom", "bootdisk", "build", "card", "test"]) {
    for (const ok of ["ok", "failed", "skipped", "unknown", "not_recorded"]) {
      accepts((r) => (r.steps[name] = ok));
    }
    for (const wrong of ["OK", "done", "", null, true]) {
      rejects((r) => (r.steps[name] = wrong), `invalid:steps.${name}`);
    }
  }
});

test("answers", () => {
  const allowed = {
    camera_started: ["yes", "no", "not_tried"],
    steps_worked: ["yes", "partly", "no", "not_tried"],
    froze: ["yes", "no"],
    error_shown: ["yes", "no"],
  };
  for (const [name, values] of Object.entries(allowed)) {
    for (const ok of values) accepts((r) => (r.answers[name] = ok));
    for (const wrong of ["maybe", "Yes", "", null, true]) {
      rejects((r) => (r.answers[name] = wrong), `invalid:answers.${name}`);
    }
  }
  rejects((r) => (r.answers.camera_started = "partly"), "invalid:answers.camera_started");
  rejects((r) => (r.answers.froze = "not_tried"), "invalid:answers.froze");
  rejects((r) => (r.answers.error_shown = "not_tried"), "invalid:answers.error_shown");
});

test("sha256 fields", () => {
  for (const key of ["rom_sha256", "build_sha256"]) {
    accepts((r) => (r[key] = "0123456789abcdef".repeat(4)));
    for (const wrong of [
      "A".repeat(64),
      "a".repeat(63),
      "a".repeat(65),
      "g".repeat(64),
      `${"a".repeat(64)}\n`,
      "",
      5,
      undefined,
    ]) {
      rejects((r) => (r[key] = wrong), `invalid:${key}`);
    }
  }
});

test("rom_size", () => {
  for (const ok of [0, 1, 33554432, 2 ** 31]) accepts((r) => (r.rom_size = ok));
  for (const wrong of [-1, 2 ** 31 + 1, 1.5, "1024", true, NaN, Infinity]) {
    rejects((r) => (r.rom_size = wrong), "invalid:rom_size");
  }
});

test("mods", () => {
  accepts((r) => (r.mods = []));
  accepts((r) => (r.mods = Array.from({ length: 16 }, (_, i) => `mod-${i}`)));
  accepts((r) => (r.mods = ["a", "x".repeat(40), "a_b.c:d-9"]));
  rejects((r) => (r.mods = Array.from({ length: 17 }, () => "m")), "invalid:mods");
  for (const wrong of [null, "sound", { 0: "sound" }, 3]) {
    rejects((r) => (r.mods = wrong), "invalid:mods");
  }
  for (const wrong of ["", "x".repeat(41), "Sound", "a b", "a/b", "a\n", "é", 7, null, ["a"]]) {
    rejects((r) => (r.mods = ["ok", wrong]), "invalid:mods[1]");
  }
});
