"""Widget-free state of the step-by-step setup wizard (issue #16), so it can be tested headless.

The wizard walks a new R5 owner through seven steps, one at a time. Every step has a
status (done, needs action, skipped or blocked) worked out from the same objects the
window uses (AssistantState for ROM, features, toolchain and build; PrepState for the
boot card) plus the few facts the person confirms here. Progress is kept in a small
JSON file so the window can be closed and reopened; on resume every stored fact that
can be re-checked (ROM, WAVs, toolchain, the last build) is checked again before it
counts.

Returning owners get a short path, "Update my card": Features, Build (which checks the
compiler itself) and the card step. It is offered only when the one-time steps (camera,
ROM, BootDisk) are already done.

Steps 2 (ROM dump) and 3 (BootDisk) guide a Canon Basic SDHC card flow that you run
yourself in the camera, with ROM readback verification, alongside picking an
existing ROM dump or confirming an earlier BootDisk setup.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
import json
import os
from pathlib import Path
import sys

TOOLS_DIR = Path(__file__).resolve().parents[1]
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

from gui import bundle, report
from gui.i18n import LANGUAGES
from messages import joined, message, phrase

from gui.state import FAILED, OK, AssistantState

DONE, NEEDS_ACTION, SKIPPED, BLOCKED = "done", "needs action", "skipped", "blocked"
STATE_VERSION = 1
DEFAULT_STATE_FILE = Path.home() / ".r5-build-assistant" / "wizard.json"

CAMERA, ROM, BOOTDISK, FEATURES, BUILD, CARD, TEST, REPORT = (
    "camera", "rom", "bootdisk", "features", "build", "card", "test", "report")
ONE_TIME = (CAMERA, ROM, BOOTDISK)
# Steps that used to be separate: the compiler check is part of Build, and the boot markers and
# the copy are one card step. Saved progress that stopped on one of them reopens on its new home.
MERGED_STEPS = {"toolchain": BUILD, "bootcard": CARD, "copy": CARD}

TEST_RECOVERY = ("If the camera freezes or shows an error, take out the battery, then the SD card. "
                 "Put the battery back and turn the camera on without the card.")
CAMERA_CARD_CHECKLIST = ("Eject the prepared SD card from the computer. With the camera off, insert only this SD card. "
         "Use a full battery, remove any other memory card and disconnect USB and HDMI.",
         "Power on, press Playback, then press SET once.",
         "Wait for the card light to go out, then wait another 60 seconds. Keep the camera on and "
         "the card and battery doors closed during this time.",
         "Switch the camera off and return the SD card to your computer.")

TEST_CHECKLIST = (
    "Eject the card from your computer.",
    "With the camera off, put in only this card. Leave the CFexpress card out and unplug any cables.",
    "Turn the camera on. It should start as usual.",
    "Take a normal photo. It should look normal.",
    "Try your new mods. For XPan, choose XPan in the menu and take a wide and a tall photo. With the "
    "screenshot button, press RATE on a photo in playback and listen for the click.",
    "Wait for the card light to go out before you turn the camera off.",
)
# The mods are built for and tested on this camera only. Any other camera can still go through the
# one-time setup steps as a test, after the person reads what that means and agrees (test mode).
SUPPORTED_MODEL, SUPPORTED_FIRMWARE = "EOS R5", "2.2.1"
OTHER_MODEL = "Other EOS R camera"
CAMERA_MODELS = ("EOS R5", "EOS R5 C", "EOS R5 Mark II", "EOS R6", "EOS R6 Mark II", "EOS R6 Mark III", "EOS R3",
                 "EOS R1", "EOS R7", "EOS R8", "EOS R10", "EOS R50", "EOS R50 V", "EOS R100", "EOS RP", "EOS R",
                 OTHER_MODEL)
FIRMWARE_MAX = 20
# Each one-time camera step has its own switch for untested cameras (test mode). While a switch is
# False, test mode shows a "not ready for your camera yet" page instead of the step. When True, the
# step runs in untested mode (ROM saved as not checked; BootDisk never uses R5's fixed BootInfo offset
# and records an unverified result), behind the honest consent warning, and can always be skipped.
OTHER_CAMERA_READY = {ROM: True, BOOTDISK: True}


def open_setup_steps() -> tuple[str, ...]:
    """The one-time camera steps that run on an untested camera."""
    return tuple(step for step, ready in OTHER_CAMERA_READY.items() if ready)


def consent_points() -> tuple[str, ...]:
    """What the owner of an untested camera agrees to: only what the app really does there."""
    steps = open_setup_steps()
    if not steps:
        return ("There are no mods for your camera yet.",
                "For now, you choose your camera and send a short report. Nothing runs on your camera.",
                "Your report shows which cameras owners are waiting for.",
                "R Mod isn’t made or supported by Canon.")
    return ("There are no mods for your camera yet, so the camera steps add nothing to it.",
            "Nobody has tried these steps on your camera. What happens is unknown.",
            *(("The firmware-copy card calls Canon’s SaveAllRomImageToFile() to read the camera’s firmware onto "
               "the SD card without writing inside the camera; on an unknown camera it may do nothing, save a "
               "different file, or fail.",) if ROM in steps else ()),
            *(("The card-startup card calls Canon’s EnableBootDisk() and SaveAllRomImageToFile() to write the "
               "permanent BootDisk setting inside the camera and save firmware to the card; on an unknown camera "
               "its effect is unverified and turning it off hasn’t been tested.",) if BOOTDISK in steps else ()),
            "The camera may freeze. Take out the battery, then the SD card, to recover.",
            *(("Card startup is a permanent change inside the camera. Turning it off again hasn’t been tested.",)
              if BOOTDISK in steps else ()),
            "A repair by Canon can’t be ruled out.",
            "You can skip these steps and still send a report.",
            "R Mod isn’t made or supported by Canon. Whether to test is your choice.")


REPORT_URLS = {
    "xpan-crop": "https://github.com/WhiteAvocad0/r-mod/issues/new?template=xpan-test-report.yml",
    "extras": "https://github.com/WhiteAvocad0/r-mod/issues/new?template=xpan-test-report.yml",
    "shutter-feedback": "https://github.com/WhiteAvocad0/r-mod/issues/new?template=r5-test-report.yml",
}


# The sidebar groups the steps under these headings.
START, CAMERA_SETUP, MAKE, PUT_ON, FEEDBACK = "start", "camera-setup", "make", "put-on", "feedback"
GROUPS = {START: "Get started", CAMERA_SETUP: "One-time camera setup", MAKE: "Make your mod",
          PUT_ON: "Put it on your camera", FEEDBACK: "Help other owners"}


@dataclass(frozen=True)
class StepInfo:
    id: str
    number: int
    title: str
    summary: str
    one_time: bool = False
    placeholder: bool = False
    group: str = START
    camera_visit: bool = False  # the person takes the card to the camera during this step


STEPS = (
    StepInfo(CAMERA, 1, "Your camera", "Choose your camera and type its firmware version.",
             True, group=START),
    StepInfo(ROM, 2, "Copy camera firmware", "Your own copy of the camera's firmware, needed to build (one time, read-only).",
             True, group=CAMERA_SETUP, camera_visit=True),
    StepInfo(BOOTDISK, 3, "Enable card startup", "A one-time, permanent camera setting that lets it start a program "
             "from the card.", True, group=CAMERA_SETUP, camera_visit=True),
    StepInfo(FEATURES, 4, "Choose your mods", "Tick what you want the mod to do.", group=MAKE),
    StepInfo(BUILD, 5, "Build your mod", "The app makes the mod on this computer and double-checks it.", group=MAKE),
    StepInfo(CARD, 6, "Get your card ready", "Put the mod on the SD card you take photos with.", group=PUT_ON),
    StepInfo(TEST, 7, "Try it on your camera", "A short checklist for the first time you turn the camera on.",
             group=PUT_ON, camera_visit=True),
    StepInfo(REPORT, 8, "Tell us how it went", "A few questions. Nothing is sent until you press Send report.",
             group=FEEDBACK),
)
TEST_PATH = (CAMERA, ROM, BOOTDISK, FEATURES, REPORT)  # an untested camera: setup checks and a report
STEP_BY_ID = {s.id: s for s in STEPS}


@dataclass(frozen=True)
class StepStatus:
    status: str
    message: str


@dataclass
class Saved:
    """What survives closing the window. Facts that can be re-checked are re-checked on resume."""
    language: str = "en"
    camera_confirmed: bool = False  # older progress: the person ticked "EOS R5 with firmware 2.2.1"
    camera_model: str = ""
    camera_firmware: str = ""
    test_consent: str | None = None  # when the person agreed to test on an untested camera
    test_consent_steps: list = field(default_factory=list)  # the camera steps that were open then
    skipped_setup: list = field(default_factory=list)  # camera steps skipped on an untested camera
    report_id: str | None = None  # the number the report service gave the last report
    bootdisk: str = "unknown"  # "unknown", "confirmed", "verified" (R5 readback), "unverified" (test mode), "disabled"
    bootdisk_rom_path: str | None = None
    bootdisk_rom_sha256: str | None = None
    profile: str | None = None
    options: dict = field(default_factory=dict)
    rom_path: str | None = None
    rom_page: str = "prepare"
    bootdisk_page: str = "auto"
    inputs: dict = field(default_factory=dict)
    toolchain_path: str | None = None
    features_confirmed: bool = False
    build_dir: str | None = None
    card_prepared: str | None = None  # "prepared" (tab result) or "elsewhere" (the person says so)
    no_mods: bool = False  # the person unticked every mod on the Features step
    copied_sha256: str | None = None
    test_checked: list = field(default_factory=list)
    mode: str = "full"
    current: str = CAMERA
    saved_at: str = ""

    def to_json(self) -> dict:
        return {"version": STATE_VERSION, **self.__dict__}

    @classmethod
    def from_json(cls, data: dict) -> "Saved":
        if not isinstance(data, dict) or data.get("version") != STATE_VERSION:
            return cls()
        known = {k: v for k, v in data.items() if k in cls.__dataclass_fields__}
        saved = cls(**known)
        if not isinstance(saved.language, str) or saved.language not in LANGUAGES:
            saved.language = "en"
        if saved.bootdisk_page not in ("auto", "setup", "camera_enable", "camera_disable", "verify"):
            saved.bootdisk_page = "auto"
        if "rom_page" not in data and saved.rom_path:
            saved.rom_page = "file"
        if saved.rom_page not in ("prepare", "camera", "return", "file"):
            saved.rom_page = "prepare"
        saved.current = MERGED_STEPS.get(saved.current, saved.current)
        if saved.current not in STEP_BY_ID:
            saved.current = CAMERA
        if saved.bootdisk not in ("unknown", "confirmed", "verified", "unverified", "disabled"):
            saved.bootdisk = "unknown"
        if not isinstance(saved.camera_model, str) or saved.camera_model not in CAMERA_MODELS:
            saved.camera_model = ""
        if not isinstance(saved.camera_firmware, str):
            saved.camera_firmware = ""
        saved.camera_firmware = saved.camera_firmware.strip()[:FIRMWARE_MAX]
        if saved.camera_confirmed and not saved.camera_model:
            saved.camera_model, saved.camera_firmware = SUPPORTED_MODEL, SUPPORTED_FIRMWARE
        if not isinstance(saved.test_consent, str):
            saved.test_consent = None
        for name in ("test_consent_steps", "skipped_setup"):
            value = getattr(saved, name)
            setattr(saved, name, [s for s in OTHER_CAMERA_READY if s in value] if isinstance(value, list) else [])
        return saved


class Wizard:
    def __init__(self, assistant: AssistantState, *, state_file: Path | None = None, prep_supported: bool = True):
        self.a = assistant
        self.state_file = DEFAULT_STATE_FILE if state_file is None else Path(state_file)
        self.prep_supported = prep_supported
        self.saved = Saved(profile=assistant.profile, options=dict(assistant.options))
        self.build_summary = None  # a runner.BuildSummary that still verifies
        self.build_note: str | None = None
        self.copy_ok_session = False
        self._rom_size: tuple | None = None  # ((path, mtime), size) for the report
        self.a.set_strict_rom(not self.test_mode)

    # -- persistence ---------------------------------------------------------------

    def save(self) -> None:
        self.saved.profile, self.saved.options = self.a.profile, dict(self.a.options)
        self.saved.rom_path = str(self.a.rom_path) if self.a.rom_path else None
        self.saved.inputs = {k: str(v) for k, v in self.a.input_paths.items() if v}
        # The included compiler moves with the app. Persist only a separate installation.
        compiler = self.a.toolchain_path
        self.saved.toolchain_path = str(compiler) if compiler and compiler != bundle.included_toolchain() else None
        self.saved.saved_at = datetime.now().astimezone().isoformat(timespec="seconds")
        try:
            self.state_file.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.state_file.with_name(self.state_file.name + ".tmp")
            tmp.write_text(json.dumps(self.saved.to_json(), indent=2) + "\n")
            os.replace(tmp, self.state_file)
        except OSError:
            pass  # progress is a convenience; the wizard works without it

    def load(self, *, verify_build=None, verify_bootdisk=None, verify_bootdisk_untested=None) -> None:
        """Restore saved progress into the assistant state; everything re-checkable is checked again
        (ROM, WAVs and toolchain by the window's normal check loop; the build by ``verify_build``;
        verified BootDisk state by ``verify_bootdisk``; unverified test-mode BootDisk state by
        ``verify_bootdisk_untested``)."""
        try:
            data = json.loads(self.state_file.read_text())
        except (OSError, ValueError):
            return
        self.saved = Saved.from_json(data)
        s, a = self.saved, self.a
        a.set_strict_rom(not self.test_mode)
        if s.bootdisk == "verified":
            if self.test_mode or not s.bootdisk_rom_path or not s.bootdisk_rom_sha256:
                s.bootdisk = "unknown"
                s.bootdisk_rom_path = None
                s.bootdisk_rom_sha256 = None
            elif verify_bootdisk is not None and not verify_bootdisk(Path(s.bootdisk_rom_path), s.bootdisk_rom_sha256):
                s.bootdisk = "unknown"
                s.bootdisk_rom_path = None
                s.bootdisk_rom_sha256 = None
        elif s.bootdisk == "unverified":
            if not self.test_mode or not s.bootdisk_rom_path or not s.bootdisk_rom_sha256:
                s.bootdisk = "unknown"
                s.bootdisk_rom_path = None
                s.bootdisk_rom_sha256 = None
            elif verify_bootdisk_untested is not None and not verify_bootdisk_untested(
                Path(s.bootdisk_rom_path), s.bootdisk_rom_sha256
            ):
                s.bootdisk = "unknown"
                s.bootdisk_rom_path = None
                s.bootdisk_rom_sha256 = None
        if s.profile in a.manifest.profiles:
            a.set_profile(s.profile)
        for oid, value in (s.options or {}).items():
            try:
                a.set_option(oid, value)
            except (KeyError, ValueError):
                pass
        a.set_rom(Path(s.rom_path) if s.rom_path else None)
        for input_id, path in (s.inputs or {}).items():
            if input_id in a.input_paths:
                a.set_input(input_id, Path(path))
        a.set_toolchain(Path(s.toolchain_path) if s.toolchain_path else None)
        copied, checked = s.copied_sha256, list(s.test_checked)
        if s.build_dir and verify_build is not None:
            summary, note = verify_build(Path(s.build_dir))
            self.set_build(summary, note=note, save=False)
        # The copy (and the test checklist) count only for the build that still verifies.
        if self.build_summary is not None and copied == self.build_summary.sha256:
            s.copied_sha256, s.test_checked = copied, checked
        else:
            s.copied_sha256, s.test_checked = None, []

    # -- facts the person confirms or the window records -----------------------------

    @property
    def test_mode(self) -> bool:
        """The chosen camera is not the one the mods are built for: only the setup steps and a report."""
        s = self.saved
        return bool(s.camera_model) and (s.camera_model, s.camera_firmware) != (SUPPORTED_MODEL, SUPPORTED_FIRMWARE)

    def set_camera(self, model: str, firmware: str) -> None:
        """The camera the person says they have. A different camera asks for consent again."""
        model = model if model in CAMERA_MODELS else ""
        firmware = firmware.strip()[:FIRMWARE_MAX]
        s = self.saved
        if (model, firmware) == (s.camera_model, s.camera_firmware):
            return
        prev_model = s.camera_model
        s.camera_model, s.camera_firmware = model, firmware
        s.camera_confirmed = (model, firmware) == (SUPPORTED_MODEL, SUPPORTED_FIRMWARE)
        s.test_consent, s.test_consent_steps, s.skipped_setup = None, [], []
        self.a.set_strict_rom(not self.test_mode)
        if prev_model or (self.test_mode and s.bootdisk in ("verified", "disabled")) or (
            not self.test_mode and s.bootdisk == "unverified"
        ):
            s.bootdisk = "unknown"
            s.bootdisk_rom_path = None
            s.bootdisk_rom_sha256 = None
            s.bootdisk_page = "auto"
        if self.test_mode and s.mode == "update":
            s.mode = "full"
        self.save()

    def set_camera_confirmed(self, value: bool) -> None:
        """The tested camera (an EOS R5 with firmware 2.2.1), or no camera chosen."""
        self.set_camera(SUPPORTED_MODEL, SUPPORTED_FIRMWARE) if value else self.set_camera("", "")

    def set_consent(self, agreed: bool) -> None:
        self.saved.test_consent = datetime.now().astimezone().isoformat(timespec="seconds") if agreed else None
        self.saved.test_consent_steps = list(open_setup_steps()) if agreed else []
        self.save()

    @property
    def consented(self) -> bool:
        """The person agreed, and no camera step was opened to untested cameras since."""
        s = self.saved
        return bool(s.test_consent) and set(open_setup_steps()) <= set(s.test_consent_steps)

    def pending(self, step_id: str) -> bool:
        """A camera step that isn't ready for the chosen camera: its page only says so."""
        return self.test_mode and not OTHER_CAMERA_READY.get(step_id, True)

    def can_skip(self) -> bool:
        """The current step is a camera step on an untested camera that isn't finished."""
        return (self.test_mode and self.current in open_setup_steps() and
                self.status(self.current).status not in (DONE, SKIPPED))

    def skip(self) -> bool:
        """Leave the current camera step out and go on; it can still be done later."""
        if not self.can_skip():
            return False
        self.saved.skipped_setup.append(self.current)
        return self.next()

    def set_report_sent(self, report_id: str) -> None:
        self.saved.report_id = report_id
        self.save()

    def number(self, step_id: str) -> int:
        """The step's number as shown: its place on the full setup, or on the shorter test path."""
        steps = TEST_PATH if self.test_mode else tuple(s.id for s in STEPS)
        return steps.index(step_id) + 1 if step_id in steps else STEP_BY_ID[step_id].number

    def total(self) -> int:
        return len(TEST_PATH) if self.test_mode else len(STEPS)

    def set_bootdisk(
        self,
        value: str,
        *,
        rom_path: Path | None = None,
        rom_sha256: str | None = None,
    ) -> None:
        if value not in ("unknown", "confirmed", "verified", "unverified", "disabled"):
            raise ValueError(f"unknown BootDisk state {value!r}")
        if value in ("verified", "unverified"):
            if rom_path is None or not rom_sha256:
                raise ValueError("Verified BootDisk state requires a readback ROM dump path and SHA-256")
            self.saved.bootdisk_rom_path = str(rom_path)
            self.saved.bootdisk_rom_sha256 = str(rom_sha256)
        else:
            self.saved.bootdisk_rom_path = None
            self.saved.bootdisk_rom_sha256 = None
        self.saved.bootdisk = value
        self.save()

    def confirm_features(self) -> None:
        self.saved.features_confirmed = True
        self.save()

    def features_changed(self) -> None:
        """A different selection invalidates the build (and so the copy)."""
        self.saved.features_confirmed = False
        if self.build_summary is not None and not self._build_matches(self.build_summary):
            self.set_build(None)
        self.save()

    def set_build(self, summary, *, note: str | None = None, save: bool = True) -> None:
        self.build_summary = summary
        self.build_note = note
        self.saved.build_dir = str(summary.output_dir) if summary is not None else None
        self.saved.copied_sha256 = None
        self.copy_ok_session = False
        self.saved.test_checked = []
        if save:
            self.save()

    def set_card_prepared(self, how: str | None) -> None:
        if how not in (None, "prepared", "elsewhere"):
            raise ValueError(how)
        self.saved.card_prepared = how
        self.save()

    def set_copied(self, sha256: str) -> None:
        if self.build_summary is None or sha256 != self.build_summary.sha256:
            raise ValueError("the copied file is not the current build")
        self.saved.copied_sha256 = sha256
        self.copy_ok_session = True
        self.save()

    def set_test_item(self, index: int, checked: bool) -> None:
        items = set(self.saved.test_checked)
        (items.add if checked else items.discard)(index)
        self.saved.test_checked = sorted(i for i in items if 0 <= i < len(TEST_CHECKLIST))
        self.save()

    # -- statuses ------------------------------------------------------------------------

    def _build_matches(self, summary) -> bool:
        options = dict(self.a.options) if any(self.a.profile in o.profiles for o in self.a.manifest.options.values()) \
            else {}
        return summary.profile == self.a.profile and summary.options == options and summary.sha256_matches_build_json

    def status(self, step_id: str) -> StepStatus:
        st = self._status(step_id)
        if self.test_mode and step_id in self.saved.skipped_setup and st.status != DONE:
            return StepStatus(SKIPPED, "You skipped this step.")
        return st

    def _status(self, step_id: str) -> StepStatus:
        a, s = self.a, self.saved
        if step_id == CAMERA:
            if not s.camera_model:
                return StepStatus(NEEDS_ACTION, "Choose your camera.")
            if not firmware_looks_valid(s.camera_firmware):
                return StepStatus(NEEDS_ACTION, "Type your camera’s firmware version, for example 2.2.1.")
            if not self.test_mode:
                return StepStatus(DONE, "EOS R5 with firmware 2.2.1: the mods are tested on this camera.")
            if not self.consented:
                return StepStatus(NEEDS_ACTION, "Read the note about your camera and decide whether to help.")
            return StepStatus(DONE, message("{model}, firmware {firmware}: no mods yet. You chose to help.",
                                            model=s.camera_model, firmware=s.camera_firmware))
        if step_id == REPORT:
            if s.report_id:
                return StepStatus(DONE, message("Report sent. Its number is {id}.", id=s.report_id))
            return StepStatus(NEEDS_ACTION, "Optional: answer a few questions and send your report.")
        if self.pending(step_id):
            return StepStatus(SKIPPED, "This step isn’t ready for your camera yet.")
        if self.test_mode and step_id == FEATURES:
            return StepStatus(SKIPPED, "No mods are built for your camera yet.")
        if self.test_mode and step_id in (BUILD, CARD, TEST):
            return StepStatus(BLOCKED, "No mods are built for your camera yet.")
        if step_id == ROM:
            check = a.rom_check()
            if a.rom_path is None:
                if self.test_mode:
                    return StepStatus(NEEDS_ACTION, "Copy your camera’s firmware, choose an existing file, or skip this step.")
                return StepStatus(NEEDS_ACTION, "A verified firmware copy is needed to continue.")
            if check.status == OK:
                if not self.test_mode and check.facts and check.facts.get("verified") is False:
                    return StepStatus(NEEDS_ACTION, "Checking the ROM...")
                return StepStatus(DONE, check.message)
            if check.status == FAILED:
                return StepStatus(NEEDS_ACTION, message("The ROM was refused: {reason}", reason=phrase(check.message)))
            return StepStatus(NEEDS_ACTION, "Checking the ROM...")
        if step_id == BOOTDISK:
            if self.test_mode:
                if s.bootdisk == "unverified":
                    return StepStatus(DONE, "Returned firmware copy saved (card startup could not be verified on this camera).")
                if s.bootdisk == "confirmed":
                    return StepStatus(DONE, "Card startup marked done by you (not verified by the app).")
                return StepStatus(NEEDS_ACTION, "Run this step, confirm it yourself, or skip this step.")
            if s.bootdisk == "verified":
                return StepStatus(DONE, "BootDisk is enabled (verified by ROM readback: BootInfo +0x04 = 0xFFFFFFFF).")
            if s.bootdisk == "confirmed":
                return StepStatus(DONE, "BootDisk is enabled, confirmed by you (not verified by the app).")
            if s.bootdisk == "disabled":
                return StepStatus(NEEDS_ACTION, "BootDisk is disabled (verified by ROM readback: BootInfo +0x04 = 0x00000000). Enable it to run autoexec.bin.")
            return StepStatus(NEEDS_ACTION, "Continue once card startup is verified or you confirm a previous check.")
        if step_id == FEATURES:
            missing = self._feature_problems()
            if missing:
                return StepStatus(NEEDS_ACTION, joined(" ", missing))
            return StepStatus(DONE, message(
                "{label}.",
                label=phrase(a.manifest.profiles[a.profile].label))) if s.features_confirmed \
                else StepStatus(NEEDS_ACTION, "Check your choice, then press Continue.")
        if step_id == BUILD:
            needed = [STEP_BY_ID[x].title for x in (ROM, FEATURES) if self.status(x).status != DONE]
            if self.build_summary is not None and self._build_matches(self.build_summary):
                return StepStatus(DONE, "Your mod is built and double-checked.")
            if needed:
                return StepStatus(BLOCKED, message("Finish first: {steps}.", steps=joined(", ", needed)))
            check = a.toolchain_check()
            if check.status == FAILED:
                return StepStatus(NEEDS_ACTION, message("The compiler was refused: {reason}", reason=phrase(check.message)))
            if check.status != OK:
                return StepStatus(NEEDS_ACTION, "Checking the compiler..." if a.toolchain_path is not None else
                                  "The compiler is needed to build. Choose its bin folder below.")
            return StepStatus(NEEDS_ACTION, self.build_note or "Press Build my mod.")
        if step_id == CARD:
            if self.status(BUILD).status != DONE:
                return StepStatus(BLOCKED, "Build your mod first.")
            if s.copied_sha256 and self.build_summary and s.copied_sha256 == self.build_summary.sha256:
                return StepStatus(DONE, "Your mod is on the card and was checked.")
            if s.card_prepared is None:
                if not self.prep_supported:
                    return StepStatus(NEEDS_ACTION, "Getting a card ready works on macOS only. Get the card ready on "
                                                    "a Mac, then say it is already done here.")
                if s.mode == "update":
                    return StepStatus(NEEDS_ACTION, "Formatting the card in the camera removes what lets it start the "
                                                    "mod. Get the card ready again: nothing is written if it is "
                                                    "still in place.")
                return StepStatus(NEEDS_ACTION, "Choose your SD card and get it ready.")
            return StepStatus(NEEDS_ACTION, "Now put the mod on the card.")
        if step_id == TEST:
            if self.status(CARD).status != DONE:
                return StepStatus(BLOCKED, "Put the mod on your card first.")
            if len(s.test_checked) == len(TEST_CHECKLIST):
                return StepStatus(DONE, "All checked. Please tell us how it went.")
            return StepStatus(NEEDS_ACTION, message(
                "{checked} of {total} checked. Tick every item to finish.",
                checked=len(s.test_checked), total=len(TEST_CHECKLIST)))
        raise KeyError(step_id)

    def _feature_problems(self) -> list[str]:
        """What the chosen features still need (the WAV files), before they can be used."""
        if self.saved.no_mods:
            return ["Tick at least one mod."]
        problems = []
        for view in self.a.input_views():
            if view.policy == "required" and view.path is None:
                problems.append(message('Pick the {label}.', label=phrase(view.label)))
            elif view.policy == "required" and view.check.status != OK:
                problems.append(message(
                    "The {label} was refused: {message}",
                    label=phrase(view.label), message=phrase(view.check.message)) if view.check.status == FAILED
                                else message('The {label} is being checked.', label=phrase(view.label)))
        return problems

    def statuses(self) -> dict[str, StepStatus]:
        return {step.id: self.status(step.id) for step in STEPS}

    # -- paths and navigation ----------------------------------------------------------

    def one_time_done(self) -> list[str]:
        """One-time steps that are not done (empty means the short path is available)."""
        return [STEP_BY_ID[x].title for x in ONE_TIME if self.status(x).status != DONE]

    def path(self) -> list[str]:
        if self.test_mode:
            return list(TEST_PATH)
        if self.saved.mode == "update":
            # The card step stays on the short path: a format in the camera removes its boot markers,
            # and getting the card ready writes nothing when they are still there.
            return [FEATURES, BUILD, CARD]
        return [s.id for s in STEPS]

    def start_update(self) -> list[str]:
        """Switch to the short path; returns the reasons it isn't available (empty on success)."""
        if self.test_mode:
            return ["No mods are built for your camera yet, so there is no card to update."]
        missing = self.one_time_done()
        if missing:
            return [message('First finish the one-time steps: {steps}.', steps=joined(', ', missing))]
        self.saved.mode = "update"
        self.saved.features_confirmed = False
        self.saved.card_prepared = None  # the card may have been formatted since; check it again
        self.saved.current = FEATURES
        self.save()
        return []

    def start_full(self) -> None:
        """Back to every step, staying on the current step."""
        self.saved.mode = "full"
        self.save()

    @property
    def current(self) -> str:
        if self.saved.current not in self.path():
            self.saved.current = self.path()[0]
        return self.saved.current

    def can_leave(self, step_id: str | None = None) -> bool:
        """Next is allowed once the step is done or skipped."""
        return self.status(step_id or self.current).status in (DONE, SKIPPED)

    def is_last(self) -> bool:
        return self.current == self.path()[-1]

    def next_blockers(self) -> list[str]:
        """Why Next (or Finish, on the last step) can't be pressed yet; empty means it can."""
        st = self.status(self.current)
        if st.status in (DONE, SKIPPED):
            return []
        if self.current == FEATURES and not self._feature_problems():
            return []  # pressing Next is what confirms the choice
        if self.current == REPORT:
            return []  # the report is optional
        return [st.message]

    def next(self) -> bool:
        """Go to the next step; False if the step isn't finished or this is the last step."""
        if self.next_blockers():
            return False
        if self.current == FEATURES:
            self.saved.features_confirmed = True
        path = self.path()
        if self.is_last():
            self.save()
            return False
        self.saved.current = path[path.index(self.current) + 1]
        self.save()
        return True

    def back(self) -> bool:
        path = self.path()
        i = path.index(self.current)
        if i == 0:
            return False
        self.saved.current = path[i - 1]
        self.save()
        return True

    def can_goto(self, step_id: str) -> bool:
        """The sidebar may jump to any step on the path that is not blocked."""
        return step_id in self.path() and self.status(step_id).status != BLOCKED

    def goto(self, step_id: str) -> bool:
        if not self.can_goto(step_id):
            return False
        self.saved.current = step_id
        self.save()
        return True

    # -- the report ------------------------------------------------------------------------

    def _result(self, step_id: str) -> str:
        """A step as the report records it."""
        st = self.status(step_id).status
        if step_id == BOOTDISK and self.test_mode and st == DONE and self.saved.bootdisk == "unverified":
            return "unknown"
        if st == DONE:
            return "ok"
        if st == SKIPPED or (self.test_mode and step_id not in self.path()):
            return "skipped"
        return "not_recorded"

    def guide_for(self, step_id: str) -> Guide:
        """The step copy for the active camera mode (removes R5-only sizes/addresses in test mode)."""
        if self.test_mode and step_id in TEST_MODE_GUIDE:
            return TEST_MODE_GUIDE[step_id]
        return GUIDE[step_id]

    def setup_facts(self) -> dict:
        """What the ROM-copy and BootDisk steps recorded, for the report.

        ``firmware_fingerprint`` is meant for a SHA-256 of the camera's fixed program code only. A hash of
        the whole software copy is not sent: the copy holds per-camera settings, so that hash would single
        out one camera. ``camera_reported`` is the model and firmware as a card script read them from the
        camera (no script does yet). Anything left as None is sent as "not recorded"."""
        size = None
        path = self.a.rom_path
        if path is not None and self.status(ROM).status == DONE:
            try:
                size = path.stat().st_size
            except OSError:
                pass
        return {"firmware_fingerprint": None, "rom_size": size, "rom_result": self._result(ROM),
                "bootdisk_result": self._result(BOOTDISK), "camera_reported": None}

    def report_facts(self) -> report.Facts:
        setup = self.setup_facts()
        built = self.build_summary if self.status(BUILD).status == DONE else None
        mods = ()
        if built is not None:
            manifest = self.a.manifest
            mods = (built.profile,) + tuple(
                f"{k}:{v}" for k, v in sorted(built.options.items())
                if v and k in manifest.options and v != manifest.options[k].default)
        return report.Facts(
            mode="test" if self.test_mode else "supported",
            model=self.saved.camera_model or "unknown", firmware=self.saved.camera_firmware,
            steps={"rom": setup["rom_result"], "bootdisk": setup["bootdisk_result"], "build": self._result(BUILD),
                   "card": self._result(CARD), "test": self._result(TEST)},
            rom_sha256=setup["firmware_fingerprint"], rom_size=setup["rom_size"],
            camera_reported=setup["camera_reported"], mods=mods)

    def report_url(self) -> str:
        return REPORT_URLS.get(self.a.profile, REPORT_URLS["xpan-crop"])


