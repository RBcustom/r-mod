"""The extras profile: xpan-crop's opt-in extras (screenshot, record cues) without the XPan crop.

Host tests only: the hook inventory and ROM admission of a build without the crop,
mock-toolchain builds of every selection, the crop-off preprocessor guards of the
shared runtime sources, and the screenshot's source check when no playback cache
exists. No camera test has covered this profile.
"""
import copy
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
XPAN_SRC = ROOT / "src" / "experimental" / "xpan"
for _path in (ROOT / "tools", XPAN_SRC / "tools", ROOT / "tests"):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

import build as build_mod  # noqa: E402
import feature_contract  # noqa: E402
import record_indicator as ri  # noqa: E402
import screenshot as sc  # noqa: E402
import xpan_build  # noqa: E402
from contracts import admit_xpan_rom_with_provenance  # noqa: E402
from host_cc import find_host_cc  # noqa: E402
import screenshot_host as H  # noqa: E402
from test_screenshot import screenshot_hooks, synthetic_screenshot_rom  # noqa: E402
from test_xpan_build_cli import write_xpan_mock_toolchain  # noqa: E402

RUNTIME = ("root_peer_shim", "export_refresh_precopy")
BOTH = (ri.HOOK_EXTENSION, sc.HOOK_EXTENSION)
# (optional extensions) -> hooks, pages, L2 tables, witness pages of a build without the crop.
SIZES = {
    (ri.HOOK_EXTENSION,): (3, 3, 3, 122),
    (sc.HOOK_EXTENSION,): (5, 5, 5, 142),
    BOTH: (6, 6, 6, 144),
}
# (record_indicator, record_stop_indicator, screenshot) selections the profile builds.
SELECTIONS = (("ding", None, None), (None, "dong", None), (None, None, "rate"), ("ding", "dong", "rate"))


def extensions(start, stop, shot):
    return (*((ri.HOOK_EXTENSION,) if start or stop else ()), *((sc.HOOK_EXTENSION,) if shot else ()))


class HookInventory(unittest.TestCase):
    def test_runtime_hook_set_is_explicit_and_matches_the_base_inventory(self):
        self.assertEqual(feature_contract.RUNTIME_DESTINATIONS, RUNTIME)
        base = json.loads((XPAN_SRC / "tools" / "feature-contract.json").read_text())
        kept = feature_contract.runtime_hooks(base["hooks"])
        self.assertEqual([h["destination"] for h in kept], list(RUNTIME))
        self.assertEqual([(int(h["va"], 16), h["length"]) for h in kept], [(0xE0100C54, 8), (0xE02A73E6, 10)])
        # The boot page hook must stay: feature_targets[0] is the boot shadow page.
        self.assertEqual(int(kept[0]["va"], 16) & ~4095, 0xE0100000)

    def test_sizes_without_the_crop(self):
        for optional, (hooks_n, pages_n, tables_n, witnesses_n) in SIZES.items():
            with self.subTest(optional=optional):
                contract, hooks, facts = feature_contract.load_hooks(optional_extensions=optional, crop=False)
                pages = sorted({int(h["va"], 16) & ~4095 for h in hooks})
                self.assertEqual((len(hooks), len(pages), len({(p >> 20) & 15 for p in pages}),
                                  len(contract["source_guard_pages"])), (hooks_n, pages_n, tables_n, witnesses_n))
                self.assertEqual(pages[0], 0xE0100000)
                self.assertEqual([h["destination"] for h in hooks[:2]], list(RUNTIME))
                self.assertEqual((contract["xpan_crop"], contract["hook_extensions"]), (False, []))
                self.assertEqual(contract["optional_hook_extensions"], list(optional))
                self.assertEqual([Path(f["selected_path"]).name for f in facts], list(optional))
                # Every base guard page stays a witness: the extras call Canon code in pages only it guards.
                base = json.loads((XPAN_SRC / "tools" / "feature-contract.json").read_text())["source_guard_pages"]
                self.assertEqual(len(base), 120)
                self.assertLessEqual(set(base), set(contract["source_guard_pages"]))
                self.assertIn("0xe07f7000", base)  # screenshot-hooks.json names it; only the base list covers it

    def test_crop_on_inventory_is_unchanged(self):
        contract, hooks, _ = feature_contract.load_hooks()
        self.assertEqual((len(hooks), len(contract["source_guard_pages"])), (40, 143))
        self.assertNotIn("xpan_crop", contract)
        self.assertEqual(len(contract["hook_extensions"]), 6)
        again = feature_contract.load_hooks(crop=True)
        self.assertEqual((again[0], again[1]), (contract, hooks))

    def test_drift_and_bad_selectors_are_refused(self):
        base = json.loads((XPAN_SRC / "tools" / "feature-contract.json").read_text())
        for edit in (lambda h: h.__setitem__("va", "0xe0100c58"), lambda h: h.__setitem__("length", 10),
                     lambda h: h.__setitem__("destination", "root_peer_shim2")):
            drifted = copy.deepcopy(base)
            edit(next(h for h in drifted["hooks"] if h["destination"] == "root_peer_shim"))
            with self.assertRaisesRegex(ValueError, "runtime hook set disagrees"):
                feature_contract.load_hooks(drifted, optional_extensions=(ri.HOOK_EXTENSION,), crop=False)
            feature_contract.load_hooks(drifted, optional_extensions=(ri.HOOK_EXTENSION,))  # the crop build's own checks
        with self.assertRaisesRegex(ValueError, "crop must be bool"):
            feature_contract.load_hooks(crop=0)

    def test_a_supplied_hook_list_loses_exactly_its_crop_hooks(self):
        _, full, _ = feature_contract.load_hooks(optional_extensions=BOTH)
        _, expected, _ = feature_contract.load_hooks(optional_extensions=BOTH, crop=False)
        self.assertEqual(feature_contract.without_crop(full, BOTH), expected)
        only_indicator = feature_contract.without_crop(full, (ri.HOOK_EXTENSION,))
        self.assertEqual([h["destination"] for h in only_indicator], [*RUNTIME, "rec_state_entry"])
        with self.assertRaisesRegex(ValueError, "runtime hook set disagrees"):
            feature_contract.without_crop([h for h in full if h["destination"] != "export_refresh_precopy"], BOTH)

    def test_generate_needs_an_extra_and_writes_the_small_tables(self):
        manifest, _, _, _, indicator_hooks, rom = synthetic_screenshot_rom()
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            with self.assertRaisesRegex(ValueError, "needs an optional hook extension"):
                feature_contract.generate(out, bytes(rom), rom_base=manifest["rom_base"], crop=False)
            self.assertEqual(list(out.iterdir()), [])
            record = feature_contract.generate(out, bytes(rom), rom_base=manifest["rom_base"],
                                               optional_extensions=(ri.HOOK_EXTENSION,), crop=False)
            self.assertEqual((out / "feature-config.h").read_text(),
                             "#define FEATURE_PAGE_COUNT 3u\n#define FEATURE_PATCH_COUNT 3u\n"
                             "#define FEATURE_WITNESS_COUNT 122u\n")
            targets = (out / "feature-targets.h").read_text()
            for name in (*RUNTIME, "rec_state_entry", "boot_shadow_page", "feature_extra_pages[1]"):
                self.assertIn(name, targets)
            for name in xpan_build.crop_symbols():
                self.assertNotIn(name, targets)
            self.assertEqual(record["pages"], [0xE0100000, 0xE02A7000, 0xE07C6000])
            self.assertFalse(record["xpan_crop"])
            self.assertEqual(record["capacity"], {"pages": 96, "tables": 15, "patches": 136})


