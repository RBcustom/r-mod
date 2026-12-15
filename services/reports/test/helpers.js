// A complete, valid schema-1 report. Each call returns a fresh copy.
export function validReport() {
  return {
    schema: 1,
    app_version: "1.4.0",
    os: "Windows 11 (10.0.26100)",
    language: "en",
    mode: "supported",
    camera: { model: "Canon EOS R5", firmware: "2.2.0" },
    steps: { rom: "ok", bootdisk: "ok", build: "ok", card: "ok", test: "not_recorded" },
    rom_sha256: "a".repeat(64),
    rom_size: 33554432,
    camera_reported: "Canon EOS R5 2.2.0",
    build_sha256: "0123456789abcdef".repeat(4),
    mods: ["sound.shutter:v2", "xpan-crop"],
    answers: { camera_started: "yes", steps_worked: "partly", froze: "no", error_shown: "no" },
    comment: "Worked first time.\n\tNo problems.",
  };
}