# -- the words on each step: what and why, what you do, and technical details ----------


def firmware_looks_valid(text: str) -> bool:
    """A firmware version as the camera shows it, such as 2.2.1 or 1.0.2."""
    parts = text.split(".")
    return 2 <= len(parts) <= 4 and all(p.isdigit() and len(p) <= 3 for p in parts) and len(text) <= FIRMWARE_MAX


SMALL_CARD, ANY_CARD = "small", "any"
CARD_BADGES = {SMALL_CARD: "SD card ≤ 32 GB", ANY_CARD: "Photo SD card"}  # named on the step


@dataclass(frozen=True)
class Need:
    """One thing a step needs, such as the SD card, the computer or the camera."""
    what: str
    detail: str
    card: str | None = None  # SMALL_CARD or ANY_CARD: the card size this step needs


@dataclass(frozen=True)
class Guide:
    why: str
    todo: str | tuple[str, ...]  # numbered steps, or one paragraph
    details: str
    needs: tuple[Need, ...] = ()

    @property
    def card(self) -> str | None:
        """The card size this step needs (step 1's overview names several, so it has none)."""
        sizes = {n.card for n in self.needs if n.card}
        return sizes.pop() if len(sizes) == 1 else None


_CAMERA_READY = Need("Camera", "Fully charged battery. Remove any other memory card and unplug USB and HDMI.")
_MAC = Need("Computer", "A Mac with a built-in SD card slot (USB card readers are not offered).")
_SMALL_CARD = Need("SD card", "32 GB or smaller (SDHC, FAT32), formatted in the camera, with at least 300 MiB "
                   "free and no AUTOEXEC.BIN on it. Bigger SDXC cards are refused for this step.", SMALL_CARD)


