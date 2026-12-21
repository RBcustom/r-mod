"""--crop-ratio camera: one height for every step of a photo, changed only while Canon has no photo in work."""
import ctypes
import json
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
XPAN = ROOT / "src" / "experimental" / "xpan"
TOOLS = XPAN / "tools"
sys.path[:0] = [str(ROOT / "tools"), str(TOOLS), str(ROOT / "tests")]

import build
import crop_ratio as cr
import feature_contract
import frame_row_profile
from host_cc import find_host_cc
import menu_vector
import test_xpan_jpeg_review as jpeg_review
import test_xpan_review_fix as review

U32 = ctypes.c_uint32
HEIGHTS = range(cr.MIN_HEIGHT, cr.MAX_HEIGHT + 1, cr.STEP)
INFO = 0x1000000E
DIALOG, ITEM, FADE, LABEL = 0x359C0, 0x359C4, 0x359E0, 0x3C260
OWNER_SLOT, OWNER = 0x171DC, 0x00200000
BUSY = (0xA0D4, 0xA0D8, 0x16DD4, 0x17454)
HOST = """
#include <stdint.h>
#include "menu_table.h"
static struct { uint32_t a, v; } m[128]; static uint32_t n; uint32_t refreshes, refresh_argument, label_at_refresh;
uint32_t crop_ratio_host_read(uint32_t a) { for (uint32_t i = 0; i < n; ++i) if (m[i].a == a) return m[i].v; return 0; }
void crop_ratio_host_write(uint32_t a, uint32_t v) {
    for (uint32_t i = 0; i < n; ++i) if (m[i].a == a) { m[i].v = v; return; }
    m[n].a = a; m[n++].v = v; }
uint32_t menu_focus, menu_opens, menu_type, menu_open_result, menu_shown, menu_draws, menu_shown_at_draw, menu_icons, menu_icons_at_draw;
uint32_t crop_menu_host_focus(void) { return menu_focus; }
uint32_t crop_menu_host_open(uint32_t type) { ++menu_opens; menu_type = type; return menu_open_result; }
void crop_menu_host_show(uint32_t row) { menu_shown = row; }
void crop_menu_host_draw(void) { ++menu_draws; menu_shown_at_draw = menu_shown; menu_icons_at_draw = menu_icons; }
void crop_menu_host_icon(uint32_t index) { if (index == 4) ++menu_icons; }
void crop_ratio_host_refresh(uint32_t v) { ++refreshes; refresh_argument = v; label_at_refresh = crop_ratio_host_read(0x3C260); }
uint32_t icon_table[MENU_ALLOCATION_BYTES / 4], icon_off, icon_cleaned;
uint8_t *crop_icon_host_table(void) { return icon_off ? 0 : (uint8_t *)icon_table; }
void crop_icon_host_clean(const void *start, uint32_t bytes) { icon_cleaned = (uint32_t)((const uint8_t *)start - (uint8_t *)icon_table) + bytes; }
"""


class Geometry(ctypes.Structure):
    _fields_ = [("height", U32), ("jpeg", U32 * 20), ("roi_a", U32 * 12), ("roi_b", U32 * 12), ("preview", U32 * 10),
                ("rows", U32 * 12 * 12)]


class Preset(ctypes.Structure):
    _fields_ = [("height", ctypes.c_uint16), ("name", ctypes.c_char * 10)]


class Settings(ctypes.Structure):
    _fields_ = [("selected", U32), ("preset", Preset * 5)]


def start(lib):
    """What the worker does once after the start, here without a card."""
    lib.crop_ratio_label.restype = ctypes.c_char_p
    return lib.crop_ratio_start(ctypes.byref(Settings.in_dll(lib, "crop_ratio_defaults")))


HEIGHTS_AT_START = [h for h, _ in cr.PRESETS]


class Facts(ctypes.Structure):
    _fields_ = [("words", U32 * 5), ("current_width", U32), ("current_height", U32)]


