"""The "Tell us how it went" report: what it contains, how it reads in plain words, and sending it.

The report goes to the R Mod report service (services/reports, a Cloudflare Worker at reports.rcount.app).
It holds only what the person sees before sending: their answers, the app version, the system name,
the camera they chose, which steps finished, the software copy's size and the mods built. Never the
software copy (ROM) or a hash of it (it holds per-camera settings, so a hash would single out one camera),
photos, serial numbers, file paths, names or email addresses.
"""

from __future__ import annotations

from dataclasses import dataclass
import json
import os
import platform
import urllib.error
import urllib.request

from gui import bundle

REPORT_URL = os.environ.get("R_MOD_REPORT_URL", "https://reports.rcount.app/v1/reports")
SCHEMA = 1
COMMENT_MAX = 1000
TIMEOUT = 20

# The questions, each with its answers (stored value, words shown). The first answer is the default.
QUESTIONS = (
    ("steps_worked", "Did the steps work?",
     (("not_tried", "Not tried yet"), ("yes", "Yes"), ("partly", "Partly"), ("no", "No"))),
    ("camera_started", "Did the camera start normally afterwards?",
     (("not_tried", "Not tried yet"), ("yes", "Yes"), ("no", "No"))),
    ("froze", "Did the camera freeze?", (("no", "No"), ("yes", "Yes"))),
    ("error_shown", "Did the camera show an error?", (("no", "No"), ("yes", "Yes"))),
)
DEFAULT_ANSWERS = {key: answers[0][0] for key, _text, answers in QUESTIONS}
STEP_RESULTS = ("ok", "failed", "skipped", "unknown", "not_recorded")
RESULT_WORDS = {"ok": "Done", "failed": "Failed", "skipped": "Skipped", "unknown": "Unknown",
                "not_recorded": "Not done"}


class ReportError(Exception):
    """Sending failed; the message is for the person."""


@dataclass(frozen=True)
class Facts:
    """What the app recorded, as the report needs it."""
    mode: str  # "supported" or "test"
    model: str
    firmware: str
    steps: dict  # step name -> one of STEP_RESULTS
    rom_sha256: str | None = None
    rom_size: int | None = None
    camera_reported: str | None = None
    build_sha256: str | None = None
    mods: tuple = ()


def clean_comment(text: str) -> str:
    """The comment as the service accepts it: Unix line ends, tabs, no other control characters."""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = "".join(c for c in text if c in "\n\t" or not (ord(c) < 32 or 127 <= ord(c) < 160))
    return text.strip()[:COMMENT_MAX]


def system_name() -> str:
    mac = platform.mac_ver()[0]
    name = f"macOS {mac}" if mac else f"{platform.system()} {platform.release()}".strip()
    return (name or "unknown")[:64]


def payload(facts: Facts, answers: dict, comment: str, language: str) -> dict:
    """The report exactly as it is sent (the service rejects anything else)."""
    comment = clean_comment(comment)
    return {
        "schema": SCHEMA,
        "app_version": bundle.VERSION,
        "os": system_name(),
        "language": language if language in ("en", "es", "zh_CN") else "en",
        "mode": facts.mode,
        "camera": {"model": facts.model[:40], "firmware": facts.firmware[:20]},
        "steps": {name: facts.steps.get(name, "not_recorded") for name in ("rom", "bootdisk", "build", "card", "test")},
        "rom_sha256": facts.rom_sha256,
        "rom_size": facts.rom_size,
        "camera_reported": facts.camera_reported,
        "build_sha256": facts.build_sha256,
        "mods": list(facts.mods)[:16],
        "answers": {key: answers.get(key, DEFAULT_ANSWERS[key]) for key in DEFAULT_ANSWERS},
        "comment": comment or None,
    }


def describe(data: dict) -> list[tuple[str, str]]:
    """(label, value) rows: the report in plain words, shown before sending. Values are not translated."""
    steps = data["steps"]
    answers = {key: dict(choices)[data["answers"][key]] for key, _text, choices in QUESTIONS}
    rows = [
        ("Camera", f"{data['camera']['model']}, firmware {data['camera']['firmware']}"),
        ("Tested camera", "Yes" if data["mode"] == "supported" else "No (test)"),
        ("App", f"R Mod Assistant {data['app_version']} on {data['os']}"),
        ("Steps", ", ".join(f"{name} {RESULT_WORDS[result].lower()}" for name, result in steps.items())),
    ]
    rows += [(text, answers[key]) for key, text, _choices in QUESTIONS]
    if data["mods"]:
        rows.append(("Mods", ", ".join(data["mods"])))
    if data["rom_size"] is not None:
        rows.append(("Software copy size", f"{data['rom_size']:,} bytes"))
    if data["rom_sha256"]:
        rows.append(("Firmware code fingerprint", data["rom_sha256"]))
    rows.append(("Comment", data["comment"] or "None"))
    return rows


def send(data: dict, *, url: str = REPORT_URL, opener=urllib.request.urlopen) -> str:
    """POST the report; returns the report number. Raises ReportError with words for the person."""
    body = json.dumps(data, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(url, data=body, method="POST", headers={
        "Content-Type": "application/json", "User-Agent": f"R-Mod-Assistant/{bundle.VERSION}"})
    try:
        with opener(request, timeout=TIMEOUT) as response:
            reply = json.loads(response.read(4096).decode("utf-8"))
    except urllib.error.HTTPError as exc:
        if exc.code == 429:
            raise ReportError("Too many reports from this network just now. Try again in a minute.") from exc
        raise ReportError(f"The report service refused the report (error {exc.code}).") from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise ReportError("Couldn’t reach the report service. Check the internet connection and try again.") \
            from exc
    except ValueError as exc:
        raise ReportError("The report service sent an answer the app doesn’t understand.") from exc
    report_id = reply.get("id") if isinstance(reply, dict) else None
    if not isinstance(report_id, str) or not report_id.startswith("RM-"):
        raise ReportError("The report service sent an answer the app doesn’t understand.")
    return report_id
