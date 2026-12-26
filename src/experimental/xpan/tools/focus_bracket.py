"""Build-side owner of opt-in focus bracketing with the mechanical shutter (--focus-bracket).

Hooks and behaviour: focus_bracket.h. This module merges the step lists: LvNormal's (sequence 0, mechanical
exposure and flash) plus the FocusShift steps (sequence 0x41) that move focus. They are read from the user's ROM at
build time and written to the output directory only; no Canon data is kept in the source tree.
"""
from __future__ import annotations

import hashlib
import re
import struct

OFF = "off"
MECHANICAL = "mechanical"
CHOICES = (OFF, MECHANICAL)
FLAG = "--focus-bracket"
DEFINE = "-DR5_FOCUS_BRACKET=1"
HOOK_EXTENSION = "focus-bracket-hooks.json"
C_MODULES = ("focus_bracket", "focus_store", "focus_zebra", "focus_long", "focus_flash", "focus_format", "focus_keys", "focus_shutter", "focus_menu", "focus_zone", "focus_sensor", "focus_star", "focus_body", "focus_far", "focus_bulb")
ASM_MODULES = (("focus_bracket_hooks.S", "focus-bracket-hooks.o"),)
SOURCE_NAMES = ("focus_bracket.h", "focus_bracket.c", "focus_bracket_hooks.S", "focus_store.c", "focus_zebra.c", "focus_long.c", "focus_flash.c", "focus_format.c", "focus_keys.c", "focus_shutter.c", "focus_shutter_pictures.h", "focus_menu.c", "focus_zone.c", "crop_store.h", "focus_sensor.c", "focus_star.c", "focus_body.c", "focus_far.c", "focus_bulb.c")
TOOL_NAMES = ("focus_bracket.py", HOOK_EXTENSION)
LISTS_HEADER = "focus-bracket-lists.h"

