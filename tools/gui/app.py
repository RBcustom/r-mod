"""R Mod Assistant (prototype, issue #16 Phase 1).

Run:  python3 tools/gui/app.py

Standard-library Python 3.11+ with Tkinter only. This window is a thin view: the
decisions live in state.py, prep_state.py, checks.py, runner.py, card.py and
tools/cardprep, and the build itself is tools/build.py with all of its checks. It
never downloads anything, never formats or partitions a card and never contacts a
camera. Boot sectors are written only by the "Prepare card" tab (issue #16 Phase 2),
after the person confirms the card, through the operating system's password prompt.
The Screenshots utility (shots.py, outside the setup steps) only reads the card.
Its look (fonts, colours, spacing and ttk styles) comes from theme.py.
"""
from __future__ import annotations

from datetime import datetime
import hashlib
import os
from pathlib import Path
import json
import queue
import subprocess
import sys
import threading
import traceback
import webbrowser

if sys.version_info < (3, 11):
    sys.exit("R Mod Assistant needs Python 3.11 or newer (https://www.python.org/downloads/).")

TOOLS_DIR = Path(__file__).resolve().parents[1]
ROOT = TOOLS_DIR.parent
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

from gui.i18n import LANGUAGES, Translator, lines_of
from messages import error_text, joined, message, phrase

from cardprep import cbasic, devices as card_devices, layout, workflow as card_flow
from gui import bundle, card, checks, report as report_mod, runner, shots, theme
import gui.wizard as wizard_mod
import screenshots as screenshots_mod
from gui.prep_state import EXPLAIN, PrepState
from gui.state import CHECKING, FAILED, OK, AssistantState, default_output_dir
from gui.theme import BUSY, DANGER, INFO, NEUTRAL, SPACE, SUCCESS, WARNING
from gui.wizard import (BLOCKED, BOOTDISK, BUILD, CAMERA, CAMERA_MODELS, CARD, CARD_BADGES, DONE,
                        FEATURES, FIRMWARE_MAX, GROUPS, GUIDE, CAMERA_CARD_CHECKLIST, NEEDS_ACTION, OTHER_MODEL,
                        REPORT, ROM, SKIPPED, STEP_BY_ID, STEPS, TEST, TEST_CHECKLIST, Guide, Wizard)


def verify_build(out: Path):
    """On resume: the last build counts only if autoexec.bin still matches its build.json."""
    try:
        summary = runner.summarize(out)
    except (OSError, ValueError, KeyError):
        return None, message("The previous build in {out} can't be read any more; build again.", out=out)
    if not summary.sha256_matches_build_json:
        return None, message('The previous build in {out} no longer matches its build.json; build again.', out=out)
    return summary, None


def verify_bootdisk(rom_path: Path, expected_sha256: str) -> bool:
    """On resume: verified BootDisk counts only if the readback ROM dump still matches and shows enabled."""
    try:
        data = card._read_file(Path(rom_path), cbasic.ROM_BYTES)
    except (card.CardError, OSError):
        return False
    if hashlib.sha256(data).hexdigest() != expected_sha256:
        return False
    try:
        return cbasic.inspect_bootinfo(data).state == "enabled"
    except (cbasic.CBasicError, ValueError):
        return False


def verify_bootdisk_untested(rom_path: Path, expected_sha256: str) -> bool:
    """On resume in test mode: unverified BootDisk counts only if the saved dump still exists and matches."""
    try:
        cbasic._stat_regular_rom(Path(rom_path), min_bytes=cbasic.MIN_UNTESTED_ROM_BYTES, max_bytes=cbasic.MAX_UNTESTED_ROM_BYTES)
        digest, _size = cbasic._stream_sha256(Path(rom_path), limit=cbasic.MAX_UNTESTED_ROM_BYTES)
    except (cbasic.CBasicError, OSError):
        return False
    return digest == expected_sha256


DOCS = {
    "Command-line getting started guide": ROOT / "docs" / "getting-started.md",
    "Prerequisites": ROOT / "docs" / "usage.md",
    "About this assistant": ROOT / "docs" / "gui.md",
}
CANNOT_DO = """The assistant builds the mod on your computer. You choose the card to prepare and confirm before the assistant writes startup markers. You run the camera setup steps yourself. If the camera freezes during testing, remove the battery, then the card. See the Getting started guide for recovery."""
CHECK_KINDS = {OK: SUCCESS, FAILED: DANGER, CHECKING: BUSY}
# A step's own result line appears once it is done; the bottom bar says what is still needed.
STEP_HEADLINES = {DONE: "Done", SKIPPED: "Skipped"}
# Shown instead of the ROM-copy and BootDisk steps for an untested camera until they are reviewed for it.
PENDING_GUIDE = Guide(
    "This step was written for the EOS R5 and hasn’t been checked for other cameras yet, so the app doesn’t "
    "run it on your camera.",
    (),
    "The maintainer is reviewing the ROM-copy and BootDisk steps for other cameras. Until then, test mode "
    "skips them. Your report at the end still tells us your camera is waiting for them.")
XS, S, M, L, XL = (SPACE[k] for k in ("xs", "s", "m", "l", "xl"))
CARD_INSET = 2 * M + 2  # a card's padding and border, for the width of the text inside it
ASIDE_GAP = 48           # between the step's column and its side notes

# The builds the mod picker chooses between: XPan (with or without extras), the extras on their own,
# and custom sounds (a separate build).
XPAN, EXTRAS, CUSTOM_SOUNDS = "xpan-crop", "extras", "shutter-feedback"
# The mod picker's own words. features.json keeps the builder's technical labels for the command line.
PROFILE_TEXT = {
    "xpan-crop": ("XPan panorama", "Wide 2.71:1 photos, framed live on the screen and in the viewfinder."),
    "shutter-feedback": ("Custom startup and shutter sounds",
                         "Your own sounds when the camera starts and when you take a photo."),
}
OPTION_TEXT = {
    "screenshot": ("Screenshot button", "Press RATE to save a picture of the camera’s screen."),
    "record_indicator": ("Sound when recording starts", "A short sound when you press the movie button."),
    "record_stop_indicator": ("Sound when recording stops", "A short sound when a video ends."),
    "shutter_count": ("Shutter count in the menu", "See how many photos your camera has taken, in the Setup menu. "
                      "Works when the camera’s menus are in English."),
    "crop_ratio": ("Change the ratio in the camera", "Five crop shapes with your own names. Press INFO at XPan to "
                   "switch, or the trash button in the menu to change one. Needs XPan."),
    "focus_bracket": ("Focus bracketing with flash", "Focus bracketing with the mechanical shutter or 1st curtain, so a flash can fire, and more. "
                      "Not with XPan."),
}
OPTION_ORDER = ("crop_ratio", "screenshot", "record_indicator", "record_stop_indicator", "shutter_count",
                "focus_bracket")
CHOICE_TEXT = {"ding": "Ding", "chirp2": "Chirp", "2k150loud": "Beep", "dong": "Dong", "rate": "On",
               "total": "Total", "both": "Total + mechanical", "mechanical": "On"}
STATUS_SHORT = {"private-lab-verified": "Tested", "hardware-untested": "Not tested yet",
                "experimental": "Not tested yet"}


def open_path(path: Path) -> None:
    if sys.platform == "darwin":
        subprocess.run(["open", str(path)], check=False)
    elif sys.platform.startswith("win"):
        os.startfile(str(path))  # noqa: S606 - opening a local folder/file the user selected
    else:
        subprocess.run(["xdg-open", str(path)], check=False)


def open_document(path: Path, *, platform: str | None = None, startfile=None, popen=subprocess.Popen,
                  browser=webbrowser.open) -> None:
    """Open one of the guides (a Markdown file in docs/).

    Windows has no app for .md files by default, so if it can't open one, Notepad shows it."""
    platform = sys.platform if platform is None else platform
    if platform.startswith("win"):
        try:
            (os.startfile if startfile is None else startfile)(str(path))  # noqa: S606 - a bundled guide
        except OSError:
            popen(["notepad.exe", str(path)])
    else:
        browser(Path(path).as_uri())


def bullets(lines) -> str:
    return joined("\n", (message('•  {line}', line=phrase(line)) for line in lines))


class Slot:
    """A place in a layout whose content can be shown or hidden without losing its position."""

    def __init__(self, ttk, parent, fill="x", **pack):
        self.frame = ttk.Frame(parent)
        self.frame.pack(fill=fill, anchor="w")
        self.pack = pack

    def show(self, widget):
        if not widget.winfo_manager():
            widget.pack(in_=self.frame, fill="x", **self.pack)

    def hide(self, widget):
        if widget.winfo_manager():
            widget.pack_forget()
            self.frame.configure(height=1)  # Tk keeps an emptied frame's old size otherwise


class Callout:
    """A neutral panel with a status icon, a short headline and optional details."""

    def __init__(self, app, parent, *, pady=(M, 0), fill="x"):
        tk, ttk = app.tk, app.ttk
        self.app, self.kind = app, NEUTRAL
        self.slot = Slot(ttk, parent, fill=fill, pady=pady)
        self.frame = ttk.Frame(self.slot.frame, padding=(M, 12), style=f"Callout.{NEUTRAL}.TFrame")
        self.icon = tk.Canvas(self.frame, width=20, height=20, highlightthickness=0, borderwidth=0)
        self.icon.grid(row=0, column=0, sticky="nw", padx=(0, 12), pady=(1, 0))
        self.headline = ttk.Label(self.frame, justify="left")
        self.headline.grid(row=0, column=1, sticky="w")
        self.body = ttk.Label(self.frame, justify="left")
        self.frame.columnconfigure(1, weight=1)
        app.wrap(self.headline, CARD_INSET + 32, full=True)
        app.wrap(self.body, CARD_INSET + 32, full=True)

    def set(self, kind, headline, body="", mono=False):
        self.kind = kind
        self.frame.configure(style=f"Callout.{kind}.TFrame")
        self.app.words.configure(self.headline, text=headline, style=f"Callout.{kind}.Headline.TLabel")
        self.app.words.configure(self.body, text=body, style=f"Callout.{kind}.Mono.TLabel" if mono else f"Callout.{kind}.TLabel")
        if body:
            self.body.grid(row=1, column=1, sticky="w", pady=(XS, 0))
        else:
            self.body.grid_remove()
        if not headline:  # body-only callouts put the text level with the icon
            self.headline.grid_remove()
            self.body.grid(row=0, column=1, sticky="w", pady=0)
        else:
            self.headline.grid()
        self.app.draw_mark(self.icon, kind, self.app.theme.colours(kind)[1])
        self.slot.show(self.frame)

    def clear(self):
        self.slot.hide(self.frame)


class StatusLine:
    """One status: an icon in the status colour and the message beside it."""

    def __init__(self, app, parent, pady=(S, 0), *, row=False, inset=0):
        ttk = app.ttk
        self.app = app
        self.prefix = "Row." if row else ""
        self.frame = ttk.Frame(parent, style="Row.TFrame" if row else "TFrame")
        self.frame.pack(fill="x", pady=pady)
        self.icon = ttk.Label(self.frame, width=2, style=f"{self.prefix}Status.{NEUTRAL}.Icon.TLabel")
        self.icon.pack(side="left", anchor="n")
        self.text = ttk.Label(self.frame, justify="left", style=f"{self.prefix}Status.{NEUTRAL}.TLabel")
        self.text.pack(side="left", anchor="n", fill="x")
        app.wrap(self.text, 24 + inset, full=True)

    def set(self, kind, text):
        self.app.words.configure(self.icon, text=theme.GLYPHS[kind], style=f"{self.prefix}Status.{kind}.Icon.TLabel")
        self.app.words.configure(self.text, text=text, style=f"{self.prefix}Status.{kind}.TLabel")

    def show_check(self, check):
        self.set(CHECK_KINDS.get(check.status, NEUTRAL), check.message or "Not checked yet.")


class Busy:
    """An indeterminate progress bar with a caption, shown only while something runs."""

    def __init__(self, app, parent, pady=(12, 0)):
        ttk = app.ttk
        self.app = app
        self.slot = Slot(ttk, parent, pady=pady)
        self.frame = ttk.Frame(self.slot.frame)
        self.bar = ttk.Progressbar(self.frame, mode="indeterminate", length=160,
                                   style="Accent.Horizontal.TProgressbar")
        self.bar.pack(side="left")
        self.label = ttk.Label(self.frame, style="Caption.TLabel", justify="left")
        self.label.pack(side="left", padx=(12, 0))
        app.wrap(self.label, 200, full=True)
        self.running = False

    def set(self, text):
        if text:
            self.app.words.configure(self.label, text=text)
            self.slot.show(self.frame)
            if not self.running:
                self.bar.start(12)
                self.running = True
        else:
            if self.running:
                self.bar.stop()
                self.running = False
            self.slot.hide(self.frame)


