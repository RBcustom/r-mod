"""Issue #34: the preview and thumbnail inside an XPan JPEG use only the rows the crop filled, in both of
Canon's sets of steps."""
import ctypes
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
XPAN = ROOT / "src" / "experimental" / "xpan"
TOOLS = XPAN / "tools"
sys.path[:0] = [str(ROOT / "tools"), str(TOOLS)]

import feature_contract
from host_cc import find_host_cc

# Requests and records of Canon's own code, run from the ROM in an emulator on 16 December 2026.
PHOTO = (0x16800000, 3)
PREVIEW = (0x078A0000, 2)
THUMB = (*PREVIEW, 0, 0, 0x07C95000, 2, 0, 0, 1920, 0, 160, 0, 0, 0, 15, 0, 0, 1920, 0, 0, 0, 1080, 0, 8, 8, 2, 3, 2, 3, 0)
RECORD = (240, 240, 240, 7, 8, 8, 8, 134, 1920, 1080)
XPAN_RECORD = (240, 240, 240, 7, 8, 8, 8, 87, 1920, 704)
U32 = ctypes.c_uint32
CLEAR = ctypes.CFUNCTYPE(None, U32, U32)


class PreviewTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        cls.n = 0

    def setUp(self):  # a fresh library, so every test starts as the camera does after power-on
        type(self).n += 1
        path = Path(self.tmp.name) / f"preview{self.n}.so"
        subprocess.run([find_host_cc(), "-std=c11", "-Wall", "-Wextra", "-Werror", "-shared", "-fPIC",
                        str(XPAN / "preview_fix.c"), "-o", str(path)], check=True, capture_output=True, text=True)
        self.lib = ctypes.CDLL(str(path))
        self.lib.xpan_preview_record.restype = ctypes.POINTER(U32)

    def note(self, address, height=3024):
        self.lib.xpan_preview_note(U32(address[0]), U32(address[1]), U32(height))

    def height(self, address):
        return self.lib.xpan_preview_height(U32(address[0]), U32(address[1]))

    def resize(self, target=PREVIEW, mode=0, tier=0, aspect=3, kind=0, code=7, lr=0xE0172F4D):
        self.lib.xpan_preview_resize((U32 * 12)(mode, tier, aspect, 0, *PHOTO, 0, 0, *target, 0, 0), U32(kind),
                                     (U32 * 5)(0, 0, 0, 0, code), U32(lr))

    def thumb(self, words=THUMB, window=2):
        """(changed, request, cleared ranges as (first row, rows))."""
        request, cleared = (U32 * 30)(*words), []
        base = 0x60000000 + words[4]
        clear = CLEAR(lambda a, n: cleared.append(((a - base) / 320, n / 320)))
        changed = self.lib.xpan_preview_thumb_apply(request, U32(window), clear)
        return changed, tuple(request), cleared

    def record(self, words=RECORD, address=PREVIEW):
        own = (U32 * 10)(*words)  # kept alive: the function may return this same record
        return tuple(self.lib.xpan_preview_record(own, (U32 * 2)(*address))[:10])

    def assertStock(self, message=None, **kw):
        self.assertEqual(self.thumb(**kw), (0, kw.get("words", THUMB), []), message)

    def test_an_xpan_photo(self):
        want = list(THUMB)
        want[14], want[21] = 31, 696
        for kind in (0, 2):
            self.resize(kind=kind)
            self.assertEqual(self.thumb(), (1, tuple(want), [(15, 16), (89, 16)]))
            self.assertEqual(self.record(), XPAN_RECORD)
            self.assertEqual(self.thumb()[0], 1, "reading does not use the note up")

    def test_geometry(self):
        self.assertEqual((self.lib.xpan_preview_rows(3024), 3024 * 15 // 64), (708, 708))
        for record in (RECORD, XPAN_RECORD):  # first + middle * (count - 1) + last, as E0CD8C50 adds them up
            first, middle, last, count, *rows, width, height = record
            self.assertEqual(first + middle * (count - 1) + last, width)
            self.assertEqual(rows[0] + rows[1] * (rows[3] - 1) + rows[2], height)
        for height in (4608, 5464):
            self.assertEqual(self.lib.xpan_preview_rows(height), 0)

    def test_every_wider_ratio_fills_canons_thumbnail_area_exactly(self):
        for height in range(200, 4608, 8):
            self.note(PREVIEW, height)
            changed, got, cleared = self.thumb()
            self.assertEqual((changed, got[21] % 24), (1, 0))
            self.assertLess(height * 15 // 64 - got[21], 24)
            self.assertLessEqual(got[21], height * 15 // 64)
            rows = [r for first, n in cleared for r in range(int(first), int(first + n))]
            rows += range(got[14], got[14] + got[21] // 12)
            self.assertEqual(sorted(rows), list(range(15, 105)), height)  # every row once: nothing old shows

    def test_everything_else_is_left_alone(self):
        self.assertStock()
        self.assertEqual(self.record(), RECORD)
        for change in ({"mode": 1}, {"tier": 1}, {"tier": 3}, {"aspect": 0}, {"aspect": 1}, {"aspect": 2},
                       {"kind": 1}, {"kind": 3},  # these two make the 3:2 preview of a RAW
                       {"code": 15}, {"code": 0}, {"lr": 0xE0172ADB}):  # 16:9 to Canon's encoder, but not cropped
            self.resize()
            self.resize(**change)
            self.assertStock(change)
            self.assertEqual(self.record(), RECORD, change)
        self.resize()
        for word in set(range(30)) - {0, 1, 2, 4, 5, 6}:
            words = list(THUMB)
            words[word] += 1
            self.assertStock(word, words=tuple(words))
        for word in range(10):
            words = list(RECORD)
            words[word] += 1
            self.assertEqual(self.record(words), tuple(words), word)
        for address in ((PREVIEW[0], 3), (PREVIEW[0] + 32, 2)):
            self.assertEqual(self.record(address=address), RECORD)

    def test_the_bars_are_painted_only_where_the_cpu_can_reach(self):
        self.resize()
        for window in (0, 1, 3, 0x10000002):
            self.assertStock(window=window)
        size = 120 * 320
        for low, high, fits in ((0x078A0000, 2, 1), (0x10000000 - size, 2, 1), (0x10000000 - size + 32, 2, 0),
                                (0x07C95000, 1, 0), (0x07C95000, 3, 0), (0x07C95010, 2, 0), (0, 2, 0), (0x17C95000, 2, 0)):
            words = list(THUMB)
            words[4:6] = low, high
            self.assertEqual(self.thumb(tuple(words))[0], fits, (hex(low), high))

    def test_a_reused_buffer_forgets_the_crop(self):
        previews = [(0x1C840000, 5), (0x1CE49000, 5), PREVIEW]
        for shot in range(60):
            crop, target = shot % 5 != 3, previews[shot % 3]
            self.resize(target, tier=0 if crop else 1)
            self.assertEqual(self.record(address=target), XPAN_RECORD if crop else RECORD, shot)

    def test_the_table_never_fills_up(self):
        for i in range(100):
            photo = (0x10000000 + i * 0x1000, 3)
            self.note(photo)
            self.assertEqual(self.height(photo), 3024, i)
        self.note((0, 0))
        self.assertEqual(self.height((0, 0)), 0)

    def test_hooks_replay_canons_instructions(self):
        extension = json.loads((TOOLS / "xpan-preview-hooks.json").read_text())
        hooks = {h["va"]: h for h in extension["hooks"]}
        self.assertEqual(len(hooks), 6)
        asm = re.sub(r"/\*.*?\*/", "", (XPAN / "preview_fix_hooks.S").read_text(), flags=re.S)
        lines = lambda text: [l.strip() for l in text.splitlines() if l.strip()]
        macros = {m[0]: lines(m[1]) for m in re.findall(r"\.macro (\w+)[^\n]*\n(.*?)\.endm", asm, flags=re.S)}
        entry = lambda va: lines(asm.split(f"ENTRY {hooks[va]['destination_symbol']} ")[1].split("DONE")[0])
        resume = lambda va: f"0x{(va + hooks[va]['length']) | 1:08x}"
        # push {r4,lr} | mov r4,r0 | mov r1,r0 | ldr r0,[pc] (the job copy) | movs r2,#48
        self.assertEqual(macros["RESIZE"], ["mov r2,r4", "mov r3,lr", "mov r4,r0", "bl xpan_preview_resize", "mov r1,r4", "ldr r0,=\\copy",
                                            "movs r2,#48", "ldr pc,=\\resume"])
        for va, literal, copy in ((0xE0CD95EA, "1848", "0x00183870"), (0xE01672AC, "1548", "0x001838a0")):
            self.assertEqual(hooks[va]["original_bytes"], "10b504460146" + literal + "3022")
            self.assertEqual((entry(va)[0], entry(va)[-1]), ("push {r4,lr}", f"RESIZE {copy},{resume(va)}"))
        self.assertEqual(entry(0xE01672AC)[1:3], ["ldr r1,=0x0003080c", "ldr r1,[r1]"])
        # mov r0,sp | bl engine | add sp,#124 | pop {r4-r7,pc}; the BL target is decoded from its bytes
        self.assertEqual(macros["THUMB"], ["mov r0,sp", "bl xpan_preview_thumb", "mov r0,sp", "ldr r3,=\\engine", "blx r3",
                                           "add sp,#124", "pop {r4,r5,r6,r7,pc}"])
        for va in (0xE0CD87D6, 0xE0CD8AB4):
            raw = bytes.fromhex(hooks[va]["original_bytes"])
            self.assertEqual((raw[:2].hex(), raw[6:].hex()), ("6846", "1fb0f0bd"))
            h1, h2 = (int.from_bytes(raw[i:i + 2], "little") for i in (2, 4))
            s, j1, j2 = h1 >> 10 & 1, h2 >> 13 & 1, h2 >> 11 & 1
            offset = (1 - (j1 ^ s)) << 23 | (1 - (j2 ^ s)) << 22 | (h1 & 1023) << 12 | (h2 & 2047) << 1
            self.assertEqual(entry(va), [f"THUMB 0x{va + 6 + offset - (s << 24) | 1:08x}"])
        # ldr r0,[r4,#12] | ldrd r1,r2,[r4] | subs r0,#1
        self.assertEqual(macros["ENCODE"], ["mov r0,r4", "mov r1,r5", "bl xpan_preview_record", "mov r4,r0",
                                            "ldr r0,[r4,#12]", "ldrd r1,r2,[r4]", "subs r0,r0,#1", "ldr pc,=\\resume"])
        for va in (0xE0CD8C7C, 0xE0CD8D7C):
            self.assertEqual((hooks[va]["original_bytes"], entry(va)), ("e068d4e90012401e", [f"ENCODE {resume(va)}"]))
        for va, hook in hooks.items():
            if "resume_thumb" in hook:
                self.assertEqual(hook["resume_thumb"], int(resume(va), 16))

    def test_only_crop_builds_carry_the_hooks(self):
        names = lambda hooks: {h["destination"] for h in hooks if "preview_" in h["destination"]}
        self.assertEqual(len(names(feature_contract.load_hooks()[1])), 6)
        for extra in ("record-indicator-hooks.json", "screenshot-hooks.json"):
            self.assertEqual(names(feature_contract.load_hooks(optional_extensions=(extra,), crop=False)[1]), set())


if __name__ == "__main__":
    unittest.main()