class CropSymbols(unittest.TestCase):
    def test_every_crop_hook_and_owner_is_forbidden_and_no_runtime_or_extra_symbol_is(self):
        forbidden = set(xpan_build.crop_symbols())
        _, hooks, _ = feature_contract.load_hooks()
        self.assertEqual({h["destination"] for h in hooks} - forbidden, set(RUNTIME))
        self.assertLessEqual(set(xpan_build.REVIEW_FIX_SYMBOLS), forbidden)
        for name in ("menu_prepare", "menu_install", "menu_report", "root_ifd_memory_admitted", "playback_report"):
            self.assertIn(name, forbidden)
        for name in (*ri.ALL_SYMBOLS, *sc.SYMBOLS, *sc.SHARED_SYMBOLS, "root_peer_check", "root_primary_prepare",
                     "root_secondary_take", "root_report", "sound_worker_entry", "boot_shadow_page"):
            self.assertNotIn(name, forbidden)

    def test_module_split_keeps_the_crop_builds_lists_and_order(self):
        self.assertEqual(xpan_build._modules(True),
                         (xpan_build.XPAN_RESIDENT_MODULES, xpan_build.XPAN_C_MODULES, xpan_build.XPAN_ASM_MODULES))
        resident, c_modules, asm = xpan_build._modules(False)
        self.assertEqual(resident, ("root_plan", "root_profile", "root_native"))
        self.assertEqual(c_modules, ("multi_plan", "code_patch", "boot_policy", "feature_pages", "export_refresh",
                                     "export_refresh_native"))
        self.assertEqual([s for s, _ in asm], ["target_page.S", "root_switch.S", "menu_hooks.S", "export_refresh_hook.S"])
        for names, full in ((xpan_build.RUNTIME_RESIDENT_MODULES, xpan_build.XPAN_RESIDENT_MODULES),
                            (xpan_build.RUNTIME_C_MODULES, xpan_build.XPAN_C_MODULES),
                            (xpan_build.RUNTIME_ASM_SOURCES, [s for s, _ in xpan_build.XPAN_ASM_MODULES])):
            self.assertLessEqual(set(names), set(full))