class App:
    def __init__(self, tk, ttk, filedialog, messagebox, tkfont, *, root=None, appearance=None, welcome=False):
        self.tk, self.ttk, self.filedialog, self.messagebox = tk, ttk, filedialog, messagebox
        self.state = AssistantState()
        self.events: queue.Queue = queue.Queue()
        self.summary: runner.BuildSummary | None = None
        self.card_info: card.CardInspection | None = None
        self.copying = False
        self.cbasic_busy: str | None = None
        self.cbasic_baselines: dict[str, tuple[Path, dict[str, str]]] = {}
        self.prep = PrepState()
        self.shots = shots.ShotsState()
        self.utility: str | None = None  # a utility shown instead of the current setup step
        self._hint: str | None = None  # why the step clicked in the sidebar is locked; cleared on the next move
        self.wizard = Wizard(self.state, prep_supported=card_devices.prepare_supported())
        self.state.set_output_dir(default_output_dir(self.state.profile, self.state.options, self.state.manifest))
        self.wizard.load(
            verify_build=verify_build,
            verify_bootdisk=verify_bootdisk,
            verify_bootdisk_untested=verify_bootdisk_untested,
        )
        self.summary = self.wizard.build_summary
        self.words = Translator(self.wizard.saved.language)
        self._wrapped: list = []
        self._need_rows = []
        self._inners = {}  # step -> the scrolled frame holding its content
        self._detecting = False  # the toolchain search is running
        self._column = theme.MAIN_COLUMN
        self._wide = True  # side notes beside the step's column (False: below it)
        self._layouts = []  # each step's (inner, column, aside box, rules, aside)
        self._aside_wrapped = []
        self._language_menus = []
        self.asides, self._aside_tech = {}, {}
        self._eyebrows = {}  # panel key -> (label, step id): "Step 2 of 5" follows the path
        self._why_labels = {}
        self._details_labels = {}
        self._syncing_camera = False

        self.root = tk.Tk() if root is None else root
        self.theme = theme.apply(self.root, ttk, tkfont, appearance=appearance)
        self.root.title(self.words.render("R Mod Assistant (prototype)"))
        self.root.minsize(*theme.MIN_WINDOW)
        width = max(theme.MIN_WINDOW[0], min(theme.DEFAULT_WINDOW[0], self.root.winfo_screenwidth() - 80))
        height = max(theme.MIN_WINDOW[1], min(theme.DEFAULT_WINDOW[1], self.root.winfo_screenheight() - 120))
        self.root.geometry(f"{width}x{height}")

        shell = self.shell = ttk.Frame(self.root)
        shell.pack(fill="both", expand=True)
        self.sidebar = self._sidebar(shell)
        self.sidebar_rule = self._hairline(shell, vertical=True)
        self.sidebar_rule.pack(side="left", fill="y")
        main = ttk.Frame(shell)
        main.pack(side="left", fill="both", expand=True)
        self._help_menu()
        self._toolbar(main)
        self._translate_menu()
        footer = self._footer(main)
        self.content = ttk.Frame(main)
        self.content.pack(fill="both", expand=True)
        footer.lift(self.content)  # Tab reaches the step's controls before Back and Next

        self.panels = {}
        self.utilities = {}  # utility id -> (frame, None, canvas), like panels but outside the setup steps
        self._camera_panel()
        self._rom_tab()
        self._bootdisk_panel()
        self._pending_panel(ROM)
        self._pending_panel(BOOTDISK)
        self._features_tab()
        self._build_tab()
        self._card_panel()
        self._test_panel()
        self._report_panel()
        self._screenshots_panel()
        # The first screen covers the window until the person starts; tests and --self-test skip it.
        self.welcome = self._welcome() if welcome else None
        if self.welcome is not None:
            shell.pack_forget()
            self.welcome.pack(fill="both", expand=True)
        self._bind_scrolling()
        self.content.bind("<Configure>", lambda event: self._set_column(event.width - self.scrollbar_width))
        self._compact = None
        shell.bind("<Configure>", lambda event: self._size_navigation(main, event.width, event.height))
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)

        self._poll_timer = self.root.after(100, self._poll)
        self.root.bind("<Destroy>", self._cancel_poll, add="+")
        self._detect_toolchain()
        self.refresh()

    # -- layout helpers ---------------------------------------------------------

    def wrap(self, label, inset=0, full=False):
        """Keep a label's wrap width in step with the column: body text at about 72 characters,
        ``full`` text (statuses, callouts, paths) at the column's width less ``inset``."""
        self._wrapped.append((label, inset, full))
        label.configure(wraplength=self._wrap_width(inset, full))
        return label

    def _wrap_width(self, inset, full):
        width = self._column - inset
        return max(160, width if full else min(self.theme.text_wrap, width))

    def _set_column(self, width):
        """Lay out the step for the content area's width: side notes beside the step's column when
        there is room, below it otherwise."""
        available = max(160, width - 2 * XL)
        wide = available >= theme.MAIN_COLUMN + ASIDE_GAP + theme.ASIDE_WIDTH
        column = available - ASIDE_GAP - theme.ASIDE_WIDTH if wide else available
        if (column, wide) == (self._column, self._wide):
            return
        self._column = column
        if wide != self._wide:
            self._wide = wide
            for layout in self._layouts:
                self._place_aside(layout, wide)
        for label in self._aside_wrapped:
            label.configure(wraplength=self._aside_wrap())
        for label, inset, full in self._wrapped:
            label.configure(wraplength=self._wrap_width(inset, full))
        self._wrap_needs()
        choice_wrap = self._wrap_width(28, False)
        for name in ("TCheckbutton", "TRadiobutton"):
            self.ttk.Style(self.root).configure(name, wraplength=choice_wrap)

    def _text(self, parent, text="", style="Body.TLabel", pady=(S, 0), inset=0, full=False):
        label = self.words.widget(self.ttk.Label, parent, text=text, style=style, justify="left")
        label.pack(anchor="w", fill="x", pady=pady)
        return self.wrap(label, inset, full)

    def _list(self, parent, lines, inset=0, numbered=False):
        """A bulleted or numbered list whose wrapped lines stay indented under their text."""
        grid = self.ttk.Frame(parent)
        grid.pack(fill="x", anchor="w")
        grid.columnconfigure(1, weight=1)
        for row, line in enumerate(lines):
            self.words.widget(self.ttk.Label, grid, text=f"{row + 1}." if numbered else "•",
                           style="Strong.TLabel" if numbered else "Body.TLabel").grid(
                row=row, column=0, sticky="nw", padx=(0, S), pady=(XS, 0))
            label = self.words.widget(self.ttk.Label, grid, text=line, style="Body.TLabel", justify="left")
            label.grid(row=row, column=1, sticky="w", pady=(XS, 0))
            self.wrap(label, inset + 3 * S)
        return grid

    def _badge(self, parent, card):
        """The card size a step needs, as a small highlighted label."""
        return self.words.widget(self.ttk.Label, parent, text=CARD_BADGES[card], style=f"CardBadge.{card}.TLabel")

    def _needs_box(self, parent, needs, title):
        """What a step needs (SD card, computer, camera...), with the card size highlighted."""
        box = self.ttk.Frame(parent, style="Needs.TFrame", padding=M)
        box.pack(fill="x", pady=(L, 0))
        self.wrap(self.words.widget(self.ttk.Label, box, text=title, style="Needs.Title.TLabel", justify="left"),
                  CARD_INSET, full=True).pack(anchor="w", fill="x")
        grid = self.ttk.Frame(box, style="Needs.Inner.TFrame")
        grid.pack(fill="x")
        grid.columnconfigure(1, weight=1)
        details = []
        titles = []
        for row, need in enumerate(needs):
            title_label = self.words.widget(self.ttk.Label, grid, text=need.what, style="Needs.Strong.TLabel")
            title_label.grid(row=row, column=0, sticky="nw", padx=(0, M), pady=(S, 0))
            titles.append(title_label)
            cell = self.ttk.Frame(grid, style="Needs.Inner.TFrame")
            cell.grid(row=row, column=1, sticky="we", pady=(S, 0))
            if need.card:
                self._badge(cell, need.card).pack(anchor="w", pady=(0, XS))
            detail = self.words.widget(self.ttk.Label, cell, text=need.detail, style="Needs.TLabel",
                                       justify="left", wraplength=self.theme.text_wrap)
            detail.pack(anchor="w", fill="x")
            details.append(detail)

        self._need_rows.append((titles, details))
        return box

    def _wrap_needs(self):
        for titles, details in self._need_rows:
            inset = CARD_INSET + M + max(title.winfo_reqwidth() for title in titles)
            for detail in details:
                detail.configure(wraplength=self._wrap_width(inset, False))

    def _card(self, parent, title=None, pady=(M, 0), style="Card.TFrame"):
        box = self.ttk.Frame(parent, style=style, padding=M)
        box.pack(fill="x", pady=pady)
        if title:
            self._text(box, title, "Subheading.TLabel", pady=(0, XS), inset=CARD_INSET)
        return box

    def _field(self, parent, label, variable, buttons, pady=(M, 0), inset=0):
        """A caption, a read-only path box (monospace) and its buttons."""
        if label:
            self._text(parent, label, "Caption.TLabel", pady=(pady[0], XS), inset=inset)
            pady = (0, pady[1])
        row = self.ttk.Frame(parent)
        row.pack(fill="x", pady=pady)
        self.ttk.Entry(row, textvariable=variable, state="readonly", style="Mono.TEntry", width=12,
                       font=self.theme.fonts["mono"]).pack(side="left", fill="x", expand=True)
        made = []
        for text, command in buttons:
            button = self.words.widget(self.ttk.Button, row, text=text, command=command)
            button.pack(side="left", padx=(S, 0))
            made.append(button)
        return made

    def _buttons(self, parent, pady=(M, 0)):
        row = self.ttk.Frame(parent)
        row.pack(fill="x", pady=pady)
        return row

    @staticmethod
    def _fit_button_row(row):
        buttons = row.pack_slaves()
        if len(buttons) < 2 or not row.winfo_ismapped():
            return
        stacked = sum(b.winfo_reqwidth() for b in buttons) + S * (len(buttons) - 1) > row.winfo_width()
        side = "top" if stacked else "left"
        for index, button in enumerate(buttons):
            if str(button.pack_info()["side"]) != side:
                gap = S if index else 0
                button.pack_configure(side=side, anchor="w", padx=(0 if stacked else gap, 0),
                                      pady=(gap if stacked else 0, 0))

    def _button(self, row, text, command=None, primary=False, **kw):
        """A button at the end of a row; primary for the step's main action."""
        first = not row.winfo_children()
        button = self.words.widget(self.ttk.Button, row, text=text, command=command, style="Primary.TButton" if primary else "TButton",
                                 **kw)
        button.pack(side="left", padx=(0 if first else S, 0))
        if not first:
            row.bind("<Configure>", lambda _e: self._fit_button_row(row))
            row.bind("<Map>", lambda _e: self._fit_button_row(row))
            for child in row.pack_slaves():
                child.bind("<Configure>", lambda _e, frame=row: self._fit_button_row(frame))
        return button

    def _textbox(self, parent, height, pady=(S, 0)):
        """A read-only, selectable monospace box for logs and reports."""
        tk, p = self.tk, self.theme.palette
        box = self.ttk.Frame(parent, style="Details.TFrame", padding=1)
        box.pack(fill="both", expand=True, pady=pady)
        text = tk.Text(box, height=height, wrap="word", state="disabled", takefocus=0, relief="flat", borderwidth=0,
                       highlightthickness=0, padx=12, pady=S, font=self.theme.fonts["mono"], background=p.surface,
                       foreground=p.text, insertbackground=p.text, selectbackground=p.selection,
                       selectforeground=p.text, inactiveselectbackground=p.selection)
        bar = self.ttk.Scrollbar(box, orient="vertical", command=text.yview, style="Thin.Vertical.TScrollbar")
        text.configure(yscrollcommand=bar.set)
        bar.pack(side="right", fill="y")
        text.pack(side="left", fill="both", expand=True)
        return text, box

    def _set_text(self, widget, text):
        widget.configure(state="normal")
        widget.delete("1.0", "end")
        widget.insert("end", self.words.render(text))
        widget.configure(state="disabled")

    def draw_mark(self, canvas, kind, background, text=None, ring=False, colour=None):
        """A round status mark: a filled circle with a glyph, or an outlined ring."""
        p = self.theme.palette
        fg = colour or (self.theme.colours(kind)[0] if kind not in (NEUTRAL, BUSY) else p.text_muted)
        size = int(canvas.cget("width"))
        canvas.configure(background=background)
        canvas.delete("all")
        if ring:
            canvas.create_oval(1, 1, size - 2, size - 2, outline=fg, width=1)
            glyph_colour = fg
        else:
            canvas.create_oval(1, 1, size - 2, size - 2, fill=fg, outline=fg)
            glyph_colour = p.bg
        canvas.create_text(size / 2, size / 2, text=text or theme.GLYPHS[kind], fill=glyph_colour,
                           font=self.theme.fonts["eyebrow"])

    def draw_logo(self, canvas, size, background):
        """The app mark: an ink squircle holding a lens ring and a vermilion dot."""
        p = self.theme.palette
        canvas.configure(background=background, width=size, height=size)
        canvas.delete("all")
        r = round(size * 0.28)
        x1 = y1 = 0
        x2 = y2 = size - 1
        points = (x1 + r, y1, x2 - r, y1, x2, y1, x2, y1 + r, x2, y2 - r, x2, y2, x2 - r, y2,
                  x1 + r, y2, x1, y2, x1, y2 - r, x1, y1 + r, x1, y1)
        canvas.create_polygon(points, smooth=True, fill=p.accent, outline=p.accent)
        ring = size * 0.24
        c = size / 2
        canvas.create_oval(c - ring, c - ring, c + ring, c + ring, outline=p.on_accent, width=max(1.5, size / 14))
        dot = size * 0.085
        dx, dy = size * 0.73, size * 0.27
        canvas.create_oval(dx - dot, dy - dot, dx + dot, dy + dot, fill=p.signal, outline=p.signal)

    def draw_step_mark(self, canvas, state, background, number):
        """A sidebar step mark: the current step is a filled ink circle, a finished step an ink tick,
        a later step an outlined number (fainter when it is locked)."""
        p, f = self.theme.palette, self.theme.fonts
        size = int(canvas.cget("width"))
        canvas.configure(background=background)
        canvas.delete("all")
        c = size / 2
        if state == "current":
            canvas.create_oval(1, 1, size - 2, size - 2, fill=p.accent, outline=p.accent)
            canvas.create_text(c, c, text=str(number), fill=p.on_accent, font=f["eyebrow"])
        elif state == DONE:
            canvas.create_line(size * 0.24, size * 0.52, size * 0.43, size * 0.70, size * 0.77, size * 0.32,
                               fill=p.accent, width=2, capstyle="round", joinstyle="round")
        elif state == SKIPPED:
            canvas.create_text(c, c, text="–", fill=p.text_muted, font=f["eyebrow"])
        else:
            colour = p.text_disabled if state == BLOCKED else p.text_muted
            canvas.create_oval(1, 1, size - 2, size - 2, outline=colour if state == BLOCKED else p.border_strong,
                               width=1)
            canvas.create_text(c, c, text=str(number), fill=colour, font=f["eyebrow"])

    def _dot(self, parent, background=None, size=6):
        """The vermilion camera-visit dot."""
        p = self.theme.palette
        dot = self.tk.Canvas(parent, width=size, height=size, highlightthickness=0, borderwidth=0,
                             background=background or p.bg)
        dot.create_oval(0, 0, size - 1, size - 1, fill=p.signal, outline=p.signal)
        return dot

    def _hairline(self, parent, vertical=False, inner=False):
        """A one-pixel rule (ttk's separator draws a bevel); inner rules divide rows of a list."""
        p = self.theme.palette
        return self.tk.Frame(parent, background=p.hover if inner else p.border, borderwidth=0, highlightthickness=0,
                             **({"width": 1} if vertical else {"height": 1}))

    # -- frame: sidebar, toolbar, footer ----------------------------------------------

    def _sidebar(self, parent):
        ttk, tk, p = self.ttk, self.tk, self.theme.palette
        side = ttk.Frame(parent, style="Sidebar.TFrame", padding=(M, L, M, M), width=theme.SIDEBAR_WIDTH)
        side.pack(side="left", fill="y")
        side.pack_propagate(False)
        brand = ttk.Frame(side, style="Sidebar.TFrame")
        brand.pack(fill="x", padx=S)
        logo = tk.Canvas(brand, highlightthickness=0, borderwidth=0)
        self.draw_logo(logo, 30, p.surface)
        logo.pack(side="left")
        names = ttk.Frame(brand, style="Sidebar.TFrame")
        names.pack(side="left", padx=(10, 0))
        self.words.widget(ttk.Label, names, text="R Mod Assistant", style="Sidebar.Title.TLabel").pack(anchor="w")
        self.words.widget(ttk.Label, names, text="Prototype", style="Sidebar.Caption.TLabel").pack(anchor="w")

        progress = ttk.Frame(side, style="Sidebar.TFrame")
        progress.pack(fill="x", padx=S, pady=(L, 0))
        self.progress_label = self.words.widget(ttk.Label, progress, text="", style="Sidebar.Caption.TLabel")
        self.progress_label.pack(anchor="w")
        self.progress_bar = tk.Canvas(progress, height=3, highlightthickness=0, borderwidth=0, background=p.border)
        self.progress_bar.pack(fill="x", pady=(6, 0))
        self.progress_bar.bind("<Configure>", lambda _e: self._paint_progress())
        self._progress = 0.0

        # The tools and the path switch sit at the bottom of the sidebar.
        bottom = ttk.Frame(side, style="Sidebar.TFrame")
        bottom.pack(side="bottom", fill="x")
        self._hairline(bottom).pack(fill="x", pady=(0, S))
        tools = ttk.Frame(bottom, style="Sidebar.TFrame")
        tools.pack(fill="x")
        self.tool_rows = {}
        parts = self._side_row(tools, shots.SCREENSHOTS, "Get your screenshots",
                               lambda: self._open_utility(shots.SCREENSHOTS))
        parts[0].pack(fill="x")
        self.tool_rows[shots.SCREENSHOTS] = {"parts": parts, "hover": False}
        # Switches between the full setup and the short "Update my card" path, from any step.
        self.mode_link = self.words.widget(ttk.Button, bottom, text="", style="Sidebar.Link.TButton", cursor="hand2",
                                           command=self._switch_mode)
        self.mode_label = self.words.widget(ttk.Label, bottom, text="", style="Sidebar.Caption.TLabel", justify="left",
                                            wraplength=theme.SIDEBAR_WIDTH - 2 * M - 2 * S)
        self.mode_label.pack(anchor="w", padx=S, pady=(S, 0))

        rows = ttk.Frame(side, style="Sidebar.TFrame")
        rows.pack(fill="x", pady=(S, 0))
        self.group_labels = {key: self.words.widget(ttk.Label, rows, text=title, style="Sidebar.Eyebrow.TLabel")
                             for key, title in GROUPS.items()}
        self.side_rows = {}
        for info in STEPS:
            parts = self._side_row(rows, info.id, info.title, lambda s=info.id: self._sidebar_clicked(s),
                                   camera_visit=info.camera_visit)
            parts[0].bind("<Up>", lambda _e, s=info.id: self._side_focus(s, -1))
            parts[0].bind("<Down>", lambda _e, s=info.id: self._side_focus(s, 1))
            self.side_rows[info.id] = {"parts": parts, "hover": False}
        self._side_path = None
        return side

    def _side_row(self, parent, key, text, on_click, camera_visit=False):
        """A sidebar row: a mark, a title and, for camera visits, a vermilion dot and "Camera visit"."""
        tk, p, f = self.tk, self.theme.palette, self.theme.fonts
        row = tk.Frame(parent, background=p.surface, highlightthickness=1, highlightbackground=p.surface,
                       highlightcolor=p.focus, takefocus=1, cursor="hand2")
        bar = tk.Frame(row, width=0, background=p.surface)
        bar.grid(row=0, column=0, rowspan=2, sticky="ns")
        mark = tk.Canvas(row, width=20, height=20, highlightthickness=0, borderwidth=0, background=p.surface)
        mark.grid(row=0, column=1, rowspan=2, sticky="n", padx=(S, 10), pady=(7, 7))
        title = self.words.widget(tk.Label, row, text=text, anchor="w", justify="left", background=p.surface,
                                  foreground=p.text, font=f["body"], borderwidth=0, padx=0, pady=0)
        title.grid(row=0, column=2, sticky="w", pady=(8, 8))
        status = tk.Frame(row, background=p.surface)
        if camera_visit:
            title.grid_configure(pady=(7, 0))
            status.grid(row=1, column=2, sticky="w", pady=(1, 7))
            dot = self._dot(status, p.surface)
            dot.pack(side="left", pady=(1, 0))
            label = self.words.widget(tk.Label, status, text="Camera visit", background=p.surface, foreground=p.warning,
                                      font=f["caption"], borderwidth=0, padx=0, pady=0)
            label.pack(side="left", padx=(5, 0))
            status.label, status.dot = label, dot
        row.columnconfigure(2, weight=1)
        parts = (row, bar, mark, title, status)
        widgets = list(parts) + ([status.label, status.dot] if camera_visit else [])
        for widget in widgets:
            widget.bind("<Button-1>", lambda _e: on_click())
            widget.bind("<Enter>", lambda _e: self._side_hover(key, True))
            widget.bind("<Leave>", lambda _e: self._side_hover(key, False))
        for binding in ("<Return>", "<KP_Enter>", "<space>"):
            row.bind(binding, lambda _e: on_click())
        return parts

    def _paint_progress(self):
        canvas, p = self.progress_bar, self.theme.palette
        width = canvas.winfo_width()
        canvas.delete("all")
        if width > 1 and self._progress > 0:
            canvas.create_rectangle(0, 0, max(3, round(width * self._progress)), 3, fill=p.signal, outline="")

    def _help_menu(self):
        bar = self.tk.Menu(self.root)
        help_menu = self.tk.Menu(bar, name="help", tearoff=False)
        for label, path in DOCS.items():
            help_menu.add_command(label=label, command=lambda p=path: open_document(p))
        bar.add_cascade(label="Help", menu=help_menu)
        self.menu_bar, self.help_menu = bar, help_menu
        self.root.configure(menu=bar)

    def _translate_menu(self):
        for menu in (self.help_menu, self.toolbar_help):
            for index, label in enumerate(DOCS):
                menu.entryconfigure(index, label=self.words.render(label))
        self.menu_bar.entryconfigure("end", label=self.words.render("Help"))

    def _change_language(self, event=None):
        combo = event.widget if event is not None and event.widget in self._language_menus else self.language_menu
        language = tuple(LANGUAGES)[combo.current()]
        for other in self._language_menus:
            other.set(LANGUAGES[language])
        if language == self.words.language:
            return
        self.words.select(language)
        self._wrap_needs()
        self.wizard.saved.language = language
        self.wizard.save()
        self.root.title(self.words.render("R Mod Assistant (prototype)"))
        self._translate_menu()
        # Only repaint: a language change must not start checks or card operations.
        self._refresh_features()
        self._refresh_mod_list()
        self._refresh_cbasic()
        self._refresh_prep()
        self._refresh_shots()

    def _disclosure(self, parent, title, pady=(M, 0)):
        """Return a content frame opened by the labelled disclosure above it."""
        button = self.words.widget(self.ttk.Button, parent, text=message(
            "▸  {title}",
            title=phrase(title)), style="Toggle.TButton")
        button.pack(anchor="w", pady=pady)
        body = self.ttk.Frame(parent)

        def toggle():
            if body.winfo_manager():
                body.pack_forget()
                self.words.configure(button, text=message('▸  {title}', title=phrase(title)))
            else:
                body.pack(fill="x", after=button)
                self.words.configure(button, text=message('▾  {title}', title=phrase(title)))

        button.configure(command=toggle)
        return body

    def _size_navigation(self, main, width, height):
        # Keep the step column usable on small screens and the last sidebar tool within reach.
        min_width, min_height = theme.SIDEBAR_MIN_WINDOW
        compact = width < min_width or height < min_height
        if compact == self._compact:
            return
        self._compact = compact
        if compact:
            self.sidebar.pack_forget()
            self.sidebar_rule.pack_forget()
            self.step_menu_button.pack(side="left", padx=(0, S), before=self.toolbar_title)
        else:
            self.step_menu_button.pack_forget()
            self.sidebar.pack(side="left", fill="y", before=main)
            self.sidebar_rule.pack(side="left", fill="y", before=main)

    def _populate_step_menu(self):
        menu, wiz = self.step_menu, self.wizard
        menu.delete(0, "end")
        for step_id in wiz.path():
            info = STEP_BY_ID[step_id]
            label = f"{wiz.number(step_id)}. {self.words.render(info.title)}"
            menu.add_command(label=label, command=lambda key=step_id: self._sidebar_clicked(key))
        menu.add_separator()
        if wiz.saved.mode == "update" or not wiz.one_time_done():
            label = "Show all steps" if wiz.saved.mode == "update" else "Update my card instead"
            menu.add_command(label=self.words.render(label), command=self._switch_mode)
        menu.add_command(label=self.words.render("Get your screenshots"),
                         command=lambda: self._open_utility(shots.SCREENSHOTS))

    def _language_combo(self, parent):
        combo = self.ttk.Combobox(parent, state="readonly", values=tuple(LANGUAGES.values()), width=9,
                                  style="Ghost.TCombobox")
        combo.set(LANGUAGES[self.words.language])
        combo.bind("<<ComboboxSelected>>", self._change_language)
        self._language_menus.append(combo)
        return combo

    def _toolbar(self, main):
        """The window's top bar: the part of the setup you are in, the language and Help."""
        header = self.ttk.Frame(main, style="Toolbar.TFrame", padding=(XL, 10, M, 10))
        header.pack(side="top", fill="x")
        self._hairline(main).pack(side="top", fill="x")
        self.step_menu_button = self.words.widget(self.ttk.Menubutton, header, text="Steps", style="Ghost.TMenubutton")
        self.step_menu = self.tk.Menu(self.step_menu_button, tearoff=False, postcommand=self._populate_step_menu)
        self.step_menu_button.configure(menu=self.step_menu)
        self.toolbar_title = self.words.widget(self.ttk.Label, header, text="", style="Toolbar.TLabel")
        self.toolbar_title.pack(side="left")
        self.help_button = self.words.widget(self.ttk.Menubutton, header, text="Help", style="Ghost.TMenubutton")
        self.toolbar_help = self.tk.Menu(self.help_button, tearoff=False)
        for label, path in DOCS.items():
            self.toolbar_help.add_command(label=label, command=lambda p=path: open_document(p))
        self.help_button.configure(menu=self.toolbar_help)
        self.help_button.pack(side="right")
        self.language_menu = self._language_combo(header)
        self.language_menu.pack(side="right", padx=(0, XS))
        self.language_label = self.words.widget(self.ttk.Label, header, text="Language", style="Caption.TLabel")
        self.language_label.pack(side="right", padx=(0, XS))

    def _footer(self, parent):
        footer = self.ttk.Frame(parent)
        footer.pack(side="bottom", fill="x")
        self._hairline(footer).pack(fill="x")
        nav = self.ttk.Frame(footer, padding=(XL, 12, M + XS, 12))
        nav.pack(fill="x")
        self.back_button = self.words.widget(self.ttk.Button, nav, text="Back", command=self._back)
        self.back_button.grid(row=0, column=0, sticky="w")
        self.next_button = self.words.widget(self.ttk.Button, nav, text="Continue", command=self._next,
                                             style="Primary.TButton")
        self.next_button.grid(row=0, column=3, sticky="e")
        self.nav_note = self.words.widget(self.ttk.Label, nav, text="", style="Caption.TLabel", wraplength=380,
                                          justify="left")
        self.nav_note.grid(row=0, column=1, sticky="ew", padx=M)
        self.skip_button = self.words.widget(self.ttk.Button, nav, text="Skip this step", command=self._skip)
        nav.columnconfigure(1, weight=1)
        self.nav_note.bind("<Configure>", lambda e: self.nav_note.configure(wraplength=max(100, e.width - 2)))
        return footer

    # -- the first screen --------------------------------------------------------------

    def _welcome(self):
        """The first screen: start or continue the setup, or update a card. No sidebar."""
        ttk, p = self.ttk, self.theme.palette
        page = ttk.Frame(self.root, padding=(XL, M, M, XL))
        top = ttk.Frame(page)
        top.pack(fill="x")
        self._language_combo(top).pack(side="right")
        column = ttk.Frame(page)
        column.place(relx=0.5, rely=0.46, anchor="center")
        logo = self.tk.Canvas(column, highlightthickness=0, borderwidth=0)
        self.draw_logo(logo, 56, p.bg)
        logo.pack(anchor="w")
        wrap = 520
        self.words.widget(ttk.Label, column, text="Welcome to R Mod Assistant", style="Heading.TLabel").pack(
            anchor="w", pady=(L, 0))
        self.words.widget(ttk.Label, column, style="Body.TLabel", justify="left", wraplength=wrap, text=(
            "Add XPan and other mods to your Canon EOS R camera. The app guides you one step at a time, and "
            "tells you when to go to your camera. The mods are tested on the EOS R5 with firmware 2.2.1; owners "
            "of other cameras can help.")).pack(anchor="w", pady=(S, 0))
        box = ttk.Frame(column, style="List.TFrame")
        box.pack(fill="x", pady=(L, 0))
        self.welcome_rows = {}
        for key, title, button_text, command in (
                ("setup", "Set up for the first time", "Start setup", self._welcome_setup),
                ("update", "Update my card", "Update", self._welcome_update)):
            if key == "update":
                self._hairline(box, inner=True).pack(fill="x")
            row = ttk.Frame(box, style="Row.TFrame", padding=(M, 14))
            row.pack(fill="x")
            texts = ttk.Frame(row, style="Row.TFrame")
            texts.pack(side="left", fill="x", expand=True)
            heading = self.words.widget(ttk.Label, texts, text=title, style="Row.Strong.TLabel")
            heading.pack(anchor="w")
            note = self.words.widget(ttk.Label, texts, text="", style="Row.Caption.TLabel", justify="left",
                                     wraplength=wrap - 160)
            note.pack(anchor="w", pady=(2, 0))
            button = self.words.widget(ttk.Button, row, text=button_text, command=command,
                                       style="Primary.TButton" if key == "setup" else "TButton")
            button.pack(side="right", padx=(M, 0))
            self.welcome_rows[key] = (heading, note, button)
        self.words.widget(ttk.Label, column, text="What you’ll need", style="Section.TLabel").pack(
            anchor="w", pady=(L, XS))
        needs = ttk.Frame(column)
        needs.pack(fill="x")
        needs.columnconfigure(1, weight=1)
        for row, need in enumerate(GUIDE[CAMERA].needs):
            self._hairline(needs).grid(row=2 * row, column=0, columnspan=2, sticky="we")
            self.words.widget(ttk.Label, needs, text=need.what, style="Strong.TLabel").grid(
                row=2 * row + 1, column=0, sticky="nw", padx=(0, M), pady=S)
            self.words.widget(ttk.Label, needs, text=need.detail, style="Muted.TLabel", justify="left",
                              wraplength=wrap - 140).grid(row=2 * row + 1, column=1, sticky="w", pady=S)
        self.words.widget(ttk.Label, column, style="Caption.TLabel", justify="left", wraplength=wrap, text=(
            "A community project, not made or supported by Canon. You use it at your own risk.")).pack(
            anchor="w", pady=(L, 0))
        return page

    def _refresh_welcome(self):
        if self.welcome is None:
            return
        w = self.wizard
        started = bool(w.saved.camera_model) or w.current != CAMERA
        heading, note, button = self.welcome_rows["setup"]
        self.words.configure(heading, text="Continue setup" if started else "Set up for the first time")
        info = STEP_BY_ID[w.current]
        self.words.configure(note, text=message("Pick up at step {number}: {title}.", number=w.number(w.current),
                                                title=phrase(info.title)) if started else
                             "About 30 minutes, with three short visits to your camera.")
        self.words.configure(button, text="Continue" if started else "Start setup")
        heading, note, button = self.welcome_rows["update"]
        missing = w.one_time_done() or w.test_mode
        self.words.configure(note, text="No mods are built for your camera yet." if w.test_mode else
                             "Change your mods and put a new build on your card." if not missing else
                             "For later: once steps 1 to 3 are done, change your mods here.")
        button.configure(state="disabled" if missing else "normal")

    def _leave_welcome(self):
        if self.welcome is not None and self.welcome.winfo_manager():
            self.welcome.pack_forget()
            self.shell.pack(fill="both", expand=True)
        self.refresh()

    def _welcome_setup(self):
        if self.wizard.saved.mode == "update":
            self.wizard.start_full()
        self._leave_welcome()

    def _welcome_update(self):
        self._update_path()
        self._leave_welcome()

    # -- steps ---------------------------------------------------------------------

    def _place_aside(self, layout, wide):
        inner, column, box, rule_v, rule_h, aside = layout
        column.grid(row=0, column=0, sticky="nwe")
        for widget in (rule_v, rule_h, aside):
            widget.pack_forget()
        if wide:
            inner.columnconfigure(1, minsize=theme.ASIDE_WIDTH)
            box.grid(row=0, column=1, sticky="nw", padx=(ASIDE_GAP, 0), pady=(XS, 0))
            rule_v.pack(side="left", fill="y")
            aside.pack(side="left", fill="both", padx=(L, 0))
        else:
            inner.columnconfigure(1, minsize=0)
            box.grid(row=1, column=0, sticky="nwe", pady=(XL, 0))
            rule_h.pack(side="top", fill="x")
            aside.pack(side="top", fill="x", pady=(M, 0))

    def _aside_wrap(self):
        return theme.ASIDE_WIDTH - L if self._wide else self._column

    def _aside_text(self, parent, text, style="Aside.TLabel", pady=(XS, 0)):
        label = self.words.widget(self.ttk.Label, parent, text=text, style=style, justify="left",
                                  wraplength=self._aside_wrap())
        label.pack(anchor="w", fill="x", pady=pady)
        self._aside_wrapped.append(label)
        return label

    def _aside_note(self, step_id, title, text="", warning=False):
        """A side note: a short bold title and plain text, no box."""
        notes = self.asides[step_id]
        if not notes.winfo_children():
            self._hairline(self._aside_tech[step_id]).pack(fill="x", pady=(0, M),
                                                                                    before=self._aside_tech[step_id].winfo_children()[0])
        note = self.ttk.Frame(notes)
        note.pack(fill="x", pady=(0, L))
        self._aside_text(note, title, "Aside.Warning.Title.TLabel" if warning else "Aside.Title.TLabel", pady=(0, 0))
        if text:
            self._aside_text(note, text)
        return note

    def _aside_link(self, parent, text, command):
        button = self.words.widget(self.ttk.Button, parent, text=text, style="Link.TButton", cursor="hand2",
                                   command=command)
        button.pack(anchor="w", pady=(XS, 0))
        return button

    def _panel(self, step_id: str, extra_details: str = "", *, utility: bool = False, pending: bool = False):
        """A wizard step: where you are (on this computer or at the camera), its title and what it is for,
        a body for its controls, the step's result once it is done, and side notes with the technical
        details. A utility (outside the setup steps) has the same shape without the step's result."""
        tk, ttk, p = self.tk, self.ttk, self.theme.palette
        if utility:
            title, guide, visit = shots.TITLE, shots.GUIDE, False
            eyebrow = "Tool  ·  Outside setup"
            key = step_id
        else:
            info, guide = STEP_BY_ID[step_id], PENDING_GUIDE if pending else GUIDE[step_id]
            title, visit = info.title, info.camera_visit
            eyebrow = message("Step {number} of {total}", number=self.wizard.number(step_id),
                              total=self.wizard.total())
            key = self._pending_key(step_id) if pending else step_id
        frame = ttk.Frame(self.content)
        canvas = tk.Canvas(frame, highlightthickness=0, borderwidth=0, background=p.bg, yscrollincrement=1)
        bar = ttk.Scrollbar(frame, orient="vertical", command=canvas.yview, style="Thin.Vertical.TScrollbar")
        self.scrollbar_width = bar.winfo_reqwidth()
        inner = ttk.Frame(canvas, padding=(XL, XL, XL, XL))
        window = canvas.create_window((0, 0), window=inner, anchor="nw")

        def sync(_e=None):
            canvas.configure(scrollregion=(0, 0, canvas.winfo_width(), inner.winfo_reqheight()))
            if inner.winfo_reqheight() > canvas.winfo_height() > 1:
                if not bar.winfo_manager():
                    bar.pack(side="right", fill="y", before=canvas)
            elif bar.winfo_manager():
                bar.pack_forget()
                canvas.yview_moveto(0)

        def resize(e):
            canvas.itemconfigure(window, width=e.width)
            sync()
        inner.bind("<Configure>", sync)
        canvas.bind("<Configure>", resize)
        canvas.configure(yscrollcommand=bar.set)
        canvas.pack(side="left", fill="both", expand=True)

        inner.columnconfigure(0, weight=1)
        column = ttk.Frame(inner)
        box = ttk.Frame(inner)
        layout = (inner, column, box, self._hairline(box, vertical=True), self._hairline(box), ttk.Frame(box))
        self._layouts.append(layout)
        self._place_aside(layout, self._wide)
        aside = layout[5]
        notes, tech = ttk.Frame(aside), ttk.Frame(aside)
        notes.pack(fill="x")
        tech.pack(fill="x")

        top = ttk.Frame(column)
        top.pack(anchor="w", fill="x")
        eyebrow_label = self.words.widget(ttk.Label, top, text=eyebrow, style="Caption.TLabel")
        eyebrow_label.pack(side="left")
        if not utility:
            self._eyebrows[key] = (eyebrow_label, step_id)
            self.words.widget(ttk.Label, top, text="·", style="Caption.TLabel").pack(side="left", padx=XS + 2)
            if visit:
                self._dot(top).pack(side="left", padx=(0, 5))
                self.words.widget(ttk.Label, top, text="Camera visit", style="Signal.Caption.TLabel").pack(side="left")
            else:
                self.words.widget(ttk.Label, top, text="On this computer", style="Caption.TLabel").pack(side="left")
        self._text(column, title, "Heading.TLabel", pady=(6, 0), full=True)
        why_label = self._text(column, guide.why, "Muted.TLabel", pady=(S, 0))
        body = ttk.Frame(column)
        body.pack(fill="x", pady=(S, 0))
        check = None if utility or (step_id == ROM and not pending) else Callout(self, column, pady=(L, 0))
        if utility:
            help_box = self._disclosure(column, "Step-by-step instructions")
            if isinstance(guide.todo, str):
                self._text(help_box, guide.todo)
            else:
                self._list(help_box, guide.todo, numbered=True)
        details_box = self._disclosure(tech, "Technical details", pady=(0, 0))
        details_label = self._aside_text(details_box, joined("\n\n", (t for t in (guide.details, extra_details) if t)),
                                         "Details.TLabel")
        if not utility and not pending:
            self._why_labels[key] = why_label
            self._details_labels[key] = (details_label, extra_details)
        (self.utilities if utility else self.panels)[key] = (frame, check, canvas)
        self._inners[key] = inner
        self.asides[key], self._aside_tech[key] = notes, tech
        return body

    @staticmethod
    def _pending_key(step_id):
        return f"{step_id}:pending"

    def _panel_key(self, step_id):
        """The panel that shows ``step_id``: the real step, or its stand-in for an untested camera."""
        if self.wizard.pending(step_id):
            return self._pending_key(step_id)
        return step_id

    def _pending_panel(self, step_id):
        tab = self._panel(step_id, pending=True)
        self._text(tab, "Press Continue. You can still send a report at the end.", pady=(M, 0))
        self._aside_note(self._pending_key(step_id), "Why it’s skipped",
                         "The copy and the camera setting were made for the EOS R5. Running them on a camera "
                         "they weren’t checked for could do something nobody has seen yet.")

    def _list_box(self, parent, pady=(0, 0)):
        """A white list with a hairline border; add rows with _list_row."""
        box = self.ttk.Frame(parent, style="List.TFrame", padding=1)
        box.pack(fill="x", pady=pady)
        return box

    def _list_row(self, box, padding=(M, 12)):
        if box.winfo_children():
            self._hairline(box, inner=True).pack(fill="x")
        row = self.ttk.Frame(box, style="Row.TFrame", padding=padding)
        row.pack(fill="x")
        return row

    def _section(self, parent, text, pady=(L, S), strong=False):
        return self._text(parent, text, "Subheading.TLabel" if strong else "Section.TLabel", pady=pady)

    def _camera_panel(self):
        tab = self._panel(CAMERA, extra_details=CANNOT_DO)
        ttk, tk = self.ttk, self.tk
        box = self._list_box(tab, pady=(M, 0))
        row = self._list_row(box, padding=(M, 12))
        self.words.widget(ttk.Label, row, text="Camera", style="Row.Caption.TLabel").grid(
            row=0, column=0, sticky="w", padx=(0, XL))
        self.words.widget(ttk.Label, row, text="Firmware version", style="Row.Caption.TLabel").grid(
            row=0, column=1, sticky="w")
        self.camera_model = ttk.Combobox(row, state="readonly", width=22)
        self.camera_model.grid(row=1, column=0, sticky="w", padx=(0, XL), pady=(XS, 0))
        self.camera_model.bind("<<ComboboxSelected>>", lambda _e: self._camera_changed())
        self.camera_fw_var = tk.StringVar()
        self.camera_fw_var.trace_add("write", lambda *_a: self._camera_changed())
        ttk.Entry(row, textvariable=self.camera_fw_var, width=10).grid(row=1, column=1, sticky="w", pady=(XS, 0))
        fit_row = self._list_row(box, padding=(M, 10))
        self.camera_fit = self.words.widget(ttk.Label, fit_row, text="", style="Row.Caption.TLabel", justify="left")
        self.camera_fit.pack(anchor="w", fill="x")
        self.wrap(self.camera_fit, CARD_INSET)
        self._section(tab, "How to find the version")
        self._list(tab, GUIDE[CAMERA].todo, numbered=True)

        self.consent_slot = Slot(ttk, tab)
        consent = self.consent_box = ttk.Frame(self.consent_slot.frame)
        setup_open = bool(wizard_mod.open_setup_steps())
        self._section(consent, "Untested on your camera" if setup_open else "No mods for your camera yet", strong=True)
        self._list(consent, wizard_mod.consent_points())
        self.consent_var = tk.BooleanVar(value=False)
        self.words.widget(ttk.Checkbutton, consent, variable=self.consent_var, command=lambda: (
            self.wizard.set_consent(self.consent_var.get()), self.refresh()),
            text="I understand, and I want to test on my camera." if setup_open else
            "I understand, and I want to help.").pack(anchor="w", pady=(M, 0))

        needs = self._disclosure(tab, "What will I need for setup?", pady=(L, 0))
        self._needs_box(needs, GUIDE[CAMERA].needs, "Equipment and files")
        self._aside_note(CAMERA, "Another camera?", "You can still help. Choose it and read the note. "
                         "Don’t update or downgrade your camera’s firmware for this.")

    def _camera_changed(self):
        if self._syncing_camera:
            return
        index = self.camera_model.current()
        model = CAMERA_MODELS[index] if index >= 0 else ""
        firmware = self.camera_fw_var.get()
        if len(firmware) > FIRMWARE_MAX:
            self.camera_fw_var.set(firmware[:FIRMWARE_MAX])
            return
        before = (self.wizard.saved.camera_model, self.wizard.saved.camera_firmware)
        self.wizard.set_camera(model, firmware)
        if (self.wizard.saved.camera_model, self.wizard.saved.camera_firmware) != before:
            self.rom_guide_status.clear()
            self.bootdisk_guide_status.clear()
            self.refresh()

    def _refresh_camera(self):
        w, s = self.wizard, self.wizard.saved
        self._syncing_camera = True
        try:
            self.camera_model.configure(values=[self.words.render(m) if m == OTHER_MODEL else m for m in CAMERA_MODELS])
            if s.camera_model in CAMERA_MODELS:
                self.camera_model.current(CAMERA_MODELS.index(s.camera_model))
            else:
                self.camera_model.set("")
            if self.camera_fw_var.get().strip() != s.camera_firmware:
                self.camera_fw_var.set(s.camera_firmware)
        finally:
            self._syncing_camera = False
        if not s.camera_model:
            text, style = "Choose your camera to see whether the mods are tested on it.", "Row.Caption.TLabel"
        elif w.test_mode:
            text, style = ("Untested on this camera. The mods are tested on the EOS R5 with firmware 2.2.1 only.",
                           "Row.Warning.Caption.TLabel")
        else:
            text, style = "Tested: the mods are built for this camera.", "Row.Caption.TLabel"
        self.words.configure(self.camera_fit, text=text, style=style)
        (self.consent_slot.show if w.test_mode else self.consent_slot.hide)(self.consent_box)
        self.consent_var.set(w.consented)

    def _cbasic_card_selector(self, parent):
        row = self.ttk.Frame(parent)
        row.pack(fill="x", pady=(S, 0))
        find_btn = self.words.widget(self.ttk.Button, row, text="Find SD cards", command=self._prep_find)
        find_btn.pack(side="left")
        choice = self.tk.StringVar()
        combo = self.ttk.Combobox(row, textvariable=choice, state="disabled", width=40)
        combo.pack(side="left", padx=(S, 0), fill="x", expand=True)
        combo.bind("<<ComboboxSelected>>", lambda _e: self._select_card(combo))
        note = self._text(parent, "", "Caption.TLabel", pady=(XS, 0), inset=CARD_INSET, full=True)
        return find_btn, choice, combo, note

    def _select_card(self, combo):
        index = combo.current()
        candidates = self.prep.accepted
        self.prep.select(candidates[index].whole_id if 0 <= index < len(candidates) else None)
        self.refresh()

    def _bootdisk_panel(self):
        tab = self._panel(BOOTDISK)
        self.bootdisk_ack = self.tk.BooleanVar(value=False)
        self.bootdisk_var = self.tk.BooleanVar(value=False)
        self.bd_pages = {key: self.ttk.Frame(tab) for key in ("setup", "camera", "verify", "complete")}
        setup = self.bd_pages["setup"]
        self.bootdisk_ack_box = self.words.widget(self.ttk.Checkbutton, setup, variable=self.bootdisk_ack, command=self.refresh,
            text="I understand this changes a permanent camera setting and there is no official way back.")
        self.bootdisk_ack_box.pack(anchor="w", pady=(M, S))
        self._text(setup, "At your computer", "Subheading.TLabel")
        guide = self.ttk.Frame(setup)
        guide.pack(fill="x")
        if self.prep.supported:
            self._text(guide, "Use your Mac’s built-in SD slot and a camera-formatted FAT32 SDHC card "
                       "with at least 300 MiB free. Back up your photos first.")
        else:
            self._text(guide, "Preparing a fresh card requires a Mac with a built-in SD slot. You can check "
                       "a returned card or use a card already marked for scripts on this computer.")
        selector = self.ttk.Frame(guide)
        if self.prep.supported:
            selector.pack(fill="x")
        self.bd_find_button, self.bd_card_choice, self.bd_card_combo, self.bd_card_note = self._cbasic_card_selector(selector)
        self.bd_enable_button = self._button(self._buttons(selector), "Prepare card to enable card startup…",
            lambda: self._prepare_cbasic_card("enable_bootdisk", self.bootdisk_guide_status), primary=True)
        self.words.widget(self.ttk.Button, guide, text="I’m returning with a card from the camera", style="Link.TButton",
                        command=lambda: self._bootdisk_page("verify")).pack(anchor="w", pady=(M, 0))
        existing = self._disclosure(guide, "My camera already starts from a card")
        self.bd_verify_file_button = self._button(self._buttons(existing), "Check an existing firmware copy…",
                                                self._verify_bootdisk_file)
        self.bootdisk_box = self.words.widget(self.ttk.Checkbutton, existing, variable=self.bootdisk_var, command=self._bootdisk_changed,
            text="I previously confirmed this setting by checking a firmware copy from this camera.")
        self.bootdisk_box.pack(anchor="w", pady=(M, 0))
        advanced = self._disclosure(guide, "Other card options and recovery")
        self.bd_stage_button = self._button(self._buttons(advanced), "Use a card already marked for scripts…",
            lambda: self._stage_cbasic_folder("enable_bootdisk", self.bootdisk_guide_status))
        self.bd_disable_button = self._button(self._buttons(advanced), "Prepare a disable card (hardware-untested)…",
            lambda: self._prepare_cbasic_card("disable_bootdisk", self.bootdisk_guide_status))
        camera = self.bd_pages["camera"]
        self.bd_camera_title = self._text(camera, "", "Subheading.TLabel")
        self._text(camera, "Disconnect AC power and use a fully charged battery.")
        self._list(camera, CAMERA_CARD_CHECKLIST, numbered=True)
        self._button(self._buttons(camera), "I’ve returned the card to my computer",
                     lambda: self._bootdisk_page("verify"), primary=True)
        verify = self.bd_pages["verify"]
        self._text(verify, "Back at your computer", "Subheading.TLabel")
        self.bd_verify_note = self._text(verify, "Insert the returned card and choose its folder. The Assistant reads the files "
                   "from the camera to check whether card startup is enabled.")
        self.bd_verify_card_button = self._button(self._buttons(verify), "Check the returned card…",
                                                self._verify_bootdisk_card, primary=True)
        self.bd_complete_note = self._text(self.bd_pages["complete"], "Camera startup is enabled. Continue to choose your features.")
        for page in ("camera", "verify", "complete"):
            self.words.widget(self.ttk.Button, self.bd_pages[page], text="Show setup and recovery options", style="Link.TButton",
                            command=lambda: self._bootdisk_page("setup")).pack(anchor="w", pady=(M, 0))
        self.bd_cbasic_busy = Busy(self, tab)
        self.bootdisk_guide_status = Callout(self, tab)

    def _bootdisk_page(self, page):
        if self._card_busy():
            return
        self.wizard.saved.bootdisk_page = page
        self.wizard.save()
        self.bootdisk_guide_status.clear()
        self.refresh()
        self.panels[BOOTDISK][2].yview_moveto(0)

    def _bootdisk_changed(self):
        self.wizard.saved.bootdisk_page = "auto"
        self.wizard.set_bootdisk("confirmed" if self.bootdisk_var.get() else "unknown")
        self.refresh()

    def _test_panel(self):
        tab = self._panel(TEST)
        head = self.ttk.Frame(tab)
        head.pack(fill="x", pady=(M, S))
        self.words.widget(self.ttk.Label, head, text="First test", style="Section.TLabel").pack(side="left")
        self.test_count = self.words.widget(self.ttk.Label, head, text="", style="Section.TLabel")
        self.test_count.pack(side="right")
        box = self._list_box(tab)
        self.test_vars, self.test_boxes = [], []
        for i, text in enumerate(TEST_CHECKLIST):
            row = self._list_row(box, padding=(M, 10))
            var = self.tk.BooleanVar(value=False)
            check = self.words.widget(self.ttk.Checkbutton, row, variable=var, text=text, style="Row.TCheckbutton",
                                      command=lambda i=i, v=var: (self.wizard.set_test_item(i, v.get()), self.refresh()))
            check.pack(anchor="w", fill="x")
            self.test_vars.append(var)
            self.test_boxes.append(check)
        note = self._aside_note(TEST, "If the camera freezes", warning=True)
        for number, line in enumerate(("Take out the battery.", "Take out the SD card.",
                                       "Put the battery back and turn the camera on without the card."), 1):
            self._aside_text(note, message("{number}. {line}", number=number, line=phrase(line)))
        self._aside_note(TEST, "Tell us how it went", "The next step asks a few questions and sends a short "
                         "report. It helps other owners.")

    def _report_panel(self):
        tab = self._panel(REPORT)
        ttk, tk = self.ttk, self.tk
        box = self._list_box(tab, pady=(M, 0))
        self.report_vars = {}
        for key, text, choices in report_mod.QUESTIONS:
            row = self._list_row(box, padding=(M, 12))
            self.wrap(self.words.widget(ttk.Label, row, text=text, style="Row.Strong.TLabel", justify="left"),
                      CARD_INSET).pack(anchor="w", fill="x")
            line = ttk.Frame(row, style="Row.TFrame")
            line.pack(anchor="w", pady=(XS, 0))
            var = tk.StringVar(value=choices[0][0])
            for value, words in choices:
                self.words.widget(ttk.Radiobutton, line, text=words, value=value, variable=var,
                                  style="Row.TRadiobutton", command=self._refresh_report).pack(side="left", padx=(0, M))
            self.report_vars[key] = var
        self._section(tab, "Anything else? (optional)")
        self._text(tab, "Don’t include your name, email address or the camera’s serial number.", "Caption.TLabel",
                   pady=(0, XS))
        p = self.theme.palette
        frame = ttk.Frame(tab, style="List.TFrame", padding=1)
        frame.pack(fill="x")
        self.report_comment = tk.Text(frame, height=4, wrap="word", relief="flat", borderwidth=0, highlightthickness=0,
                                      padx=12, pady=S, font=self.theme.fonts["body"], background=p.raised,
                                      foreground=p.text, insertbackground=p.text, undo=True)
        self.report_comment.pack(fill="x")
        self.report_comment.bind("<KeyRelease>", lambda _e: self._refresh_report())
        preview = self._disclosure(tab, "What will be sent", pady=(L, 0))
        self.report_preview, _ = self._textbox(preview, 9)
        buttons = self._buttons(tab, pady=(L, 0))
        self.report_send = self._button(buttons, "Send report", self._send_report)
        self._button(buttons, "Copy report", self._copy_report)
        self.report_busy = Busy(self, tab)
        self.report_status = Callout(self, tab)
        self._aside_note(REPORT, "What happens to it", "The R Mod maintainer reads it to decide which cameras get "
                         "the mods next. Your comment is never published.")
        note = self._aside_note(REPORT, "Prefer GitHub?", "You can write a public report there instead.")
        self._aside_link(note, "Open the GitHub form  ↗", lambda: webbrowser.open(self.wizard.report_url()))

    def _report_data(self):
        answers = {key: var.get() for key, var in self.report_vars.items()}
        return report_mod.payload(self.wizard.report_facts(), answers, self.report_comment.get("1.0", "end"),
                                  self.wizard.saved.language)

    def _refresh_report(self):
        if self.wizard.current != REPORT or self.utility is not None:
            return
        data = self._report_data()
        render = self.words.render
        self._set_text(self.report_preview, joined("\n", (f"{render(label)}: {render(value)}"
                                                         for label, value in report_mod.describe(data))))
        self.report_send.configure(state="disabled" if self.report_busy.running else "normal")

    def _copy_report(self):
        self.root.clipboard_clear()
        self.root.clipboard_append(json.dumps(self._report_data(), ensure_ascii=False, indent=2))
        self.report_status.set(INFO, "Report copied.", "Paste it into the GitHub form if sending doesn’t work.")

    def _send_report(self):
        data = self._report_data()
        self.report_busy.set("Sending…")
        self.report_send.configure(state="disabled")
        self.report_status.clear()
        self._background(lambda: report_mod.send(data), self._report_sent)

    def _report_sent(self, result):
        self.report_busy.set(None)
        if isinstance(result, report_mod.ReportError):
            self.report_status.set(DANGER, "The report wasn’t sent.", str(result))
        elif isinstance(result, Exception):
            self.report_status.set(DANGER, "The report wasn’t sent.", error_text(result))
        else:
            self.wizard.set_report_sent(result)
            self.report_status.set(SUCCESS, message("Sent. Your report number is {id}.", id=result),
                                   "Quote it if you ever want the report deleted. Thank you for helping.")
        self.refresh()

    def _full_path(self):
        self.wizard.start_full()
        self.refresh()

    def _update_path(self):
        reasons = self.wizard.start_update()
        if reasons:
            self.messagebox.showinfo(self.words.render("Update my card"), self.words.render(joined("\n", reasons)))
        self.utility = None
        self._hint = None
        self.refresh()

    def _switch_mode(self):
        if self.wizard.saved.mode == "update":
            self._full_path()
        else:
            self._update_path()

    def _sidebar_clicked(self, step_id):
        self.utility = None
        self._hint = None
        if step_id in self.wizard.path() and not self.wizard.goto(step_id):
            info = STEP_BY_ID[step_id]
            self._hint = message(
                "Step {number} is locked. {reason}",
                number=self.wizard.number(step_id), reason=phrase(self.wizard.status(step_id).message))
        self.refresh()
        return "break"

    def _goto(self, step_id):
        """A "Change" link: jump to an earlier step."""
        self._sidebar_clicked(step_id)
        self._visible()[1][2].yview_moveto(0)

    def _side_focus(self, step_id, delta):
        path = self.wizard.path()
        if step_id in path:
            target = path[max(0, min(len(path) - 1, path.index(step_id) + delta))]
            self.side_rows[target]["parts"][0].focus_set()
        return "break"

    def _side_hover(self, step_id, inside):
        if step_id in self.tool_rows:
            self.tool_rows[step_id]["hover"] = inside
            self._paint_tool_row(step_id)
            return
        self.side_rows[step_id]["hover"] = inside
        self._paint_row(step_id)

    def _open_utility(self, key):
        self.utility = key
        self.refresh()
        self.utilities[key][2].yview_moveto(0)
        return "break"

    def _row_colours(self, current, hover):
        """(background, border) of a sidebar row: the current row is lifted to white with a hairline."""
        p = self.theme.palette
        if current:
            return p.raised, p.border_strong
        bg = p.hover if hover else p.surface
        return bg, bg

    def _paint_tool_row(self, key):
        p, f = self.theme.palette, self.theme.fonts
        row, bar, mark, title, status = self.tool_rows[key]["parts"]
        current = key == self.utility
        bg, edge = self._row_colours(current, self.tool_rows[key]["hover"])
        for widget in (row, bar, mark, title, status):
            widget.configure(background=bg)
        row.configure(highlightbackground=edge)
        title.configure(font=f["subheading"] if current else f["body"])
        canvas, size = mark, int(mark.cget("width"))
        canvas.delete("all")
        colour = p.accent if current else p.text_muted
        # A small picture frame: the screenshots tool.
        canvas.create_rectangle(3, 5, size - 4, size - 6, outline=colour, width=1.5)
        canvas.create_line(5, size - 8, 9, size - 12, 12, size - 9, size - 6, size - 13, fill=colour, width=1.2)

    def _visible(self):
        """(id, (frame, check, canvas)) of what the content area shows: a utility or the current step."""
        if self.utility is not None:
            return self.utility, self.utilities[self.utility]
        return self.wizard.current, self.panels[self._panel_key(self.wizard.current)]

    def _paint_row(self, step_id):
        p, f, w = self.theme.palette, self.theme.fonts, self.wizard
        row, bar, mark, title, status = self.side_rows[step_id]["parts"]
        st, info = w.status(step_id).status, STEP_BY_ID[step_id]
        current = step_id == w.current and self.utility is None
        bg, edge = self._row_colours(current, self.side_rows[step_id]["hover"])
        widgets = [row, bar, mark, title, status] + ([status.label, status.dot] if info.camera_visit else [])
        for widget in widgets:
            widget.configure(background=bg)
        row.configure(highlightbackground=edge)
        title.configure(font=f["subheading"] if current else f["body"],
                        foreground=p.text_disabled if st == BLOCKED and not current else p.text)
        self.draw_step_mark(mark, "current" if current and st not in (DONE, SKIPPED) else st, bg, w.number(step_id))

    def _next(self):
        self._hint = None
        w = self.wizard
        if w.is_last() and not w.next_blockers():
            w.next()  # records the step; there is no step after it
            self.refresh()
            self._finish()
            return
        w.next()
        self.refresh()

    def _skip(self):
        self._hint = None
        self.wizard.skip()
        self.refresh()

    def _finish(self):
        if self.wizard.saved.mode == "update":
            text = ("Your card has the new mod, and the app checked it.\n\n"
                    "Eject the card, put it in the camera and turn the camera on. If the camera freezes or "
                    "shows an error, take out the battery, then the card, and turn the camera on without the card.")
        elif self.wizard.test_mode:
            text = ("Thank you for testing on your camera.\n\n"
                    "If you sent a report, we’ll use it to decide which cameras get the mods next. You can come "
                    "back and send another one any time.")
        else:
            text = ("Setup is complete. Thank you for testing.\n\n"
                    "Next time, choose ‘Update my card’ to change your mods and put a new build on your card.")
        self.messagebox.showinfo(self.words.render("All done"), self.words.render(text))

    def _back(self):
        self._hint = None
        if self.utility is not None:
            self.utility = None  # back to the setup step that was open
        else:
            self.wizard.back()
        self.refresh()

    def _refresh_wizard(self):
        w = self.wizard
        path, current = w.path(), w.current
        if path != self._side_path:
            for info in STEPS:
                self.side_rows[info.id]["parts"][0].pack_forget()
            for label in self.group_labels.values():
                label.pack_forget()
            group = None
            for step_id in path:
                info = STEP_BY_ID[step_id]
                if info.group != group:
                    group = info.group
                    self.group_labels[group].pack(anchor="w", padx=S, pady=(M, XS))
                self.side_rows[step_id]["parts"][0].pack(fill="x")
            self._side_path = list(path)
        for step_id in path:
            self._paint_row(step_id)
        info = STEP_BY_ID[current]
        done = sum(w.status(step).status in (DONE, SKIPPED) for step in path)
        self._progress = done / len(path)
        if w.saved.mode == "update":
            self.words.configure(self.progress_label, text=message(
                "Updating your card: {done} of {total} done", done=done, total=len(path)))
        else:
            self.words.configure(self.progress_label, text=message(
                "Step {number} of {total}", number=w.number(current), total=w.total()))
        for label, step_id in self._eyebrows.values():
            self.words.configure(label, text=message("Step {number} of {total}", number=w.number(step_id),
                                                     total=w.total()))
        for step_id in (ROM, BOOTDISK):
            guide = w.guide_for(step_id)
            if step_id in self._why_labels:
                self.words.configure(self._why_labels[step_id], text=guide.why)
            if step_id in self._details_labels:
                details_label, extra = self._details_labels[step_id]
                self.words.configure(details_label, text=joined("\n\n", (t for t in (guide.details, extra) if t)))
        self._paint_progress()
        missing = w.one_time_done()
        if w.saved.mode == "update":
            self.words.configure(self.mode_label, text="Updating your card. The one-time steps are done.")
            self.words.configure(self.mode_link, text="Show all steps")
            self.mode_link.pack(anchor="w", padx=S, pady=(XS, 0), after=self.mode_label)
        else:
            self.words.configure(self.mode_label, text="Progress saves automatically.")
            self.words.configure(self.mode_link, text="Update my card instead")
            if missing:  # the short path needs the one-time steps
                self.mode_link.pack_forget()
            else:
                self.mode_link.pack(anchor="w", padx=S, pady=(XS, 0), after=self.mode_label)
        for key, (frame, _check, _canvas) in self.utilities.items():
            if key == self.utility:
                if not frame.winfo_manager():
                    frame.pack(fill="both", expand=True)
            elif frame.winfo_manager():
                frame.pack_forget()
        for key in self.tool_rows:
            self._paint_tool_row(key)
        shown = self._panel_key(current)
        for key, (frame, check, _canvas) in self.panels.items():
            if key == shown and self.utility is None:
                st = w.status(current)
                if check is not None:
                    if st.status in STEP_HEADLINES:
                        check.set(SUCCESS if st.status == DONE else NEUTRAL, st.message.removeprefix("Skipped: "))
                    else:
                        check.clear()
                if not frame.winfo_manager():
                    frame.pack(fill="both", expand=True)
            elif frame.winfo_manager():
                frame.pack_forget()
        if self.utility is None and w.can_skip():
            self.skip_button.grid(row=0, column=2, sticky="e", padx=(0, S))
        else:
            self.skip_button.grid_remove()
        if self.utility is not None:
            self.words.configure(self.toolbar_title, text="Tools")
            self.words.configure(self.back_button, state="normal", text="Back to setup")
            self.words.configure(self.next_button, state="disabled", text="Continue")
            self.words.configure(self.nav_note, text="")
        else:
            self.words.configure(self.toolbar_title, text=GROUPS[info.group])
            self.words.configure(self.back_button, state="normal" if path.index(current) > 0 else "disabled", text="Back")
            blockers = w.next_blockers()
            self.words.configure(self.next_button, state="disabled" if blockers else "normal",
                                 text="Finish" if w.is_last() else "Continue")
            self.words.configure(self.nav_note, text=self._hint or (blockers[0] if blockers else ""),
                                 style="Hint.Caption.TLabel" if self._hint else "Caption.TLabel")
        self._refresh_camera()
        self.bootdisk_var.set(w.saved.bootdisk in ("confirmed", "verified"))
        self.bootdisk_box.configure(state="normal" if not self._card_busy() and (self.bootdisk_ack.get() or
                                   self.bootdisk_var.get()) else "disabled")
        test_blocked = w.status(TEST).status == BLOCKED
        for i, (var, box) in enumerate(zip(self.test_vars, self.test_boxes)):
            var.set(i in w.saved.test_checked)
            box.configure(state="disabled" if test_blocked else "normal")
        self.words.configure(self.test_count, text=message("{checked} of {total}", checked=len(w.saved.test_checked),
                                                           total=len(TEST_CHECKLIST)))
        self._refresh_welcome()
        self._refresh_report()

    def _bind_scrolling(self):
        """Wheel and trackpad scrolling for the current step (not for logs or drop-downs)."""
        def target(event):
            widget = event.widget
            if not isinstance(widget, self.tk.Misc) or isinstance(widget, (self.tk.Text, self.ttk.Combobox)):
                return None
            if not str(widget).startswith(str(self.content)):
                return None
            canvas = self._visible()[1][2]
            first, last = canvas.yview()
            return canvas if (first, last) != (0.0, 1.0) else None

        def scroll(event, pixels):
            canvas = target(event)
            if canvas is not None and pixels:
                canvas.yview_scroll(int(pixels), "units")

        def wheel(event):
            delta = event.delta
            scroll(event, -delta * 0.4 if abs(delta) >= 120 else -delta * 8)

        def touchpad(event):
            dy = int(event.delta) & 0xFFFF
            scroll(event, -(dy - 0x10000 if dy >= 0x8000 else dy))
        def reveal(event):
            """Keyboard focus scrolls the focused control into view."""
            key, (_frame, _check, canvas) = self._visible()
            widget, inner = event.widget, self._inners.get(key)
            if inner is None or not isinstance(widget, self.tk.Misc) or not str(widget).startswith(str(inner) + "."):
                return
            total = max(1, inner.winfo_height())
            top, height = canvas.canvasy(0), canvas.winfo_height()
            y = widget.winfo_rooty() - inner.winfo_rooty()
            if y - M < top:
                canvas.yview_moveto(max(0, y - M) / total)
            elif y + widget.winfo_height() + M > top + height:
                canvas.yview_moveto((y + widget.winfo_height() + M - height) / total)
        self.root.bind_all("<FocusIn>", reveal, add="+")
        self.root.bind_all("<MouseWheel>", wheel, add="+")
        self.root.bind_all("<Button-4>", lambda e: scroll(e, -48), add="+")
        self.root.bind_all("<Button-5>", lambda e: scroll(e, 48), add="+")
        try:
            self.root.bind_all("<TouchpadScroll>", touchpad, add="+")  # Tk 9 trackpads
        except self.tk.TclError:
            pass

    def _background(self, work, done):
        """Run work() off the UI thread; done(result) runs back on it."""
        def target():
            try:
                result = work()
            except Exception as exc:  # surfaced to the person, never swallowed
                result = exc
            self.events.put((done, result))
        threading.Thread(target=target, daemon=True).start()

    def _cancel_poll(self, event):
        if event.widget is self.root and self._poll_timer is not None:
            self.root.after_cancel(self._poll_timer)
            self._poll_timer = None

    def _poll(self):
        """Deliver background results on the UI thread; a failing callback never stops the loop."""
        try:
            while True:
                try:
                    done, result = self.events.get_nowait()
                except queue.Empty:
                    break
                try:
                    done(result)
                except Exception:
                    traceback.print_exc()
                    try:
                        self._append_log("Internal error (details printed to the terminal):\n"
                                         + traceback.format_exc(limit=1))
                    except Exception:
                        pass
        finally:
            if self._poll_timer is not None:
                self._poll_timer = self.root.after(100, self._poll)

    # -- tabs ---------------------------------------------------------------

    def _rom_tab(self):
        tab = self._panel(ROM)
        host = self.ttk.Frame(tab)
        host.pack(fill="x", pady=(M, 0))
        self.rom_pages = {name: self.ttk.Frame(host) for name in ("prepare", "camera", "return", "file")}
        start = self.rom_pages["prepare"]
        self._text(start, "At your computer", "Subheading.TLabel", pady=(0, S))
        self._badge(start, GUIDE[ROM].card).pack(anchor="w")
        if self.prep.supported:
            self._text(start, "Back up your photos first. Insert a camera-formatted SDHC card into your Mac’s "
                       "built-in SD slot. Use FAT32 with at least 300 MiB free.")
        else:
            self._text(start, "Preparing a new card requires a Mac with a built-in SD slot. On this computer, "
                       "you can use an existing firmware copy or import one from a returned card.")
        selector = self.ttk.Frame(start)
        if self.prep.supported:
            selector.pack(fill="x")
        self.rom_find_button, self.rom_card_choice, self.rom_card_combo, self.rom_card_note = (
            self._cbasic_card_selector(selector))
        self.rom_prep_row = self.ttk.Frame(selector)
        self.rom_prep_button = self._button(self.rom_prep_row, "Prepare this card…",
            lambda: self._prepare_cbasic_card("dump", self.rom_guide_status), primary=True)

        saved_copy = self.words.widget(self.ttk.Button, start, text="I already have a firmware copy…", command=self._pick_rom,
                                     style="Link.TButton" if self.prep.supported else "Primary.TButton")
        saved_copy.pack(anchor="w", pady=(M, 0))
        self.words.widget(self.ttk.Button, start, text="I’m returning with a card from the camera", style="Link.TButton",
                        command=lambda: self._rom_page("return")).pack(anchor="w")
        help_box = self.ttk.Frame(start)
        help_toggle = self.words.widget(self.ttk.Button, start, text="▸  Which SD card can I use?", style="Toggle.TButton")
        help_toggle.pack(anchor="w", pady=(M, 0))

        def toggle_card_help():
            if help_box.winfo_manager():
                help_box.pack_forget()
                self.words.configure(help_toggle, text="▸  Which SD card can I use?")
            else:
                help_box.pack(fill="x")
                self.words.configure(help_toggle, text="▾  Which SD card can I use?")

        help_toggle.configure(command=toggle_card_help)
        self._text(help_box, "For a fresh copy, use a card formatted in the camera, without the mod file "
                   "AUTOEXEC.BIN or boot markers. A USB reader cannot prepare it. If you already have a "
                   "firmware copy on this computer, you can choose that file without a card.")
        self.rom_stage_button = self._button(self._buttons(help_box, pady=(XS, 0)),
            "Use a card already marked for scripts…",
            lambda: self._stage_cbasic_folder("dump", self.rom_guide_status))

        camera = self.rom_pages["camera"]
        self._text(camera, "At your camera", "Subheading.TLabel", pady=(0, S))
        self._list(camera, CAMERA_CARD_CHECKLIST, numbered=True)
        self._button(self._buttons(camera), "I’ve returned the card to my computer",
                     lambda: self._rom_page("return"), primary=True)

        returned = self.rom_pages["return"]
        self._text(returned, "Back at your computer", "Subheading.TLabel", pady=(0, S))
        self.rom_return_note = self._text(returned, "Choose the SD card in the folder picker. The Assistant will find the firmware "
                   "copy, save it on this computer and verify it.")
        self.rom_import_button = self._button(self._buttons(returned), "Import and check firmware copy…",
                                             self._import_rom_from_card, primary=True)
        self._button(self._buttons(returned), "Review camera instructions", lambda: self._rom_page("camera"))

        file = self.rom_pages["file"]
        self.rom_result_title = self._text(file, "", "Subheading.TLabel", pady=(0, S))
        self.rom_var = self.tk.StringVar()
        self._field(file, "Local firmware file", self.rom_var, [("Choose a different file…", self._pick_rom)])
        self.rom_status = StatusLine(self, file)
        for page in (camera, returned, file):
            self._button(self._buttons(page, pady=(S, 0)), "Back to firmware copy options",
                         lambda: self._rom_page("prepare"))
        self.rom_cbasic_busy = Busy(self, tab)
        self.rom_guide_status = Callout(self, tab)

    def _rom_page(self, page):
        if self._card_busy():
            return
        self.wizard.saved.rom_page = page
        self.wizard.save()
        self.rom_guide_status.clear()
        self.refresh()
        self.panels[ROM][2].yview_moveto(0)

    def _features_tab(self):
        """One flat tick-list: each mod is its own row. XPan, the screenshot button and the recording sounds
        combine freely (with XPan unticked the extras build without it); custom sounds is a separate build,
        so ticking it unticks the others and the other way round."""
        tab = self._panel(FEATURES)
        ttk, tk, s = self.ttk, self.tk, self.state
        manifest = s.manifest
        box = self._list_box(tab, pady=(M, 0))
        self.profile_rows, self.option_widgets, self.input_widgets = {}, {}, {}
        self.profile_checks = {}
        self._last_choice = {}

        def row_head(row, label, description, command):
            head = ttk.Frame(row, style="Row.TFrame")
            head.pack(fill="x")
            var = tk.BooleanVar(value=False)
            check = self.words.widget(ttk.Checkbutton, head, text=label, variable=var, style="Row.Strong.TCheckbutton",
                                      command=command)
            check.pack(side="left")
            status = self.words.widget(ttk.Label, head, text="", style="Row.Caption.TLabel")
            status.pack(side="right")
            self.wrap(self.words.widget(ttk.Label, row, text=description, style="Row.Caption.TLabel", justify="left"),
                      CARD_INSET + 26).pack(anchor="w", padx=(26, 0))
            return head, var, check, status

        def profile_row(profile_id):
            view = manifest.profiles[profile_id]
            label, description = PROFILE_TEXT.get(profile_id, (view.label, view.description))
            row = self._list_row(box, padding=(M, 14))
            _head, var, check, status = row_head(row, label, description,
                                                 lambda pid=profile_id: self._tick_profile(pid))
            self.profile_rows[profile_id] = (var, row, status)
            self.profile_checks[profile_id] = check
            return row

        profile_row(XPAN)
        for option_id in dict.fromkeys(o for o in OPTION_ORDER + tuple(manifest.options) if o in manifest.options):
            option = manifest.options[option_id]
            label, description = OPTION_TEXT.get(option_id, (option.label, option.description))
            row = self._list_row(box, padding=(M, 14))
            head, var, check, status = row_head(row, label, description,
                                                lambda oid=option_id: self._tick_option(oid))
            choices = [c for c in option.choices if c.value != option.default]
            combo = None
            if len(choices) > 1:
                width = max(8, max(len(self.words.render(CHOICE_TEXT.get(c.value, c.label))) for c in choices))
                combo = ttk.Combobox(head, state="readonly", width=width)
                combo.pack(side="left", padx=(S, 0))
                combo.bind("<<ComboboxSelected>>", lambda _e, oid=option_id: self._choose_option(oid))
            self.option_widgets[option_id] = (check, var, combo, status, choices)
        row = profile_row(CUSTOM_SOUNDS)
        for input_id, policy in manifest.profiles[CUSTOM_SOUNDS].inputs:
            if policy != "required":
                continue
            spec = manifest.inputs[input_id]
            i_row = ttk.Frame(row, style="Row.TFrame")
            self.words.widget(ttk.Label, i_row, text=spec.label, style="Row.TLabel").pack(anchor="w")
            field = ttk.Frame(i_row, style="Row.TFrame")
            field.pack(fill="x", pady=(XS, 0))
            i_var = tk.StringVar()
            ttk.Entry(field, textvariable=i_var, state="readonly", style="Mono.TEntry", width=12,
                      font=self.theme.fonts["mono"]).pack(side="left", fill="x", expand=True)
            button = self.words.widget(ttk.Button, field, text="Choose…", command=lambda i=input_id: self._pick_wav(i))
            button.pack(side="left", padx=(S, 0))
            status = StatusLine(self, i_row, pady=(XS, 0), row=True, inset=CARD_INSET + 26)
            self.input_widgets[input_id] = (i_var, button, status, i_row)
        self._text(tab, "Custom sounds can’t be combined with the other mods. Ticking it unticks them, and the "
                   "other way round.", "Caption.TLabel", pady=(S, 0))
        self.wav_note = self._text(tab, "Sound files must be WAV, 48 kHz, mono, 16-bit PCM. They are used "
                                   "exactly as they are.", "Caption.TLabel", pady=(XS, 0))

    def _features_edited(self):
        self._new_output()
        self.wizard.features_changed()
        self.refresh()

    def _extras_on(self):
        """The extras (options) that are on in the current selection."""
        s = self.state
        return [oid for oid, option in s.manifest.options.items()
                if s.profile in option.profiles and s.options[oid] != option.default]

    def _ticked(self, key):
        """Whether a row shows ticked: XPan, custom sounds, or an extra (option id)."""
        s, none = self.state, self.wizard.saved.no_mods
        if none:
            return False
        if key in (XPAN, CUSTOM_SOUNDS):
            return s.profile == key
        return key in self._extras_on()

    def _apply_ticks(self, xpan, custom, extras):
        """Turn the ticked rows into a build: custom sounds alone; XPan with any extras; the extras alone;
        or nothing yet. ``extras`` maps each ticked extra to its choice. An extra the build cannot have goes."""
        s, manifest = self.state, self.state.manifest
        extras = {oid: v for oid, v in extras.items()
                  if (XPAN if xpan else EXTRAS) in manifest.options[oid].profiles}
        self.wizard.saved.no_mods = not (custom or xpan or extras)
        if custom:
            s.set_profile(CUSTOM_SOUNDS)
        elif xpan or extras:
            s.set_profile(XPAN if xpan else EXTRAS)
            for option_id, option in manifest.options.items():
                self._set_option(option_id, extras.get(option_id, option.default), edited=False)
        self._features_edited()

    def _current_ticks(self):
        extras = {oid: self.state.options[oid] for oid in self.option_widgets if self._ticked(oid)}
        return self._ticked(XPAN), self._ticked(CUSTOM_SOUNDS), extras

    def _tick_profile(self, profile_id):
        on = self.profile_rows[profile_id][0].get()
        xpan, custom, extras = self._current_ticks()
        if profile_id == CUSTOM_SOUNDS:
            # A separate build: ticking it unticks every other mod.
            self._apply_ticks(False, on, {}) if on else self._apply_ticks(xpan, False, extras)
        else:
            self._apply_ticks(on, False, extras)

    def _preferred_choice(self, option_id):
        """The choice a ticked extra starts with: the one used last, else a tested one, else the first."""
        _check, _var, _combo, _status, choices = self.option_widgets[option_id]
        last = self._last_choice.get(option_id)
        if last in (c.value for c in choices):
            return last
        return next((c.value for c in choices if c.status == "private-lab-verified"), choices[0].value)

    def _tick_option(self, option_id):
        on = self.option_widgets[option_id][1].get()
        xpan, _custom, extras = self._current_ticks()
        if on:
            extras[option_id] = self._preferred_choice(option_id)
            profiles = self.state.manifest.options[option_id].profiles
            xpan = XPAN in profiles and (xpan or EXTRAS not in profiles)
        else:
            extras.pop(option_id, None)
        self._apply_ticks(xpan, False, extras)

    def _choose_option(self, option_id):
        _check, _var, combo, _status, choices = self.option_widgets[option_id]
        value = choices[combo.current()].value
        self._last_choice[option_id] = value
        if self._ticked(option_id):
            self._set_option(option_id, value)
        else:
            self.refresh()

    def _set_option(self, option_id, value, edited=True):
        try:
            self.state.set_option(option_id, value)
        except ValueError as exc:
            self.messagebox.showerror(self.words.render("Option not available"), self.words.render(error_text(exc)))
        if value != self.state.manifest.options[option_id].default:
            self._last_choice[option_id] = value
        if edited:
            self._features_edited()

    def _status_text(self, status_id):
        tested = status_id == "private-lab-verified"
        return STATUS_SHORT.get(status_id, ""), "Row.Caption.TLabel" if tested else "Row.Warning.Caption.TLabel"

    def _refresh_features(self):
        s, manifest = self.state, self.state.manifest
        xpan = self._ticked(XPAN)
        for profile_id, (var, _row, status) in self.profile_rows.items():
            var.set(self._ticked(profile_id))
            text, style = self._status_text(manifest.profiles[profile_id].status)
            self.words.configure(status, text=text, style=style)
        for option_id, (check, var, combo, status, choices) in self.option_widgets.items():
            on = self._ticked(option_id)
            var.set(on)
            shown = s.options[option_id] if on else self._preferred_choice(option_id)
            choice = next(c for c in choices if c.value == shown)
            if combo is not None:
                combo.configure(values=[self.words.render(CHOICE_TEXT.get(c.value, c.label)) for c in choices],
                                state="readonly")
                combo.current(choices.index(choice))
            # Without XPan the extras are another build: a choice counts as tested only if that build is too.
            build_status = manifest.profiles[EXTRAS].status
            status_id = choice.status if xpan or not on or build_status == "private-lab-verified" else build_status
            text, style = self._status_text(status_id)
            self.words.configure(status, text=text, style=style)
        any_wav = False
        for view in s.input_views():
            var, button, status, row = self.input_widgets[view.id]
            shown = view.enabled and not self.wizard.saved.no_mods
            if shown and not row.winfo_manager():
                row.pack(fill="x", padx=(26, 0), pady=(M, 0))
            elif not shown and row.winfo_manager():
                row.pack_forget()
            any_wav = any_wav or shown
            var.set(str(view.path or ""))
            if shown:
                status.show_check(view.check)
        if any_wav:
            self.wav_note.pack(anchor="w", fill="x", pady=(XS, 0))
        else:
            self.wav_note.pack_forget()
        # An untested camera sees what the mods are, but none is built for it yet.
        untested = self.wizard.test_mode
        rows = [(self.profile_checks[pid], None, status) for pid, (_v, _r, status) in self.profile_rows.items()]
        rows += [(check, combo, status) for check, _v, combo, status, _c in self.option_widgets.values()]
        for check, combo, status in rows:
            check.state(["disabled"] if untested else ["!disabled"])
            if combo is not None:
                combo.configure(state="disabled" if untested else "readonly")
            if untested:
                self.words.configure(status, text="Not built for your camera yet", style="Row.Warning.Caption.TLabel")

    def _build_tab(self):
        tab = self._panel(BUILD)
        ttk = self.ttk
        head = ttk.Frame(tab)
        head.pack(fill="x", pady=(M, S))
        self.words.widget(ttk.Label, head, text="In your mod", style="Section.TLabel").pack(side="left")
        self.words.widget(ttk.Button, head, text="Change", style="Link.TButton", cursor="hand2",
                          command=lambda: self._goto(FEATURES)).pack(side="right")
        self.mod_list = self._list_box(tab)
        self._mod_rows = None

        # The compiler is checked by itself; it only takes space here when it needs the person.
        self.tc_slot = Slot(ttk, tab, pady=(L, 0))
        self.tc_frame = ttk.Frame(self.tc_slot.frame)
        self._text(self.tc_frame, "Compiler", "Section.TLabel", pady=(0, 0))
        self.tc_status = StatusLine(self, self.tc_frame)
        self.tc_install = ttk.Frame(self.tc_frame)
        included = bundle.included_toolchain()
        if included:
            self._text(self.tc_install, "The compiler included with the app didn’t pass its check. Install the "
                       "app again, or choose the bin folder of another GNU Arm 15.2.1 installation.")
        else:
            self._text(self.tc_install, "The app needs the free GNU Arm 15.2.1 compiler. Download it, unpack it "
                       "anywhere (for example a ‘tools’ folder in your home folder), then choose its bin folder.")
            self.words.widget(ttk.Button, self.tc_install, text="Open the download page  ↗", style="Link.TButton",
                              cursor="hand2", command=lambda: webbrowser.open(checks.TOOLCHAIN_RELEASES_URL)).pack(
                anchor="w", pady=(S, 0))
        self.tc_var = self.tk.StringVar()
        self.tc_fields = ttk.Frame(self.tc_frame)
        self.tc_fields.pack(fill="x")
        self._field(self.tc_fields, "Compiler’s bin folder", self.tc_var, [
            ("Choose bin folder…", self._pick_toolchain),
            ("Use included compiler" if included else "Look again", lambda: self._detect_toolchain(explicit=True))])

        self.out_var = self.tk.StringVar()
        self.blockers = Callout(self, tab)
        row = self._buttons(tab, pady=(L, 0))
        self.build_button = self._button(row, "Build my mod", self._build, primary=True)
        self.build_busy = Busy(self, tab)
        self.result = Callout(self, tab)
        self.log_toggle = self.words.widget(ttk.Button, tab, text="▸  Build log", style="Toggle.TButton", cursor="hand2",
                                            command=lambda: self._show_log(not self.log_box.winfo_manager()))
        self.log_toggle.pack(anchor="w", pady=(L, 0))
        self.log_slot = Slot(ttk, tab, fill="both", pady=(XS, 0))
        self.log, self.log_box = self._textbox(self.log_slot.frame, height=10, pady=(0, 0))
        self.log_box.pack_forget()
        destination = self._disclosure(tab, "Build folder")
        self._field(destination, "Save the next build in", self.out_var, [("Change…", self._pick_output)])

        note = self._aside_note(BUILD, "Your build")
        self.build_tech = self._aside_text(note, "Nothing built yet.")
        self.memory_slot = Slot(ttk, note, pady=(S, 0))
        self.memory = ttk.Frame(self.memory_slot.frame)
        self._aside_text(self.memory, "Canon memory left after this build", pady=(0, 0))
        self.gauge = ttk.Progressbar(self.memory, maximum=100, style="Accent.Horizontal.TProgressbar")
        self.gauge.pack(fill="x", pady=(XS, 0))
        self.open_out = self._aside_link(note, "Show the build folder", lambda: open_path(self.summary.output_dir))
        self.open_contents = self._aside_link(note, "What’s in this build",
                                              lambda: open_path(self.summary.output_dir / runner.CONTENTS_NAME))
        for link in (self.open_out, self.open_contents):
            link.configure(state="disabled")

    def _refresh_mod_list(self):
        """The "In your mod" rows: what the next build contains, in the picker's words."""
        s, manifest = self.state, self.state.manifest
        rows = []
        if self.wizard.saved.no_mods:
            rows.append(("Nothing chosen yet", ""))
        else:
            if s.profile != EXTRAS:
                rows.append((PROFILE_TEXT.get(s.profile, (manifest.profiles[s.profile].label,))[0], "On"))
            for option_id in self.option_widgets:
                option = manifest.options[option_id]
                if s.profile in option.profiles and s.options[option_id] != option.default:
                    choice = next(c for c in option.choices if c.value == s.options[option_id])
                    rows.append((OPTION_TEXT.get(option_id, (option.label,))[0], CHOICE_TEXT.get(choice.value, choice.label)))
            for view in s.input_views():
                if view.enabled:
                    rows.append((view.label, view.path.name if view.path else "Not chosen yet"))
        key = (tuple(rows), self.words.language)
        if key == self._mod_rows:
            return
        self._mod_rows = key
        for child in self.mod_list.winfo_children():
            for widget in (child, *child.winfo_children()):
                self.words.labels.pop(widget, None)
            child.destroy()
        for name, value in rows:
            row = self._list_row(self.mod_list, padding=(M, 10))
            self.words.widget(self.ttk.Label, row, text=name, style="Row.Muted.TLabel").pack(side="left")
            if value:
                self.words.widget(self.ttk.Label, row, text=value, style="Row.Strong.TLabel").pack(side="right")

    def _show_log(self, show: bool):
        """The build log is folded away; it opens on request and when a build fails."""
        if show:
            self.log_box.pack(in_=self.log_slot.frame, fill="both", expand=True)
        else:
            self.log_slot.hide(self.log_box)
        self.words.configure(self.log_toggle, text="▾  Build log" if show else "▸  Build log")

    def _card_panel(self):
        """Get the photo card ready (boot markers) and put the mod on it: one step, two parts."""
        tab = self._panel(CARD, extra_details=EXPLAIN)
        ttk = self.ttk
        self._section(tab, "Before you start", pady=(M, S))
        self._list(tab, GUIDE[CARD].todo[:3], numbered=True)

        self._section(tab, "1.  Get the card ready", pady=(XL, S), strong=True)
        self.prep_done_slot = Slot(ttk, tab)
        self.prep_done = ttk.Frame(self.prep_done_slot.frame)
        self.prep_done_line = StatusLine(self, self.prep_done, pady=(0, 0))
        self.words.widget(ttk.Button, self.prep_done, text="Get another card ready", style="Link.TButton",
                          cursor="hand2", command=lambda: (self.wizard.set_card_prepared(None), self.refresh())).pack(
            anchor="w", pady=(XS, 0))
        self.prep_area_slot = Slot(ttk, tab)
        area = self.prep_area = ttk.Frame(self.prep_area_slot.frame)
        self._text(area, "SD card", "Caption.TLabel", pady=(0, XS))
        row = ttk.Frame(area)
        row.pack(fill="x")
        self.prep_find = self.words.widget(ttk.Button, row, text="Look for cards", command=self._prep_find)
        self.prep_find.pack(side="left")
        self.prep_choice = self.tk.StringVar()
        self.prep_combo = ttk.Combobox(row, textvariable=self.prep_choice, state="disabled", width=40)
        self.prep_combo.pack(side="left", padx=(S, 0), fill="x", expand=True)
        self.prep_combo.bind("<<ComboboxSelected>>", lambda _e: self._select_card(self.prep_combo))
        self.prep_details = self._text(area, "", "Muted.TLabel", full=True)
        buttons = self._buttons(area)
        self.prep_button = self._button(buttons, "Get this card ready", lambda: self._prep_run("mark"), primary=True)
        self.prep_busy = Busy(self, area)
        self.prep_blockers = self._text(area, "", "Caption.TLabel", full=True)
        self.words.widget(ttk.Button, area, text="My card is already ready", style="Link.TButton", cursor="hand2",
                          command=lambda: (self.wizard.set_card_prepared("elsewhere"), self.refresh())).pack(
            anchor="w", pady=(M, 0))
        self.prep_title = Callout(self, tab)
        self.prep_log_slot = Slot(ttk, tab, pady=(S, 0))
        self.prep_log, self.prep_log_box = self._textbox(self.prep_log_slot.frame, height=8, pady=(0, 0))
        self.prep_log_box.pack_forget()

        self._section(tab, "2.  Put the mod on the card", pady=(XL, S), strong=True)
        self.copy_hint = self._text(tab, "", "Caption.TLabel", pady=(0, 0))
        self.card_var = self.tk.StringVar()
        self._field(tab, "Card folder", self.card_var, [("Choose card folder…", self._pick_card)], pady=(S, 0))
        self.card_report = Callout(self, tab)
        self.card_confirm = self.tk.BooleanVar(value=False)
        self.card_confirm_slot = Slot(ttk, tab, pady=(M, 0))  # shown only when there are warnings
        self.card_confirm_box = self.words.widget(ttk.Checkbutton,
            self.card_confirm_slot.frame, variable=self.card_confirm, command=self.refresh,
            text="I have checked the warnings above and this really is my camera card.")
        row = self._buttons(tab)
        self.copy_button = self._button(row, "Put the mod on the card", self._copy, primary=True)
        self.copy_busy = Busy(self, tab)
        self.copy_result = Callout(self, tab)

        undo = self._aside_note(CARD, "You can undo this", "The app saves a backup of the card’s start-up area "
                                "each time it gets a card ready.")
        self.prep_undo = self._aside_link(undo, "Undo the last change", lambda: self._prep_run("undo"))
        self.prep_restore = self._aside_link(undo, "Restore from a backup…", lambda: self._prep_run("restore"))
        self._aside_note(CARD, "Formatting the card", "Format only in the camera, after you copy your photos. "
                         "Formatting erases the card and removes what lets it start the mod: get it ready again "
                         "afterwards.")
        self._aside_note(CARD, "Already has the mod?", "Choose the same card. Only the mod is updated; your "
                         "photos stay on the card.")

    def _card_busy(self) -> bool:
        return bool(self.cbasic_busy or self.prep.busy or self.prep.session is not None or self.copying)

    def _selected_rom_args(self) -> tuple[str, dict[str, str | None]]:
        options = {
            oid: (self.state.options[oid] if self.state.manifest.option_availability(self.state.profile, oid)[0] else None)
            for oid in self.state.manifest.options
        }
        return self.state.profile, options

    @staticmethod
    def _refused_cards(cards):
        rows = (message("{whole_id} ({model}): {reason}", whole_id=c.whole_id,
                        model=c.model or c.bus or "?", reason=phrase(c.refusals[0])) for c in cards)
        return message("Not offered: {cards}", cards=joined("; ", rows))

    def _refresh_cbasic(self):
        p = self.prep
        accepted = p.accepted
        busy = self._card_busy()
        values = [self.words.render(c.summary()) for c in accepted]
        selected_text = self.words.render(p.selected.summary()) if p.selected else ""
        lines: list[str] = []
        unsuitable = p.selected and (p.selected.filesystem != "FAT32" or
                                     (p.selected.disk_bytes or 0) >= layout.SDHC_MAX_SECTORS * layout.SECTOR)
        if p.selected:
            lines.append(message('Selected: {card}', card=phrase(p.selected.summary())))
            if unsuitable:
                lines.append("Note: guided Canon Basic requires a FAT32 SDHC card (up to 32 GB); "
                             "SDXC / exFAT cards are untested and refused.")
        elif p.searched and not accepted:
            lines.append(p.error or "No usable SD card found. Check the card is in the built-in SD slot and search again.")
        elif p.searched:
            lines.append("Choose your FAT32 SDHC card above.")
        elif not p.supported:
            lines.append("Preparing raw SCRIPT sectors is offered on macOS only; use 'Stage ... on folder' "
                         "if your card already has SCRIPT.")
        else:
            lines.append("Click 'Find SD cards' to locate your FAT32 SDHC card (up to 32 GB).")
        if p.refused:
            lines.append(self._refused_cards(p.refused))
        note = joined("\n", lines)
        for find_btn, choice, combo, note_label in (
            (self.rom_find_button, self.rom_card_choice, self.rom_card_combo, self.rom_card_note),
            (self.bd_find_button, self.bd_card_choice, self.bd_card_combo, self.bd_card_note),
        ):
            find_btn.configure(state="disabled" if busy else "normal")
            combo.configure(values=values, state="readonly" if accepted and not busy else "disabled")
            choice.set(selected_text)
            self.words.configure(note_label, text=note)

        self.words.configure(self.rom_card_note, text=note if p.searched or p.selected else "")
        if accepted:
            self.rom_card_combo.pack(side="left", padx=(S, 0), fill="x", expand=True)
        else:
            self.rom_card_combo.pack_forget()
        self.words.configure(self.rom_find_button, style="TButton" if p.selected else "Primary.TButton",
                                       text="Search again" if p.searched else "Find my SD card")
        if p.selected and not unsuitable:
            self.rom_prep_row.pack(fill="x", pady=(S, 0))
        else:
            self.rom_prep_row.pack_forget()
        for name, frame in self.rom_pages.items():
            if name == self.wizard.saved.rom_page:
                if not frame.winfo_manager():
                    frame.pack(fill="x")
            else:
                frame.pack_forget()
        can_raw = p.supported and p.selected is not None and not unsuitable and not busy
        self.rom_prep_button.configure(state="normal" if can_raw else "disabled")
        self.rom_stage_button.configure(state="normal" if not busy else "disabled")
        self.rom_import_button.configure(state="normal" if not busy else "disabled")
        test_mode = self.wizard.test_mode
        self.words.configure(
            self.rom_return_note,
            text=(
                "Choose the SD card in the folder picker. The Assistant will look for a gang1NN.bin firmware "
                "copy, save it on this computer without checking it, and remove the script files from the card. "
                "If your camera used another filename, go back and choose it with ‘I already have a firmware copy…’."
                if test_mode
                else "Choose the SD card in the folder picker. The Assistant will find the firmware "
                     "copy, save it on this computer and verify it."
            ),
        )
        self.words.configure(
            self.rom_import_button,
            text="Import firmware copy (not checked)…" if test_mode else "Import and check firmware copy…",
        )
        self.words.configure(
            self.bootdisk_ack_box,
            text=(
                "I understand this is permanent, turning it off is untested, there are no mods for my camera "
                "yet, and the app cannot verify the result."
                if test_mode
                else "I understand this changes a permanent camera setting and there is no official way back."
            ),
        )
        self.words.configure(
            self.bd_verify_note,
            text=(
                "Insert the returned card and choose its folder. The Assistant saves the returned firmware copy, "
                "removes the script files, and compares it with your earlier copy if you have one. It cannot "
                "verify whether card startup is enabled on this camera."
                if test_mode
                else "Insert the returned card and choose its folder. The Assistant reads the files "
                     "from the camera to check whether card startup is enabled."
            ),
        )
        self.words.configure(
            self.bd_verify_card_button,
            text="Import returned card (not verified)…" if test_mode else "Check the returned card…",
        )
        self.words.configure(
            self.bd_verify_file_button,
            text="Compare an existing firmware copy…" if test_mode else "Check an existing firmware copy…",
        )
        self.words.configure(
            self.bd_complete_note,
            text=(
                "Returned firmware copy saved. The app cannot verify whether card startup is enabled on this camera."
                if test_mode and self.wizard.saved.bootdisk == "unverified"
                else "You marked card startup as done. The app did not verify it on this camera."
                if test_mode
                else "Camera startup is enabled. Continue to choose your features."
            ),
        )
        page = self.wizard.saved.bootdisk_page
        if page == "auto":
            page = "complete" if self.wizard.status(BOOTDISK).status == DONE else "setup"
        elif page.startswith("camera_"):
            self.words.configure(self.bd_camera_title, text="At your camera · disable card startup" if page == "camera_disable" else
                                 "At your camera · enable card startup")
            page = "camera"
        for name, frame in self.bd_pages.items():
            if name == page:
                if not frame.winfo_manager():
                    frame.pack(fill="x", before=self.bd_cbasic_busy.slot.frame)
            else:
                frame.pack_forget()
        ack = self.bootdisk_ack.get()
        self.bd_find_button.configure(state="normal" if ack and not busy else "disabled",
                                      style="TButton" if p.selected else "Primary.TButton")
        if not p.searched:
            self.words.configure(self.bd_card_note, text="")
        if accepted:
            self.bd_card_combo.pack(side="left", padx=(S, 0), fill="x", expand=True)
        else:
            self.bd_card_combo.pack_forget()
        if p.selected and not unsuitable:
            self.bd_enable_button.pack(side="left")
        else:
            self.bd_enable_button.pack_forget()
        self.bd_enable_button.configure(state="normal" if (ack and can_raw) else "disabled")
        self.bd_disable_button.configure(state="normal" if (ack and can_raw) else "disabled")
        self.bd_stage_button.configure(state="normal" if (ack and not busy) else "disabled")
        self.bd_verify_card_button.configure(state="normal" if not busy else "disabled")
        self.bd_verify_file_button.configure(state="normal" if not busy else "disabled")
        self.rom_cbasic_busy.set((self.cbasic_busy or p.busy) if self.wizard.current == ROM else None)
        self.bd_cbasic_busy.set(self.cbasic_busy if self.wizard.current == BOOTDISK else None)

    @staticmethod
    def _set_cbasic_status(callout: Callout, text: str, kind: str = NEUTRAL):
        if text.strip():
            callout.set(kind, *lines_of(text))
        else:
            callout.clear()

    @staticmethod
    def _cbasic_task_label(task: str) -> str:
        return {
            "dump": "SaveAllRomImageToFile() (read-only ROM dump)",
            "enable_bootdisk": "EnableBootDisk() + SaveAllRomImageToFile()",
            "disable_bootdisk": "DisableBootDisk() + SaveAllRomImageToFile()",
        }[task]

    def _default_card_initialdir(self) -> str:
        if self.prep.selected and self.prep.selected.mount_point:
            return self.prep.selected.mount_point
        return "/Volumes" if sys.platform == "darwin" else str(Path.home())

    def _prepare_cbasic_card(self, task: str, status_callout: Callout):
        if self._card_busy():
            self._set_cbasic_status(status_callout, "Wait for the current card operation to finish.", WARNING)
            return
        if not self.prep.supported:
            self._set_cbasic_status(status_callout, "Preparing raw SCRIPT sectors is offered on macOS only.", DANGER)
            return
        cand = self.prep.selected
        if cand is None:
            self._set_cbasic_status(status_callout, "Click 'Find SD cards' and choose your FAT32 SDHC card first.", WARNING)
            return
        if task == "disable_bootdisk":
            disable_prompt = (
                "DisableBootDisk() has NEVER been run on real camera hardware, and on your camera it may not "
                "exist, may do nothing, or may behave differently.\n\n"
                "Only proceed if you accept the risk of testing this on your camera. Continue?"
                if self.wizard.test_mode
                else "DisableBootDisk() (0xE0B38D74) is the stock inverse in the R5 2.2.1 ROM, "
                "but it has NEVER been run on real camera hardware yet.\n\n"
                "Only proceed if you accept the risk of testing this on your camera. Continue?"
            )
            if not self.messagebox.askokcancel(
                self.words.render("Disable BootDisk (hardware-untested)"),
                self.words.render(disable_prompt),
                icon="warning",
            ):
                return

        self._read_cbasic_card(cand, task, status_callout)

    def _ask_retry_verification(self, report):
        prompt = joined("\n", [
            report.title, *report.lines, "",
            "Retry verification on this card? The assistant will read the boot sectors again without writing them.",
        ])
        return self.messagebox.askretrycancel(self.words.render("Retry verification"), self.words.render(prompt),
                                              icon="warning")

    def _read_cbasic_card(self, cand, task, status_callout, *, verify_only=False):
        if self._card_busy() or self.prep.selected != cand or (task != "dump" and not self.bootdisk_ack.get()):
            return
        ops = card_devices.MacOps()
        self.cbasic_busy = "Reading card and checking FAT32 SDHC layout (macOS asks for your password)..."
        self._set_cbasic_status(status_callout, self.cbasic_busy, INFO)
        self.refresh()

        def failed(error):
            self.cbasic_busy = None
            self._set_cbasic_status(status_callout, message("Card preparation stopped\n{session}", session=error), DANGER)
            self.refresh()
            self.messagebox.showerror(self.words.render("Canon Basic card preparation"), self.words.render(error_text(error)))

        def read_done(session):
            if isinstance(session, Exception):
                failed(session)
                return
            if session.needs_write:
                c = session.snapshot.candidate
                sectors = ", ".join(str(w.sector) for w in session.plan.writes)
                prompt = joined("\n\n", [
                    message('Prepare {card} for Canon Basic?', card=c.label()),
                    message('{model}, {whole_id}.', model=c.model, whole_id=c.whole_id),
                    message(
                        "This writes the Canon Basic SCRIPT marker at FAT32 boot sector byte 496 (sector(s) {sectors}, "
                        "{size:,} bytes), then stages script.req and extend.m for {task}.",
                        sectors=sectors, size=len(session.plan.writes) * 512,
                        task=phrase(self._cbasic_task_label(task))),
                    "Nothing else on the card is changed. macOS will ask for your administrator password.",
                    message('Backup of the card as it is now: {backup}', backup=session.backup.folder),
                ])
                if not self.messagebox.askokcancel(self.words.render("Prepare Canon Basic card"), self.words.render(prompt), icon="warning"):
                    self.cbasic_busy = "Mounting the card again..."
                    self.refresh()
                    self._background(lambda: card_flow.cancel(session, ops), lambda r: self._cbasic_cancelled(r, status_callout))
                    return
                self.cbasic_busy = "Writing SCRIPT marker and verifying (macOS asks for your password)..."
                self._set_cbasic_status(status_callout, self.cbasic_busy, INFO)
                self.refresh()

                self._background(lambda: card_flow.write(session, ops), lambda r: checked(r, session))
            else:
                checked(session.report, session)

        def checked(report, session):
            if isinstance(report, Exception):
                failed(report)
                return
            lines = [report.title, *report.lines]
            if not report.ok:
                self.cbasic_busy = None
                msg = joined("\n", lines)
                self._set_cbasic_status(status_callout, msg, DANGER)
                self.refresh()
                if report.retryable:
                    if self._ask_retry_verification(report):
                        self._read_cbasic_card(cand, task, status_callout, verify_only=True)
                else:
                    self.messagebox.showerror(self.words.render("Canon Basic card preparation"), self.words.render(msg))
                return

            def mounted(refreshed):
                if (isinstance(refreshed, Exception) or not refreshed.mounted
                        or not card_devices.same_card(session.snapshot.candidate, refreshed)):
                    self.cbasic_busy = None
                    lines.append("Could not confirm the selected card’s mount folder. No script files were staged.")
                    if isinstance(refreshed, Exception):
                        lines.append(error_text(refreshed))
                    msg = joined("\n", lines)
                    self._set_cbasic_status(status_callout, msg, DANGER)
                    self.refresh()
                    self.messagebox.showerror(self.words.render("Canon Basic card preparation"), self.words.render(msg))
                    return
                self._stage_cbasic_folder_impl(Path(refreshed.mount_point), task, status_callout,
                                               backup_dir=session.backup.folder, prefix_lines=lines)

            # Either the original selection or the raw read may have lacked mounted volume details.
            self._background(lambda: ops.refresh(cand), mounted)

        self._background(lambda: card_flow.start(cand, ops, self.prep.backup_root, kind="script",
                                                verify_only=verify_only), read_done)

    def _cbasic_cancelled(self, report, status_callout: Callout):
        self.cbasic_busy = None
        lines = ["Cancelled. Nothing was written."]
        if not isinstance(report, Exception) and report is not None:
            lines = [report.title] + report.lines
        self._set_cbasic_status(status_callout, joined("\n", lines), WARNING)
        self.refresh()

    def _stage_cbasic_folder(self, task: str, status_callout: Callout):
        if self._card_busy():
            self._set_cbasic_status(status_callout, "Wait for the current card operation to finish.", WARNING)
            return
        if task == "disable_bootdisk" and not self.messagebox.askokcancel(
            self.words.render("Disable BootDisk (hardware-untested)"),
            self.words.render(
                "DisableBootDisk() has NEVER been run on real camera hardware, and on your camera it may not "
                "exist, may do nothing, or may behave differently. Continue?"
                if self.wizard.test_mode
                else "DisableBootDisk() (0xE0B38D74) has NEVER been run on real camera hardware yet. Continue?"
            ),
            icon="warning",
        ):
            return
        folder = self.filedialog.askdirectory(
            title=self.words.render("Choose the FAT32 SDHC card's top folder (must already have SCRIPT)"),
            initialdir=self._default_card_initialdir(),
        )
        if not folder:
            return
        backup_dir = self.prep.backup_root / f"cbasic-{task}-{datetime.now().strftime('%Y%m%d-%H%M%S')}"
        self._stage_cbasic_folder_impl(Path(folder), task, status_callout, backup_dir=backup_dir)

    def _stage_cbasic_folder_impl(self, folder: Path, task: str, status_callout: Callout, *,
                                  backup_dir: Path, prefix_lines: list[str] | tuple[str, ...] = ()):
        try:
            info = card.inspect_card(folder)
        except OSError as exc:
            self.cbasic_busy = None
            self._set_cbasic_status(status_callout, message(
                "Could not inspect {folder}\n{exc}",
                folder=folder, exc=exc), DANGER)
            self.refresh()
            return
        if info.errors:
            self.cbasic_busy = None
            msg = joined(" ", info.errors)
            self._set_cbasic_status(status_callout, message('Card refused\n{msg}', msg=phrase(msg)), DANGER)
            self.refresh()
            self.messagebox.showerror(self.words.render("Card refused"), self.words.render(msg))
            return
        if info.existing is not None:
            self.cbasic_busy = None
            msg = message(
                "{name} is on this card. Remove or back up AUTOEXEC.BIN first so a BootDisk-enabled camera starts "
                "normal Canon firmware for Canon Basic.",
                name=info.existing.name)
            self._set_cbasic_status(status_callout, message('AUTOEXEC.BIN present\n{msg}', msg=phrase(msg)), DANGER)
            self.refresh()
            self.messagebox.showerror(self.words.render("AUTOEXEC.BIN present"), self.words.render(msg))
            return
        if info.warnings and not self.messagebox.askokcancel(
            self.words.render("Confirm card folder"),
            self.words.render(joined("\n\n", [joined("\n", info.warnings), "Stage script.req and extend.m in this folder anyway?"])),
            icon="warning",
        ):
            self.cbasic_busy = None
            self._set_cbasic_status(status_callout, "Staging cancelled.", WARNING)
            self.refresh()
            return

        self.cbasic_busy = "Staging script.req and extend.m..."
        self._set_cbasic_status(status_callout, self.cbasic_busy, INFO)
        self.refresh()

        def done(staged):
            self.cbasic_busy = None
            if isinstance(staged, Exception):
                self._set_cbasic_status(status_callout, message(
                    "Could not stage files\n{staged}",
                    staged=staged), DANGER)
                self.refresh()
                self.messagebox.showerror(self.words.render("Staging failed"), self.words.render(error_text(staged)))
                return
            mode_key = "dump" if task == "dump" else "bootdisk"
            self.cbasic_baselines[mode_key] = (staged.card_root, staged.baseline_gang1)
            if task == "dump":
                self._rom_page("camera")
                self._set_cbasic_status(status_callout, joined("\n", list(prefix_lines) + staged.messages), SUCCESS)
                return
            self._bootdisk_page("camera_disable" if task == "disable_bootdisk" else "camera_enable")
            self._set_cbasic_status(status_callout, joined("\n", list(prefix_lines) + staged.messages), SUCCESS)

        exact_size = not self.wizard.test_mode
        self._background(
            lambda: cbasic.stage_script_files(
                info.root, task, backup_dir, confirmed_warnings=info.warnings, exact_size=exact_size
            ),
            done,
        )

    def _import_rom_from_card(self):
        self._collect_from_returned_card("rom", self.rom_guide_status)

    def _verify_bootdisk_card(self):
        self._collect_from_returned_card("bootdisk", self.bootdisk_guide_status)

    def _collect_from_returned_card(self, mode: str, status_callout: Callout):
        if self._card_busy():
            self._set_cbasic_status(status_callout, "Wait for the current card operation to finish.", WARNING)
            return
        folder = self.filedialog.askdirectory(
            title=self.words.render("Choose the returned SD card folder"),
            initialdir=self._default_card_initialdir(),
        )
        if not folder:
            return
        resolved = Path(folder).resolve()
        mode_key = "dump" if mode == "rom" else "bootdisk"
        baseline_entry = self.cbasic_baselines.get(mode_key)
        if baseline_entry and baseline_entry[0] == resolved:
            baseline_gang1, require_new = baseline_entry[1], True
        else:
            baseline_gang1, require_new = None, False
        before_rom = None
        if mode == "bootdisk" and self.state.rom_path is not None and self.state.rom_path.is_file():
            before_rom = self.state.rom_path
        test_mode = self.wizard.test_mode
        profile, options = self._selected_rom_args()
        backup_dir = self.prep.backup_root / f"cbasic-returned-{datetime.now().strftime('%Y%m%d-%H%M%S')}"

        self.cbasic_busy = (
            "Reading firmware copy from the card..."
            if test_mode
            else "Reading and verifying gang1NN.bin from the card..."
        )
        self._set_cbasic_status(status_callout, self.cbasic_busy, INFO)
        self.refresh()

        def done(returned):
            self.cbasic_busy = None
            if isinstance(returned, Exception):
                self._set_cbasic_status(status_callout, message(
                    "Verification failed\n{returned}",
                    returned=returned), DANGER)
                self.refresh()
                self.messagebox.showerror(self.words.render("ROM dump / BootInfo check"), self.words.render(error_text(returned)))
                return
            if test_mode != self.wizard.test_mode:
                self.refresh()
                return
            self.cbasic_baselines.pop(mode_key, None)
            if test_mode:
                if mode == "rom":
                    self.state.set_rom(returned.local_path)
                    self.wizard.saved.rom_page = "file"
                    self.wizard.save()
                    kind = SUCCESS
                    dialog_title = "Firmware copy saved (not checked)"
                else:
                    self.wizard.saved.bootdisk_page = "auto"
                    self.wizard.set_bootdisk("unverified", rom_path=returned.local_path, rom_sha256=returned.sha256)
                    if self.state.rom_path is None:
                        self.state.set_rom(returned.local_path)
                    kind = WARNING
                    dialog_title = "Firmware copy saved (not verified)"
            elif mode == "rom":
                self.state.set_rom(returned.local_path)
                self.wizard.saved.rom_page = "file"
                self.wizard.save()
                if returned.bootinfo.state == "enabled":
                    self.wizard.saved.bootdisk_page = "auto"
                    self.wizard.set_bootdisk("verified", rom_path=returned.local_path, rom_sha256=returned.sha256)
                kind = SUCCESS
                dialog_title = "ROM dump verified"
            else:
                self.wizard.saved.bootdisk_page = "auto"
                if returned.bootinfo.state == "enabled":
                    self.wizard.set_bootdisk("verified", rom_path=returned.local_path, rom_sha256=returned.sha256)
                    if self.state.rom_path is None:
                        self.state.set_rom(returned.local_path)
                    kind = SUCCESS
                else:
                    self.wizard.set_bootdisk("disabled")
                    kind = WARNING
                dialog_title = "ROM dump verified"
            text = joined("\n", returned.messages)
            self._set_cbasic_status(status_callout, text, kind)
            self.refresh()
            self.messagebox.showinfo(self.words.render(dialog_title), self.words.render(text))

        self._background(
            lambda: cbasic.collect_returned_dump(
                resolved,
                cbasic.DEFAULT_DUMP_ROOT,
                baseline_gang1=baseline_gang1,
                require_new=require_new,
                before_rom=before_rom,
                profile=profile,
                options=options,
                clean_scripts=True,
                backup_dir=backup_dir,
                strict_target=not test_mode,
                check_bootdisk=(mode == "bootdisk"),
            ),
            done,
        )

    def _verify_bootdisk_file(self):
        if self._card_busy():
            return
        test_mode = self.wizard.test_mode
        target: Path | None = None
        if self.state.rom_path is not None and self.state.rom_path.is_file():
            choice = self.messagebox.askyesnocancel(
                self.words.render("Compare firmware copy" if test_mode else "Verify BootDisk from ROM"),
                self.words.render(message(
                    "Use the firmware copy already selected in Step 2?\n\n{rom_path}\n\n"
                    "Yes = use Step 2’s copy\nNo = choose another copy to compare against Step 2’s copy"
                    if test_mode
                    else "Check the ROM dump already selected in Step 2?\n\n{rom_path}\n\n"
                         "Yes = check Step 2's ROM\nNo = choose another ROM file",
                    rom_path=self.state.rom_path)),
            )
            if choice is None:
                return
            if choice:
                target = self.state.rom_path
        if target is None:
            picked = self.filedialog.askopenfilename(title=self.words.render(
                "Choose a firmware copy (e.g. gang101.bin)"
                if test_mode
                else "Choose a 64 MiB ROM dump (e.g. gang101.bin)"
            ))
            if not picked:
                return
            target = Path(picked)

        before_path = None
        if self.state.rom_path is not None and self.state.rom_path.is_file() and target != self.state.rom_path:
            before_path = self.state.rom_path
        profile, options = self._selected_rom_args()
        self.cbasic_busy = "Checking the camera startup setting…"
        self._set_cbasic_status(self.bootdisk_guide_status, self.cbasic_busy, INFO)
        self.refresh()

        def done(result):
            self.cbasic_busy = None
            if isinstance(result, Exception):
                self.refresh()
                self._set_cbasic_status(self.bootdisk_guide_status, message(
                    "Check failed\n{result}",
                    result=result), DANGER)
                return
            if test_mode != self.wizard.test_mode:
                self.refresh()
                return
            if not result.ok:
                self._set_cbasic_status(self.bootdisk_guide_status, message(
                    "ROM refused\n{message}",
                    message=phrase(result.message)), DANGER)
                self.refresh()
                return
            self.wizard.saved.bootdisk_page = "auto"
            state_value = result.facts.get("boot_disk_state")
            if state_value == "unverified":
                self.wizard.set_bootdisk("unverified", rom_path=target, rom_sha256=result.facts["rom_sha256"])
                self._set_cbasic_status(
                    self.bootdisk_guide_status,
                    message("Card startup not verified\n{message}", message=phrase(result.message)),
                    WARNING,
                )
            elif state_value == "enabled":
                self.wizard.set_bootdisk("verified", rom_path=target, rom_sha256=result.facts["rom_sha256"])
                self._set_cbasic_status(self.bootdisk_guide_status, message(
                    "BootDisk enabled\n{message}",
                    message=phrase(result.message)), SUCCESS)
            else:
                self.wizard.set_bootdisk("disabled")
                self._set_cbasic_status(
                    self.bootdisk_guide_status,
                    message(
                        "BootDisk disabled\n{message} Enable BootDisk on the camera before running autoexec.bin.",
                        message=phrase(result.message)),
                    WARNING,
                )
            self.refresh()

        self._background(
            (lambda: checks.check_bootinfo_untested(target, before_path=before_path))
            if test_mode
            else (lambda: checks.check_bootinfo(target, before_path=before_path, profile=profile, options=options)),
            done,
        )

    def _refresh_prep(self):
        p = self.prep
        accepted = p.accepted
        busy = self._card_busy()
        self.prep_combo.configure(values=[self.words.render(c.summary()) for c in accepted],
                                  state="readonly" if accepted and not busy else "disabled")
        self.prep_choice.set(self.words.render(p.selected.summary()) if p.selected else "")
        lines = p.selected.details() if p.selected else []
        if p.searched and not accepted:
            lines.append(p.error or "No usable SD card found. Check the card is in the built-in SD slot and search again.")
        if p.refused:
            lines.append(self._refused_cards(p.refused))
        self.words.configure(self.prep_details, text=joined("\n", lines))
        self.prep_details.pack_configure(pady=(S, 0) if lines else (0, 0))
        blocked = p.blockers() + ([message(
            "Wait: {cbasic_busy}",
            cbasic_busy=phrase(self.cbasic_busy))] if self.cbasic_busy else [])
        if p.selected:
            self.prep_button.pack(side="left")
        else:
            self.prep_button.pack_forget()
        if accepted:
            self.prep_combo.pack(side="left", padx=(S, 0), fill="x", expand=True)
        else:
            self.prep_combo.pack_forget()
        self.prep_find.configure(state="disabled" if busy else "normal",
                                 style="TButton" if p.selected else "Primary.TButton")
        for button in (self.prep_button, self.prep_undo, self.prep_restore):
            button.configure(state="disabled" if blocked else "normal")
        self.prep_busy.set(p.busy)
        self.words.configure(self.prep_blockers, text="" if not blocked else message(
            "Next:\n{steps}",
            steps=bullets(blocked)))
        if p.error:
            self.prep_title.set(DANGER, p.error)
            body = []
        elif p.report:
            self.prep_title.set(SUCCESS if p.report.ok else DANGER, p.report.title)
            body = p.report.lines
        else:
            self.prep_title.clear()
            body = []
        self._set_text(self.prep_log, joined("\n", body))
        if body:
            self.prep_log_slot.show(self.prep_log_box)
        else:
            self.prep_log_slot.hide(self.prep_log_box)

    def _prep_find(self):
        if self._card_busy():
            return
        self.prep.busy = "Looking for SD cards..."
        self.refresh()

        def done(result):
            self.prep.busy = None
            if isinstance(result, Exception):
                self.prep.set_candidates([])
                self.prep.error = message('Could not list cards: {result}', result=result)
            else:
                self.prep.set_candidates(result)
            self.refresh()
        self._background(card_devices.enumerate_candidates, done)

    def _prep_run(self, kind):
        """Prepare ("mark"), Undo ("undo": the latest backup) or Restore ("restore": a chosen backup)."""
        p = self.prep
        if p.blockers() or self.cbasic_busy:
            return
        cand, source = p.selected, None
        if kind == "undo":
            if card_flow.latest_backup(cand, p.backup_root) is None:  # early hint; the choice is made after the read
                p.failed(message(
                    "No backup of this card from before it was prepared was found in {backup_root}. Use 'Restore from a "
                    "chosen backup...' instead.",
                    backup_root=p.backup_root))
                self.refresh()
                return
            source = card_flow.LATEST
        elif kind == "restore":
            folder = self.filedialog.askdirectory(title=self.words.render("Choose a card backup folder (it contains manifest.json)"),
                                                  initialdir=str(p.backup_root))
            if not folder:
                return
            try:
                source = card_flow.load_backup(Path(folder))
            except card_flow.PrepFailure as exc:
                p.failed(error_text(exc))
                self.refresh()
                return
        self._read_prep_card(kind, cand, source)

    def _read_prep_card(self, kind, cand, source, *, verify_only=False):
        p = self.prep
        if p.blockers() or self.cbasic_busy or p.selected != cand:
            return
        self.wizard.set_card_prepared(None)
        token = p.begin("Reading the card and saving a backup (macOS asks for your password)...")
        ops = card_devices.MacOps()
        self.refresh()

        def read_done(result):
            if isinstance(result, Exception):
                p.failed(message("Not prepared: {result}" if kind == "mark" else "Not restored: {result}", result=result))
                self.refresh()
                return
            verdict = p.read_finished(token, result)
            if verdict == "stale":
                p.busy = "Mounting the card again..."
                self.refresh()
                self._background(lambda: card_flow.cancel(result, ops) if result.needs_write else None,
                                 lambda _r: (setattr(p, "busy", None), self.refresh()))
                return

            def finished(report, show):
                self._prep_finished(report, None, show=show, kind=kind)
                if isinstance(report, card_flow.Report) and report.retryable and self._ask_retry_verification(report):
                    self._read_prep_card(kind, cand, result.source, verify_only=True)

            if verdict == "done":
                finished(result.report, False)
                return
            self.refresh()
            title, text = p.confirmation()
            ok = self.messagebox.askokcancel(self.words.render(title), self.words.render(text), icon="warning")
            if not ok or not p.may_write(token, result):
                p.busy = "Mounting the card again..."
                p.session = None
                self.refresh()
                note = "Cancelled at the confirmation." if not ok else \
                    "The card or choice changed during the confirmation; nothing was written."
                self._background(lambda: card_flow.cancel(result, ops), lambda r: self._prep_finished(r, note))
                return
            p.begin_write(result)
            self.refresh()
            self._background(lambda: card_flow.write(result, ops),
                             lambda r: finished(r, True))
        self._background(lambda: card_flow.start(cand, ops, p.backup_root, restore_from=source,
                                                verify_only=verify_only), read_done)

    def _prep_finished(self, report, note, show=False, kind=None):
        if isinstance(report, Exception):  # write() and cancel() report instead of raising; be safe anyway
            report = card_flow.Report(False, "Card state unknown.", [f"{report}",
                                      "Read the card again (Prepare or Undo) before using it."])
        if kind == "mark" and report.ok:
            self.wizard.set_card_prepared("prepared")
        elif kind in ("undo", "restore") and report.ok:
            self.wizard.set_card_prepared(None)
        if note:
            report.lines.insert(0, note)
        self.prep.finished(report)
        self.refresh()
        if show and not report.retryable:
            self.messagebox.showinfo(self.words.render("Card preparation"), self.words.render(joined("\n", [report.title] + report.lines)))

    def _on_close(self):
        p = self.prep
        if self.shots.busy and not self.messagebox.askokcancel(
                self.words.render("Quit"), self.words.render("Screenshots are still being converted. Quit anyway? The card is not changed.")):
            return
        if (p.busy or self.cbasic_busy) and not self.messagebox.askokcancel(
                self.words.render("Quit"), self.words.render("A card operation is still running. Quitting now can leave the card unmounted. Quit anyway?")):
            return
        if p.session is not None:
            try:
                card_flow.cancel(p.session, card_devices.MacOps())
            except Exception:
                pass
        self.root.destroy()

    # -- refresh --------------------------------------------------------------

    def refresh(self):
        s = self.state
        self._refresh_wizard()
        self.rom_var.set(str(s.rom_path or ""))
        check = s.rom_check()
        self.rom_status.show_check(check)
        rom_title = (
            "Firmware copy saved (not checked)"
            if check.status == OK and (check.facts or {}).get("verified") is False
            else "Firmware copy verified" if check.status == OK
            else "Choose another firmware copy" if check.status == FAILED
            else "Checking your firmware copy…"
        )
        self.words.configure(self.rom_result_title, text=rom_title)
        self._refresh_features()
        self._refresh_mod_list()
        self.tc_var.set(str(s.toolchain_path or ""))
        compiler = s.toolchain_check().status
        if compiler in (OK, CHECKING) or self._detecting:
            self.tc_install.pack_forget()
        else:
            self.tc_install.pack(fill="x", before=self.tc_fields)
        if not self._detecting:
            self.tc_status.show_check(s.toolchain_check())
        (self.tc_slot.hide if compiler in (OK, CHECKING) and not self._detecting else self.tc_slot.show)(self.tc_frame)
        self.out_var.set(str(s.output_dir or ""))
        blockers = s.blockers()
        if blockers and not s.building:
            self.blockers.set(NEUTRAL, "Before you can build:", bullets(blockers))
        else:
            self.blockers.clear()
        self.build_button.configure(state="disabled" if blockers else "normal")
        self.words.configure(self.build_button, text="Build again" if self.wizard.status(BUILD).status == DONE
                             else "Build my mod")
        self.build_busy.set("Building... this usually takes under a minute." if s.building else None)
        prepared = self.wizard.saved.card_prepared is not None
        if prepared:
            self.prep_area_slot.hide(self.prep_area)
            self.prep_done_line.set(SUCCESS, "This card is ready for the mod." if self.wizard.saved.card_prepared ==
                                    "prepared" else "You said this card is already ready.")
            self.prep_done_slot.show(self.prep_done)
        else:
            self.prep_done_slot.hide(self.prep_done)
            self.prep_area_slot.show(self.prep_area)
        self.words.configure(self.copy_hint, text="" if prepared else "First get the card ready above.")
        ready_to_copy = self.summary is not None and self.card_info is not None and not self.card_info.errors \
            and (not self.card_info.warnings or self.card_confirm.get()) and not s.building and not self.copying \
            and not self.prep.blocks_copy and not self.cbasic_busy and prepared
        if self.card_info:
            self.copy_button.pack(side="left")
        else:
            self.copy_button.pack_forget()
        self.copy_button.configure(state="normal" if ready_to_copy else "disabled")
        warned = bool(self.card_info and self.card_info.warnings)
        self.card_confirm_box.configure(state="normal" if warned else "disabled")
        (self.card_confirm_slot.show if warned else self.card_confirm_slot.hide)(self.card_confirm_box)
        self.copy_busy.set("Copying..." if self.copying else None)
        self._refresh_cbasic()
        self._refresh_prep()
        self._refresh_shots()
        for what, input_id in s.needs_check():
            self._start_check(what, input_id)
        self._offer_prepared_card()

    def _start_check(self, what, input_id=None, *, fallback_toolchain=None):
        s = self.state
        key = s.begin(what, input_id)
        if what == "rom":
            rom, profile, options, strict = key
            work = (
                (lambda: checks.check_rom(Path(rom), profile=profile, options=dict(options)))
                if strict
                else (lambda: checks.check_rom_untested(Path(rom)))
            )
        elif what == "toolchain":
            work = lambda: checks.check_toolchain(Path(key[0]))
        else:
            work = lambda: checks.check_wav(Path(key[0]))

        def done(result):
            if isinstance(result, Exception):
                result = checks.CheckResult(False, message('Check failed: {result}', result=result))
            applied = s.finish(what, key, result.ok, result.message, result.facts, input_id=input_id)
            if applied and not result.ok and fallback_toolchain is not None:
                # A saved override is no longer usable. The normal refresh checks the included compiler.
                s.set_toolchain(fallback_toolchain)
                self.wizard.save()
            self.refresh()
        self._background(work, done)

    # -- actions --------------------------------------------------------------

    def _pick_rom(self):
        if self._card_busy():
            return
        path = self.filedialog.askopenfilename(title=self.words.render("Choose your camera’s firmware copy (ROM dump)"))
        if path:
            self.state.set_rom(Path(path))
            self._rom_page("file")

    def _new_output(self):
        """A fresh, selection-named folder in the same parent (the builder needs a new folder each time)."""
        parent = self.state.output_dir.parent if self.state.output_dir else bundle.builds_root(ROOT)
        name = default_output_dir(self.state.profile, self.state.options, self.state.manifest).name
        self.state.set_output_dir(parent / name)

    def _pick_wav(self, input_id):
        path = self.filedialog.askopenfilename(title=self.words.render(self.state.manifest.inputs[input_id].label),
                                               filetypes=[(self.words.render("WAV audio"), "*.wav *.WAV"),
                                                          (self.words.render("All files"), "*")])
        if path:
            self.state.set_input(input_id, Path(path))
            self.wizard.features_changed()
            self.refresh()

    def _pick_toolchain(self):
        path = self.filedialog.askdirectory(title=self.words.render("Choose the toolchain's bin folder (contains arm-none-eabi-gcc)"))
        if path:
            self.state.set_toolchain(Path(path))
            self.wizard.save()
            self.refresh()

    def _detect_toolchain(self, explicit=False):
        included = bundle.included_toolchain()
        if included:
            saved = self.state.toolchain_path
            selected = included if explicit or saved is None else saved
            self.state.set_toolchain(selected)
            if explicit:
                self.wizard.save()
            self._start_check("toolchain", fallback_toolchain=included if selected != included else None)
            self.refresh()
            return
        self._detecting = True
        self.tc_status.set(BUSY, "Looking for an installed GNU Arm 15.2.1 toolchain...")

        def done(result):
            self._detecting = False
            self.refresh()
            if isinstance(result, Exception):
                self.tc_status.set(DANGER, message('Detection failed: {result}', result=result))
                return
            path, check, notes = result
            if path is None:
                headline = ("No GNU Arm 15.2.1 toolchain found. Download and unpack the compiler, "
                            "then choose its bin folder.")
                self.tc_status.set(DANGER, joined("\n", [headline, *notes]))
                return
            self.state.offer_detected_toolchain(path, check.message, check.facts, explicit=explicit)
            self.refresh()
        self._background(checks.detect_toolchain, done)

    def _pick_output(self):
        parent = self.filedialog.askdirectory(title=self.words.render("Choose where to create the new output folder"))
        if parent:
            name = default_output_dir(self.state.profile, self.state.options, self.state.manifest).name
            self.state.set_output_dir(Path(parent) / name)
            self.refresh()

    def _append_log(self, line):
        self.log.configure(state="normal")
        self.log.insert("end", line + "\n")
        self.log.see("end")
        self.log.configure(state="disabled")

    def _build(self):
        s = self.state
        argv = s.build_argv()
        out = s.output_dir
        s.building = True
        self.summary = None
        self.result.clear()
        self.memory_slot.hide(self.memory)
        self.gauge.configure(value=0)
        self._set_text(self.log, "")
        self._append_log("python3 tools/build.py " + " ".join(argv))
        self.refresh()

        def on_line(line):
            self.events.put((self._append_log, line))

        def done(outcome):
            s.building = False
            if isinstance(outcome, Exception):
                self.result.set(DANGER, "Build could not run", error_text(outcome))
                self._show_log(True)
            elif not outcome.ok:
                self.result.set(DANGER, "Build refused or failed", outcome.error_text())
                self._show_log(True)
            else:
                self._built(out)
            self._new_output()
            self.refresh()
        self._background(lambda: runner.run_build(argv, out, on_line), done)

    def _built(self, out):
        try:
            summary = runner.summarize(out)
            contents = runner.write_contents(summary, self.state.manifest)
        except (OSError, ValueError, KeyError) as exc:
            self.result.set(DANGER, "Build finished but its record could not be read", error_text(exc))
            return
        self.summary = summary
        self.wizard.set_build(summary if summary.sha256_matches_build_json else None,
                              note=None if summary.sha256_matches_build_json else "The build does not match build.json.")
        matches = summary.sha256_matches_build_json
        match = "matches build.json" if matches else "DOES NOT MATCH build.json"
        self.result.set(SUCCESS if matches else DANGER,
                        "Your mod is ready" if matches else "Built, but autoexec.bin DOES NOT MATCH build.json",
                        "Built and double-checked on this computer. Nothing was uploaded." if matches else
                        "Build again. If this happens again, please report it.")
        self.words.configure(self.build_tech, text=message(
            "File: {autoexec}\nSHA-256: {sha256} ({match})\n{memory}\nWhat’s in this build: {contents}",
            autoexec=summary.autoexec.name, sha256=summary.sha256, match=phrase(match),
            memory=phrase(runner.memory_line(summary)), contents=contents.name))
        self.gauge.configure(value=100 * summary.remaining_heap / summary.heap_pool)
        self.memory_slot.show(self.memory)
        self.open_out.configure(state="normal")
        self.open_contents.configure(state="normal")
        self._append_log(runner.contents_text(summary, self.state.manifest))

    def _offer_prepared_card(self):
        """Once the card is ready, choose its folder for the copy if it is mounted and nothing is chosen."""
        if self.utility is not None or self.wizard.current != CARD or self.card_var.get() or self._card_busy() \
                or self.wizard.saved.card_prepared is None:
            return
        mount = self.prep.selected.mount_point if self.prep.selected else None
        if mount and Path(mount).is_dir():
            self._inspect_card_folder(mount)

    def _pick_card(self):
        path = self.filedialog.askdirectory(title=self.words.render("Choose the card's top folder"), initialdir=self._default_card_initialdir())
        if path:
            self._inspect_card_folder(path)

    def _inspect_card_folder(self, path):
        self.card_var.set(path)
        self.card_confirm.set(False)
        self.card_info = None
        self.card_report.set(BUSY, "Looking at the card...")
        self.refresh()
        self._background(lambda: card.inspect_card(Path(path)), lambda info: self._card_inspected(path, info))

    def _card_inspected(self, path, info):
        if self.card_var.get() != path:
            return  # another folder was chosen meanwhile
        if isinstance(info, Exception):
            self.card_report.set(DANGER, "Could not look at the card", error_text(info))
            return
        self.card_info = info
        lines = [message('Folder: {root}', root=info.root)]
        if info.total_bytes is not None:
            lines.append(message('Drive size: {size:,.1f} GB', size=info.total_bytes / 1000 ** 3))
        lines.append("DCIM folder: found" if info.has_dcim else "DCIM folder: not found")
        lines.append(message(
            "Existing autoexec.bin: {name}",
            name=info.existing.name) if info.existing else "Existing autoexec.bin: none")
        lines += [message(
            "REFUSED: {reason}",
            reason=phrase(e)) for e in info.errors] + [message(
            "Warning: {reason}",
            reason=phrase(w)) for w in info.warnings]
        if self.summary is None:
            lines.append("Build your mod first (step 5).")
        if info.errors:
            kind, headline = DANGER, "This folder is refused"
        elif info.warnings:
            kind, headline = WARNING, "Check the warnings before you copy"
        else:
            kind, headline = NEUTRAL, "Card checked"
        self.card_report.set(kind, headline, joined("\n", lines))
        self.refresh()

    def _copy(self):
        summary, info = self.summary, self.card_info
        backups = summary.output_dir / "card-backup"
        if not self.messagebox.askokcancel(
            self.words.render("Put the mod on the card"),
            self.words.render(message(
                "Put the mod on {root}?\n\nYour photos and videos stay on the card. If it already has the mod, "
                "the old copy is saved to {backups} first.",
                root=info.root, backups=backups)),
        ):
            return
        if self.prep.blocks_copy or self.cbasic_busy:
            return  # a card preparation step is running or waiting for confirmation
        confirmed = list(info.warnings) if self.card_confirm.get() else []
        self.copying = self.prep.copying = True
        self.copy_result.clear()
        self.refresh()

        def done(result):
            self.copying = self.prep.copying = False
            if isinstance(result, (card.CardError, OSError)):
                self.copy_result.set(DANGER, "Not copied", error_text(result))
            elif isinstance(result, Exception):
                self.copy_result.set(DANGER, "Copy failed unexpectedly", error_text(result))
            else:
                self.copy_result.set(SUCCESS, "The mod is on the card and was checked. Eject the card before you "
                                              "take it out.", joined("\n", result.messages))
                try:
                    self.wizard.set_copied(result.sha256)
                except ValueError:
                    pass  # a newer build replaced the one that was copied
                self.messagebox.showinfo(self.words.render("Done"), self.words.render(joined("\n\n", result.messages)))
            self.refresh()
        screenshot = summary.options.get("screenshot", "off") != "off"
        self._background(lambda: card.copy_to_card(summary.autoexec, summary.sha256, info.root, backups,
                                                   confirmed_warnings=confirmed, screenshot_folder=screenshot), done)

    # -- screenshots (a utility, not a setup step) ---------------------------------------

    def _screenshots_panel(self):
        tab = self._panel(shots.SCREENSHOTS, utility=True)
        Callout(self, tab, pady=(S, 0)).set(INFO, "Where these files come from", shots.LAB_NOTE)
        self.shots_src_var = self.tk.StringVar()
        self._field(tab, "Screenshots from (the card's top folder, DCIM, or an R5SHOTS folder)", self.shots_src_var,
                    [("Choose card or folder…", self._pick_shots_source)], pady=(L, 0))
        self.shots_src_status = StatusLine(self, tab)
        self.shots_out_var = self.tk.StringVar()
        self._field(tab, "Save the PNG files in (on this computer)", self.shots_out_var,
                    [("Change…", self._pick_shots_output)])
        self.shots_out_status = StatusLine(self, tab)
        row = self._buttons(tab, pady=(L, 0))
        self.shots_button = self._button(row, "Convert to PNG", self._convert_shots, primary=True)
        self.shots_open = self._button(row, "Open output folder", lambda: open_path(self.shots.output_dir))
        self.shots_busy = Busy(self, tab)
        self.shots_blockers = self._text(tab, "", "Caption.TLabel", full=True)
        self.shots_result = Callout(self, tab)
        self.shots_log_slot = Slot(self.ttk, tab, pady=(S, 0))
        self.shots_log, self.shots_log_box = self._textbox(self.shots_log_slot.frame, height=8, pady=(0, 0))
        self.shots_log_box.pack_forget()

    def _refresh_shots(self):
        st = self.shots
        src = st.source
        self.shots_src_var.set(str(src.picked) if src else "")
        if src is None:
            self.shots_src_status.set(NEUTRAL, "No folder chosen yet.")
        else:
            self.shots_src_status.set(SUCCESS if src.files else WARNING, src.describe())
        self.shots_out_var.set(str(st.output_dir))
        problem = st.output_problem()
        if problem:
            self.shots_out_status.set(DANGER, problem)
        elif st.output_dir.is_dir():
            self.shots_out_status.set(NEUTRAL, "This folder exists. Screenshots already converted into it are "
                                               "skipped; existing files are never overwritten.")
        else:
            self.shots_out_status.set(NEUTRAL, "A new folder. It is created when you convert.")
        blockers = st.blockers()
        self.shots_button.configure(state="disabled" if blockers else "normal")
        self.shots_open.configure(state="normal" if st.can_open_output() else "disabled")
        self.shots_busy.set(st.busy)
        shown = [b for b in blockers if b != problem and not (src and b == src.describe())] if not st.busy else []
        self.words.configure(self.shots_blockers, text=bullets(shown))
        self.shots_blockers.pack_configure(pady=(S, 0) if shown else (0, 0))
        report = st.report()
        if report is None:
            self.shots_result.clear()
            lines = []
        else:
            kind, headline, lines = report
            self.shots_result.set(kind, headline)
        self._set_text(self.shots_log, joined("\n", lines))
        if lines:
            self.shots_log_slot.show(self.shots_log_box)
        else:
            self.shots_log_slot.hide(self.shots_log_box)

    def _pick_shots_source(self):
        folder = self.filedialog.askdirectory(title=self.words.render("Choose the card's top folder, or a folder with screenshots"))
        if not folder:
            return
        self.shots.busy = "Looking for screenshots..."
        self.refresh()

        def done(result):
            self.shots.busy = None
            if isinstance(result, Exception):
                self.shots.set_source(shots.Source(Path(folder), None, (), False))
                self.shots.error = message('Could not look at {folder}: {result}', folder=folder, result=result)
            else:
                self.shots.set_source(result)
            self.refresh()
        self._background(lambda: shots.find_source(Path(folder)), done)

    def _pick_shots_output(self):
        folder = self.filedialog.askdirectory(title=self.words.render("Choose where to save the PNG files"))
        if folder:
            self.shots.set_output(Path(folder))
            self.refresh()

    def _convert_shots(self):
        st = self.shots
        if st.blockers():
            return
        source, out = st.begin()
        self.refresh()

        def progress(index, total, name):
            self.events.put((lambda _r: (st.progress(index, total, name), self._refresh_shots()), None))

        def done(result):
            st.finished(result)
            self.refresh()
        self._background(lambda: screenshots_mod.convert_folder(source.shots, out, picked=source.picked,
                                                                home=st.home, on_progress=progress), done)


