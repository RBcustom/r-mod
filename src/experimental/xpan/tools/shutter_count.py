"""Build-side owner of the opt-in shutter count in the Setup menu (--shutter-count, issue #42).

Two value-less Setup-menu items show the camera's lifetime counters instead of their
names: total pictures, and (with "both") the mechanical shutter. shutter_count.c reads
them with Canon's own read-only property getter, when Canon builds the menu page and on
the worker task while the camera is idle, and serves them through Canon's string getter:
the window the XPan Q label already owns with the crop, shutter_label_hook.S without it.

Admits the choice, names the hook extensions and checks the linked image: the bindings,
the state's place, and that no entry able to change a counter or a property is in it.
"""
from __future__ import annotations

import re
import struct

from contracts import thumb_branch

OFF = "off"
TOTAL = "total"
BOTH = "both"
CHOICES = (OFF, TOTAL, BOTH)
FLAG = "--shutter-count"
LINES = {TOTAL: 1, BOTH: 2}  # R5_SHUTTER_COUNT
GUARD_EXTENSION = "shutter-count-guards.json"  # guard pages only, every build with the option
HOOK_EXTENSION = "shutter-label-hooks.json"    # the string getter window, without the crop only
C_MODULES = ("shutter_count",)
ASM_MODULES = (("shutter_label_hook.S", "shutter-label-hook.o"),)  # without the crop only
SOURCE_NAMES = ("shutter_count.h", "shutter_count.c", "shutter_label.inc", "shutter_label_hook.S")
TOOL_NAMES = ("shutter_count.py", GUARD_EXTENSION, HOOK_EXTENSION)

HOOK = (0xE0B5D22C, 8, "70b5044601210e20")
HOOK_ENTRY = "shutter_label_entry"
Q_LABEL_ENTRY = "q_label_entry"
GETTER = 0xE07F265F
SYMBOLS = ("shutter_count_step", "shutter_count_text", "shutter_count_format", "shutter_count_api", "shutter_count_state")
ORIGINAL = {HOOK_ENTRY: "shutter_label_original", Q_LABEL_ENTRY: "q_label_original_getter"}
HOOK_SYMBOLS = (HOOK_ENTRY, ORIGINAL[HOOK_ENTRY])
Q_LABEL_DELEGATE = 0x1E  # q_label_entry: the Q label's own tests, then the code below
STATE_BYTES = 4 * 15 + 2 * 2 * 40  # struct shutter_count_state
# What shutter_count.o may import; the screenshot's two words only with --screenshot.
IMPORTS = {"root_mod_active"}
SCREENSHOT_IMPORTS = {"one_press_state", "inject_guard"}
# Canon code that can change a lifetime counter or a property. None may be named in the image.
FORBIDDEN = {
    0xE0C695EC: "po.relcount.set",
    0xE0C695F2: "po.relcount.clear",
    0xE0C695C8: "po.relcount.print",
    0xE054CB66: "scsWriteReleaseCount",
    0xE0C96F84: "release counter publisher",
    0xE02833E0: "mechanical counter publisher",
    0xE077295E: "RAM release counter increment",
    0xE07F2098: "PropertyMgr setter",
}


def admit_choice(choice: str | None) -> str:
    choice = OFF if choice is None else choice
    if choice not in CHOICES:
        raise ValueError(f"unknown {FLAG} {choice!r}; choose one of {', '.join(CHOICES)}")
    return choice


def enabled(choice: str) -> bool:
    return choice != OFF


def define(choice: str) -> str:
    return f"-DR5_SHUTTER_COUNT={LINES[choice]}"


def extensions(crop: bool) -> tuple[str, ...]:
    """The string getter window belongs to the XPan Q label when the crop is built."""
    return (GUARD_EXTENSION,) if crop else (GUARD_EXTENSION, HOOK_EXTENSION)


def facts(choice: str) -> dict:
    choice = admit_choice(choice)
    if not enabled(choice):
        raise ValueError("shutter count facts need --shutter-count total or both")
    lines = [{"shows": "total pictures", "property": "0x12000003", "string_id": "0x150a",
              "replaces": "Manual/software URL"}]
    if choice == BOTH:
        lines.append({"shows": "mechanical shutter", "property": "0x12000001", "string_id": "0x0899",
                      "replaces": "Certification Logo Display"})
    return {"choice": choice, "lines": lines, "language": "English menus only", "getter": hex(GETTER),
            "writes_camera_state": False}


def check_hooks(hooks: list[dict], *, selected: bool, crop: bool) -> None:
    """One owner of the string getter window: the Q label with the crop, this option without it."""
    window = [(int(h["va"], 16), h["length"], h["original_hex"].lower(), h["destination"]) for h in hooks
              if h["destination"] in (HOOK_ENTRY, Q_LABEL_ENTRY) or int(h["va"], 16) == HOOK[0]]
    if crop:
        bad = any(row[3] == HOOK_ENTRY for row in window) or (selected and window != [(*HOOK, Q_LABEL_ENTRY)])
    else:
        bad = window != ([(*HOOK, HOOK_ENTRY)] if selected else [])
    if bad:
        raise ValueError(f"shutter count hook inventory disagrees with {FLAG}")