class Admission(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.inputs = synthetic_screenshot_rom()

    def admit(self, rom, crop, start="ding", stop=None, shot="rate", hooks="full"):
        manifest, contract, xpan_contract, base_hooks, indicator_hooks, _ = self.inputs
        if hooks == "full":
            hooks = [*(indicator_hooks if start or stop else base_hooks), *(screenshot_hooks() if shot else [])]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "rom.bin"
            path.write_bytes(bytes(rom))
            return xpan_build.admit_xpan_rom(path, indicator=start, stop_indicator=stop, screenshot=shot,
                                             manifest=manifest, target_contract=contract, xpan_contract=xpan_contract,
                                             xpan_hooks=hooks, **({} if crop else {"crop": False}))

    def test_admits_each_selection_without_crop_resources(self):
        rom = self.inputs[-1]
        for start, stop, shot in SELECTIONS:
            with self.subTest(start=start, stop=stop, shot=shot):
                for hooks in ("full", None):  # a supplied crop-build list, or the committed inventory
                    a = self.admit(rom, False, start, stop, shot, hooks)
                    self.assertEqual((a.row_profile, a.vector_bytes, a.vector_proof), (None, None, None))
                    expected = SIZES[extensions(start, stop, shot)][0]
                    self.assertEqual(len(a.hooks), expected)
                    self.assertEqual([h["destination"] for h in a.hooks[:2]], list(RUNTIME))
                    # 3 boot tables + 156 code pages + the selected extras' pages; no framing table, no menu vector.
                    regions = 3 + 156 + (3 if start or stop else 0) + (25 if shot else 0)
                    self.assertEqual(a.rom_provenance["verified_xpan_regions"], regions)
                    self.assertFalse(a.rom_provenance["xpan_crop"])
                    names = {e["name"] for e in a.rom_provenance["xpan_fingerprints"]}
                    self.assertFalse(names & {"framing_table", "menu_vector_resource"})

    def test_crop_on_admission_is_unchanged(self):
        a = self.admit(self.inputs[-1], True)
        self.assertEqual(a.rom_provenance["verified_xpan_regions"], 2 + 3 + 156 + 3 + 25)
        self.assertNotIn("xpan_crop", a.rom_provenance)
        self.assertEqual(len(a.hooks), 44)
        self.assertIsNotNone(a.vector_bytes)

    def test_crop_resources_are_not_checked_but_runtime_and_extras_pages_are(self):
        manifest, _, xpan_contract, *_ = self.inputs
        base = manifest["rom_base"]

        def flipped(address):
            rom = bytearray(self.inputs[-1])
            rom[address - base] ^= 0xFF
            return rom

        # The menu vector resource is read by the crop only and lies in no fingerprinted code page.
        vector = xpan_contract["menu_vector_resource"]["address"] + 8
        self.admit(flipped(vector), False)
        with self.assertRaisesRegex(ValueError, "menu_vector_resource"):
            self.admit(flipped(vector), True)
        # The framing table is not checked as a table, but its page is one of the 156 code pages
        # every build keeps, so a changed table is still refused, by the page's name.
        table = xpan_contract["framing_table"]["address"] + 8
        with self.assertRaisesRegex(ValueError, "framing_table"):
            self.admit(flipped(table), True)
        with self.assertRaisesRegex(ValueError, "xpan_page_e20cf000"):
            self.admit(flipped(table), False)
        refused = {
            "boot table": (xpan_contract["boot_tables"][0]["address"], "boot_table"),
            "runtime hook window": (0xE02A73E6, "xpan_page_e02a7000"),
            "base guard page the screenshot relies on": (0xE07F7000 + 0x40, "xpan_page_e07f7000"),
            "indicator page": (0xE0B0B87C, "record_indicator_page_e0b0b000"),
            "screenshot hook page": (0xE04A8028, "screenshot_page_e04a8000"),
        }
        for name, (address, message) in refused.items():
            with self.subTest(refused=name):
                with self.assertRaisesRegex(ValueError, message):
                    self.admit(flipped(address), False)

    def test_needs_an_extra_and_matching_hooks(self):
        rom = self.inputs[-1]
        for kwargs in (dict(start=None, stop=None, shot=None), dict(start="off", stop="off", shot="off")):
            with self.assertRaisesRegex(ValueError, "needs at least one of --record-indicator"):
                self.admit(rom, False, **kwargs)
        base_hooks = self.inputs[3]
        with self.assertRaisesRegex(ValueError, "record indicator hook inventory disagrees"):
            self.admit(rom, False, "ding", None, None, hooks=base_hooks)
        with self.assertRaisesRegex(ValueError, "screenshot hook inventory disagrees"):
            self.admit(rom, False, None, None, "rate", hooks=base_hooks)
        with self.assertRaisesRegex(ValueError, "runtime hook set disagrees"):
            self.admit(rom, False, "ding", None, None,
                       hooks=[h for h in self.inputs[4] if h["destination"] != "root_peer_shim"])
        with self.assertRaisesRegex(ValueError, "crop must be bool"):
            admit_xpan_rom_with_provenance(bytes(8), crop=None)

    def test_check_rom_runs_the_extras_admission(self):
        manifest, contract, xpan_contract, _, indicator_hooks, rom = self.inputs
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "rom.bin"
            path.write_bytes(bytes(rom))
            kwargs = dict(manifest=manifest, target_contract=contract, xpan_contract=xpan_contract,
                          xpan_hooks=[*indicator_hooks, *screenshot_hooks()])
            summary = build_mod.check_rom(path, profile="extras", record_indicator="ding", screenshot="rate", **kwargs)
            self.assertEqual((summary["profile"], summary["record_indicator"], summary["record_stop_indicator"],
                              summary["screenshot"]), ("extras", "ding", "off", "rate"))
            self.assertEqual(summary["verified_xpan_regions"], 3 + 156 + 3 + 25)
            with self.assertRaisesRegex(ValueError, "--profile extras needs at least one of"):
                build_mod.check_rom(path, profile="extras", **kwargs)
            self.assertEqual(list(Path(tmp).iterdir()), [path])


def write_crop_off_mock_toolchain(bin_dir: Path, manifest: dict) -> None:
    """test_xpan_build_cli's mock toolchain whose linker emits no crop symbol."""
    write_xpan_mock_toolchain(bin_dir, manifest)
    driver = bin_dir / "_mock_xpan_driver.py"
    text = driver.read_text()
    for name in xpan_build.crop_symbols():
        text = text.replace(f'"{name}",', "")
    assert "menu_prepare" not in text and "review_crop_apply" not in text and "root_peer_check" in text
    driver.write_text(text)


class MockBuild(unittest.TestCase):
    """build_image(profile="extras") with a mock toolchain (no symbol of the opt-in code is linked)."""

    @classmethod
    def setUpClass(cls):
        cls.inputs = synthetic_screenshot_rom()

    def build(self, start, stop, shot, *, toolchain=write_crop_off_mock_toolchain, hooks="full", profile="extras"):
        manifest, contract, xpan_contract, base_hooks, indicator_hooks, rom = self.inputs
        tmp = tempfile.TemporaryDirectory(prefix="r5-extras-")
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        (root / "rom.bin").write_bytes(bytes(rom))
        (root / "tc").mkdir()
        toolchain(root / "tc", manifest)
        if hooks == "full":
            hooks = [*(indicator_hooks if start or stop else base_hooks), *(screenshot_hooks() if shot else [])]
        out = root / "out"

        def call():
            with mock.patch.dict(os.environ, {}, clear=True):
                return build_mod.build_image(rom_path=root / "rom.bin", toolchain_dir=root / "tc", output_dir=out,
                                             profile=profile, manifest=manifest, target_contract=contract,
                                             xpan_contract=xpan_contract, xpan_hooks=hooks, record_indicator=start,
                                             record_stop_indicator=stop, screenshot=shot)
        return call, out

    def compiled(self, out):
        cmds = [json.loads(line) for line in (out / "build.log").read_text().splitlines() if line.startswith("[")]
        return [(Path(next(a for a in c if a.endswith((".c", ".S")))).name, c) for c in cmds
                if Path(c[0]).name == "arm-none-eabi-gcc" and "-c" in c]

    def test_each_selection_compiles_the_runtime_and_its_extras_only(self):
        runtime = {"observer.c", "observer-bindings.c", "sound_worker.c", "sound_boot.c", "boot_mmu.c", "root_plan.c",
                   "root_profile.c", "root_native.c", "sound-worker-bindings.c", "multi_plan.c", "code_patch.c",
                   "boot_policy.c", "feature_pages.c", "export_refresh.c", "export_refresh_native.c", "target_page.S",
                   "root_switch.S", "menu_hooks.S", "export_refresh_hook.S", "handoff.S", "footer.S"}
        crop_sources = {f"{n}.c" for n in (*xpan_build.XPAN_RESIDENT_MODULES, *xpan_build.XPAN_C_MODULES)} | {
            s for s, _ in xpan_build.XPAN_ASM_MODULES} | {"frame_row.c"}
        crop_sources -= runtime
        for start, stop, shot in SELECTIONS:
            with self.subTest(start=start, stop=stop, shot=shot):
                call, out = self.build(start, stop, shot)
                # The mock linker emits none of the opt-in symbols: the linked-image owner refuses,
                # after the crop-retained check passed.
                expected = "record indicator symbols missing" if start or stop else "screenshot symbols missing"
                with self.assertRaisesRegex(ValueError, expected):
                    call()
                compiled = self.compiled(out)
                names = {n for n, _ in compiled}
                extras = {
                    *((f"{m}.c" for m in ri.C_MODULES) if start or stop else ()),
                    *((s for s, _ in ri.ASM_MODULES) if start or stop else ()),
                    *((f"{m}.c" for m in sc.C_MODULES) if shot else ()),
                    *((s for s, _ in sc.ASM_MODULES) if shot else ()),
                    "rec-tone-bindings.c", *(["capture-cue-bindings.c"] if shot else []),
                }
                self.assertEqual(names, runtime | extras)
                self.assertFalse(names & crop_sources)
                self.assertEqual({n for n, argv in compiled if xpan_build.CROP_OFF_DEFINE not in argv}, {"footer.S"})
                for _, argv in compiled:
                    self.assertNotIn(str(out / "frame-row"), argv)
                    self.assertIn("-DR5_CROP_ONLY=1" if "footer.o" not in argv[-1] else "-c", argv)
                link = next(json.loads(line) for line in (out / "build.log").read_text().splitlines()
                            if line.startswith("[") and "arm-none-eabi-ld" in json.loads(line)[0])
                objects = {Path(a).name for a in link if a.endswith(".o")}
                for crop_object in ("menu_native.o", "frame-row.o", "playback_native.o", "review_crop.o", "q-label-hooks.o",
                                    "heap_native.o", "ifd_memory.o"):
                    self.assertNotIn(crop_object, objects)
                for name in ("menu-vector.bin", "menu-vector-source.h", "frame-row"):
                    self.assertFalse((out / name).exists(), name)
                self.assertTrue((out / "target-page.bin").is_file())
                hooks_n, pages_n, _tables, witnesses_n = SIZES[extensions(start, stop, shot)]
                feature = json.loads((out / "feature-contract.json").read_text())
                self.assertEqual((len(feature["hooks"]), len(feature["pages"]), len(feature["source_guard_pages"])),
                                 (hooks_n, pages_n, witnesses_n))
                self.assertFalse(feature["xpan_crop"])
                self.assertEqual((out / "feature-config.h").read_text().splitlines()[:2],
                                 [f"#define FEATURE_PAGE_COUNT {pages_n}u", f"#define FEATURE_PATCH_COUNT {hooks_n}u"])
                config = json.loads((out / "source-manifest.json").read_text())["configuration"]
                self.assertEqual(config["profile"], "extras-only")
                self.assertIs(config["xpan_crop"], False)
                for key in ("native_crop_large_trial", "native_rear_lcd_trial", "captured_frame_tags",
                            "xpan_instant_review_fix"):
                    self.assertIs(config[key], False, key)
                for key in ("private_feature_root", "precopy_report_refresh", "capture_observer"):
                    self.assertIs(config[key], True, key)
                self.assertIsNone(config["menu_vector_proof"])
                self.assertEqual(config["record_indicator"] is not None, bool(start or stop))
                self.assertEqual("screenshot" in config, bool(shot))

    def test_a_linked_crop_symbol_is_refused(self):
        # The unchanged mock linker emits menu_prepare and the review-fix symbols.
        call, out = self.build("ding", None, None, toolchain=write_xpan_mock_toolchain)
        with self.assertRaisesRegex(ValueError, "XPan crop retained in a build without it: .*menu_prepare"):
            call()
        self.assertFalse((out / "autoexec.bin").exists())

    def test_no_extra_is_refused_before_any_output(self):
        for kwargs in (dict(start=None, stop=None, shot=None), dict(start="off", stop="off", shot="off")):
            call, out = self.build(**kwargs)
            with self.assertRaisesRegex(ValueError, "--profile extras needs at least one of --record-indicator, "
                                                    "--record-stop-indicator, --screenshot"):
                call()
            self.assertFalse(out.exists())
        # The builder itself refuses too, whatever the caller checked.
        manifest, contract, xpan_contract, base_hooks, *_ = self.inputs
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(ValueError, "needs at least one of"):
                xpan_build.build_xpan_image(
                    rom_path=Path(tmp) / "rom.bin", toolchain_dir=Path(tmp), output_dir=Path(tmp) / "out",
                    validate_output_dir=lambda p: p, manifest_input_key=str, observer_source_header=None,
                    shutter_worker_source_header=None, crop=False)

    def test_wavs_are_forbidden(self):
        with self.assertRaisesRegex(ValueError, "--profile extras forbids --startup-wav and --shutter-wav"):
            build_mod.build_image(rom_path=Path("r.bin"), startup_wav=Path("a.wav"), toolchain_dir=Path("t"),
                                  output_dir=Path("o"), profile="extras", screenshot="rate")

    def test_build_record_of_a_complete_build(self):
        """The linked-image owner stubbed out, so the mock build completes and the record can be read."""
        call, out = self.build("ding", None, None)
        with mock.patch.object(ri, "verify_linked", lambda *a, **k: {"cue": "ding", "stop_cue": "off"}):
            record = call()
        self.assertEqual((record["build_profile"], record["profile"]), ("extras", "extras-only"))
        self.assertIs(record["configuration"]["xpan_crop"], False)
        self.assertFalse(record["rom_admission"]["xpan_crop"])
        self.assertEqual(json.loads((out / "build.json").read_text())["build_profile"], "extras")
        self.assertIn("Extras worker (no XPan crop) runs rec_tone_step then boot_mmu_tick",
                      record["observer"]["limitations"][-1])
        self.assertTrue((out / "autoexec.bin").is_file())

    def test_worker_limitation_names_every_step(self):
        text = xpan_build._worker_limitation
        self.assertEqual(text(False, False, False, True), "Headless XPan worker runs boot_mmu_tick only; shutter audio disabled")
        self.assertEqual(text(True, False, False, True), "XPan worker runs rec_tone_step then boot_mmu_tick; shutter audio disabled")
        self.assertEqual(text(False, True, False, True),
                         "XPan worker runs combo_observe_step then boot_mmu_tick; shutter audio disabled")
        self.assertEqual(text(False, False, True, False),
                         "Extras worker (no XPan crop) runs shutter_count_step then boot_mmu_tick; shutter audio disabled")
        self.assertEqual(text(True, True, False, False), "Extras worker (no XPan crop) runs rec_tone_step, combo_observe_step "
                                                  "then boot_mmu_tick; shutter audio disabled")

    def test_cli_refusals_and_acceptance(self):
        with tempfile.TemporaryDirectory(prefix="r5-extras-cli-") as tmp:
            out = Path(tmp) / "out"
            base = [sys.executable, str(ROOT / "tools" / "build.py"), "--rom", "r.bin", "--toolchain", "t",
                    "--output", str(out), "--profile", "extras"]
            for argv, text in (([], "needs at least one of --record-indicator, --record-stop-indicator, --screenshot"),
                               (["--screenshot", "off", "--record-indicator", "off"], "needs at least one of"),
                               (["--screenshot", "rate", "--startup-wav", "a.wav"], "forbids --startup-wav"),
                               (["--screenshot", "on"], "invalid choice")):
                proc = subprocess.run([*base, *argv], capture_output=True, text=True)
                self.assertEqual(proc.returncode, 2, argv)
                self.assertIn(text, proc.stderr, argv)
                self.assertFalse(out.exists(), argv)
            # An accepted selection gets as far as reading the ROM, which is not there.
            proc = subprocess.run([*base, "--record-stop-indicator", "dong"], capture_output=True, text=True)
            self.assertNotEqual(proc.returncode, 2)
            self.assertIn("Toolchain directory does not exist", proc.stderr)
            self.assertFalse(out.exists())


def preprocess(source: Path, include_dir: Path, *defines: str, asm: bool = False) -> subprocess.CompletedProcess:
    """Preprocess a copy of source placed in include_dir (in resident/ for a resident source), so that
    quoted includes resolve only there, never against the real source directory."""
    home = include_dir / "resident" if source.parent.name == "resident" else include_dir
    home.mkdir(exist_ok=True)
    copy_path = home / source.name
    copy_path.write_text(source.read_text())
    cmd = [find_host_cc(), "-E", "-P", *(["-x", "assembler-with-cpp"] if asm else ["-std=c11"]), "-nostdinc",
           "-DOBSERVER_FIRMWARE", "-DOBS_FIRMWARE", "-DR5_CROP_ONLY=1", *defines, "-I", str(include_dir), str(copy_path)]
    return subprocess.run(cmd, capture_output=True, text=True)


class CropOffGuards(unittest.TestCase):
    """The shared runtime sources preprocess with R5_XPAN_CROP_OFF and no crop header on the include path."""

    RUNTIME_HEADERS = ("boot_mmu.h", "root_native.h", "root_plan.h", "multi_plan.h", "boot_policy.h", "feature_pages.h",
                       "code_patch.h", "export_refresh.h")
    EXTRA_HEADERS = ("rec_state.h", "rec_tone.h", "tone_gen.h", "combo_observe.h", "combo_capture.h", "hw_jpeg_inject.h",
                     "y22_stream.h", "picture_layer.h", "one_press.h")
    STUBS = ("stdint.h", "stddef.h", "stdatomic.h", "observer.h", "observer-source.h", "feature-config.h",
             "feature-targets.h", "sound_worker.h")

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix="r5-extras-guards-")
        cls.addClassCleanup(cls.tmp.cleanup)
        cls.include = Path(cls.tmp.name) / "include"
        cls.include.mkdir()
        for name in (*cls.RUNTIME_HEADERS, *cls.EXTRA_HEADERS):
            source = XPAN_SRC / "resident" / name if name == "boot_mmu.h" else XPAN_SRC / name
            (cls.include / name).write_text(source.read_text())
        for name in cls.STUBS:  # system and generated headers: their content is not under test
            (cls.include / name).write_text("")
        (cls.include / "resident").mkdir()
        (cls.include / "resident" / "boot_mmu.h").write_text((XPAN_SRC / "resident" / "boot_mmu.h").read_text())

    def check(self, relative, *defines, asm=False):
        on = preprocess(XPAN_SRC / relative, self.include, *defines, asm=asm)
        off = preprocess(XPAN_SRC / relative, self.include, *defines, "-DR5_XPAN_CROP_OFF=1", asm=asm)
        self.assertEqual(off.returncode, 0, off.stderr)
        # Without the define the same file needs its crop headers, which this include path lacks.
        self.assertNotEqual(on.returncode, 0, relative)
        self.assertRegex(on.stderr, r"file not found|No such file")
        return off.stdout

    def test_boot_mmu_reports_the_root_rows_only(self):
        for defines in ((), ("-DR5_RECORD_INDICATOR=1",), ("-DR5_SCREENSHOT=1",),
                        ("-DR5_RECORD_INDICATOR=1", "-DR5_SCREENSHOT=1")):
            text = self.check("resident/boot_mmu.c", *defines)
            self.assertIn("root_report(reports,&late);", text)
            for name in ("menu_report", "jpeg_crop_trace_report", "frame_native_report", "frame_disable_report",
                         "playback_report"):
                self.assertNotIn(name, text)
            self.assertEqual("rec_tone_report(reports);" in text, "-DR5_RECORD_INDICATOR=1" in defines)
            self.assertEqual("combo_observe_report(reports);" in text, "-DR5_SCREENSHOT=1" in defines)
            self.assertIn("export_refresh_worker", text)

    def test_root_native_drops_the_ifd_gate(self):
        text = self.check("root_native.c")
        self.assertNotIn("root_ifd_memory_admitted(uint32_t handle,uint32_t bytes)\n{", text)
        self.assertNotIn("ifd_memory_span", text)
        for name in ("root_primary_prepare", "root_secondary_take", "root_peer_check", "root_report"):
            self.assertRegex(text, r"void " + name + r"\(")

    def test_feature_pages_needs_only_the_selected_owners(self):
        for defines in (("-DR5_RECORD_INDICATOR=1",), ("-DR5_SCREENSHOT=1",),
                        ("-DR5_RECORD_INDICATOR=1", "-DR5_SCREENSHOT=1")):
            text = self.check("feature_pages.c", *defines)
            self.assertIn("export_refresh_precopy", text)
            self.assertIn("root_peer_shim", text)
            self.assertIn("feature_prepare_pages", text)
            self.assertEqual("rec_state_entry" in text, "-DR5_RECORD_INDICATOR=1" in defines)
            self.assertEqual("combo_gui_dispatch_entry" in text, "-DR5_SCREENSHOT=1" in defines)

    def test_one_press_reports_an_unknown_view(self):
        text = self.check("one_press.c", "-DR5_SCREENSHOT=1")
        body = re.search(r"static uint32_t op_view_xpan\(void\)\s*\{(.*?)\}", text, re.S).group(1)
        self.assertEqual(body.split(), ["return", "0u;"])
        self.assertEqual(H.OP["XPAN_UNKNOWN"], 0)
        self.assertNotIn("playback_native_cache_snapshot", text)
        self.assertNotIn("playback_box_kind", text)

    def test_menu_hooks_keeps_only_the_peer_shim(self):
        source = XPAN_SRC / "menu_hooks.S"
        off = preprocess(source, self.include, "-DR5_XPAN_CROP_OFF=1", asm=True)
        on = preprocess(source, self.include, asm=True)
        self.assertEqual((off.returncode, on.returncode), (0, 0), off.stderr + on.stderr)
        for name in ("menu_heap_shim", "menu_resource_shim", "menu_prepare", "menu_install", "menu_vector",
                     "menu-vector.bin", "0xe07e9acd", "0xe026b003"):
            self.assertNotIn(name, off.stdout)
            self.assertIn(name, on.stdout)
        for text in (".global root_peer_shim", "bl root_peer_check", "0xe0168bc9", "0xe03dadeb",
                     "ldr pc,=0xe0100c5d", '.section .resident_text,"ax",%progbits'):
            self.assertIn(text, off.stdout)
        # The peer shim is the same text in both builds.
        shim = lambda text: text[text.index(".global root_peer_shim"):text.index(".ltorg", text.index(".global root_peer_shim"))]
        self.assertEqual(shim(off.stdout), shim(on.stdout))

    def test_crop_on_text_of_every_guarded_file_carries_no_guard_residue(self):
        """With the crop (the define absent or 0) each guarded file preprocesses to the same text."""
        full = Path(self.tmp.name) / "full"
        full.mkdir()
        for path in (*XPAN_SRC.glob("*.h"), *(XPAN_SRC / "resident").glob("*.h"), *(XPAN_SRC / "frame-row").glob("*.h")):
            (full / path.name).write_text(path.read_text())
        for name in (*self.STUBS, "menu-vector-source.h", "pcm_runtime.h"):
            (full / name).write_text("")
        (full / "resident").mkdir()
        (full / "resident" / "boot_mmu.h").write_text((XPAN_SRC / "resident" / "boot_mmu.h").read_text())
        for relative, asm in (("resident/boot_mmu.c", False), ("root_native.c", False), ("feature_pages.c", False),
                              ("one_press.c", False), ("menu_hooks.S", True)):
            absent = preprocess(XPAN_SRC / relative, full, "-DR5_SCREENSHOT=1", "-DR5_RECORD_INDICATOR=1", asm=asm)
            zero = preprocess(XPAN_SRC / relative, full, "-DR5_SCREENSHOT=1", "-DR5_RECORD_INDICATOR=1",
                              "-DR5_XPAN_CROP_OFF=0", asm=asm)
            self.assertEqual(absent.returncode, 0, absent.stderr)
            self.assertEqual(absent.stdout, zero.stdout, relative)
            self.assertNotIn("R5_XPAN_CROP_OFF", absent.stdout)