GUIDE = {
    CAMERA: Guide(
        "The mods are built for and tested on the original Canon EOS R5 with firmware 2.2.1. Owners of "
        "other EOS R cameras can help too.",
        ("On the camera, press MENU and open the yellow Setup tab (the wrench).",
         "Go to the last Setup page and choose Firmware. The version is shown there.",
         "Check the model name on the front of the camera."),
        "Keep the firmware version that is already on your camera. Step 2 checks the copy of the camera’s "
        "software itself. Mods for other cameras need a port first: see docs/porting.md.",
        (Need("Camera", "Your EOS R camera and a fully charged battery. The mods work on an EOS R5 with "
              "firmware 2.2.1."),
         Need("Small SD card", "32 GB or less, for steps 2 and 3. You only need it once.", SMALL_CARD),
         Need("Photo SD card", "The SD card you take photos with, for steps 6 and 7. Any size works.", ANY_CARD),
         Need("Computer", "A Mac with a built-in SD card slot to get cards ready. On Windows or Linux the app "
              "can build the mod and copy it, but it can’t get cards ready."),
         Need("Compiler", "Included in this app." if bundle.is_frozen() else
              "The free GNU Arm 15.2.1 compiler. Step 5 helps you set it up."),
         Need("Camera visits", "Three: steps 2, 3 and 7 ask you to take the card to the camera."))),
    ROM: Guide(
        "Make a private copy of your camera’s firmware for the build. This step reads the camera’s "
        "firmware and saves a copy on your computer.",
        CAMERA_CARD_CHECKLIST,
        "The dump must be exactly 67,108,864 bytes and pass the builder's strict admission (check_rom: checksum, "
        "startup bytes and, for XPan, fingerprinted pages), plus the four BootInfo/IsScriptMode fingerprints "
        "(0xE0B38CD4, 0xE00068C0, 0xE0006FC4, 0xE06F73DC). Canon Basic on R5 2.2.1 uses SCRIPT (6 B) at FAT32 "
        "VBR byte 496 (0x1F0), 17-byte script.req ('for DC_scriptdisk'), and extend.m calling "
        "SaveAllRomImageToFile() (requires >= 300 MiB free and no AUTOEXEC.BIN or native boot markers). "
        "SDXC/exFAT cards (>= 0x4000000 sectors) check LBA-1 for SCRIPT and are untested, so guided Canon "
        "Basic refuses them. Keep your ROM dump private; gang2NN.bin is not needed.",
        (_SMALL_CARD, _MAC, _CAMERA_READY)),
    BOOTDISK: Guide(
        "The BootDisk setting lets your R5 run the mod from an SD card when you turn it on. "
        "It stays enabled even after you remove or format the card. There is no "
        "official Canon uninstaller.",
        CAMERA_CARD_CHECKLIST,
        "EnableBootDisk() (0xE0B38D62) writes 0xFFFFFFFF to BootInfo +0x04 (file offset 0x3FF8004). The guided "
        "script calls EnableBootDisk() followed by SaveAllRomImageToFile() so the returned gang1NN.bin lets the "
        "app verify BootInfo +0x04, check loader invariants (+0x00 == 0, +0x0C/+0x10..+0x1F/+0x24 == 0xFFFFFFFF), "
        "compare the first 48 bytes against an earlier dump, and immediately remove extend.m and script.req so a "
        "stray SET cannot repeat a flash write. DisableBootDisk() (0xE0B38D74, writing 0x00000000) is the stock "
        "inverse in the R5 2.2.1 ROM, but it has NOT been tested on hardware yet. The app itself never writes "
        "camera flash or NVRAM: you run the card in the camera.",
        (_SMALL_CARD, _MAC, _CAMERA_READY)),
    FEATURES: Guide(
        "Tick only what you want. Each mod works on its own, except custom sounds, which is a separate "
        "build.",
        ("Tick the mods you want.",
         "For custom sounds, choose your startup and shutter sound files.",
         "Press Continue."),
        "XPan adds a 2.71:1 panoramic crop. The screenshot button and the recording sounds work with or "
        "without XPan; without it they are a separate build. Custom sounds play your own startup and shutter "
        "sounds; their files must be WAV, 48 kHz, mono, 16-bit PCM (see docs/usage.md for an ffmpeg command). "
        "They are embedded unchanged. Step 7 walks you through testing what you chose.",
        (Need("Files", "Custom sounds only: two WAV files, 48 kHz, mono, 16-bit PCM."),)),
    BUILD: Guide(
        "The app turns your choices into the mod, on this computer. It usually takes under a minute. "
        "Nothing is uploaded.",
        ("Check the list of mods. Press Change to pick again.",
         "Press Build my mod and wait for the result.",
         "Press Continue."),
        "The build runs python3 tools/build.py with the exact arguments shown in the build log, in a separate "
        "process. The result is hashed again and compared with build.json, and BUILD-CONTENTS.txt lists what "
        "is inside. The compiler (GNU Arm 15.2.1) goes through the builder’s toolchain check (target "
        "arm-none-eabi, GCC 15.2.1) first. The app never downloads anything."),
    CARD: Guide(
        "Put the mod on the SD card you take photos with. Any size of card works from here on.",
        ("Copy your photos and videos to your computer, just in case.",
         "If you want to format the card, do it in the camera, not on your computer.",
         "Put the card in your Mac’s built-in SD card slot, then choose it below.",
         "Press Get this card ready, then Put the mod on the card."),
        "Getting the card ready writes two Canon boot markers (EOS_DEVELOP and BOOTDISK) so a camera that can "
        "start the mod loads it from this card. The app saves a backup of the card’s boot sectors first, so you "
        "can undo it. Formatting the card in the camera removes the markers: get the card ready again after a "
        "format. Then autoexec.bin is copied to a temporary file, read back, renamed and read back again against "
        "build.json. Any autoexec.bin already on the card is backed up to the build folder first.",
        (Need("SD card", "The card you take photos with, formatted in the camera.", ANY_CARD), _MAC)),
    TEST: Guide(
        "Take your camera and go through this list. Tick each item as you go.",
        ("Work through the checklist with your camera.",
         TEST_RECOVERY,
         "Tell us how it went in the next step."),
        "Never attach your camera software copy (ROM), photos or card images to a report. Quote the "
        "source_manifest_sha256 from build.json so others can tell which build you tested.",
        (Need("SD card", "Only the card with the mod on it. Leave the CFexpress card out for the first test.",
              ANY_CARD), _CAMERA_READY)),
    REPORT: Guide(
        "Your answers help decide which cameras get the mods next. Nothing is sent until you press Send report.",
        ("Answer the questions.",
         "Check what will be sent.",
         "Press Send report, then Finish."),
        "The report goes to reports.rcount.app, a small service run by the R Mod maintainer on Cloudflare. It "
        "stores the answers, the app version, your computer’s system name, the camera model and firmware you "
        "chose, which steps finished, the size of your software copy and the mods you built. It never receives "
        "the software copy or its fingerprint, photos, serial numbers, file paths, names or email addresses, and "
        "it doesn’t store your IP address. To have a report deleted, open an issue quoting its "
        "number."),
}

