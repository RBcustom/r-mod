"""--shutter-count (issue #42): the lifetime counters in two Setup-menu lines.

Host tests only: shutter_count.c compiled for the host with a fake camera, the hook
inventories and ROM admission with and without the XPan crop, and the checks on a
linked image. No camera test has covered this code; a private lab build showed both lines.
"""
import copy
import ctypes as C
import hashlib
import json
from pathlib import Path
import re
import struct
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
XPAN_SRC = ROOT / "src" / "experimental" / "xpan"
for _path in (ROOT / "tools", XPAN_SRC / "tools", ROOT / "tests"):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

import build as build_mod  # noqa: E402
import feature_contract  # noqa: E402
import record_indicator as ri  # noqa: E402
import screenshot as sc  # noqa: E402
import shutter_count as shc  # noqa: E402
import xpan_build  # noqa: E402
from host_cc import find_host_cc  # noqa: E402
from test_screenshot import screenshot_hooks, synthetic_screenshot_rom  # noqa: E402

HEADER = (XPAN_SRC / "shutter_count.h").read_text()
CONTRACT = json.loads((ROOT / "config" / "xpan_target_contract.json").read_text())


def number(name: str) -> int:
    value = re.search(rf"^#define {name} (?:UINT32_C\()?(0x[0-9a-f]+|\d+)", HEADER, re.M)
    return int(value.group(1), 0)


TOTAL_ID, MECH_ID = number("SC_ID_TOTAL"), number("SC_ID_MECH")
TOTAL_EN, MECH_EN = number("SC_ENGLISH_TOTAL"), number("SC_ENGLISH_MECH")
RELEASE, MECHA = number("SC_PROP_RELEASE"), number("SC_PROP_MECHA")
BOOT, POLL, PUBLISH, ASK = (number(f"SC_{n}_TICKS") for n in ("BOOT", "POLL", "PUBLISH", "ASK"))
BUSY = tuple(number(n) for n in ("SC_REC_STATE", "SC_JOB_MAIN", "SC_JOB_SUB", "SC_DEVELOP_STATE"))
SLOT = number("SC_PROPMGR_SLOT")

READ = C.CFUNCTYPE(C.c_uint32, C.c_uint32)
GET = C.CFUNCTYPE(C.c_int32, C.c_uint32, C.POINTER(C.c_void_p), C.POINTER(C.c_uint32))
HOST = """
#include "shutter_count.h"
#if defined(R5_SCREENSHOT) && R5_SCREENSHOT
#include "hw_jpeg_inject.h"
#include "one_press.h"
struct one_press_state one_press_state; struct inject_guard inject_guard;
void host_job(uint32_t s, uint32_t c, uint32_t b) { one_press_state.state = s; inject_guard.capture = c; inject_guard.busy = b; }
#endif
static uint32_t (*host_read)(uint32_t); static int32_t (*host_get)(uint32_t, const uint8_t **, uint32_t *);
static uint32_t rd(uint32_t a) { return host_read(a); }
static int32_t gt(uint32_t i, const uint8_t **p, uint32_t *l) { return host_get(i, p, l); }
static unsigned host_on = 1; static unsigned on(void) { return host_on; }
void host_active(unsigned v) { host_on = v; }
const struct shutter_count_api shutter_count_api = {rd, gt, on};
void host_set(void *r, void *g) { host_read = (uint32_t (*)(uint32_t))r; host_get = (int32_t (*)(uint32_t, const uint8_t **, uint32_t *))g; }
uint32_t host_state_bytes(void) { return sizeof shutter_count_state; }
"""


