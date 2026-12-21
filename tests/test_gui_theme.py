"""Design tokens of R Mod Assistant, and a headless smoke test of every wizard step."""
import ast
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT / "tests"))

from gui import theme  # noqa: E402
from gui_window_scenarios import WindowFixture, make_root


class FontResolutionTests(unittest.TestCase):
    def test_first_installed_candidate_wins_case_insensitively(self):
        family = theme.resolve_family(("Cantarell", "Ubuntu", "DejaVu Sans", theme.NATIVE),
                                      ["dejavu sans", "Ubuntu", "Liberation Sans"], "sans-serif", "Helvetica")
        self.assertEqual(family, "Ubuntu")

    def test_native_family_stands_for_tks_own_font(self):
        # macOS: the system font (SF Pro) is not listed by font.families(), so it comes first as NATIVE.
        family = theme.resolve_family(theme.UI_FONTS["darwin"], ["Helvetica Neue", "Helvetica"],
                                      ".AppleSystemUIFont", "Helvetica")
        self.assertEqual(family, ".AppleSystemUIFont")

    def test_missing_native_family_falls_through_to_the_next_candidate(self):
        family = theme.resolve_family(theme.UI_FONTS["darwin"], ["Helvetica Neue"], "", "Helvetica")
        self.assertEqual(family, "Helvetica Neue")

    def test_nothing_installed_falls_back_to_native_then_last_resort(self):
        self.assertEqual(theme.resolve_family(("Segoe UI",), [], "Tahoma", "Helvetica"), "Tahoma")
        self.assertEqual(theme.resolve_family(("Segoe UI",), [], None, "Helvetica"), "Helvetica")

    def test_each_platform_prefers_its_own_ui_font(self):
        self.assertEqual(theme.UI_FONTS["darwin"][0], theme.NATIVE)
        self.assertIn("Segoe UI", theme.UI_FONTS["win32"][:2])
        for family in ("Cantarell", "Ubuntu", "DejaVu Sans"):
            self.assertIn(family, theme.UI_FONTS["linux"])
        for fonts in (*theme.UI_FONTS.values(), *theme.MONO_FONTS.values()):
            self.assertIn(theme.NATIVE, fonts)  # Tk's own font is always a fallback
        self.assertEqual(theme.resolve_family(theme.UI_FONTS["win32"], ["Arial", "Segoe UI", "Tahoma"],
                                              "Segoe UI", "Helvetica"), "Segoe UI")
        self.assertEqual(theme.resolve_family(theme.MONO_FONTS["linux"], ["Liberation Mono", "DejaVu Sans Mono"],
                                              "Courier", "Courier"), "DejaVu Sans Mono")

    def test_platform_key(self):
        self.assertEqual(theme.platform_key("darwin"), "darwin")
        self.assertEqual(theme.platform_key("win32"), "win32")
        self.assertEqual(theme.platform_key("cygwin"), "win32")
        self.assertEqual(theme.platform_key("linux"), "linux")
        self.assertEqual(theme.platform_key("freebsd14"), "linux")