TEST_MODE_GUIDE = {
    ROM: Guide(
        "Try making a private copy of your camera’s firmware. This step is untested on your camera and saves "
        "the copy without checking it.",
        CAMERA_CARD_CHECKLIST,
        "The card script calls only Canon’s named SaveAllRomImageToFile() procedure (no hardcoded R5 addresses "
        "and no flash or NVRAM writes). If your camera does not support Canon Basic script disks or does not "
        "register that procedure, the script may do nothing or stop with an error. File names and sizes can "
        "differ from the R5’s 64 MiB gang1NN.bin. In test mode the app accepts a regular firmware file from "
        "1 MiB to 256 MiB, saves a private copy with SHA-256 readback, removes extend.m and script.req from "
        "the card, and marks the copy as not checked. The builder still accepts only a verified EOS R5 (2.2.1) "
        "copy. Keep your copy private; never upload or share it.",
        (_SMALL_CARD, _MAC, _CAMERA_READY)),
    BOOTDISK: Guide(
        "A permanent setting inside the camera that lets it start a program from an SD card. There are no mods "
        "for your camera yet, turning it off is untested, and the app cannot verify whether it worked on your "
        "camera.",
        CAMERA_CARD_CHECKLIST,
        "The card script calls Canon’s named EnableBootDisk() procedure followed by SaveAllRomImageToFile() "
        "(no hardcoded R5 addresses). Whether EnableBootDisk() or DisableBootDisk() exists, changes only one "
        "setting, or can be undone on your camera has not been tested on hardware; even on the EOS R5 (2.2.1), "
        "DisableBootDisk() is hardware-untested. Because BootInfo’s location is known only for the EOS R5 "
        "(2.2.1), the app never reads that offset on another camera: it saves the returned copy, removes "
        "extend.m and script.req from the card, compares bytes against your Step 2 copy if present, and "
        "records the result as unverified.",
        (_SMALL_CARD, _MAC, _CAMERA_READY)),
}