def main() -> int:
    try:
        import tkinter as tk
        from tkinter import filedialog, font as tkfont, messagebox, ttk
    except ImportError:
        print(
            "This Python has no Tkinter, which R Mod Assistant needs.\n"
            "- macOS/Windows: the python.org installer includes it.\n"
            "- Homebrew Python: install the matching python-tk formula.\n"
            "- Linux: install your distribution's python3-tk package.\n"
            "The command-line builder (tools/build.py) works without it.",
            file=sys.stderr,
        )
        return 1
    app = App(tk, ttk, filedialog, messagebox, tkfont, welcome=True)
    app.root.mainloop()
    return 0


def _compiler_smoke(bin_dir: Path, work: Path) -> None:
    """Check the included GCC front end, assembler, linker and objcopy without camera inputs."""
    from toolchain import controlled_environment

    env = controlled_environment()
    # No globally installed Arm tools may satisfy a missing compiler component.
    env["PATH"] = str(bin_dir)
    source = work / "sum.c"
    source.write_text("unsigned sum(unsigned a, unsigned b) { return a + b; }\n", encoding="ascii")
    for tool, args in (
        ("gcc", ["-mcpu=cortex-a9", "-mthumb", "-ffreestanding", "-c", "sum.c", "-o", "sum.o"]),
        ("ld", ["-e", "sum", "sum.o", "-o", "sum.elf"]),
        ("objcopy", ["-O", "binary", "sum.elf", "sum.bin"]),
    ):
        exe = bin_dir / ("arm-none-eabi-" + tool + (".exe" if sys.platform == "win32" else ""))
        proc = subprocess.run([str(exe), *args], cwd=work, env=env, capture_output=True, text=True, timeout=60)
        if proc.returncode:
            raise ValueError(f"{exe.name} exited with {proc.returncode}: {proc.stderr.strip()}")
    if (work / "sum.bin").stat().st_size == 0:
        raise ValueError("objcopy produced an empty binary")