BASE = 0xE0000000
HOOKS = (  # va, length, original bytes, destination
    (0xE077176E, 12, "d4f8080101282ed0fff708fe", "focus_bracket_lock_entry"),
    (0xE03CD1EC, 8, "4ff00009d2f81809", "focus_bracket_shutter_rule_entry"),
    (0xE03AE882, 10, "d4f83425d2f8180978b1", "focus_bracket_drive_rule_entry"),
    (0xE03E4FCA, 10, "d4f83425d2f8980b0328", "focus_bracket_firing_entry"),
    (0xE07A48DA, 10, "36f006ff012813d1122c", "focus_bracket_drive_list_entry"),
    (0xE0B19B3C, 8, "2a46314640469847", "focus_bracket_menu_entry"),
    (0xE0C7D6C0, 10, "f5f6c2f108b127f02007", "focus_bracket_loop_entry"),
    (0xE0C98E34, 10, "0220fff77affd8f603f0", "focus_bracket_flash_entry"),
    (0xE0C9C210, 10, "2de9f0470024dff8e082", "focus_bracket_params_entry"),
    (0xE0C9CEB6, 10, "70b50d460646fff7eafa", "focus_bracket_row_entry"),
    (0xE0771662, 10, "61694ff0100c18292161", "focus_bracket_drive_entry"),
    (0xE0B44628, 8, "1d46ddf828801446", "focus_bracket_key_entry"),
    (0xE0B5D238, 8, "124d34b184f433f9", "focus_bracket_name_entry"),
    (0xE0B9622E, 10, "40f61301ae4d0026089f", "focus_bracket_info_key_entry"),
    (0xE08198A6, 10, "2de9f04f0d468bb00446", "focus_zebra_setting_entry"),
    (0xE01BDBA2, 10, "2de9ff410026dde90b54", "focus_zebra_width_entry"),
    (0xE01BDC16, 10, "38b50025049c40b10128", "focus_zebra_colour_entry"),
    (0xE038ABF4, 8, "b44202d04ff44070", "focus_long_limit_entry"),
    (0xE0C8D55C, 8, "2de9f04104467e4e", "focus_long_key_entry"),
    (0xE0C113C2, 12, "00232146f3f5e7fcb3f735f3", "focus_format_entry"),
    (0xE060086A, 10, "4ff00008d849d84e601a", "focus_subject_live_entry"),
    (0xE0AAB154, 8, "614e40f611018c42", "focus_subject_info_entry"),
    (0xE038AA00, 8, "009909b9e1680091", "focus_iso_auto_entry"),
    (0xE0628472, 10, "2de9f04782468a2086b0", "focus_subject_icon_entry"),
    (0xE09F33EC, 8, "2de9ff4f142a83b0", "focus_menu_entry"),
    (0xE062DBD0, 8, "0cb1032802d00022", "focus_shutter_icon_entry"),
    (0xE026AD98, 8, "10b50446a548c069", "focus_picture_entry"),
    (0xE0C7DC86, 10, "6ff4804024f019fa38b3", "focus_bracket_hold_entry"),
    (0xE0A78ED0, 8, "0949024616480968", "focus_flash_sync_entry"),
    (0xE0CA9408, 8, "4346294a69462846", "focus_flash_time_entry"),
    (0xE0BA0D4C, 8, "b9f1000f05d00b23", "focus_flash_stack_row_entry"),
    (0xE0BA0D70, 8, "032f05d11a231e22", "focus_flash_row_entry"),
    (0xE0BAB740, 10, "616ca8f1c008fdf7d7ff", "focus_flash_orders_entry"),
    (0xE0BAB794, 10, "98f800000025c006aad5", "focus_flash_way_entry"),
    (0xE0CA92B6, 10, "c7f6c5f5d0f8fc0203e0", "focus_flash_ready_entry"),
    (0xE038AC70, 8, "2046bde8104029e7", "focus_fast_limit_entry"),
    (0xE03AEE82, 12, "304697f3a1fe012842d13ee0", "focus_fast_clamp_entry"),
    (0xE084EDE0, 8, "b0f5585f05d90020", "focus_fast_timing_entry"),
    (0xE084F120, 10, "b1f5585f03d8a7f347fe", "focus_fast_silent_entry"),
    (0xE084F276, 10, "b1f5585f0bd8a7f39cfd", "focus_fast_curtain_entry"),
    (0xE080C096, 10, "2de9f04706461f461546", "focus_fast_dark_entry"),
    (0xE080C308, 8, "2de9f0410f460546", "focus_fast_dark_row_entry"),
    (0xE05F7898, 8, "01ebc00000ebc400", "focus_zone_entry"),
    (0xE06D2170, 8, "0246d9f800004c46", "focus_zone_eye_entry"),
    (0xE019CCDC, 8, "b5f8ae00a4f85a06", "focus_zone_shown_entry"),
    (0xE07DB862, 10, "e24942f2c40249685050", "focus_stack_entry"),
    (0xE093D5FC, 8, "2de9ff4f0646adb0", "focus_star_jpeg_entry"),
    (0xE093DD96, 10, "33463a4629462046fff7", "focus_star_raw_entry"),
    (0xE0B16DA2, 10, "10b5fff7e9ff99f789f9", "focus_menu_shown_entry"),
    (0xE07F8EFC, 8, "2de9ff4f044683b0", "focus_frames_entry"),
    (0xE03E5C98, 10, "012081f8c900d4f83405", "focus_frames_card1_entry"),
    (0xE03E5FEE, 10, "009754f3e0fdd4f83415", "focus_frames_card2_entry"),
    (0xE0804380, 8, "e86b6060286ce060", "focus_merge_entry"),
    (0xE06F9CBC, 10, "2de9fc470446fff737fa", "focus_body_entry"),
    (0xE06D5B8E, 10, "38b50c46054645f063fc", "focus_bulb_dial_entry"),
    (0xE062C4C0, 8, "f0b50c468db00546", "focus_bulb_text_entry"),
    (0xE0C7DA28, 10, "2168d0f8600ec1f88800", "focus_far_shots_entry"),
    (0xE038A12A, 10, "2de9f8430446dff8d083", "focus_bulb_slower_entry"),
    (0xE0AB8012, 12, "0020019060880395adf80800", "focus_far_width_entry"),
    (0xE09BB716, 10, "a16803b02846bde8f043", "focus_far_pulses_entry"),
    (0xE0A2D0EA, 10, "3ff57dfb6068002802d0", "focus_far_restart_entry"),
)
API = (0xE077138B, 0xE077139B, 0xE07726B5, 0xE0CA211B, 0xE0CA2127, 0xE07D6929, 0xE0B9672D, 0xE07C8329, 0xE07545F5, 0xE0819A09)
# focus_store_api after its first word: the file calls, in order (crop_ratio.py STORE_API); None: the mod's own function.
STORE_API = (0xE07E1E4B, None, 0xE07E2111, 0xE07E2D6F, 0xE07E207D, 0xE07E1F0B, 0xE07F068B, 0xE07E283F, 0xE07F0719, 0xE07E40EF)
STORE_PATH = b"B:/R5FPS.CFG\0"
SYMBOLS = (*(h[3] for h in HOOKS), "focus_bracket_lock", "focus_bracket_row", "focus_bracket_params", "focus_bracket_timing", "focus_bracket_key",
           "focus_bracket_drive", "focus_bracket_info_key", "focus_zebra_setting", "focus_zebra_look", "focus_zebra_name", "focus_zebra_step", "focus_sensor_step", "focus_sensor_name", "focus_menu_open",
           "focus_long_key", "focus_fast_limit", "focus_zone", "focus_zone_eye", "focus_zone_shown", "focus_stack_chosen", "focus_flash_on", "focus_flash_orders", "focus_flash_sync", "focus_flash_ready", "focus_flash_way", "focus_flash_time", "focus_flash_refresh", "focus_format", "focus_subject_key", "focus_key_step", "focus_subject_icon", "focus_shutter_icon", "focus_picture", "focus_iso_auto", "focus_menu_info", "focus_menu_ask", "focus_menu_shown", "focus_star", "focus_star_raw", "focus_frames", "focus_frames_format", "focus_body", "focus_bulb_dial", "focus_bulb_slower", "focus_bulb_refresh", "focus_bulb_text", "focus_far_reached", "focus_lens_step", "focus_far_choose", "focus_far_mark", "focus_far_shots", "focus_far_pulses", "focus_far_width", "focus_front_name",
           "focus_bracket_name",
           "focus_bracket_wait_bits", "focus_bracket_busy", "focus_bracket_let_go", "focus_bracket_step", "focus_store_step", "focus_store_api", "focus_bracket_api", "focus_bracket_state", "fb_rows", "fb_words")