class Camera:
    """One freshly loaded copy of shutter_count.c and a fake Canon around it."""

    cache: dict = {}
    tmp = tempfile.TemporaryDirectory(prefix="r5-shutter-count-")

    def __init__(self, lines=2, screenshot=False):
        key = (lines, screenshot)
        if key not in self.cache:
            out = Path(self.tmp.name) / f"count{lines}{int(screenshot)}.so"
            host = out.with_suffix(".c")
            host.write_text(HOST)
            subprocess.run([find_host_cc(), "-shared", "-fPIC", "-std=c11", "-O1", "-Wall", "-Wextra", "-Werror",
                            f"-DR5_SHUTTER_COUNT={lines}", *(["-DR5_SCREENSHOT=1"] if screenshot else []),
                            "-I", str(XPAN_SRC), "-I", str(XPAN_SRC / "resident"), "-I", str(ROOT / "src" / "r5_221"),
                            str(XPAN_SRC / "shutter_count.c"), str(host), "-o", str(out)], check=True)
            self.cache[key] = out.read_bytes()
        copy_ = tempfile.NamedTemporaryFile(dir=self.tmp.name, suffix=".so", delete=False)  # own globals per camera
        copy_.write(self.cache[key])
        copy_.close()
        self.lib = C.CDLL(copy_.name)
        self.lib.shutter_count_text.restype = C.c_void_p
        self.lib.shutter_count_text.argtypes = [C.c_uint32, C.c_void_p]
        self.lib.host_set.argtypes = [C.c_void_p, C.c_void_p]
        self.words = {SLOT: 0x1234}
        self.values = {RELEASE: struct.pack("<I", 113_353), MECHA: struct.pack("<II", 95_593, 0)}
        self.result = {}
        self.gets, self.reads, self.tick, self.on = [], [], 0, 1
        self.during = None
        self._read, self._get = READ(self.read), GET(self.get)
        self.lib.host_set(C.cast(self._read, C.c_void_p), C.cast(self._get, C.c_void_p))

    def read(self, address):
        self.reads.append(address)
        return self.words.get(address, 0)

    def get(self, prop, pointer, length):
        self.gets.append((self.tick, prop))
        if self.during:
            self.during(prop)
        rc = self.result.get(prop, 0)
        if rc:  # Canon leaves uninitialised words on failure
            pointer[0], length[0] = 0xDEAD, 8
            return rc
        data = self.values[prop]
        self.keep = getattr(self, "keep", [])
        buffer = C.create_string_buffer(data, len(data))
        self.keep.append(buffer)
        pointer[0], length[0] = C.addressof(buffer), len(data)
        return 0

    def run(self, ticks):
        for _ in range(ticks):
            self.lib.shutter_count_step()
            self.tick += 1

    def active(self, on):
        self.on = on
        self.lib.host_active(on)

    def pointer(self, string_id, canon):
        """What is published now, without the read that a menu page makes."""
        self.lib.host_active(0)
        p = self.lib.shutter_count_text(string_id, canon)
        self.lib.host_active(self.on)
        return p

    def page(self):
        """Canon builds the menu page: both names, each copied before the next is asked for."""
        out = []
        for string_id, canon in ((TOTAL_ID, TOTAL_EN), (MECH_ID, MECH_EN)):
            p = self.lib.shutter_count_text(string_id, canon)
            out.append(None if p == canon else C.string_at(p).decode())
        return tuple(out)

    def shoot(self, total=1, mechanical=0):
        """Canon's counters after photos: the mechanical one is set to `mechanical`."""
        self.values[RELEASE] = struct.pack("<I", struct.unpack("<I", self.values[RELEASE])[0] + total)
        self.values[MECHA] = struct.pack("<II", mechanical, 0)

    def text(self, string_id, canon):
        p = self.pointer(string_id, canon)
        return None if p == canon else C.string_at(p).decode()

    @property
    def total(self):
        return self.text(TOTAL_ID, TOTAL_EN)

    @property
    def mech(self):
        return self.text(MECH_ID, MECH_EN)