VIEW = H.PHOTO
XPAN = (2 << 30) | (1 << 28) | (100 << 18) | (14 << 4)  # 100/0014, an XPan JPEG L left on the card


class UnknownViewWithoutPlaybackCache(unittest.TestCase):
    """A build without the crop has no playback cache: op_view_xpan is always OP_XPAN_UNKNOWN.

    one_press.c is driven through its host seam with the pre-check fixed at unknown."""

    @classmethod
    def setUpClass(cls):
        cls.lib = H.capture_lib(False)

    def setUp(self):
        self.c = H.CaptureCamera(self.lib, False)
        self.c.lcd(data=H.DATA)
        self.c.display(out=0)
        self.c.step(1)
        self.c.xpan(H.OP["XPAN_UNKNOWN"])

    def finish(self, save):
        c = self.c
        self.lib.one_press_dry(1 if save else 0, 2400, 1600 if save else 1344)
        c.done(0x302CDCD0)
        c.end(0)
        self.assertEqual(c.op()["state"], H.OP["IDLE"])
        c.guard().develop = 0

    def test_a_3_2_view_saves_and_becomes_the_last_good_source(self):
        c, OP = self.c, H.OP
        c.good(VIEW)
        c.playback(handle=VIEW)
        c.tap(200)
        op = c.op()
        self.assertEqual((op["outcome"], op["source"], c.g("op_start_handle"), c.fm_seen()),
                         (OP["START"], OP["SOURCE_VIEW"], VIEW, [VIEW | 2]))
        self.assertEqual(c.defer()["xpan"], OP["XPAN_UNKNOWN"])
        self.finish(save=True)
        self.assertEqual((c.op()["saves"], c.op()["cancels"], c.op()["end_reason"], c.defer()["last_good"]),
                         (1, 0, OP["END_SAVE"], VIEW))

    def test_an_xpan_view_is_started_then_cancelled_by_the_dry_run_and_never_saved(self):
        c, OP = self.c, H.OP
        c.good(VIEW, XPAN)  # Canon's Resize check accepts an XPan JPEG: only the dry run can tell
        c.playback(handle=XPAN)
        c.tap(200)
        op = c.op()
        self.assertEqual((op["outcome"], op["source"], c.g("op_start_handle"), c.fm_seen()),
                         (OP["START"], OP["SOURCE_VIEW"], XPAN, [XPAN | 2]), "no pre-check: the view is tried")
        self.finish(save=False)  # the dry run saw 2400x1344
        op = c.op()
        self.assertEqual((op["saves"], op["cancels"], op["end_reason"]), (0, 1, OP["END_DRY_GEOMETRY"]))
        self.assertEqual(c.defer()["last_good"], 0, "a cancelled XPan view never becomes the last good source")
        self.assertEqual(c.g("op_end_save"), 0, "DevelopEnd is told not to save")

    def test_an_xpan_view_after_a_good_one_is_still_tried_itself(self):
        """Without the pre-check the last good photo does not replace an XPan view that Canon accepts."""
        c, OP = self.c, H.OP
        c.good(VIEW, XPAN)
        c.playback(handle=VIEW)
        c.tap(200)
        self.finish(save=True)
        self.assertEqual(c.defer()["last_good"], VIEW)
        c.view(XPAN)
        c.tap(600)
        self.assertEqual((c.op()["source"], c.g("op_start_handle")), (OP["SOURCE_VIEW"], XPAN))
        self.finish(save=False)
        self.assertEqual((c.op()["saves"], c.op()["cancels"], c.defer()["last_good"]), (1, 1, VIEW))


if __name__ == "__main__":
    unittest.main()