class TokenTests(unittest.TestCase):
    def test_type_scale_has_a_clear_hierarchy(self):
        for base in (12.0, 13.0, 13.3, 16.0, 20.0):
            px = {token: theme.font_px(token, base) for token in theme.TYPE_SCALE}
            self.assertGreater(px["heading"], px["title"])
            self.assertGreater(px["title"], px["body"])
            self.assertEqual(px["subheading"], px["body"])
            self.assertLess(px["caption"], px["body"])
            self.assertLess(px["mono"], px["body"])
            self.assertTrue(all(v >= theme.MIN_FONT_PX for v in px.values()))
        self.assertEqual(theme.font_px("body", 13.3), 13)   # macOS
        self.assertEqual(theme.font_px("body", 12.0), 13)   # Windows 9 pt and Linux Tk: never smaller than 13 px
        self.assertEqual(theme.font_px("heading", 13.0), 24)
        self.assertEqual(theme.font_px("body", 16.0), 16)   # a larger desktop font scales the whole scale
        for name in ("heading", "title", "subheading"):
            self.assertTrue(theme.TYPE_SCALE[name].bold, name)
        self.assertTrue(theme.TYPE_SCALE["mono"].mono)

    def test_native_px_reads_tk_sizes(self):
        self.assertEqual(theme.native_px(-12, 1.33), 12.0)       # negative sizes are pixels
        self.assertAlmostEqual(theme.native_px(10, 1.3335), 13.335)  # positive sizes are points
        self.assertEqual(theme.native_px(0, 1.0), theme.BODY_PX)

    def test_spacing_follows_the_8_px_grid(self):
        self.assertEqual(theme.SPACE["xs"], 4)  # the half step, only between a label and its line
        for name, value in theme.SPACE.items():
            if name != "xs":
                self.assertEqual(value % 8, 0, name)
        self.assertEqual(list(theme.SPACE.values()), sorted(theme.SPACE.values()))
        self.assertEqual(theme.BUTTON_PADDING[0] % 8, 0)

    def test_layout_tokens(self):
        self.assertEqual(theme.MIN_WINDOW, (640, 480))
        self.assertGreaterEqual(theme.DEFAULT_WINDOW[0], theme.MIN_WINDOW[0])
        self.assertGreaterEqual(theme.DEFAULT_WINDOW[1], theme.MIN_WINDOW[1])
        self.assertTrue(60 <= theme.LINE_LENGTH <= 75)

    def test_palettes_are_valid_and_readable(self):
        hex_colour = re.compile(r"#[0-9A-Fa-f]{6}")
        for name, p in theme.PALETTES.items():
            with self.subTest(palette=name):
                for field, value in theme.palette_colours(p).items():
                    self.assertRegex(value, hex_colour, field)
                c = theme.contrast
                self.assertGreaterEqual(c(p.text, p.bg), 7)
                self.assertGreaterEqual(c(p.text, p.surface), 7)
                self.assertGreaterEqual(c(p.text_muted, p.bg), 4.5)
                self.assertGreaterEqual(c(p.text_muted, p.surface), 4.5)
                self.assertGreaterEqual(c(p.on_accent, p.accent), 4.5)
                self.assertGreaterEqual(c(p.accent_text, p.bg), 4.5)
                self.assertGreaterEqual(c(p.accent_text, p.accent_subtle), 4.5)
                for kind in theme.KINDS:
                    fg, bg, _ = theme.kind_colours(p, kind)
                    self.assertGreaterEqual(c(fg, bg), 4.5, kind)
                    self.assertGreaterEqual(c(p.text, bg), 7, kind)
                for status in (p.warning, p.danger):
                    self.assertGreaterEqual(c(status, p.bg), 4.5)
                # Disabled text must look disabled, yet stay visible.
                self.assertLess(c(p.text_disabled, p.bg), 4.5)
                self.assertGreater(c(p.text_disabled, p.bg), 1.8)
                self.assertLess(c(p.text_disabled, p.bg), c(p.text_muted, p.bg))
        self.assertLess(theme._luminance(theme.DARK.bg), theme._luminance(theme.LIGHT.bg))

    def test_status_panels_share_a_surface_and_focus_is_visible(self):
        for p in theme.PALETTES.values():
            for kind in theme.KINDS:
                self.assertEqual(theme.kind_colours(p, kind)[1:], (p.raised, p.border))
            # The signal colour is a fill (progress, camera visits); its text form is the warning colour.
            self.assertGreaterEqual(theme.contrast(p.signal, p.bg), 3)
            self.assertGreaterEqual(theme.contrast(p.warning, p.raised), 4.5)
            self.assertGreaterEqual(theme.contrast(p.text_muted, p.raised), 4.5)
            for surface in (p.bg, p.surface, p.accent_subtle):
                self.assertGreaterEqual(theme.contrast(p.focus, surface), 3)
            self.assertNotEqual(p.warning, p.danger)

    def test_theme_module_does_not_import_tk(self):
        tree = ast.parse((ROOT / "tools" / "gui" / "theme.py").read_text())
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported |= {a.name.split(".")[0] for a in node.names}
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module.split(".")[0])
        self.assertNotIn("tkinter", imported)