class Counter(unittest.TestCase):
    def test_both_lines_after_the_first_read(self):
        cam = Camera()
        cam.run(BOOT)
        self.assertEqual((cam.gets, cam.total, cam.mech), ([], None, None), "Canon's text until a value is read")
        cam.run(1)
        self.assertEqual([p for _, p in cam.gets], [MECHA, RELEASE])
        self.assertEqual((cam.total, cam.mech), ("Total shots: 113,353", "Mechanical shutter: 95,593"))

    def test_total_only_never_reads_or_serves_the_mechanical_counter(self):
        cam = Camera(lines=1)
        cam.run(BOOT + 3 * POLL)
        self.assertEqual({p for _, p in cam.gets}, {RELEASE})
        self.assertEqual((cam.total, cam.mech), ("Total shots: 113,353", None))

    def test_new_photos_show_at_the_next_poll(self):
        cam = Camera()
        cam.run(BOOT + 1)
        cam.values[RELEASE] = struct.pack("<I", 113_356)
        cam.run(POLL - 1)
        self.assertEqual(cam.total, "Total shots: 113,353")
        cam.run(1)
        self.assertEqual((cam.total, cam.mech), ("Total shots: 113,356", "Mechanical shutter: 95,593"))
        self.assertEqual([t for t, p in cam.gets if p == RELEASE], [BOOT, BOOT + POLL])

    def test_no_property_call_while_canon_is_busy_or_propertymgr_is_absent(self):
        for word in (*BUSY, SLOT):
            with self.subTest(word=hex(word)):
                cam = Camera()
                cam.words[word] = 0 if word == SLOT else 1
                cam.run(BOOT + 3 * POLL)
                self.assertEqual((cam.gets, cam.total), ([], None))
                cam.words[word] = 1 if word == SLOT else 0
                cam.run(1)
                self.assertEqual((len(cam.gets), cam.total), (2, "Total shots: 113,353"), "read at the first idle tick")

    def test_no_property_call_when_the_boot_checks_refused_the_mod(self):
        cam = Camera()
        cam.active(0)
        cam.run(BOOT + 3 * POLL)
        self.assertEqual((cam.gets, cam.reads, cam.page()), ([], [], (None, None)))

    def test_the_first_menu_page_has_both_numbers_before_the_worker_reads(self):
        for ticks in (0, 1, BOOT - 1):
            cam = Camera()
            cam.run(ticks)
            self.assertEqual(cam.page(), ("Total shots: 113,353", "Mechanical shutter: 95,593"))
            self.assertEqual([p for _, p in cam.gets], [MECHA, RELEASE], "one read serves both lines")
        cam = Camera(lines=1)
        self.assertEqual((cam.page(), cam.gets), (("Total shots: 113,353", None), [(0, RELEASE)]))

    def test_a_menu_page_never_shows_an_old_number(self):
        cam = Camera()
        cam.run(BOOT + 1)
        for _ in range(4):
            cam.run(ASK)
            cam.shoot(1, 95_593)
            self.assertEqual(cam.page()[0], f"Total shots: {struct.unpack('<I', cam.values[RELEASE])[0]:,}")

    def test_a_menu_page_reads_while_the_worker_waits(self):
        cam = Camera()
        for word in BUSY:
            cam.words[word] = 1
        cam.run(BOOT + POLL)
        self.assertEqual(cam.gets, [])
        self.assertEqual(cam.page()[0], "Total shots: 113,353")

    def test_a_menu_page_makes_no_call_without_propertymgr_or_for_another_language(self):
        cam = Camera()
        cam.words[SLOT] = 0
        self.assertEqual((cam.page(), cam.gets), ((None, None), []))
        cam.words[SLOT] = 1
        self.assertEqual(cam.lib.shutter_count_text(TOTAL_ID, 0xE3690000), 0xE3690000)
        self.assertEqual(cam.gets, [])

    def test_a_menu_page_during_the_workers_read_gets_the_published_text(self):
        cam = Camera()
        cam.run(BOOT + 1)
        cam.shoot(1, 95_593)
        inside = []

        def ask(_):
            cam.during = None
            inside.append(cam.page())
        cam.during = ask
        cam.run(POLL)
        self.assertEqual(inside, [("Total shots: 113,353", "Mechanical shutter: 95,593")])
        self.assertEqual(len(cam.gets), 4, "the page did not read inside the worker's read")
        self.assertEqual(cam.total, "Total shots: 113,354")

    def test_the_mechanical_line_includes_canons_missing_photo(self):
        cam = Camera()  # the owner's R5, 16 December 2026: 96,308 at the start, 96,309 after two photos, 96,310 next time
        cam.values = {RELEASE: struct.pack("<I", 114_032), MECHA: struct.pack("<II", 96_308, 0)}
        cam.run(BOOT + 1)
        self.assertEqual(cam.mech, "Mechanical shutter: 96,308")
        cam.shoot(2, 96_309)
        cam.run(POLL)
        self.assertEqual(cam.mech, "Mechanical shutter: 96,310")
        cam.shoot(5, 96_309)  # electronic photos
        cam.run(POLL)
        self.assertEqual((cam.total, cam.mech), ("Total shots: 114,039", "Mechanical shutter: 96,310"))
        cam.shoot(1, 96_310)
        cam.run(ASK)
        self.assertEqual(cam.page()[1], "Mechanical shutter: 96,311")

    def test_the_mechanical_line_is_canons_number_until_it_moves_with_a_photo(self):
        cam = Camera()
        self.assertEqual(cam.page()[1], "Mechanical shutter: 95,593")
        cam.shoot(0, 95_594)  # the controller's number arrives after the first read: no photo, nothing missing
        cam.run(ASK)
        self.assertEqual(cam.page()[1], "Mechanical shutter: 95,594")
        cam.shoot(1, 95_594)  # one photo: electronic, or a mechanical one Canon has not counted yet
        cam.run(ASK)
        self.assertEqual(cam.page()[1], "Mechanical shutter: 95,594")

    def test_no_property_call_during_a_screenshot(self):
        for job in ((1, 0, 0), (2, 0, 0), (0, 1, 0), (0, 0, 1)):
            with self.subTest(job=job):
                cam = Camera(screenshot=True)
                cam.lib.host_job(*job)
                cam.run(BOOT + 2 * POLL)
                self.assertEqual(cam.gets, [])
                cam.lib.host_job(0, 0, 0)
                cam.run(1)
                self.assertEqual(len(cam.gets), 2)

    def test_a_failed_short_or_null_read_keeps_the_last_good_value(self):
        cam = Camera()
        cam.result[MECHA] = 29
        cam.run(BOOT + 1)
        self.assertEqual((cam.total, cam.mech), ("Total shots: 113,353", None))
        cam.result = {RELEASE: 29}
        cam.run(POLL)
        self.assertEqual((cam.total, cam.mech), ("Total shots: 113,353", "Mechanical shutter: 95,593"))
        cam.result, cam.values[RELEASE] = {}, b"\x01\x02\x03"
        cam.run(POLL)
        self.assertEqual(cam.total, "Total shots: 113,353")

    def test_only_the_two_ids_with_canons_english_string(self):
        cam = Camera()
        cam.run(BOOT + 1)
        for string_id, canon in ((TOTAL_ID, 0xE3690000), (MECH_ID, 0xE35C0000), (TOTAL_ID, MECH_EN), (MECH_ID, TOTAL_EN),
                                 (TOTAL_ID, 0), (0, TOTAL_EN), (TOTAL_ID + 1, TOTAL_EN), (0x10F, 0xE351_0000)):
            self.assertEqual(cam.pointer(string_id, canon) or 0, canon)

    def test_a_served_pointer_keeps_its_text_for_a_second(self):
        cam = Camera()
        cam.run(BOOT + 1)
        for value in range(113_354, 113_360):
            p = cam.pointer(TOTAL_ID, TOTAL_EN)
            before = C.string_at(p, 40)
            cam.values[RELEASE] = struct.pack("<I", value)
            cam.run(POLL)  # the new value goes into the other set
            self.assertEqual(C.string_at(p, 40), before)
            self.assertNotEqual(cam.pointer(TOTAL_ID, TOTAL_EN), p)
            self.assertEqual(cam.total, f"Total shots: {value:,}")
            self.assertEqual(before[-1], 0)
        self.assertGreater(POLL, PUBLISH)

    def test_format(self):
        cam = Camera()
        for label, limit in (("Total shots: ", 30), ("Mechanical shutter: ", 32)):
            for value in (0, 9, 10, 999, 1000, 95_593, 999_999, 1_000_000, 113_356_789, 999_999_999, 1_000_000_000, 2**32 - 1):
                out = C.create_string_buffer(b"\xAA" * 48, 48)
                n = cam.lib.shutter_count_format(out, label.encode(), C.c_uint32(value), limit)
                grouped = f"{label}{value:,}"
                text = grouped if len(grouped) <= limit else f"{label}{value}"
                self.assertEqual((out.value.decode(), n), (text, len(text)))
                self.assertLessEqual(n, limit)
                self.assertEqual(out.raw[n + 1:], b"\xAA" * (47 - n), "nothing past the NUL")
        out = C.create_string_buffer(b"\xAA" * 48, 48)
        self.assertEqual(cam.lib.shutter_count_format(out, b"Total shots: ", 12345, 17), 0)
        self.assertEqual(out.raw[:2], b"\0\xAA")

    def test_state_size_matches_the_builder(self):
        self.assertEqual(Camera().lib.host_state_bytes(), shc.STATE_BYTES)