def forbidden_entries(data: bytes, once: tuple[int, ...] = ()) -> list[str]:
    """`once`: entries another option needs, each named one time and no more (focus_bracket.py COUNT_ENTRIES)."""
    return [name for va, name in FORBIDDEN.items()
            if sum(data.count(struct.pack("<I", at)) for at in (va, va | 1)) > (va in once)]


def check_object(undefined: str, disassembly: str, *, screenshot: bool) -> None:
    """shutter_count.o alone: its imports, and no movt, so any ROM address in it is a literal the image scan sees."""
    imports = {line.split()[-1] for line in undefined.splitlines() if line.strip()}
    if imports != IMPORTS | (SCREENSHOT_IMPORTS if screenshot else set()):
        raise ValueError("shutter count: unexpected imports: " + ", ".join(sorted(imports)))
    if re.search(r"\bmovt\b", disassembly):
        raise ValueError("shutter count: a movt constant in shutter_count.o")


def hook_code(at: int, original: int, text: int, choice: str) -> bytes:
    """The machine code of shutter_label.inc linked at `at`, with r1 and lr pushed: the id tests, the return to
    Canon's getter for every other id, and the served path."""
    code = bytes.fromhex("a0f69901" "41b1") if choice == BOTH else b""  # subw r1,r0,#0x899; cbz r1,serve
    code += bytes.fromhex("41f20a51" "81ea0001" "19b1" "bde80240")  # movw r1,#0x150a; eor.w r1,r1,r0; cbz; ldmia {r1,lr}
    code += thumb_branch(at + len(code), original | 1, link=False)
    code += bytes.fromhex("bde80240" "10b5" "0446")  # ldmia {r1,lr}; push {r4,lr}; mov r4,r0
    code += thumb_branch(at + len(code), original | 1, link=True)
    code += bytes.fromhex("0146" "2046")  # mov r1,r0; mov r0,r4
    code += thumb_branch(at + len(code), text | 1, link=True)
    return code + bytes.fromhex("10bd")  # pop {r4,pc}


def check_hook_code(data: bytes, symbols: dict, choice: str, owner: str) -> None:
    """The linked hook, its replay of Canon's first 8 bytes and its patch record, byte for byte."""
    load = symbols["_resident_load_offset"] - symbols["_resident_start"]
    entry, original = symbols[owner], symbols[ORIGINAL[owner]]
    start = entry + (2 if owner == HOOK_ENTRY else Q_LABEL_DELEGATE)
    code = hook_code(start, original, symbols["shutter_count_text"], choice)
    replay = bytes.fromhex(HOOK[2] + "dff800f0") + struct.pack("<I", HOOK[0] + HOOK[1] | 1)  # ldr.w pc,[pc]
    if (data[load + entry:load + entry + 2] != bytes.fromhex("02b5")  # push {r1,lr}
            or data[load + start:load + start + len(code)] != code
            or original % 4 or data[load + original:load + original + len(replay)] != replay):
        raise ValueError("shutter count: the linked string getter hook differs from its source")
    patch = struct.pack("<3I", HOOK[0], entry | 1, HOOK[1]) + bytes.fromhex(HOOK[2])
    if data.count(patch) != 1 or data.count(struct.pack("<I", HOOK[0])) != 1:
        raise ValueError("shutter count: the string getter patch record differs")


def verify_linked(data: bytes, symbols: dict, sizes: dict, t: dict, hooks: list[dict], *, crop: bool,
                  minimum_user_left: int, remaining_user_bytes: int, once: tuple[int, ...] = ()) -> dict:
    """Check the finalized image; return the linked record."""
    expected = SYMBOLS if crop else (*SYMBOLS, *HOOK_SYMBOLS)
    missing = [n for n in expected if n not in symbols]
    if missing:
        raise ValueError("shutter count symbols missing from opt-in build: " + ", ".join(missing))
    if crop and any(n in symbols for n in HOOK_SYMBOLS):
        raise ValueError("shutter count: two owners of the string getter window")
    if remaining_user_bytes < minimum_user_left:
        raise ValueError("shutter count Canon heap floor")
    check_hooks(hooks, selected=True, crop=crop)
    state = symbols["shutter_count_state"]
    if state % 4 or sizes.get("shutter_count_state") != STATE_BYTES or not (
            symbols["_bss_start"] <= state <= state + STATE_BYTES <= symbols["_bss_objects_end"]):
        raise ValueError("shutter_count_state outside owned BSS")
    for name in expected:
        if name != "shutter_count_state" and not symbols["_resident_start"] <= symbols[name] < symbols["_resident_data_end"]:
            raise ValueError(name + " outside resident initialized section")
    at = symbols["_resident_load_offset"] + symbols["shutter_count_api"] - symbols["_resident_start"]
    read, getter, active = struct.unpack_from("<3I", data, at)
    if getter != GETTER or active != symbols.get("root_mod_active", -1) | 1 or not read & 1 or not symbols["_resident_start"] <= read < symbols["_resident_data_end"]:
        raise ValueError("linked shutter count API table mismatch")
    owner = Q_LABEL_ENTRY if crop else HOOK_ENTRY
    check_hook_code(data, symbols, t["choice"], owner)
    hits = forbidden_entries(data, once)
    if hits:
        raise ValueError("shutter count: an entry that can change a counter or property is in the image: " + ", ".join(hits))
    return {**t, "hook_owner": owner, "state_address": state,
            "remaining_user_bytes": remaining_user_bytes, "hardware_verified": False}