STATE_BYTES = 4 * (8 + 9 + 23 + 64)

RECORDS = {0x00: 0xE1CD92D8, 0x41: 0xE1CDCE28}  # sequence ID -> record; its phase rows start at +0xDC
PHASES = ("ENTER", "AFTER", "CONTI", "AFTER", "EXIT", "CANCEL")
STEP = struct.Struct("<IIQQII")                 # handler, 0, predecessors, successors, name, 0
NOTHING = ()
# phase -> (LvNormal steps to drop, {FocusShift step to add, or step to extend: steps it must also wait for})
EDITS = {
    "ENTER": (("AeReCalcExposureParam_Kick",), {
        "AeLockForFocusShift": NOTHING,
        "LensEnterFocusShift": NOTHING,
        "LvAfFocusShiftStartPosition": ("LensEnterFocusShift", "LvStop"),
        "LensFocusShiftGetFirstAv": ("LvAfFocusShiftStartPosition",),
        "AeReCalcExposureParam": ("AeLockForFocusShift", "LensFocusShiftGetFirstAv"),
        "PoCreateJob": ("AeReCalcExposureParam",),
        "LensNotifyReleaseEmdPrecision": ("LensEnterFocusShift",),
        "MechaReleaseStart_Kick": ("AeReCalcExposureParam",),  # do not hold the armed shutter while the lens moves
    }),
    "AFTER": (("AeReCalcExposureParam_Check",), {
        "LvAfFocusShiftNextPosition": ("ShootTransendCheck",),
        "LensFocusShiftGetNewAv": ("LvAfFocusShiftNextPosition",),
        "AeUpdateExposureCompensationApex": ("LensFocusShiftGetNewAv",),
        # Live view restarts while the lens moves, with the exposure of the frame just taken: it copies that before the new one is written.
        "AeReCalcOrLockExposureParam": ("AeUpdateExposureCompensationApex", "LvAeGetSimpleLvAv"),
        "LvAfPredictDriveStartForLv": ("LvAfFocusShiftNextPosition",),  # one focus drive at a time
        "PoEventShootEnd": ("AeReCalcOrLockExposureParam",),
    }),
    "CONTI": (("AeReCalcExposureParam_Kick",), {}),
    "EXIT": ((), {
        "AeLockCancelForFocusShift": NOTHING,
        "AeClearExposureCompensationApex": ("AeLockCancelForFocusShift",),
        "PoFocusShiftEnd": NOTHING,
        "LensExitFocusShift": ("LensReleaseEnd",),
    }),
    "CANCEL": ((), {"LensExitFocusShift": NOTHING}),
}