class AppearanceTests(unittest.TestCase):
    @staticmethod
    def runner(stdout="", exc=None):
        def run(*_args, **_kwargs):
            if exc:
                raise exc
            return subprocess.CompletedProcess([], 0, stdout, "")
        return run

    def test_environment_override(self):
        for value in ("dark", "light", " Dark "):
            self.assertEqual(theme.detect_appearance("darwin", environ={theme.APPEARANCE_ENV: value},
                                                     run=self.runner(exc=AssertionError("not called"))),
                             value.strip().lower())

    def test_macos_reads_apple_interface_style(self):
        self.assertEqual(theme.detect_appearance("darwin", environ={}, run=self.runner("Dark\n")), "dark")
        # In light mode the key does not exist: empty output and a non-zero exit.
        self.assertEqual(theme.detect_appearance("darwin", environ={}, run=self.runner("")), "light")
        self.assertEqual(theme.detect_appearance("darwin", environ={}, run=self.runner(exc=OSError("no defaults"))),
                         "light")
        self.assertEqual(theme.detect_appearance(
            "darwin", environ={}, run=self.runner(exc=subprocess.TimeoutExpired("defaults", 2))), "light")

    def test_linux_reads_gtk_theme_or_gsettings(self):
        self.assertEqual(theme.detect_appearance("linux", environ={"GTK_THEME": "Adwaita:dark"},
                                                 run=self.runner(exc=AssertionError("not called"))), "dark")
        self.assertEqual(theme.detect_appearance("linux", environ={}, run=self.runner("'prefer-dark'\n")), "dark")
        self.assertEqual(theme.detect_appearance("linux", environ={}, run=self.runner("'default'\n")), "light")
        self.assertEqual(theme.detect_appearance("linux", environ={}, run=self.runner(exc=FileNotFoundError())),
                         "light")

    @unittest.skipIf(sys.platform.startswith("win"), "winreg exists on Windows")
    def test_windows_without_registry_falls_back_to_light(self):
        self.assertEqual(theme.detect_appearance("win32", environ={}), "light")


class VisibleWindowTests(unittest.TestCase):
    """Each native window gets a fresh process and a single Tk interpreter, like the desktop app."""

    def run_scenarios(self, *names):
        script = Path(__file__).with_name("gui_window_scenarios.py")
        with tempfile.TemporaryDirectory() as directory:
            for name in names:
                # Inherit stdout/stderr so native faults, subtest tracebacks and partial timeout output reach CI.
                result = subprocess.run([sys.executable, "-u", "-X", "faulthandler", str(script), name, directory],
                                        timeout=60)
                if result.returncode == 77:
                    self.skipTest("Tk is not available here (no tkinter or no display)")
                self.assertEqual(result.returncode, 0, f"GUI scenario {name} exited with {result.returncode}")

    def test_language_switch_preserves_the_current_session_and_reopens_in_the_saved_language(self):
        self.run_scenarios("switch_language", "reopen_session")

    def test_compact_navigation_and_translated_controls_fit_after_resizing(self):
        self.run_scenarios("compact_navigation")

    def test_content_and_controls_reflow_in_both_directions(self):
        self.run_scenarios("resize_content")