def self_test() -> int:
    """`--self-test`: build the window hidden, show every step in both appearances, then exit.

    Saved progress goes to a temporary folder (the person's own wizard.json is never
    read or written). The packaged window checks its included compiler and builds a
    standalone test program there. A checkout skips the external compiler search.
    Both modes also start the builder with arguments it must refuse.
    For CI and for checking a packaged app; prints one line per check."""
    import tempfile
    import tkinter as tk
    from tkinter import filedialog, font as tkfont, messagebox, ttk
    from gui import wizard as wizard_mod

    def check(ok, what):
        print(("ok    " if ok else "FAIL  ") + what, flush=True)
        if not ok:
            raise SystemExit(1)

    missing = [str(path) for path in DOCS.values() if not path.is_file()]
    check(not missing, "linked documents are present" + (f" (missing {', '.join(missing)})" if missing else ""))
    import toolchain
    try:
        toolchain.controlled_environment()  # the builder refuses to run with ambient build overrides
        refused = ""
    except ValueError as exc:
        refused = f" ({exc})"
    check(not refused, "the builder accepts this environment" + refused)
    saved_state, saved_detect = wizard_mod.DEFAULT_STATE_FILE, checks.detect_toolchain
    with tempfile.TemporaryDirectory() as tmp:
        wizard_mod.DEFAULT_STATE_FILE = Path(tmp) / "wizard.json"
        included = bundle.included_toolchain()
        if included is None:
            checks.detect_toolchain = lambda: (None, None, [])
        try:
            for appearance in ("light", "dark"):
                root = tk.Tk()
                root.withdraw()
                try:
                    app = App(tk, ttk, filedialog, messagebox, tkfont, root=root, appearance=appearance)
                    if included:
                        # Complete the startup check through the same callback as the event loop.
                        while app.state.toolchain_check().status == CHECKING:
                            done, result = app.events.get(timeout=120)
                            done(result)
                        verified = app.state.toolchain_check()
                        check(app.state.toolchain_path == included and verified.status == OK,
                              f"the build step accepts the included compiler ({verified.message})")
                        if appearance == "light":
                            _compiler_smoke(app.state.toolchain_path, Path(tmp))
                            check(True, "included compiler compiles, assembles, links and converts a standalone program")
                    for step in STEPS:
                        app.wizard.saved.current = step.id
                        app.refresh()
                        root.update_idletasks()
                        check(app.panels[step.id][0].winfo_manager() != "", f"{appearance}: step {step.id}")
                    app._open_utility(shots.SCREENSHOTS)
                    root.update_idletasks()
                    check(app.utilities[shots.SCREENSHOTS][0].winfo_manager() != "", f"{appearance}: screenshots")
                finally:
                    root.destroy()
            out = Path(tmp) / "out"
            outcome = runner.run_build(["--profile", "xpan-crop", "--rom", "r.bin", "--toolchain", "t",
                                        "--output", str(out), "--startup-wav", "a.wav"], out, lambda _line: None)
            check(outcome.returncode == 2 and "forbids --startup-wav" in outcome.error_text() and not out.exists(),
                  f"builder starts and refuses bad arguments ({' '.join(bundle.builder_command(runner.BUILD_PY))})")
        finally:
            wizard_mod.DEFAULT_STATE_FILE, checks.detect_toolchain = saved_state, saved_detect
    print("self-test passed", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