def admit_choice(choice: str | None) -> str:
    choice = OFF if choice is None else choice
    if choice not in CHOICES:
        raise ValueError(f"unknown {FLAG} {choice!r}; choose one of {', '.join(CHOICES)}")
    return choice


def enabled(choice: str) -> bool:
    return choice != OFF


def facts(choice: str) -> dict:
    if not enabled(admit_choice(choice)):
        raise ValueError(f"focus bracket facts need {FLAG} {MECHANICAL}")
    return {"choice": choice, "sequence": "0x41", "writes_camera_state": False, "hardware_verified": False}


def name_at(rom: bytes, va: int) -> str:
    raw = rom[va - BASE:rom.index(b"\0", va - BASE)]
    if not re.fullmatch(rb"\w{4,}", raw):
        raise ValueError(f"focus bracket: no step name at {hex(va)}")
    return raw.decode()


def phase_row(rom: bytes, sequence: int, phase: str) -> tuple[int, int, int]:
    """(first step, count, name) of Canon's phase, checked against the name it must have."""
    record = RECORDS[sequence] - BASE
    if struct.unpack_from("<I", rom, record)[0] != sequence:
        raise ValueError("focus bracket: sequence record")
    first, count, name = struct.unpack_from("<3I", rom, record + 0xDC + 12 * PHASES.index(phase))
    if name_at(rom, name) != {0x00: "LvNormal_", 0x41: "LvFocusShift_"}[sequence] + phase:
        raise ValueError(f"focus bracket: {hex(sequence)} {phase} is not the expected list")
    return first, count, name


def graph(rom: bytes, sequence: int, phase: str) -> dict:
    """step name -> (handler, names it waits for, name pointer), in ROM order; both link directions checked."""
    first, count, _ = phase_row(rom, sequence, phase)
    rows = [STEP.unpack_from(rom, first - BASE + STEP.size * i) for i in range(count)]
    names = [name_at(rom, r[4]) for r in rows]
    if len(set(names)) != count or any(r[1] or r[5] or not r[0] & 1 for r in rows):
        raise ValueError(f"focus bracket: {phase} steps")
    for i, a in enumerate(rows):
        if a[2] >> count or a[3] >> count or any((a[3] >> j & 1) != (rows[j][2] >> i & 1) for j in range(count)):
            raise ValueError(f"focus bracket: {phase} links")
    return {n: (r[0], {names[j] for j in range(count) if r[2] >> j & 1}, r[4]) for n, r in zip(names, rows)}


def ancestors(g: dict) -> dict:
    """name -> every step that must finish first; a cycle would hang the camera."""
    done: dict = {}

    def visit(n, path):
        if n in path:
            raise ValueError(f"focus bracket: cycle at {n}")
        if n not in done:
            done[n] = set().union(*({p} | visit(p, path | {n}) for p in g[n][1]))
        return done[n]

    for n in g:
        visit(n, frozenset())
    return done


def lost_order(original: dict, merged: dict) -> list:
    """Pairs (first, then) the original guarantees and the merged list does not."""
    old, new = ancestors(original), ancestors(merged)
    return [(p, n) for n in old if n in new for p in sorted(old[n]) if p in new and p not in new[n]]


def merge(normal: dict, focus: dict, drop: tuple, add: dict) -> dict:
    out = {n: (h, set(before) - set(drop), p) for n, (h, before, p) in normal.items() if n not in drop}
    for n, before in add.items():
        if n not in out:
            out[n] = (focus[n][0], set(), focus[n][2])
        out[n][1].update(before)
    if len(out) > 64 or not all(b <= out.keys() for _, b, _ in out.values()):
        raise ValueError("focus bracket: merged list")
    if lost_order(normal, out):
        raise ValueError("focus bracket: the merged list loses an ordering of LvNormal")
    return out


def pack(g: dict) -> bytes:
    bit = {n: 1 << i for i, n in enumerate(g)}
    return b"".join(STEP.pack(h, 0, sum(bit[p] for p in before), sum(bit[m] for m in g if n in g[m][1]), name, 0)
                    for n, (h, before, name) in g.items())


def merged_lists(rom: bytes) -> dict:
    """phase -> (packed steps, step count, Canon's name pointer of the FocusShift phase)."""
    out = {}
    for phase, (drop, add) in EDITS.items():
        for sequence in RECORDS:  # the packer must reproduce Canon's own lists byte for byte
            first, count, _ = phase_row(rom, sequence, phase)
            if pack(graph(rom, sequence, phase)) != rom[first - BASE:first - BASE + STEP.size * count]:
                raise ValueError(f"focus bracket: {phase} does not round-trip")
        g = merge(graph(rom, 0x00, phase), graph(rom, 0x41, phase), drop, add)
        out[phase] = pack(g), len(g), phase_row(rom, 0x41, phase)[2]
    return out