class WindowSmokeTests(WindowFixture):
    def visible_step(self, app):
        return [step for step, (frame, _check, _canvas) in app.panels.items() if frame.winfo_manager()]

    def test_every_step_builds_in_light_and_dark(self):
        for appearance in ("light", "dark"):
            with self.subTest(appearance=appearance):
                if appearance == "dark":
                    self._destroy()
                    self.root = make_root()
                app = self.build(appearance)
                self.assertEqual(app.theme.appearance, appearance)
                self.assertEqual(self.root.cget("background"), theme.PALETTES[appearance].bg)
                self.assertTrue(app.theme.families["ui"] and app.theme.families["mono"])
                sizes = {k: abs(int(f.actual("size"))) for k, f in app.theme.fonts.items()}
                self.assertGreater(sizes["heading"], sizes["body"])
                self.assertEqual({k for k in app.panels if ":" not in k}, {s.id for s in self.wizard_mod.STEPS})
                for step in self.wizard_mod.STEPS:
                    app.wizard.saved.current = step.id
                    app.refresh()
                    self.root.update_idletasks()
                    self.assertEqual(self.visible_step(app), [step.id])
                    packed = [s for s, row in app.side_rows.items() if row["parts"][0].winfo_manager()]
                    self.assertEqual(packed, app.wizard.path())
                app._open_utility("screenshots")  # the Tools section's utility, outside the steps
                self.root.update_idletasks()
                self.assertEqual(self.visible_step(app), [])
                self.assertTrue(app.utilities["screenshots"][0].winfo_manager())

    def test_gating_and_controls_are_unchanged(self):
        app = self.build("light")
        w = self.wizard_mod
        self.assertEqual(app.wizard.current, w.CAMERA)
        self.assertTrue(app.next_button.instate(["disabled"]))
        self.assertTrue(app.back_button.instate(["disabled"]))
        app._sidebar_clicked(w.BUILD)  # blocked: the sidebar does not jump there
        self.assertEqual(app.wizard.current, w.CAMERA)
        app.wizard.set_camera_confirmed(True)
        app.refresh()
        self.assertFalse(app.next_button.instate(["disabled"]))
        app._next()
        self.assertEqual(app.wizard.current, w.ROM)
        self.assertEqual(self.visible_step(app), [w.ROM])
        self.assertEqual(app._side_focus(w.ROM, 1), "break")
        self.assertTrue(app.bootdisk_box.instate(["disabled"]))   # needs the acknowledgement first
        app.bootdisk_ack.set(True)
        app.refresh()
        self.assertFalse(app.bootdisk_box.instate(["disabled"]))
        self.assertTrue(app.build_button.instate(["disabled"]))
        self.assertTrue(app.copy_button.instate(["disabled"]))
        self.assertTrue(app.card_confirm_box.instate(["disabled"]))
        for button in (app.prep_button, app.prep_undo, app.prep_restore):
            self.assertTrue(button.instate(["disabled"]))
        self.assertEqual(app.blockers.headline.cget("text"), "Before you can build:")
        self.assertTrue(app.prep_area.winfo_manager(), "the card is not ready yet")
        self.assertFalse(app.prep_done.winfo_manager())
        app.wizard.set_card_prepared("elsewhere")
        app.refresh()
        self.assertFalse(app.prep_area.winfo_manager())
        self.assertTrue(app.prep_done.winfo_manager())

    def test_flow_guidance(self):
        app = self.build("light")
        w = self.wizard_mod
        # A locked step says why in the footer instead of doing nothing.
        app._sidebar_clicked(w.BUILD)
        self.assertEqual(app.wizard.current, w.CAMERA)
        self.assertIn("Step 5 is locked", app.nav_note.cget("text"))
        self.assertEqual(str(app.nav_note.cget("style")), "Hint.Caption.TLabel")
        self.assertEqual(app.toolbar_title.cget("text"), "Get started")
        self.assertEqual(app.progress_label.cget("text"), "Step 1 of 8")
        app.wizard.set_camera_confirmed(True)
        app._next()
        self.assertNotIn("locked", app.nav_note.cget("text"))
        # The short path is offered from the sidebar once steps 1 to 3 are done, and can be left again.
        self.assertFalse(app.mode_link.winfo_manager())
        app.wizard.set_bootdisk("confirmed")
        app.state.set_rom(self.work_dir / "gang100.bin")
        app.state.finish("rom", app.state.rom_key(), True, "ROM accepted")
        app.refresh()
        self.assertTrue(app.mode_link.winfo_manager())
        app.mode_link.invoke()
        self.assertEqual(app.wizard.saved.mode, "update")
        self.assertEqual(app.wizard.current, w.FEATURES)
        self.assertEqual(app.mode_link.cget("text"), "Show all steps")
        self.assertEqual([g for g, label in app.group_labels.items() if label.winfo_manager()], ["make", "put-on"])
        app.mode_link.invoke()
        self.assertEqual(app.wizard.saved.mode, "full")
        self.assertEqual(len([r for r in app.side_rows.values() if r["parts"][0].winfo_manager()]), 8)
        self.assertEqual(sum(1 for label in app.group_labels.values() if label.winfo_manager()), 5)
        # Features: one flat tick-list. Each mod is independent; custom sounds is a separate build.
        profile = lambda pid: app.profile_rows[pid][0]
        option = lambda oid: app.option_widgets[oid][1]
        tick = lambda var, on, handler, key: (var.set(on), handler(key))
        app.state.set_profile("shutter-feedback")
        app.refresh()
        self.root.update_idletasks()
        self.assertTrue(all(row.winfo_manager() for *_x, row in app.input_widgets.values()))
        tick(option("record_indicator"), True, app._tick_option, "record_indicator")
        self.assertEqual(app.state.profile, "extras", "a sound on its own builds without XPan")
        self.assertEqual(app.state.options["record_indicator"], "ding", "the tested cue comes first")
        self.assertFalse(profile("xpan-crop").get())
        self.assertFalse(profile("shutter-feedback").get())
        self.assertFalse(any(row.winfo_manager() for *_x, row in app.input_widgets.values()))
        self.assertEqual(app.option_widgets["record_indicator"][3].cget("text"), "Tested")
        tick(profile("xpan-crop"), True, app._tick_profile, "xpan-crop")
        self.assertEqual(app.state.profile, "xpan-crop")
        self.assertEqual(app.state.options["record_indicator"], "ding", "XPan keeps the ticked extras")
        self.assertEqual(app.option_widgets["record_indicator"][3].cget("text"), "Tested")
        tick(option("screenshot"), True, app._tick_option, "screenshot")
        tick(profile("xpan-crop"), False, app._tick_profile, "xpan-crop")
        self.assertEqual(app.state.profile, "extras")
        self.assertEqual(app.state.options["screenshot"], "rate")
        combo = app.option_widgets["record_indicator"][2]
        combo.current(1)
        app._choose_option("record_indicator")
        self.assertEqual(app.state.options["record_indicator"], "chirp2")
        self.assertEqual(app.state.profile, "extras")
        self.assertEqual(app.option_widgets["record_indicator"][3].cget("text"), "Not tested yet",
                         "a tested build does not make an untested sound tested")
        tick(option("record_indicator"), False, app._tick_option, "record_indicator")
        self.assertEqual(app.state.options["record_indicator"], "off")
        tick(option("record_indicator"), True, app._tick_option, "record_indicator")
        self.assertEqual(app.state.options["record_indicator"], "chirp2", "ticking again keeps the last choice")
        # Custom sounds unticks every other mod, and the other way round.
        tick(profile("shutter-feedback"), True, app._tick_profile, "shutter-feedback")
        self.assertEqual(app.state.profile, "shutter-feedback")
        self.assertFalse(any(option(o).get() for o in app.option_widgets))
        # Unticking every mod blocks Continue until one is ticked again.
        tick(profile("shutter-feedback"), False, app._tick_profile, "shutter-feedback")
        self.assertTrue(app.next_button.instate(["disabled"]))
        self.assertEqual(app.nav_note.cget("text"), "Tick at least one mod.")
        tick(profile("xpan-crop"), True, app._tick_profile, "xpan-crop")
        self.assertEqual(app.state.profile, "xpan-crop")
        self.assertFalse(app.next_button.instate(["disabled"]))
        app._next()
        self.assertTrue(app.wizard.saved.features_confirmed)
        self.assertIn("XPan panorama", [w.cget("text") for w in self._descendants(app.mod_list)
                                        if w.winfo_class() == "TLabel"])
        # The build log is folded away until asked for.
        self.assertFalse(app.log_box.winfo_manager())
        app.log_toggle.invoke()
        self.assertTrue(app.log_box.winfo_manager())
        # The copy step's warning checkbox appears only with warnings.
        self.assertFalse(app.card_confirm_box.winfo_manager())

    def test_bootdisk_camera_handoff_survives_reopening(self):
        app = self.build("light")
        w = self.wizard_mod
        app.wizard.goto(w.BOOTDISK)
        app._bootdisk_page("camera_disable")
        self._destroy()
        self.root = make_root()
        reopened = self.build("dark")
        self.assertTrue(reopened.bd_pages["camera"].winfo_manager())
        self.assertIn("disable", reopened.bd_camera_title.cget("text"))
        self.assertFalse(reopened.bd_pages["verify"].winfo_manager())
        self.assertTrue(reopened.next_button.instate(["disabled"]))
        reopened._bootdisk_page("verify")
        self.assertTrue(reopened.bd_pages["verify"].winfo_manager())
        self.assertFalse(reopened.bd_pages["setup"].winfo_manager())

    def test_returned_card_shortcut_and_resume(self):
        app = self.build("light")
        app.wizard.goto(self.wizard_mod.ROM)
        app.refresh()
        start = app.rom_pages["prepare"]
        self.assertTrue(start.winfo_manager())
        self.assertFalse(app.rom_pages["return"].winfo_manager())
        shortcut = next(button for button in self._descendants(start)
                        if button.winfo_class() == "TButton" and "returning" in button.cget("text"))
        shortcut.invoke()
        self.assertFalse(start.winfo_manager())
        self.assertTrue(app.rom_pages["return"].winfo_manager())
        self.assertTrue(app.next_button.instate(["disabled"]))
        self._destroy()
        self.root = make_root()
        reopened = self.build("light")
        self.assertTrue(reopened.rom_pages["return"].winfo_manager())
        self.assertTrue(reopened.next_button.instate(["disabled"]))

    def test_camera_visits_and_card_size_are_named(self):
        app = self.build("light")
        w = self.wizard_mod
        visits = [step for step, row in app.side_rows.items() if row["parts"][4].winfo_children()]
        self.assertEqual(visits, [w.ROM, w.BOOTDISK, w.TEST])
        self.assertEqual(app.side_rows[w.ROM]["parts"][4].label.cget("text"), "Camera visit")
        badges = {str(widget.cget("text")) for widget in self._descendants(app.panels[w.ROM][0])
                  if widget.winfo_class() == "TLabel" and "CardBadge" in str(widget.cget("style"))}
        self.assertEqual(badges, {"SD card ≤ 32 GB"})

    def test_an_untested_camera_can_test_after_agreeing(self):
        app = self.build("light")
        w = self.wizard_mod
        self.assertFalse(app.consent_box.winfo_manager())
        app.camera_model.current(w.CAMERA_MODELS.index("EOS R6 Mark II"))
        app._camera_changed()
        app.camera_fw_var.set("1.5.0")
        self.root.update_idletasks()
        self.assertTrue(app.wizard.test_mode)
        self.assertTrue(app.consent_box.winfo_manager())
        self.assertEqual(str(app.camera_fit.cget("style")), "Row.Warning.Caption.TLabel")
        self.assertTrue(app.next_button.instate(["disabled"]), "testing needs the person's agreement")
        self.assertEqual(app.progress_label.cget("text"), "Step 1 of 5")
        app.consent_var.set(True)
        app.wizard.set_consent(True)
        app.refresh()
        self.assertFalse(app.next_button.instate(["disabled"]))
        app._next()
        self.assertEqual(self.visible_step(app), [w.ROM], "ROM step is open in test mode")
        self.assertTrue(app.skip_button.winfo_manager())
        self.assertIn("not checked", app.rom_import_button.cget("text"))
        app._skip()
        self.assertEqual(self.visible_step(app), [w.BOOTDISK], "BootDisk step is open in test mode")
        self.assertTrue(app.skip_button.winfo_manager())
        self.assertIn("not verified", app.bd_verify_card_button.cget("text"))
        app._skip()
        self.assertEqual(self.visible_step(app), [w.FEATURES])
        self.assertTrue(app.option_widgets["screenshot"][0].instate(["disabled"]))
        self.assertEqual(app.option_widgets["screenshot"][3].cget("text"), "Not built for your camera yet")
        app._next()
        self.assertEqual(self.visible_step(app), [w.REPORT])
        self.assertEqual(app.next_button.cget("text"), "Finish")
        preview = app.report_preview.get("1.0", "end")
        self.assertIn("EOS R6 Mark II, firmware 1.5.0", preview)
        self.assertNotIn("fingerprint", preview)
        with mock.patch.object(app, "_background", lambda work, done: done("RM-ABCDEFGH")):
            app._send_report()
        self.assertEqual(app.wizard.saved.report_id, "RM-ABCDEFGH")
        self.assertIn("RM-ABCDEFGH", app.report_status.headline.cget("text"))
        packed = [s for s, row in app.side_rows.items() if row["parts"][0].winfo_manager()]
        self.assertEqual(packed, list(w.TEST_PATH))

    def test_an_open_camera_step_shows_a_skip_button_on_another_camera(self):
        w = self.wizard_mod
        with mock.patch.dict(w.OTHER_CAMERA_READY, {w.ROM: True, w.BOOTDISK: False}):
            app = self.build("light")
            self.assertFalse(app.skip_button.winfo_manager())
            app.wizard.set_camera("EOS R6 Mark II", "1.5.0")
            app.wizard.set_consent(True)
            app.refresh()
            app._next()
            self.assertEqual(self.visible_step(app), [w.ROM], "the real step, not the stand-in page")
            self.assertTrue(app.skip_button.winfo_manager())
            self.assertTrue(app.next_button.instate(["disabled"]))
            app._skip()
            self.assertEqual(self.visible_step(app), ["bootdisk:pending"])
            self.assertFalse(app.skip_button.winfo_manager())

    def test_finish_on_the_last_step(self):
        app = self.build("light")
        w = self.wizard_mod
        app.messagebox = mock.Mock()
        app.wizard.saved.current = w.TEST
        app.refresh()
        self.assertEqual(app.next_button.cget("text"), "Continue")
        self.assertTrue(app.next_button.instate(["disabled"]), "the test step is locked until a copy")
        # The report is the last step, and optional: Finish works without sending it.
        app.wizard.saved.current = w.REPORT
        app.refresh()
        self.assertEqual(app.next_button.cget("text"), "Finish")
        self.assertFalse(app.next_button.instate(["disabled"]))
        app._next()
        app.messagebox.showinfo.assert_called_once()
        self.assertEqual(app.wizard.current, w.REPORT)

    def test_results_busy_states_and_details_render(self):
        from cardprep import workflow
        app = self.build("light")
        self.assertFalse(app.prep_title.frame.winfo_manager())  # no result yet
        app.prep.finished(workflow.Report(True, "Done and verified.", ["Backup: /tmp/backup", "Sectors 12, 23, 0, 11."]))
        app.refresh()
        self.assertEqual(app.prep_title.kind, theme.SUCCESS)
        self.assertIn("Backup: /tmp/backup", app.prep_log.get("1.0", "end"))
        self.assertTrue(app.prep_log_box.winfo_manager())
        app.prep.failed("Not prepared: the card was removed.")
        app.refresh()
        self.assertEqual(app.prep_title.headline.cget("text"), "Not prepared: the card was removed.")
        self.assertEqual(app.prep_title.kind, theme.DANGER)
        self.assertFalse(app.prep_log_box.winfo_manager())
        app.prep.busy = "Looking for SD cards..."
        app.refresh()
        self.assertTrue(app.prep_busy.running)
        self.assertIn("Wait: Looking for SD cards...", app.prep_blockers.cget("text"))
        app.prep.busy = None
        app.refresh()
        self.assertFalse(app.prep_busy.running)
        app.state.building = True
        app.refresh()
        self.assertTrue(app.build_busy.running)
        app.state.building = False
        app.refresh()
        self.assertFalse(app.build_busy.running)
        app.result.set(theme.DANGER, "Build refused or failed", "firmware signature mismatch")
        app.copy_result.set(theme.SUCCESS, "Done", "Copied and verified AUTOEXEC.BIN.")
        app.card_report.set(theme.WARNING, "Check the warnings before you copy", "Warning: no DCIM folder.")
        app.copy_result.clear()
        self.assertFalse(app.copy_result.frame.winfo_manager())
        frame = app.panels[self.wizard_mod.CAMERA][0]
        toggles = [w for w in self._descendants(frame) if w.winfo_class() == "TButton"
                   and "details" in str(w.cget("text"))]
        self.assertEqual(len(toggles), 1)
        toggles[0].invoke()
        self.assertIn("▾", toggles[0].cget("text"))
        toggles[0].invoke()
        self.assertIn("▸", toggles[0].cget("text"))
        app._set_column(500)  # a narrow window re-wraps the text and puts the side notes under the step
        self.assertTrue(all(int(str(label.cget("wraplength"))) <= 500 for label, _i, _f in app._wrapped))
        self.assertFalse(app._wide)
        app._set_column(1000)
        self.assertTrue(app._wide)
        self.assertTrue(all(int(str(label.cget("wraplength"))) <= theme.ASIDE_WIDTH for label in app._aside_wrapped))

    def test_welcome_screen_starts_or_continues_the_setup(self):
        app = self.app_mod.App(*self.modules, root=self.root, appearance="light", welcome=True)
        self.root.update_idletasks()
        self.assertTrue(app.welcome.winfo_manager())
        self.assertFalse(app.shell.winfo_manager())
        heading, _note, start = app.welcome_rows["setup"]
        self.assertEqual(heading.cget("text"), "Set up for the first time")
        self.assertTrue(app.welcome_rows["update"][2].instate(["disabled"]), "the one-time steps are not done")
        start.invoke()
        self.assertFalse(app.welcome.winfo_manager())
        self.assertTrue(app.shell.winfo_manager())
        app.wizard.set_camera_confirmed(True)
        app.refresh()
        self.assertEqual(heading.cget("text"), "Continue setup")



class SelfTestModeTests(unittest.TestCase):
    """The packaged app's --self-test (gui.app.self_test), run here from the checkout."""

    def test_self_test_passes_and_leaves_saved_progress_alone(self):
        root = make_root()
        if root is None:
            self.skipTest("Tk is not available here (no tkinter or no display)")
        root.destroy()
        from gui import app as app_mod, checks, wizard
        before = (wizard.DEFAULT_STATE_FILE, checks.detect_toolchain)
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(wizard, "DEFAULT_STATE_FILE", Path(tmp) / "own" / "wizard.json"), \
                mock.patch("sys.stdout") as out:
            self.assertEqual(app_mod.self_test(), 0)
            self.assertFalse((Path(tmp) / "own").exists())
            self.assertEqual(wizard.DEFAULT_STATE_FILE, Path(tmp) / "own" / "wizard.json")
        self.assertEqual((wizard.DEFAULT_STATE_FILE, checks.detect_toolchain), before)
        printed = "".join(call.args[0] for call in out.write.call_args_list)
        self.assertIn("self-test passed", printed)
        self.assertNotIn("FAIL", printed)


if __name__ == "__main__":
    unittest.main()
