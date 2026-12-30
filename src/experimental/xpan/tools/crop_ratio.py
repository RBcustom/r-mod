"""Build-side owner of the opt-in crop ratio set in the camera (--crop-ratio, with the XPan crop only).

crop_ratio.c holds every number the crop's hooks need for one height and switches all of them
at once, only while Canon has no photo in work. This module admits the choice, names the hook
extension and checks the linked image.
"""
from __future__ import annotations

import struct

OFF = "off"
CAMERA = "camera"
CHOICES = (OFF, CAMERA)
FLAG = "--crop-ratio"
DEFINE = "-DR5_CROP_RATIO=1"
HOOK_EXTENSION = "crop-ratio-hooks.json"
C_MODULES = ("crop_ratio", "crop_menu", "crop_store", "crop_icon")
ASM_MODULES = (("crop_ratio_hook.S", "crop-ratio-hook.o"), ("crop_menu_hooks.S", "crop-menu-hooks.o"))
SOURCE_NAMES = ("crop_ratio.h", "crop_ratio.c", "crop_ratio_hook.S", "crop_menu.h", "crop_menu.c", "crop_menu_hooks.S",
                "crop_store.h", "crop_store.c", "crop_icon.h", "crop_icon.c")
TOOL_NAMES = ("crop_ratio.py", HOOK_EXTENSION)

HOOK_ENTRY = "crop_ratio_entry"
HOOKS = ((0xE0B44620, 8, "2de9fc478146454e", HOOK_ENTRY),              # Quick Control screen, every event
         (0xE0BC6284, 8, "2de9f0410446f34d", "crop_menu_page_entry"),  # menu page Cropping/aspect ratio, every event
         (0xE09B1096, 10, "2de9f04f4ff0000bc9b0", "crop_menu_store_entry"))  # on-screen keyboard, store (type, text)
# Every Canon function the two modules call, once each in the image: the Q screen's refresh, the keyboard's opener,
# the dialog of a handle, its focus id, the menu page's text line, the row's picture,
# the drawing of a dialog.
CALLS = (0xE0B451F7, 0xE09AE493, 0xE0749023, 0xE07CA8B7, 0xE0BC5E6F, 0xE0BC5FDF, 0xE07C8329)
# crop_store_api after its first word: the file calls, in order; None: the mod's own function.
STORE_API = (0xE07E1E4B, None, 0xE07E2111, 0xE07E2D6F, 0xE07E207D, 0xE07E1F0B, 0xE07F068B, 0xE07E283F, 0xE07F0719, 0xE07E40EF)
STORE_PATH = b"B:/RMOD.CFG\0"
KEYBOARD_TYPE = 17  # belongs to no setting: Canon's store function only logs (crop_menu.h)
SYMBOLS = (*(h[3] for h in HOOKS), "crop_menu_event", "crop_menu_store", "crop_menu_text", "crop_menu_parse",
           "crop_ratio_next", "crop_ratio_edit", "crop_ratio_why", "crop_ratio_selected", "crop_ratio_label", "crop_ratio_divide",
           "crop_ratio_start", "crop_ratio_settings", "crop_ratio_settings_ok",
           "crop_store_step", "crop_store_api", "crop_icon_show", "crop_icon_draw", "menu_table_ready",
           "crop_ratio_key", "crop_ratio_active", "crop_ratio_row",
           "crop_ratio_height_ok", "crop_ratio_off", "crop_ratio_mark_shot", "crop_ratio_shot_height", "crop_ratio_defaults")
MIN_HEIGHT, MAX_HEIGHT, STEP, XPAN_HEIGHT = 2048, 4592, 16, 3024
PRESETS = ((3024, "XPan"), (2736, ""), (2048, ""), (4096, ""), (3424, ""))  # at the first start
NAME_LETTERS = 8


def settings(selected: int, presets) -> bytes:
    """struct crop_settings, as linked and as stored in RMOD.CFG."""
    return struct.pack("<I", selected) + b"".join(struct.pack("<H10s", h, n.encode("ascii")) for h, n in presets)


def admit_choice(choice: str | None) -> str:
    choice = OFF if choice is None else choice
    if choice not in CHOICES:
        raise ValueError(f"unknown {FLAG} {choice!r}; choose one of {', '.join(CHOICES)}")
    return choice


def enabled(choice: str) -> bool:
    return choice != OFF