class Sources(unittest.TestCase):
    def test_no_source_names_a_counter_write_entry_as_code(self):
        for name in shc.SOURCE_NAMES:
            code = re.sub(r"/\*.*?\*/", "", (XPAN_SRC / name).read_text(), flags=re.S).lower()
            for va in shc.FORBIDDEN:
                self.assertNotIn(f"{va:08x}", code, name)
                self.assertNotIn(f"{va | 1:08x}", code, name)

    def test_header_and_hook_ids_agree(self):
        asm = (XPAN_SRC / "shutter_label.inc").read_text()
        self.assertEqual([int(re.search(rf"#define SC_ASM_ID_{n} (0x[0-9a-f]+)", asm).group(1), 16) for n in ("TOTAL", "MECH")],
                         [TOTAL_ID, MECH_ID])
        self.assertEqual(number("SC_PROP_GET"), shc.GETTER)
        self.assertIn(f"ldr pc,=0x{shc.HOOK[0] + shc.HOOK[1] + 1:08x}", (XPAN_SRC / "shutter_label_hook.S").read_text())
        for name, owner, pattern in (("SC_REC_STATE", "combo_observe.h", "COMBO_REC_STATE_WORD"),
                                     ("SC_JOB_MAIN", "combo_capture.h", "CAPTURE_JOB_STATE_MAIN"),
                                     ("SC_JOB_SUB", "combo_capture.h", "CAPTURE_JOB_STATE_SUB"),
                                     ("SC_DEVELOP_STATE", "hw_jpeg_inject.h", "INJECT_GUI_DEVELOP_STATE")):
            value = re.search(rf"#define {pattern} (?:UINT32_C\()?(0x[0-9a-f]+)", (XPAN_SRC / owner).read_text()).group(1)
            self.assertEqual(number(name), int(value, 16), name)

    def test_contract_pins_the_strings_ids_and_guard_pages(self):
        regions = {r["name"]: r for r in CONTRACT["shutter_count_code_fingerprints"]}
        table = 0xE3500044
        for name, address, raw in (
            ("shutter_count_total_english", TOTAL_EN, b"Manual/software URL\0"),
            ("shutter_count_mechanical_english", MECH_EN, b"Certification Logo Display\0"),
            ("shutter_count_total_string_offset", table + 8 + 4 * TOTAL_ID, struct.pack("<I", TOTAL_EN - table)),
            ("shutter_count_mechanical_string_offset", table + 8 + 4 * MECH_ID, struct.pack("<I", MECH_EN - table)),
            ("shutter_count_total_property_id", 0xE082D6B8, struct.pack("<I", RELEASE)),
            ("shutter_count_mechanical_property_id", 0xE0282D24, struct.pack("<I", MECHA)),
        ):
            r = regions[name]
            self.assertEqual((r["address"], r["bytes"], r["sha256"]), (address, len(raw), hashlib.sha256(raw).hexdigest()))
        guards = json.loads((XPAN_SRC / "tools" / shc.GUARD_EXTENSION).read_text())
        self.assertEqual(guards["hooks"], [])
        pages = {r["address"] for r in regions.values() if r["bytes"] == 4096}
        self.assertEqual({int(p, 16) for p in guards["source_guard_pages"]}, pages)
        self.assertIn(shc.GETTER & ~4095, pages)


