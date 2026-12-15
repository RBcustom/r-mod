// Strict validation of a report body (schema 1).
//
// validateReport(obj) returns {ok: true, value} or {ok: false, error}.
// `value` is a fresh object holding only the validated fields, in a fixed key
// order, with every string exactly as it was sent. `error` is a short string
// that names the field: "invalid:camera.model", "missing:steps.rom",
// "unknown_key:camera.serial".

const LANGUAGES = ["en", "es", "zh_CN"];
const MODES = ["supported", "test"];
const STEP_NAMES = ["rom", "bootdisk", "build", "card", "test"];
const STEP_STATES = ["ok", "failed", "skipped", "unknown", "not_recorded"];
const YES_NO = ["yes", "no"];
const ANSWERS = {
  camera_started: ["yes", "no", "not_tried"],
  steps_worked: ["yes", "partly", "no", "not_tried"],
  froze: YES_NO,
  error_shown: YES_NO,
};
const TOP_KEYS = [
  "schema",
  "app_version",
  "os",
  "language",
  "mode",
  "camera",
  "steps",
  "rom_sha256",
  "rom_size",
  "camera_reported",
  "build_sha256",
  "mods",
  "answers",
  "comment",
];

const SHA256 = /^[0-9a-f]{64}$/;
const MOD_NAME = /^[a-z0-9_.:-]+$/;
const SAFE_KEY = /^[A-Za-z0-9_]{1,40}$/;
const MAX_ROM_SIZE = 2 ** 31;
const MAX_MODS = 16;

class Invalid extends Error {}

function bad(path) {
  throw new Invalid(`invalid:${path}`);
}

function join(path, key) {
  return path ? `${path}.${key}` : key;
}

// Checks that `v` is a plain object with exactly the keys in `keys`.
function object(v, path, keys) {
  if (v === null || typeof v !== "object" || Array.isArray(v)) {
    bad(path || "body");
  }
  for (const key of Object.keys(v)) {
    if (!keys.includes(key)) {
      // Only echo key names that are short and plain.
      const where = SAFE_KEY.test(key) ? join(path, key) : path || "body";
      throw new Invalid(`unknown_key:${where}`);
    }
  }
  for (const key of keys) {
    if (!Object.hasOwn(v, key)) throw new Invalid(`missing:${join(path, key)}`);
  }
}

function isControl(cp) {
  return cp <= 0x1f || (cp >= 0x7f && cp <= 0x9f);
}

// Length is counted in Unicode code points (the same as Python's len()).
function string(v, path, min, max, { multiline = false } = {}) {
  if (typeof v !== "string") bad(path);
  if (v.length > max * 2 || !v.isWellFormed()) bad(path);
  let count = 0;
  for (const ch of v) {
    const cp = ch.codePointAt(0);
    if (isControl(cp) && !(multiline && (cp === 0x0a || cp === 0x09))) bad(path);
    count += 1;
  }
  if (count < min || count > max) bad(path);
  return v;
}

function oneOf(v, path, allowed) {
  if (typeof v !== "string" || !allowed.includes(v)) bad(path);
  return v;
}

function sha256OrNull(v, path) {
  if (v === null) return null;
  if (typeof v !== "string" || !SHA256.test(v)) bad(path);
  return v;
}

function check(obj) {
  object(obj, "", TOP_KEYS);

  if (obj.schema !== 1) bad("schema");

  object(obj.camera, "camera", ["model", "firmware"]);
  object(obj.steps, "steps", STEP_NAMES);
  object(obj.answers, "answers", Object.keys(ANSWERS));

  const steps = {};
  for (const name of STEP_NAMES) {
    steps[name] = oneOf(obj.steps[name], `steps.${name}`, STEP_STATES);
  }

  const answers = {};
  for (const [name, allowed] of Object.entries(ANSWERS)) {
    answers[name] = oneOf(obj.answers[name], `answers.${name}`, allowed);
  }

  if (obj.rom_size !== null) {
    if (!Number.isInteger(obj.rom_size) || obj.rom_size < 0 || obj.rom_size > MAX_ROM_SIZE) {
      bad("rom_size");
    }
  }

  if (!Array.isArray(obj.mods) || obj.mods.length > MAX_MODS) bad("mods");
  const mods = obj.mods.map((mod, i) => {
    const path = `mods[${i}]`;
    string(mod, path, 1, 40);
    if (!MOD_NAME.test(mod)) bad(path);
    return mod;
  });

  return {
    schema: 1,
    app_version: string(obj.app_version, "app_version", 1, 32),
    os: string(obj.os, "os", 1, 64),
    language: oneOf(obj.language, "language", LANGUAGES),
    mode: oneOf(obj.mode, "mode", MODES),
    camera: {
      model: string(obj.camera.model, "camera.model", 1, 40),
      firmware: string(obj.camera.firmware, "camera.firmware", 0, 20),
    },
    steps,
    rom_sha256: sha256OrNull(obj.rom_sha256, "rom_sha256"),
    rom_size: obj.rom_size,
    camera_reported:
      obj.camera_reported === null
        ? null
        : string(obj.camera_reported, "camera_reported", 0, 80),
    build_sha256: sha256OrNull(obj.build_sha256, "build_sha256"),
    mods,
    answers,
    comment:
      obj.comment === null
        ? null
        : string(obj.comment, "comment", 0, 1000, { multiline: true }),
  };
}

export function validateReport(obj) {
  try {
    return { ok: true, value: check(obj) };
  } catch (err) {
    if (err instanceof Invalid) return { ok: false, error: err.message };
    throw err;
  }
}