def lists_header(rom: bytes) -> str:
    """fb_words and fb_rows for focus_bracket.c, one row per phase in Canon's order."""
    data, start, lists = b"", {}, merged_lists(rom)
    for phase, (steps, _, _) in lists.items():
        start[phase] = len(data) // 4
        data += steps
    words = struct.unpack(f"<{len(data) // 4}I", data)
    rows = [f"{{(uint32_t)(uintptr_t)&fb_words[{start[p]}],{lists[p][1]}u,{hex(lists[p][2])}u}}" for p in PHASES]
    return (
        "/* Generated from the selected ROM; never commit. */\n"
        f"const uint32_t fb_words[{len(words)}] DATA __attribute__((aligned(8))) = {{\n"
        + "".join(",".join(hex(w) + "u" for w in words[i:i + 8]) + ",\n" for i in range(0, len(words), 8))
        + "};\nconst struct fb_row fb_rows[FB_PHASES] DATA = {\n" + ",\n".join(rows) + "\n};\n"
    )


def check_hooks(hooks: list[dict], *, selected: bool) -> None:
    names = {h[3] for h in HOOKS}
    found = sorted((int(h["va"], 16), h["length"], h["original_hex"].lower(), h["destination"])
                   for h in hooks if h["destination"] in names)
    if found != (sorted(HOOKS) if selected else []):
        raise ValueError(f"focus bracket hook inventory disagrees with {FLAG}")


def verify_linked(data: bytes, symbols: dict, sizes: dict, t: dict, hooks: list[dict], rom: bytes, *,
                  minimum_user_left: int, remaining_user_bytes: int) -> dict:
    """Check the finalized image; return the linked record."""
    missing = [n for n in SYMBOLS if n not in symbols]
    if missing:
        raise ValueError("focus bracket symbols missing from opt-in build: " + ", ".join(missing))
    if remaining_user_bytes < minimum_user_left:
        raise ValueError("focus bracket Canon heap floor")
    check_hooks(hooks, selected=True)
    state = symbols["focus_bracket_state"]
    if state % 4 or sizes.get("focus_bracket_state") != STATE_BYTES or not (
            symbols["_bss_start"] <= state <= state + STATE_BYTES <= symbols["_bss_objects_end"]):
        raise ValueError("focus_bracket_state outside owned BSS")
    for name in SYMBOLS:
        if name != "focus_bracket_state" and not (
                symbols["_resident_start"] <= symbols[name] < symbols["_resident_data_end"]):
            raise ValueError(name + " outside resident initialized section")
    at = lambda name: symbols["_resident_load_offset"] + symbols[name] - symbols["_resident_start"]
    if struct.unpack_from(f"<{len(API)}I", data, at("focus_bracket_api")) != API:
        raise ValueError("linked focus bracket API table mismatch")
    own = lambda v: v & 1 and symbols["_resident_start"] <= v < symbols["_resident_data_end"]
    idle, *calls = struct.unpack_from(f"<{1 + len(STORE_API)}I", data, at("focus_store_api"))
    if not own(idle) or any(not own(got) if want is None else got != want for got, want in zip(calls, STORE_API)) or (
            data.count(STORE_PATH) != 1):
        raise ValueError("focus bracket: the settings file's calls or name differ")
    for va, length, before, name in HOOKS:
        if data.count(struct.pack("<3I", va, symbols[name] | 1, length) + bytes.fromhex(before)) != 1:
            raise ValueError(f"focus bracket: the patch record of {hex(va)} differs")
    lists = merged_lists(rom)
    for i, phase in enumerate(PHASES):
        first, count, name = struct.unpack_from("<3I", data, at("fb_rows") + 12 * i)
        steps, expected, expected_name = lists[phase]
        offset = at("fb_words") + first - symbols["fb_words"]
        if first % 8 or (count, name) != (expected, expected_name) or data[offset:offset + len(steps)] != steps:
            raise ValueError(f"focus bracket: linked {phase} list differs")
    return {**t, "state_address": state, "steps": {p: v[1] for p, v in lists.items()},
            "lists_sha256": hashlib.sha256(b"".join(v[0] for v in lists.values())).hexdigest(),
            "remaining_user_bytes": remaining_user_bytes}