def synthetic_rom():
    manifest, contract, xpan_contract, hooks, indicator_hooks, rom = synthetic_screenshot_rom()
    xpan_contract = copy.deepcopy(xpan_contract)
    for region in xpan_contract["shutter_count_code_fingerprints"]:
        at = region["address"] - manifest["rom_base"]
        region["sha256"] = hashlib.sha256(rom[at:at + region["bytes"]]).hexdigest()
    return manifest, contract, xpan_contract, hooks, indicator_hooks, rom


class Admission(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.inputs = synthetic_rom()

    def admit(self, choice, crop, rom=None, hooks=None):
        manifest, contract, xpan_contract, *_, good = self.inputs
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "rom.bin"
            path.write_bytes(bytes(rom or good))
            return xpan_build.admit_xpan_rom(path, indicator=None, stop_indicator=None, shutter_count=choice,
                                             manifest=manifest, target_contract=contract, xpan_contract=xpan_contract,
                                             xpan_hooks=hooks, crop=crop)

    def test_one_owner_of_the_string_getter(self):
        for crop, owner in ((True, "q_label_entry"), (False, "shutter_label_entry")):
            for choice in ("total", "both"):
                got = self.admit(choice, crop)
                self.assertEqual([h["destination"] for h in got.hooks if int(h["va"], 16) == shc.HOOK[0]], [owner])
                self.assertEqual(len(got.hooks), 40 if crop else 3)
        self.assertEqual(len(self.admit("off", True).hooks), 40)

    def test_pages_are_checked_only_with_the_option(self):
        manifest = self.inputs[0]
        rom = bytearray(self.inputs[-1])
        rom[0xE05BC1DC - manifest["rom_base"]] ^= 0xFF
        self.admit("off", True, rom)
        for crop in (True, False):
            with self.assertRaisesRegex(ValueError, "shutter_count_page_e05bc000"):
                self.admit("total", crop, rom)

    def test_a_list_that_disagrees_with_the_option_is_refused(self):
        _, with_hook, _ = feature_contract.load_hooks(optional_extensions=shc.extensions(False), crop=False)
        _, crop_hooks, _ = feature_contract.load_hooks()
        for hooks, selected, crop in ((with_hook, False, False), (with_hook[:2], True, False),
                                      ([h for h in crop_hooks if h["destination"] != "q_label_entry"], True, True),
                                      ([*crop_hooks, with_hook[-1]], True, True)):
            with self.assertRaisesRegex(ValueError, "shutter count hook inventory disagrees"):
                shc.check_hooks(hooks, selected=selected, crop=crop)
        shc.check_hooks(crop_hooks, selected=False, crop=True)
        shc.check_hooks(with_hook, selected=True, crop=False)

    def test_every_combination_fits_the_page_tables(self):
        manifest, *_, rom = self.inputs
        for crop in (True, False):
            for others in ((), (ri.HOOK_EXTENSION,), (sc.HOOK_EXTENSION,), (ri.HOOK_EXTENSION, sc.HOOK_EXTENSION)):
                with self.subTest(crop=crop, others=others), tempfile.TemporaryDirectory() as tmp:
                    feature_contract.generate(Path(tmp), bytes(rom), rom_base=manifest["rom_base"], crop=crop,
                                              optional_extensions=(*others, *shc.extensions(crop)))

    def test_choices(self):
        self.assertEqual((shc.admit_choice(None), shc.CHOICES), ("off", ("off", "total", "both")))
        with self.assertRaisesRegex(ValueError, "unknown --shutter-count 'on'"):
            shc.admit_choice("on")
        with self.assertRaisesRegex(ValueError, "total or both"):
            shc.facts("off")
        self.assertEqual([len(shc.facts(c)["lines"]) for c in ("total", "both")], [1, 2])
        self.assertIn("--shutter-count", build_mod.build_parser().format_help())
        with self.assertRaisesRegex(ValueError, "--shutter-count"):
            build_mod.build_image(rom_path=Path("r"), toolchain_dir=Path("t"), output_dir=Path("o"),
                                  startup_wav=Path("a"), shutter_wav=Path("b"), shutter_count="total")


class LinkedImage(unittest.TestCase):
    def image(self, crop=False):
        start, api = 0x199000, 0x199100
        symbols = {"_resident_start": start, "_resident_data_end": start + 0x1000, "_resident_load_offset": 0x40,
                   "_bss_start": 0x1A0000, "_bss_objects_end": 0x1A1000, "shutter_count_state": 0x1A0100}
        symbols.update({n: start + 0x200 + 4 * i for i, n in enumerate((*shc.SYMBOLS[:3], *(() if crop else shc.HOOK_SYMBOLS)))})
        symbols["shutter_count_api"] = api
        data = bytearray(0x2000)
        symbols["root_mod_active"] = start + 0x310
        struct.pack_into("<3I", data, 0x40 + api - start, start + 0x301, shc.GETTER, start + 0x311)
        owner = shc.Q_LABEL_ENTRY if crop else shc.HOOK_ENTRY
        entry, original = start + 0x400, start + 0x480
        symbols[owner], symbols[shc.ORIGINAL[owner]] = entry, original
        body = entry + (shc.Q_LABEL_DELEGATE if crop else 2)
        for at, raw in ((entry, bytes.fromhex("02b5")),
                        (body, shc.hook_code(body, original, symbols["shutter_count_text"], "both")),
                        (original, bytes.fromhex("70b5044601210e20dff800f035d2b5e0")),
                        (start + 0x500, struct.pack("<3I", shc.HOOK[0], entry | 1, 8) + bytes.fromhex(shc.HOOK[2]))):
            data[0x40 + at - start:0x40 + at - start + len(raw)] = raw
        _, hooks, _ = feature_contract.load_hooks(optional_extensions=shc.extensions(crop), crop=crop)
        return data, symbols, {"shutter_count_state": shc.STATE_BYTES}, hooks

    def verify(self, data, symbols, sizes, hooks, crop=False, left=600_000):
        return shc.verify_linked(bytes(data), symbols, sizes, shc.facts("both"), hooks, crop=crop,
                                 minimum_user_left=524_304, remaining_user_bytes=left)

    def test_accepts_both_owners(self):
        for crop, owner in ((False, "shutter_label_entry"), (True, "q_label_entry")):
            record = self.verify(*self.image(crop), crop=crop)
            self.assertEqual((record["hook_owner"], record["hardware_verified"], record["writes_camera_state"]), (owner, False, False))

    def test_refuses_any_entry_that_can_change_a_counter(self):
        for va, name in shc.FORBIDDEN.items():
            for word in (va, va | 1):
                for at in (0x1000, 0x1001):
                    data, *rest = self.image()
                    struct.pack_into("<I", data, at, word)
                    with self.assertRaisesRegex(ValueError, re.escape(name)):
                        self.verify(data, *rest)

    def test_an_entry_another_option_needs_is_allowed_one_time_only(self):
        data = bytearray(64)
        struct.pack_into("<I", data, 8, 0xE0C96F85)
        self.assertEqual(shc.forbidden_entries(bytes(data)), ["release counter publisher"])
        self.assertEqual(shc.forbidden_entries(bytes(data), (0xE0C96F84,)), [])
        struct.pack_into("<I", data, 20, 0xE0C96F84)
        self.assertEqual(shc.forbidden_entries(bytes(data), (0xE0C96F84,)), ["release counter publisher"])
        self.assertEqual(shc.forbidden_entries(struct.pack("<I", 0xE02833E1), (0xE0C96F84,)), ["mechanical counter publisher"])

    def test_hook_code_is_the_code_the_compiler_produced(self):
        # From the disassembly of real builds (GNU as 15.2.1): total and both, at their linked addresses.
        self.assertEqual(shc.hook_code(0x19C786, 0x19C7B4, 0x19C600, "both").hex(),
                         "a0f6990141b141f20a5181ea000119b1bde8024000f00bb8bde8024010b5044600f005f801462046fff727ff10bd")
        self.assertEqual(shc.hook_code(0x19C71A, 0x19C744, 0x19C5B8, "total").hex(),
                         "41f20a5181ea000119b1bde8024000f00cb8bde8024010b5044600f006f801462046fff73cff10bd")

    def test_refuses_any_changed_hook_byte(self):
        for crop in (False, True):
            good, symbols, sizes, hooks = self.image(crop)
            owner = shc.Q_LABEL_ENTRY if crop else shc.HOOK_ENTRY
            load = symbols["_resident_load_offset"] - symbols["_resident_start"]
            first = shc.Q_LABEL_DELEGATE if crop else 2
            places = [load + symbols[owner] + i for i in (0, 1, *range(first, first + 46))]
            places += [load + symbols[shc.ORIGINAL[owner]] + i for i in range(16)]
            places += [load + symbols["_resident_start"] + 0x500 + i for i in range(20)]
            for at in places:
                data = bytearray(good)
                data[at] ^= 1
                with self.assertRaisesRegex(ValueError, "string getter (hook|patch record) differs"):
                    self.verify(data, symbols, sizes, hooks, crop=crop)

    def test_refuses_drift(self):
        data, symbols, sizes, hooks = self.image()
        bad = bytearray(data)
        struct.pack_into("<I", bad, 0x144, 0xE07F2661)
        cases = (
            (bad, symbols, sizes, hooks, {}, "API table"),
            (data, {**symbols, "root_mod_active": 0x199320}, sizes, hooks, {}, "API table"),
            (data, {k: v for k, v in symbols.items() if k != "shutter_label_entry"}, sizes, hooks, {}, "symbols missing"),
            (data, symbols, {"shutter_count_state": 4}, hooks, {}, "owned BSS"),
            (data, {**symbols, "shutter_count_text": 0x1B0000}, sizes, hooks, {}, "outside resident"),
            (data, symbols, sizes, hooks[:2], {}, "inventory disagrees"),
            (data, symbols, sizes, hooks, {"left": 1}, "heap floor"),
            (data, symbols, sizes, self.image(True)[3], {"crop": True}, "symbols missing|two owners"),
        )
        for d, s, z, h, kw, message in cases:
            with self.assertRaisesRegex(ValueError, message):
                self.verify(d, s, z, h, **kw)

    def test_object_check(self):
        shc.check_object("         U root_mod_active\n", "ldr r0, [pc]", screenshot=False)
        shc.check_object("         U inject_guard\n         U one_press_state\n         U root_mod_active\n", "", screenshot=True)
        with self.assertRaisesRegex(ValueError, "unexpected imports: memcpy"):
            shc.check_object("         U memcpy\n         U root_mod_active\n", "", screenshot=False)
        with self.assertRaisesRegex(ValueError, "movt"):
            shc.check_object("         U root_mod_active\n", "  movt\tr0, #57471", screenshot=False)


if __name__ == "__main__":
    unittest.main()
