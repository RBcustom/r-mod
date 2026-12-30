"""--focus-bracket: the step-list merge and the option's rules. Host tests only.

The built machine code is checked against a ROM by tools/check_focus_bracket.py, not here (no ROM in the tests).
"""
import json
from pathlib import Path
import struct
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
TOOLS = ROOT / "src" / "experimental" / "xpan" / "tools"
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(TOOLS))

import features  # noqa: E402
import focus_bracket as fb  # noqa: E402


def steps(**before):
    return {n: (0xE0000001 + 2 * i, set(b.split()), 0xE0001000 + 16 * i) for i, (n, b) in enumerate(before.items())}


class MergeTests(unittest.TestCase):
    normal = steps(Start="", Old="Start", Fire="Old Start", End="Fire")
    focus = steps(Start="", Move="Start")

    def test_adds_and_drops_steps(self):
        out = fb.merge(self.normal, self.focus, ("Old",), {"Move": ("Start",), "Fire": ("Move",)})
        self.assertEqual({n: v[1] for n, v in out.items()},
                         {"Start": set(), "Fire": {"Start", "Move"}, "End": {"Fire"}, "Move": {"Start"}})
        self.assertEqual(out["Move"][0], self.focus["Move"][0])

    def test_refuses_what_would_hang_or_reorder(self):
        with self.assertRaisesRegex(ValueError, "cycle"):
            fb.merge(self.normal, self.focus, (), {"Start": ("End",)})
        with self.assertRaisesRegex(ValueError, "loses an ordering"):
            fb.merge(steps(Start="", Old="Start", Fire="Old"), self.focus, ("Old",), {})
        with self.assertRaisesRegex(ValueError, "merged list"):
            fb.merge(self.normal, self.focus, (), {"End": ("Missing",)})

    def test_pack_links_both_directions(self):
        rows = list(fb.STEP.iter_unpack(fb.pack(self.normal)))
        self.assertEqual([r[2] for r in rows], [0, 1, 3, 4])
        self.assertEqual([r[3] for r in rows], [6, 4, 8, 0])


class OptionTests(unittest.TestCase):
    def test_choices_and_hooks(self):
        self.assertEqual(features.load().options["focus_bracket"].values, fb.CHOICES)
        self.assertEqual(fb.admit_choice(None), fb.OFF)
        with self.assertRaisesRegex(ValueError, "unknown --focus-bracket 'on'"):
            fb.admit_choice("on")
        self.assertFalse(fb.LOG, "a build for tests is never the public one")
        for name, hooks in ((fb.HOOK_EXTENSION, tuple(h for h in fb.HOOKS if h not in fb.GATE_HOOKS)), (fb.LOG_EXTENSION, fb.LOG_HOOKS), (fb.GATE_EXTENSION, fb.GATE_HOOKS)):
            extension = json.loads((TOOLS / name).read_text())
            self.assertEqual(tuple((h["va"], h["length"], h["original_bytes"], h["destination_symbol"])
                                   for h in extension["hooks"]), hooks)

    def test_every_hooked_and_guarded_page_is_fingerprinted(self):
        contract = json.loads((ROOT / "config" / "xpan_target_contract.json").read_text())
        own, shared = ({e["address"] for e in contract[k] if e["bytes"] == 4096} for k in ("focus_bracket_code_fingerprints", "extra_code_fingerprints"))
        need = {h[0] & ~4095 for h in fb.HOOKS + fb.LOG_HOOKS + fb.GATE_HOOKS} | {a & ~4095 for a in fb.COUNT_ENTRIES}
        for name in (fb.HOOK_EXTENSION, fb.LOG_EXTENSION, fb.GATE_EXTENSION):
            need |= {int(g, 16) for g in json.loads((TOOLS / name).read_text())["source_guard_pages"]}
        self.assertEqual(own, need - (shared - own))

    def test_state_size_and_api_match_the_sources(self):
        header = (TOOLS.parent / "focus_bracket.h").read_text()
        state = header.split("struct focus_bracket_state {")[1].split("};")[0]
        fields = [n for line in state.splitlines() if "int32_t" in line
                  for n in line.split(";")[0].replace("uint32_t", "").replace("int32_t", "").split(",")]
        size = {"timing[FB_TIMING_WORDS]": 9, "notes[FB_NOTES]": 64}
        self.assertEqual(sum(4 * size.get(n.strip(), 1) for n in fields), fb.STATE_BYTES)
        source = (TOOLS.parent / "focus_bracket.c").read_text()
        for address in fb.API:
            self.assertIn(hex(address) + "u", source)
        self.assertEqual(struct.calcsize("<IIQQII"), fb.STEP.size)


if __name__ == "__main__":
    unittest.main()