class CropRatioTests(unittest.TestCase):
    sources = ()

    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.dir, cls.n = Path(tmp.name), 0
        (cls.dir / "frame-row").mkdir()
        (cls.dir / "frame-row" / "frame_row_constants.h").write_text(
            frame_row_profile.render_synthetic_constants_header())
        (cls.dir / "host.c").write_text(HOST)

    def setUp(self):  # a fresh library: the state after power-on
        type(self).n += 1
        path = self.dir / f"ratio{self.n}.so"
        subprocess.run([find_host_cc(), "-std=c11", "-Wall", "-Wextra", "-Werror", "-shared", "-fPIC", "-DR5_CROP_RATIO=1",
                        "-DCROP_RATIO_HOST", "-DXPAN_RECT_HOST", "-DXPAN_GUI_HOST", "-DXPAN_JPEG_HOST",
                        "-I", str(self.dir), "-I", str(XPAN), str(self.dir / "host.c"),
                        *(str(XPAN / n) for n in (*self.sources, "crop_ratio.c", "crop_menu.c", "crop_icon.c", "frame_memory.c", "rect_crop.c", "gui_crop.c",
                                                  "preview_fix.c", "playback_box.c", "jpeg_crop.c")),
                        "-o", str(path)], check=True, capture_output=True, text=True)
        self.lib = ctypes.CDLL(str(path))
        self.lib.crop_ratio_active.restype = ctypes.POINTER(Geometry)
        self.lib.crop_ratio_row.restype = self.lib.xpan_jpeg_crop_parameters.restype = ctypes.POINTER(U32)
        self.lib.xpan_roi_crop_record.restype = self.lib.xpan_preview_record.restype = ctypes.POINTER(U32)
        for address, value in ((OWNER_SLOT, OWNER), (OWNER + 0x18C0, 0x55000007), (OWNER + 0x22B4, 8192),
                               (OWNER + 0x22B8, 3024), (DIALOG, 0x44000), (ITEM, 52), (LABEL, 271)):
            self.write(address, value)
        self.lib.crop_ratio_label.restype = ctypes.c_char_p
        if not (self.sources and self._testMethodName in vars(type(self))):  # the store's own tests: the store does it
            self.assertEqual(start(self.lib), 1)

    def write(self, address, value):
        self.lib.crop_ratio_host_write(U32(address), U32(value))

    def read(self, address):
        return self.lib.crop_ratio_host_read(U32(address)) & 0xFFFFFFFF

    def set(self, height):
        return self.lib.crop_ratio_edit(U32(height), b"")

    @property
    def presets(self):
        s = Settings()
        self.assertEqual(self.lib.crop_ratio_settings(ctypes.byref(s)), 1)
        return s.selected, [(p.height, p.name.decode()) for p in s.preset]

    @property
    def now(self):
        return self.lib.crop_ratio_active().contents

    def box(self, *words):
        facts = Facts((U32 * 5)(*words), 8192, 5464)
        ratio = (U32 * 2)()
        kind = self.lib.playback_box_kind(ctypes.byref(facts))
        return kind, tuple(ratio) if self.lib.playback_box_ratio(ctypes.byref(facts), ratio) else None

    def test_the_start_is_the_fixed_xpan(self):
        g = self.now
        self.assertEqual((g.height, self.lib.crop_ratio_label()), (3024, b"XPan 2.71:1"))
        self.assertEqual(tuple(g.jpeg), (8192, 8192, 3024, 0, 0, 512, 512, 512, 15, 8, 8, 8, 377, 1920, 15, 16, 1, 1, 4, 4))
        self.assertEqual(tuple(g.roi_a), (8192, 1, 1, 1, 1, 0, 0, 1, 0, 1220, 8192, 3024))
        self.assertEqual(tuple(g.preview), (240, 240, 240, 7, 8, 8, 8, 87, 1920, 704))
        self.assertEqual(self.lib.crop_ratio_shot_height(), 3024)
        header = (self.dir / "frame-row" / "frame_row_constants.h").read_text()
        projected = [tuple(int(v[:-1]) for v in m.split(",")) for m in re.findall(r"\},\{([0-9u,]+)\}\}", header)]
        self.assertEqual([tuple(self.lib.crop_ratio_row(i)[:12]) for i in range(12)], projected)

    def test_every_height_gives_one_consistent_set(self):
        for h in HEIGHTS:
            with self.subTest(height=h):
                self.assertEqual(self.set(h), 1)
                g, top = self.now, (5464 - h) // 2
                self.assertEqual(tuple(self.lib.xpan_jpeg_crop_parameters()[:13])[2::10], (h, h // 8 - 1))
                for va, roi in ((0xE1D5C088, g.roi_a), (0xE1D5C358, g.roi_b)):
                    self.assertEqual(tuple(self.lib.xpan_roi_crop_record(U32(va))[:12])[9:], (top, 8192, h))
                    self.assertEqual(tuple(roi)[9:], (top, 8192, h))
                self.assertEqual(top % 8, 4)
                rows = h * 15 // 64
                self.assertEqual((g.preview[7], g.preview[9]), (rows // 8 - 1, rows & ~7))
                self.assertEqual(h // 8 % 2, 0)  # the review band is centred in 682 rows
                self.assertLessEqual(abs(float(self.lib.crop_ratio_label().split()[1][:-2]) - 8192 / h), 0.00501)
                self.assertEqual(self.read(OWNER + 0x22B8), h)
                rect = (U32 * 12)(8192, 4608, 8192, 4608, 5, 6, 8192, 4608, 8192, 5464)
                self.assertEqual(self.lib.xpan_rect_project(1, 0, 7, rect), 1)
                self.assertEqual(tuple(rect), (8192, h, 8192, h, 5, 6, 8192, h, 8192, 5464, 0, 0))
                self.assertEqual(self.box(7, 8192, h, 0, top), (1, (8192, h)))
                self.assertEqual(self.box(7, 8192, h, 0, 0), (2, (8192, h)))
                self.assertEqual(self.box(7, 8192, h, 0, top + 8)[0], 0)

    def test_the_live_view_rows_are_centred_and_even(self):
        stock = [r["original"] for r in self.synthetic()]
        for h in (2048, 2736, 3424, 4096, 4592):
            self.set(h)
            for i, o in enumerate(stock):
                row = self.lib.crop_ratio_row(i)[:12]
                self.assertEqual(row[7] % 2, 0)
                self.assertLessEqual(abs(row[7] - o[7] * h / 4608), 1)
                self.assertEqual((row[9] - o[9], row[11] - o[11]), ((o[7] - row[7]) // 2,) * 2)
                self.assertEqual([v for k, v in enumerate(row) if k not in (7, 9, 11)],
                                 [v for k, v in enumerate(o) if k not in (7, 9, 11)])

    def synthetic(self):
        header = (self.dir / "frame-row" / "frame_row_constants.h").read_text()
        return [{"original": [int(v[:-1]) for v in m.split(",")]} for m in re.findall(r"\{\{([0-9u,]+)\},", header)]

    def test_photos_that_are_not_ours_stay_stock(self):
        for words in ((7, 8192, 4608, 0, 428), (7, 8192, 4608, 0, 0), (0, 8192, 5464, 0, 0), (7, 8192, 3024, 8, 1220),
                      (7, 6000, 3024, 0, 1220), (6, 8192, 3024, 0, 1220), (7, 8192, 3032, 0, 1216), (7, 8192, 2032, 0, 1716)):
            self.assertEqual(self.box(*words), (0, None), words)

    def test_a_photo_in_work_keeps_its_ratio(self):
        for word in BUSY:
            self.write(word, 4)
            self.assertEqual(self.set(4096), 0)
            self.lib.crop_ratio_key(U32(INFO))
            self.assertEqual((self.now.height, self.read(OWNER + 0x22B8), self.read(LABEL)), (3024, 3024, 271))
            self.write(word, 0)
        self.assertEqual(U32.in_dll(self.lib, "refreshes").value, 0)

    def test_the_review_keeps_the_ratio_of_the_photo(self):
        self.set(4096)
        self.lib.crop_ratio_mark_shot()
        self.set(2048)
        self.assertEqual((self.now.height, self.lib.crop_ratio_shot_height()), (2048, 4096))

    def test_other_heights_are_refused(self):
        for h in (2032, 2056, 3025, 4608, 5464, 0xFFFFFFFF):
            self.assertEqual(self.set(h), 0)
        self.assertEqual(self.now.height, 3024)

    def test_a_record_handed_out_survives_the_next_change(self):
        for first, second in ((2048, 4096), (4096, 3424), (3424, 2736)):
            self.set(first)
            held = self.lib.xpan_jpeg_crop_parameters()
            self.set(second)
            self.assertEqual((held[2], self.now.height), (first, second))

    def test_info_steps_through_the_ratios_and_redraws_the_label(self):
        seen = []
        for _ in range(6):
            self.write(LABEL, 271)
            self.lib.crop_ratio_key(U32(INFO))
            seen.append(self.now.height)
            self.assertEqual([U32.in_dll(self.lib, n).value for n in ("refresh_argument", "label_at_refresh")], [1, 0])
        self.assertEqual(seen, [*HEIGHTS_AT_START[1:], *HEIGHTS_AT_START[:2]])

    def test_the_key_works_only_on_the_aspect_item_with_xpan(self):
        for address, value in ((DIALOG, 0), (ITEM, 50), (FADE, 1), (OWNER + 0x18C0, 0x07000000), (OWNER_SLOT, 0)):
            old = self.read(address)
            self.write(address, value)
            self.lib.crop_ratio_key(U32(INFO))
            self.write(address, old)
        for event in (0x10000014, 0x81C, 0x81D, 0x83C, 0x841, 0):
            self.lib.crop_ratio_key(U32(event))
        self.assertEqual((self.now.height, U32.in_dll(self.lib, "refreshes").value), (3024, 0))

    def test_another_label_is_not_touched(self):
        self.write(LABEL, 99)
        self.lib.crop_ratio_key(U32(INFO))
        self.assertEqual((self.now.height, self.read(LABEL)), (HEIGHTS_AT_START[1], 99))

    def test_nothing_changes_before_the_presets_are_there(self):
        path = Path(self.lib._name)
        fresh = ctypes.CDLL(str(shutil.copy(path, path.with_suffix(".fresh.so"))))
        fresh.crop_ratio_label.restype = ctypes.c_char_p
        self.assertEqual((fresh.crop_ratio_next(), fresh.crop_ratio_edit(U32(4096), b"x")), (0, 0))
        self.assertEqual(fresh.crop_ratio_label(), b"XPan 2.71:1")
        self.assertEqual((start(fresh), fresh.crop_ratio_next(), fresh.crop_ratio_label()), (1, 1, b"Crop 2.99:1"))

    def test_names(self):
        for name, kept in (("Cinema", "Cinema"), ("Panorama", "Panorama"), ("Panoramas", "Panorama"), ("", ""),
                           ("Wide  ", "Wide"), ("Film one two", "Film one")):
            self.assertEqual(self.lib.crop_ratio_edit(U32(3504), name.encode()), 1)
            self.assertEqual(self.presets[1][0], (3504, kept))
            self.assertEqual(self.lib.crop_ratio_label().decode(), (kept or "Crop") + " 2.34:1")
        self.assertEqual(self.lib.crop_ratio_edit(U32(0), b"Again"), 1)  # the name alone
        self.assertEqual((self.presets[1][0], self.now.height), ((3504, "Again"), 3504))

    def test_an_edit_changes_only_the_preset_in_use(self):
        self.lib.crop_ratio_next()
        self.lib.crop_ratio_edit(U32(4096), b"Two")
        self.assertEqual(self.presets, (1, [cr.PRESETS[0], (4096, "Two"), *cr.PRESETS[2:]]))
        for word in BUSY:
            self.write(word, 4)
            self.assertEqual(self.lib.crop_ratio_edit(U32(2048), b"No"), 0)
            self.assertEqual(self.lib.crop_ratio_next(), 0)
            self.write(word, 0)
        self.assertEqual(self.presets, (1, [cr.PRESETS[0], (4096, "Two"), *cr.PRESETS[2:]]))

    def test_two_presets_may_have_the_same_ratio(self):
        self.lib.crop_ratio_edit(U32(2736), b"One")
        seen = [self.lib.crop_ratio_label() for _ in range(6) if self.lib.crop_ratio_next()]
        self.assertEqual(seen[:1] + seen[4:], [b"Crop 2.99:1", b"One 2.99:1", b"Crop 2.99:1"])



class CropMenuTests(CropRatioTests):
    """A ratio typed in the menu. The inherited tests run again with the menu code linked."""

    TRASH, TOP, KEYBOARD = 0x10000014, 0x800, 17
    SP = 0x00100000

    def setUp(self):
        super().setUp()
        self.lib.crop_menu_text.restype = ctypes.c_char_p
        self.write(0x37250, 0x1234)
        self.var("menu_focus").value = 25

    def var(self, name):
        return U32.in_dll(self.lib, name)

    def event(self, event):
        return self.lib.crop_menu_event(U32(event))

    def type(self, text, kind=KEYBOARD):
        used = self.event(self.TRASH)
        if text is not None:
            self.lib.crop_menu_store(U32(kind), text.encode())
        self.var("menu_shown").value = 0
        self.assertEqual(self.event(self.TOP), 0)  # Canon draws the page itself
        return used

    def line(self, changed=None):
        """What Canon's string getter returns for the page's text line; changed: one stack word of another caller."""
        for offset, value in {0x24: 0xE0BC5E99, 8: 0x010C0900, 0xC: 271, 0x10: 9, **(changed or {})}.items():
            self.write(self.SP + offset, value)
        return self.lib.crop_menu_text(U32(self.SP))

    def parse(self, text):
        height, name, held = U32(), ctypes.c_char_p(), ctypes.create_string_buffer(text.encode())  # name points into held
        ok = self.lib.crop_menu_parse(held, ctypes.byref(height), ctypes.byref(name))
        return (height.value, name.value.decode()) if ok else None

    def test_parse(self):
        for text, height in (("65:24", 3024), ("21:9", 3504), ("2.39:1", 3424), ("2.39", 3424), ("4:1", 2048), ("2/1", 4096),
                             ("1.85-1", 4432), ("235x100", 3488), (" 2 : 1 ", 4096), ("2.3333333", 3504), ("9999:5600", 4592),
                             ("16:9", 0), ("3:2", 0), ("4.1:1", 0), ("1:2", 0), ("", 0), (":", 0), ("65:", 0), (":24", 0),
                             ("65:24:1", 0), ("12345:1", 0), ("0:0", 0), ("1:0", 0), ("-2:1", 0), ("2..1", 0),
                             ("2:1 2", 0), ("2.39 - Cine", 0), ("2:1 .", 0), ("16:9 Wide", 0)):
            self.assertEqual(self.parse(text), (height, "") if height else None, text)

    def test_parse_names(self):
        for text, want in (("21:9 Cinema", (3504, "Cinema")), ("2.39 Cinema", (3424, "Cinema")), ("2:1Two", (4096, "Two")),
                           ("2.39 xpan", (3424, "xpan")), ("2 X", (4096, "X")), ("2 x 1 x", (4096, "x")),
                           ("Cinema", (0, "Cinema")), ("  My 2nd", (0, "My 2nd")), ("x2", (0, "x2"))):
            self.assertEqual(self.parse(text), want, text)

    def test_every_pair_gives_the_nearest_height_or_is_refused(self):
        for x in range(1, 100):
            for y in range(1, 60):
                nearest = (2 * 512 * y + x) // (2 * x) * 16
                self.assertEqual(self.parse(f"{x}:{y}"), (nearest, "") if nearest in HEIGHTS else None, (x, y))

    def test_info_takes_the_next_preset_on_the_xpan_row(self):
        seen = []
        for _ in range(6):
            self.var("menu_shown").value = 0
            self.assertEqual((self.event(0x1000000E), self.var("menu_shown").value), (1, 25))
            seen.append(self.line())
        self.assertEqual(seen, [b"2 Crop 2.99:1 (trash: edit)", b"3 Crop 4.00:1 (trash: edit)", b"4 Crop 2.00:1 (trash: edit)",
                                b"5 Crop 2.39:1 (trash: edit)", b"1 XPan 2.71:1 (trash: edit)", b"2 Crop 2.99:1 (trash: edit)"])
        self.write(0xA0D4, 4)
        self.assertEqual((self.event(0x1000000E), self.line()), (1, b"Busy (3), try again"))
        self.write(0xA0D4, 0)
        self.var("menu_focus").value = 22
        self.assertEqual((self.event(0x1000000E), self.now.height), (0, 2736))
        self.assertEqual(self.var("menu_opens").value, 0)

    def test_info_draws_the_page_after_the_new_text(self):
        """Canon draws the page after its own events only: without this the new text waited for the next visit (camera, 20 Dec)."""
        draws = self.var("menu_draws")
        self.event(0x1000000E)
        self.assertEqual([self.var(n).value for n in ("menu_draws", "menu_shown_at_draw", "menu_icons_at_draw")], [1, 25, 1])
        self.write(0xA0D4, 4)
        self.event(0x1000000E)  # "Busy (3), try again" has to be seen too
        self.assertEqual(draws.value, 2)
        self.write(0xA0D4, 0)
        icons = self.var("menu_icons").value
        self.type("21:9 Cinema")  # Canon draws when the keyboard closes
        self.assertEqual(self.var("menu_icons").value, icons + 1)
        self.var("menu_focus").value = 22
        self.event(0x1000000E)  # not our row
        self.assertEqual(draws.value, 2)

    def test_a_name(self):
        self.type("21:9 Cinema")
        self.assertEqual((self.now.height, self.line()), (3504, b"1 Cinema 2.34:1 (trash: edit)"))
        self.type("Panoramas")
        self.assertEqual((self.now.height, self.line()), (3504, b"1 Panorama 2.34:1 (trash: edit)"))  # the longest line
        self.type("2:1")
        self.assertEqual((self.now.height, self.line()), (4096, b"1 Crop 2.00:1 (trash: edit)"))
        self.type("2:1 B\x7f\x01r")
        self.assertEqual(self.presets[1][0], (4096, "B  r"))

    def test_a_typed_ratio_is_used_and_shown(self):
        self.assertEqual(self.type("21:9"), 1)
        self.assertEqual((self.var("menu_opens").value, self.var("menu_type").value, self.var("menu_shown").value), (1, 17, 25))
        self.assertEqual((self.now.height, self.line()), (3504, b"1 Crop 2.34:1 (trash: edit)"))

    def test_a_refused_text_says_why_once(self):
        self.type("16:9")
        self.assertEqual((self.now.height, self.line(), self.line()), (3024, b"Use 1.79:1 to 4:1", b"1 XPan 2.71:1 (trash: edit)"))
        self.event(self.TRASH)
        self.lib.crop_menu_store(U32(17), b"2:1")
        self.write(0xA0D4, 4)
        self.event(self.TOP)
        self.assertEqual((self.now.height, self.line()), (3024, b"Busy (3), try again"))

    def test_the_reason_for_a_refusal(self):
        for word, reason in zip((0x16DD4, 0xA0D4, 0xA0D8, 0x17454), b"2334"):
            self.write(word, 1)
            self.type("2:1")
            self.assertEqual((self.now.height, self.line()), (3024, b"Busy (%c), try again" % reason))
            self.write(word, 0)

    def test_a_text_that_arrives_after_the_page(self):
        self.event(self.TRASH)
        self.event(self.TOP)
        self.assertEqual(self.line(), b"Nothing typed")
        draws = self.var("menu_draws").value
        self.lib.crop_menu_store(U32(17), b"2:1 Late")
        self.assertEqual((self.now.height, self.line(), self.var("menu_draws").value),
                         (4096, b"1 Late 2.00:1 (trash: edit)", draws + 1))
        self.lib.crop_menu_store(U32(17), b"4:1")  # used once
        self.event(self.TOP)
        self.assertEqual((self.now.height, self.line()), (4096, b"1 Late 2.00:1 (trash: edit)"))

    def test_cancel_and_empty_text_change_nothing(self):
        for text in (None, ""):
            self.type(text)
            self.assertEqual((self.now.height, self.line(), self.line()), (3024, b"Nothing typed", b"1 XPan 2.71:1 (trash: edit)"))

    def test_only_our_own_keyboard_is_read(self):
        self.lib.crop_menu_store(U32(17), b"2:1")  # not opened by the mod
        self.event(self.TOP)
        self.type("2:1", kind=8)
        self.var("menu_open_result").value = 1  # Canon refused to open it
        self.type("2:1")
        self.assertEqual(self.now.height, 3024)

    def test_a_long_text_is_cut_at_the_keyboard_s_own_limit(self):
        self.type("2:1" + " " * 17 + "9")
        self.assertEqual(self.now.height, 4096)

    def test_the_trash_button_is_used_only_on_the_xpan_row(self):
        for row in (13, 16, 19, 22, 0):
            self.var("menu_focus").value = row
            self.assertEqual(self.event(self.TRASH), 0)
        self.var("menu_focus").value = 25
        self.write(0x37254, 1)  # the page swallows keys
        self.assertEqual(self.event(self.TRASH), 0)
        self.write(0x37254, 0)
        self.write(0x37250, 0)  # no page
        self.assertEqual(self.event(self.TRASH), 0)
        self.assertEqual(self.var("menu_opens").value, 0)

    def test_only_that_text_line_gets_the_text(self):
        for offset, value in ((0x24, 0xE061E9B3), (8, 0xB), (0xC, 272), (0x10, 8)):
            self.assertIsNone(self.line({offset: value}))


STORE_HOST = """
#include <string.h>
#include "crop_store.h"
uint32_t s_idle = 1, s_have, s_len, s_busy_io, s_creates, s_removes, s_flushes, s_fail_create, s_fail_map, s_fail_write, s_fail_open, s_open_fds;
uint8_t s_card[512]; extern const uint32_t *const crop_store_host_file;
static void io(void) { if (!s_idle) ++s_busy_io; }
static int name(const char *p) { return !strcmp(p, "B:/RMOD.CFG"); }
static uint32_t f_idle(void) { return s_idle; }
static int32_t f_open(const char *p, uint32_t m) { (void)m; io(); if (!name(p) || !s_have || s_fail_open) return -1; ++s_open_fds; return 3; }
static void *f_uncached(void *b, uint32_t n) { (void)n; return b; }
static int32_t f_read(int32_t fd, void *b, uint32_t n) { (void)fd; io(); uint32_t k = s_len < n ? s_len : n; memcpy(b, s_card, k); return (int32_t)k; }
static int32_t f_close(int32_t fd) { (void)fd; io(); --s_open_fds; return 0; }
static int32_t f_remove(const char *p) { io(); if (name(p)) { ++s_removes; s_have = 0; } return 0; }
static int32_t f_create(const char *p) { io(); if (!name(p) || s_fail_create) return -1; ++s_creates; ++s_open_fds; s_have = 1; s_len = 0; return 5; }
static int32_t f_map(uint32_t o[2], uint32_t va, uint32_t n, uint32_t a, uint32_t b) { (void)a; (void)b; if ((va | n) & 31u) return -1; o[0] = va; o[1] = 0; return s_fail_map ? -1 : 0; }
static int32_t f_unmap(uint32_t va, uint32_t n, uint32_t a, uint32_t b) { (void)va; (void)n; (void)a; (void)b; return 0; }
static int32_t f_write(int32_t fd, uint32_t u, uint32_t lo, uint32_t hi, uint32_t n) { (void)fd; (void)u; (void)lo; (void)hi; io(); if (s_fail_write) return -1; s_len = n; memcpy(s_card, crop_store_host_file, n); return (int32_t)n; }
static int32_t f_flush(const char *d) { io(); ++s_flushes; return strcmp(d, "B:/"); }
const struct crop_store_api crop_store_api = {f_idle, f_open, f_uncached, f_read, f_close, f_remove, f_create, f_map, f_write, f_unmap, f_flush};
"""


class CropStoreTests(CropRatioTests):
    """The ratio after power-off. setUp loads a fresh library: a start of the camera; restart() starts it again."""

    def setUp(self):
        (self.dir / "host.c").write_text(HOST + STORE_HOST)
        self.sources = ("crop_store.c",)
        super().setUp()

    def restart(self, change=None):
        """Power off and on with the same card."""
        card = bytes((ctypes.c_uint8 * 512).in_dll(self.lib, "s_card")), self.var("s_have").value, self.var("s_len").value
        super().setUp()
        data = bytearray(card[0])
        if change:
            change(data)
        ctypes.memmove(ctypes.addressof((ctypes.c_uint8 * 512).in_dll(self.lib, "s_card")), bytes(data), 512)
        self.var("s_have").value, self.var("s_len").value = card[1:]

    def var(self, name):
        return U32.in_dll(self.lib, name)

    def run_ticks(self, n):
        for _ in range(n):
            self.lib.crop_store_step()
        self.assertEqual((self.var("s_busy_io").value, self.var("s_open_fds").value), (0, 0))

    def use(self, height, name=""):
        self.assertEqual(self.lib.crop_ratio_edit(U32(height), name.encode()), 1)

    def test_the_presets_come_back(self):
        self.run_ticks(260)
        names = ("A", "Cinema", "Panorama", "", "x y")
        for height, name in zip((2048, 2736, 3504, 4592, 3024), names):
            self.use(height, name)
            self.lib.crop_ratio_next()
        want = [(2048, "A"), (2736, "Cinema"), (3504, "Panorama"), (4592, ""), (3024, "x y")]
        for selected in (0, 1, 2, 3, 4):
            self.assertEqual(self.presets, (selected, want))
            self.run_ticks(110)
            self.restart()
            self.run_ticks(249)
            self.assertEqual((self.now.height, self.lib.crop_ratio_next()), (3024, 0))
            self.run_ticks(1)
            self.assertEqual((self.presets, self.now.height), ((selected, want), want[selected][0]))
            self.lib.crop_ratio_next()

    def test_info_before_the_load_costs_nothing(self):
        """Seen on the camera, 17 December 2026: INFO right after the start, and the typed ratio was gone."""
        self.run_ticks(260)
        self.use(3504, "Cinema")
        self.run_ticks(110)
        self.restart()
        self.run_ticks(100)
        self.lib.crop_ratio_key(U32(INFO))
        self.run_ticks(400)
        self.assertEqual((self.presets, self.var("s_creates").value), ((0, [(3504, "Cinema"), *cr.PRESETS[1:]]), 0))

    def test_the_file(self):
        self.run_ticks(260)
        self.use(3504, "Cinema")
        self.run_ticks(110)
        card = bytes((ctypes.c_uint8 * 512).in_dll(self.lib, "s_card"))
        want = cr.settings(0, ((3504, "Cinema"), *cr.PRESETS[1:]))
        self.assertEqual(card[:508], (b"RMOD" + (2).to_bytes(4, "little") + want).ljust(508, b"\0"))

    def test_nothing_is_written_without_a_change(self):
        self.run_ticks(2000)
        self.assertEqual([self.var(n).value for n in ("s_creates", "s_removes", "s_flushes")], [0, 0, 0])
        self.use(4096)
        self.run_ticks(99)
        self.use(2048)  # still stepping through
        self.run_ticks(100)
        self.assertEqual(self.var("s_creates").value, 0)
        self.run_ticks(2000)
        self.assertEqual([self.var(n).value for n in ("s_creates", "s_removes", "s_flushes")], [1, 1, 1])
        self.restart()
        self.run_ticks(2000)
        self.assertEqual((self.now.height, self.var("s_creates").value), (2048, 0))

    def test_back_to_the_stored_ratio_writes_nothing(self):
        self.run_ticks(260)
        self.use(4096)
        self.run_ticks(50)
        self.use(3024, "XPan")
        self.run_ticks(500)
        self.assertEqual(self.var("s_creates").value, 0)

    def test_a_busy_camera_waits(self):
        self.run_ticks(260)
        self.use(4096)
        self.var("s_idle").value = 0
        self.run_ticks(1000)
        self.assertEqual(self.var("s_creates").value, 0)
        self.var("s_idle").value = 1
        self.run_ticks(1)
        self.assertEqual(self.var("s_creates").value, 1)

    def test_a_screen_drawn_before_the_load_draws_its_button_again(self):
        """Seen on the camera, 20 December 2026: the info screen kept "XPan" after the start."""
        self.run_ticks(260)
        self.use(4432)
        self.run_ticks(110)
        self.restart()
        self.write(0x22364, 0x400001A6)
        self.run_ticks(249)
        self.assertEqual(self.read(0x22364), 0x400001A6)
        self.run_ticks(1)
        self.assertEqual((self.now.height, self.read(0x22364)), (4432, 0xFFFFFFFF))

    def test_a_photo_at_the_load_does_not_lose_the_setting(self):
        self.run_ticks(260)
        self.use(4096)
        self.run_ticks(110)
        self.restart()
        self.write(0xA0D4, 4)  # busy for the change, after the file was read
        self.run_ticks(800)
        self.assertEqual((self.now.height, self.var("s_creates").value), (3024, 0))
        self.write(0xA0D4, 0)
        self.run_ticks(1)
        self.assertEqual(self.now.height, 4096)

    def test_a_damaged_file_is_ignored(self):
        def flip(at):
            return lambda d: d.__setitem__(at, d[at] ^ 1)

        def resum(d, at, value):  # a right sum around a wrong value
            d[at:at + len(value)] = value
            s = 0x52353231
            for i in range(0, 508, 4):
                s = ((s << 5 | s >> 27) ^ int.from_bytes(d[i:i + 4], "little")) & 0xFFFFFFFF
            d[508:] = s.to_bytes(4, "little")
        # 8: selected, 12: first height, 14: its name, 72: the last height
        bad = [lambda d, at=at, v=v: resum(d, at, v) for at, v in (
            (4, b"\1"), (8, b"\5"), (12, (4608).to_bytes(2, "little")), (12, (3025).to_bytes(2, "little")), (12, b"\0\0"),
            (60, b"\0\0"), (14, b"a\0b"), (14, b"a\x1f"), (14, b"a\x80"), (14, b"123456789"))]
        def stored():
            self.setUp()
            self.run_ticks(260)
            self.use(4096, "Two")
            self.run_ticks(110)
        for change in (*map(flip, (0, 4, 8, 12, 14, 70, 100, 508)), *bad):
            stored()
            self.restart(change)
            self.run_ticks(400)
            self.assertEqual((self.presets, self.now.height), ((0, list(cr.PRESETS)), 3024))
            self.assertEqual((self.var("s_creates").value, self.var("s_have").value), (0, 1))  # the file stays as it is
        stored()
        self.restart(lambda d: resum(d, 12, (2048).to_bytes(2, "little")))  # the helper itself makes valid files
        self.run_ticks(400)
        self.assertEqual((self.now.height, self.presets[1][0]), (2048, (2048, "Two")))

    def test_card_errors(self):
        for fault in ("s_fail_create", "s_fail_map", "s_fail_write"):
            self.setUp()
            self.run_ticks(260)
            self.use(4096)
            self.var(fault).value = 1
            self.run_ticks(3000)
            self.assertLessEqual(self.var("s_removes").value, 1)  # not over and over
            self.assertEqual(self.now.height, 4096)
            self.var(fault).value = 0
            self.use(2048)
            self.run_ticks(110)
            self.restart()
            self.run_ticks(260)
            self.assertEqual(self.now.height, 2048)
        self.restart()
        self.var("s_fail_open").value = 1
        self.run_ticks(1000)
        self.assertEqual((self.now.height, self.var("s_creates").value), (3024, 0))


def review_lib(test):
    """The review code as --crop-ratio builds it."""
    tmp = tempfile.TemporaryDirectory()
    test.addClassCleanup(tmp.cleanup)
    (Path(tmp.name) / "frame-row").mkdir()
    (Path(tmp.name) / "frame-row" / "frame_row_constants.h").write_text(
        frame_row_profile.render_synthetic_constants_header())
    (Path(tmp.name) / "host.c").write_text(HOST)
    return review.build_lib("-DR5_CROP_RATIO=1", "-DCROP_RATIO_HOST", "-I", tmp.name, str(Path(tmp.name) / "host.c"),
                            str(XPAN / "crop_ratio.c"), str(XPAN / "crop_menu.c"), str(XPAN / "crop_icon.c"))


class ReviewWithTheOption(review.ReviewFixTests):
    """Every review test again, and the band of a photo taken at another ratio."""

    @classmethod
    def setUpClass(cls):
        cls.base = review_lib(cls)

    def test_the_band_is_the_photo_s_own(self):
        cam = self.cam
        for height, flags in ((2048, 0x100101), (2736, 0x1), (4096, 0x100101), (4592, 0x100000)):
            start(cam.lib)
            self.assertEqual(cam.lib.crop_ratio_edit(U32(height), b""), 1)
            cam.shot(flags=flags)
            cam.lib.crop_ratio_edit(U32(3424), b"")  # changed after the photo: its review keeps the old band
            cam.outline()
            rows = height // 8
            self.assertEqual(cam.crop()[1:], (0, [0, (682 - rows) // 2, 0, (682 - rows) // 2, 1024, rows]))
            cam.end_review()


class JpegReviewWithTheOption(jpeg_review.LetterboxAndToken):
    @classmethod
    def setUpClass(cls):
        cls.base = review_lib(cls)
        jpeg_review.LetterboxAndToken.n = 0  # its setUp counts on the base class


def picture():
    """A made-up "XPan" picture with the chunks of the real one, which comes from Canon's ROM."""
    paths = [{"segments": [2, *[4] * n, 0], "coordinates": [0] * (2 * n + 2)} for n in (3, 40, 3, 34)]
    group, style, tail = menu_vector.pack_paths(paths), struct.pack("<HH12x", 0xBBB0, 16), b""
    for n in range(1, 5):
        tail += struct.pack("<HHHHHH", 0xAAAC, 12, 0, 0, n, 0)
    tail = struct.pack("<HH32x", 0x2220, 36) + tail + struct.pack("<HH", 0xFFFF, 4)
    head = bytearray(72)
    total = 88 + len(group) + len(tail)
    struct.pack_into("<HHII", head, 0, 0x9999, 12, total, 6)
    struct.pack_into("<HHII", head, 12, 0x1112, 60, total, 88 + len(group) - 12)
    struct.pack_into("<4h", head, 36, 0, 1360, 0, 800)
    struct.pack_into("<H", head, 52, 4)
    return bytes(head) + style + group + tail


class IconTests(CropRatioTests):
    """The XPan item's picture (crop_icon.h). Inherits the ratio tests: they must not care."""
    FIRST = 10944 + 1024  # the first slot's offset in the table's allocation
    LIMITS = ((9, 12), (46, 146), (12, 12), (45, 130))  # commands and coordinates of Canon's "16:9"

    def setUp(self):
        super().setUp()
        self.table = (U32 * ((self.FIRST + 6144 + 32) // 4)).in_dll(self.lib, "icon_table")
        self.memory = (ctypes.c_uint8 * ctypes.sizeof(self.table)).from_buffer(self.table)
        self.table[518], self.table[10944 // 4] = 10944, len(picture())
        self.memory[10948:10948 + len(picture())] = picture()

    def draw(self, hundredths):
        out = ctypes.create_string_buffer(1020)
        n = self.lib.crop_icon_draw(out, picture(), U32(hundredths))
        self.assertLessEqual(n, 1020)
        self.assertFalse(any(out.raw[n:]))
        return out.raw[:n]

    @property
    def shown(self):
        offset = self.table[518]
        return offset, bytes(self.memory[offset + 4:offset + 4 + self.table[offset // 4]])

    @staticmethod
    def contours(path):
        result, values = [], iter(path["coordinates"])
        for s in path["segments"]:
            if s == 2:
                result.append([])
            if s:
                result[-1].append((next(values), next(values)))
        return result

    def test_every_ratio_is_a_valid_picture(self):
        seen, real = set(), menu_vector.decode(picture())
        for value in sorted({(819200 + h // 2) // h for h in HEIGHTS} | {100, 999, 388, 388 + 100}):
            data = self.draw(value)
            facts = menu_vector.decode(data)  # sizes, offsets, counts, and Canon's rounded reads stay inside
            self.assertEqual((len(facts["paths"]), facts["bounds_units"]), (4, real["bounds_units"]))
            for path, (commands, coordinates) in zip(facts["paths"], self.LIMITS):
                self.assertLessEqual(len(path["segments"]), commands)
                self.assertLessEqual(len(path["coordinates"]), coordinates)
            self.assertEqual(menu_vector.control_bounds(facts["paths"])[2:], (0, 510))
            self.assertLessEqual(menu_vector.control_bounds(facts["paths"])[1], 1210)
            paths = [{k: p[k] for k in ("segments", "coordinates")} for p in facts["paths"]]
            self.assertEqual(data[88:], menu_vector.pack_paths(paths) + picture()[88 + struct.unpack_from("<H", picture(), 90)[0]:])
            seen.add(data)
        self.assertEqual(len(seen), len({(819200 + h // 2) // h for h in HEIGHTS} | {100, 999, 388, 488}))

    def test_the_digits(self):
        """Read back on a seven-segment grid: which strokes of each digit are filled, for both fill rules."""
        probes = {"a": (12, 5), "b": (26, 17), "c": (26, 36), "d": (16, 46), "e": (5, 32), "f": (5, 20), "g": (16, 25)}
        want = dict(zip("0123456789", ("abcdef", "", "abdeg", "abcdg", "bcfg", "acdfg", "acdefg", "abc", "abcdefg", "abcdfg")))
        for digit, strokes in want.items():
            path = menu_vector.decode(self.draw(100 + int(digit)))["paths"][3]
            for name, (x, y) in probes.items():
                crossings = winding = 0
                px, py = (88 + x) * 10 + 3, y * 10 + 3
                for c in self.contours(path):
                    for (x1, y1), (x2, y2) in zip(c, c[1:] + c[:1]):
                        if (y1 > py) != (y2 > py) and px < x1 + (py - y1) * (x2 - x1) / (y2 - y1):
                            crossings, winding = crossings + 1, winding + (1 if y2 > y1 else -1)
                self.assertEqual(crossings % 2 == 1, winding != 0, (digit, name))
                if digit not in "1247":  # these have slanted strokes
                    self.assertEqual(winding != 0, name in strokes, (digit, name))

    def test_the_picture_follows_the_ratio(self):
        offsets = []
        for height, text in ((2736, 299), (2048, 400), (4096, 200), (3424, 239)):
            self.assertEqual(self.lib.crop_ratio_next(), 1)
            self.assertEqual((self.now.height, self.shown[1]), (height, self.draw(text)))
            offsets.append(self.shown[0])
            self.assertEqual(U32.in_dll(self.lib, "icon_cleaned").value, 519 * 4)  # the entry, last
        self.assertEqual(self.lib.crop_ratio_next(), 1)
        self.assertEqual(self.shown, (10944, picture()))  # 2.71:1: "XPan"
        before = bytes(self.memory[self.FIRST:])
        for offset in offsets + [10944]:  # again: the same addresses, and nothing is written
            self.lib.crop_ratio_next()
            self.assertEqual(self.shown[0], offset)
        self.assertEqual(bytes(self.memory[self.FIRST:]), before)

    def test_many_edits_never_write_the_picture_in_use(self):
        for i, height in enumerate([*HEIGHTS, 2048, *HEIGHTS]):
            offset, data = self.shown
            self.assertEqual(self.set(height), 1)
            if self.shown[0] != offset:
                self.assertEqual(bytes(self.memory[offset + 4:offset + 4 + len(data)]), data)
            self.assertEqual(self.shown[1], picture() if height == 3024 else self.draw((819200 + height // 2) // height))
            self.assertFalse(any(self.memory[self.FIRST + 6144:]))

    def test_without_the_table_nothing_is_written(self):
        U32.in_dll(self.lib, "icon_off").value = 1
        before = bytes(self.memory)
        self.assertEqual((self.set(2048), self.now.height, bytes(self.memory)), (1, 2048, before))

    def test_info_makes_canon_draw_the_two_buttons_again(self):
        for i in range(12):
            self.write(0x191D5C + 8 * i, 52 if i == 8 else 40 + i)
            self.write(0x3C424 + 4 * i, 1)
        for i, value in enumerate((0, 1, 2, 7, 13)):
            self.write(0x192070 + 12 * i, value)
            self.write(0x192070 + 12 * i + 8, 3)
        self.lib.crop_ratio_key(U32(INFO))
        self.assertEqual([self.read(0x3C424 + 4 * i) for i in range(12)], [6 if i == 8 else 1 for i in range(12)])
        self.assertEqual([self.read(0x192070 + 12 * i + 8) for i in range(5)], [3, 3, 3, 6, 3])
        self.write(0x3C424 + 32, 1)
        self.write(0xA0D4, 4)  # refused: nothing to draw
        self.lib.crop_ratio_key(U32(INFO))
        self.assertEqual(self.read(0x3C424 + 32), 1)


class CropRatioBuildTests(unittest.TestCase):
    def test_the_option_belongs_to_the_crop(self):
        option = build.FEATURES.options["crop_ratio"]
        self.assertEqual((option.profiles, option.values, option.default), (("xpan-crop",), cr.CHOICES, cr.OFF))
        with self.assertRaisesRegex(ValueError, "--crop-ratio"):
            cr.admit_choice("free")
        error = build.api_selection_error("extras", startup_wav=None, shutter_wav=None,
                                          options={"screenshot": "rate", "crop_ratio": "camera"})
        self.assertEqual(error, "--crop-ratio requires --profile xpan-crop")

    def test_the_hook_is_linked_only_when_selected(self):
        _, stock, _ = feature_contract.load_hooks()
        _, chosen, _ = feature_contract.load_hooks(optional_extensions=(cr.HOOK_EXTENSION,))
        cr.check_hooks(stock, selected=False)
        cr.check_hooks(chosen, selected=True)
        self.assertEqual(len(chosen) - len(stock), 3)
        for hooks, selected in ((stock, True), (chosen, False)):
            with self.assertRaises(ValueError):
                cr.check_hooks(hooks, selected=selected)

    def test_the_lists_match_the_source(self):
        source, header = ((XPAN / n).read_text() for n in ("crop_ratio.c", "crop_ratio.h"))
        presets = re.findall(r"\{(XPAN_LARGE_HEIGHT|\d+u), \"(.*?)\"\}", source)
        self.assertEqual(tuple((3024 if "XPAN" in h else int(h[:-1]), n) for h, n in presets), cr.PRESETS)
        for name, value in (("NAME_LETTERS", cr.NAME_LETTERS), ("PRESETS", len(cr.PRESETS)), ("MIN_HEIGHT", cr.MIN_HEIGHT), ("MAX_HEIGHT", cr.MAX_HEIGHT), ("STEP", cr.STEP)):
            self.assertIn(f"#define CROP_RATIO_{name} {value}u", header)
        pages = {e["address"] for e in json.loads((ROOT / "config" / "xpan_target_contract.json").read_text())[
            "crop_ratio_code_fingerprints"]}
        guards = {int(p, 16) for p in json.loads((TOOLS / cr.HOOK_EXTENSION).read_text())["source_guard_pages"]}
        self.assertEqual(pages, guards | {h[0] & ~4095 for h in cr.HOOKS})


if __name__ == "__main__":
    unittest.main()