def facts(choice: str) -> dict:
    if not enabled(admit_choice(choice)):
        raise ValueError(f"crop ratio facts need {FLAG} {CAMERA}")
    return {"choice": choice, "start": "8192x3024", "width": 8192, "presets": [list(p) for p in PRESETS],
            "control": "INFO on the aspect item of the Quick Control screen or the XPan row of the Cropping/aspect ratio menu page",
            "edit": "X:Y and a name, trash on that row, 4:1 to 1.79:1",
            "keyboard_type": KEYBOARD_TYPE, "kept_after_power_off": "B:/RMOD.CFG"}


def check_hooks(hooks: list[dict], *, selected: bool) -> None:
    names, sites = {h[3] for h in HOOKS}, {h[0] for h in HOOKS}
    windows = [(int(h["va"], 16), h["length"], h["original_hex"].lower(), h["destination"]) for h in hooks
               if h["destination"] in names or int(h["va"], 16) in sites]
    if sorted(windows) != (sorted(HOOKS) if selected else []):
        raise ValueError(f"crop ratio hook inventory disagrees with {FLAG}")


def hook_code(entry: int, key: int) -> bytes:
    """The linked hook up to its literals: only r2 == INFO calls C, then Canon's 8 bytes are replayed."""
    from contracts import thumb_branch

    code = bytes.fromhex("2de90f50" "dff81cc0" "6245" "02d1" "1046")  # push; ldr r12; cmp r2,r12; bne; mov r0,r2
    code += thumb_branch(entry + len(code), key | 1, link=True)
    return code + bytes.fromhex("bde80f50" "2de9fc47" "8146" "024e" "dff80cf0")


def verify_linked(data: bytes, symbols: dict, t: dict, hooks: list[dict], *, minimum_user_left: int,
                  remaining_user_bytes: int) -> dict:
    """Check the finalized image; return the linked record."""
    missing = [n for n in SYMBOLS if n not in symbols]
    if missing:
        raise ValueError("crop ratio symbols missing from opt-in build: " + ", ".join(missing))
    if remaining_user_bytes < minimum_user_left:
        raise ValueError("crop ratio Canon heap floor")
    check_hooks(hooks, selected=True)
    for name in SYMBOLS:
        if not symbols["_resident_start"] <= symbols[name] < symbols["_resident_data_end"]:
            raise ValueError(name + " outside resident initialized section")
    load = symbols["_resident_load_offset"] - symbols["_resident_start"]
    at, presets = load + symbols["crop_ratio_defaults"], settings(0, PRESETS)
    if data[at:at + len(presets)] != presets:
        raise ValueError("crop ratio: the linked presets differ")
    entry = symbols[HOOK_ENTRY]
    code = hook_code(entry, symbols["crop_ratio_key"])
    literals = struct.pack("<3I", 0x1000000E, 0x000359B8, HOOKS[0][0] + HOOKS[0][1] | 1)
    if entry % 4 or data[load + entry:load + entry + len(code)] != code:
        raise ValueError("crop ratio: the linked hook differs from its source")
    if literals not in data[load + entry:load + entry + len(code) + 16]:
        raise ValueError("crop ratio: the linked hook's literals differ")
    replays = {"crop_menu_page_entry": "2de9f041" "0446", "crop_menu_store_entry": "2de9f04f" "4ff0000b" "c9b0"}
    for va, length, original, name in HOOKS:
        patch = struct.pack("<3I", va, symbols[name] | 1, length) + bytes.fromhex(original)
        if data.count(patch) != 1:
            raise ValueError(name + ": the patch record differs")
        body = data[load + symbols[name]:load + symbols[name] + 72]
        if name in replays and (bytes.fromhex(replays[name]) not in body or struct.pack("<I", va + length | 1) not in body):
            raise ValueError(name + ": the linked hook differs from its source")
    counts = [data.count(struct.pack("<I", call)) for call in CALLS]
    if not all(counts) or ("focus_bracket_state" not in symbols and max(counts) != 1):  # that mod's settings page makes some of them too
        raise ValueError("crop ratio: the calls into Canon's code differ")
    own = lambda v: v & 1 and symbols["_resident_start"] <= v < symbols["_resident_data_end"]
    idle, *api = struct.unpack_from(f"<{1 + len(STORE_API)}I", data, load + symbols["crop_store_api"])
    if not own(idle) or any(not own(got) if want is None else got != want for got, want in zip(api, STORE_API)):
        raise ValueError("crop ratio: the file calls differ")
    vector = load + symbols["menu_vector"]
    if struct.unpack_from("<HHH", data, vector + 88)[::2] != (0xCC10, 4):
        raise ValueError("crop ratio: the XPan picture's paths are not where crop_icon.c expects them")
    if data.count(STORE_PATH) != 1:
        raise ValueError("crop ratio: the settings file's name differs")
    return {**t, "remaining_user_bytes": remaining_user_bytes, "hardware_verified": False}
