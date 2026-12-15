"""Design tokens and the ttk style of R Mod Assistant.

The tokens (fonts, type scale, spacing, palettes, window sizes) are plain data with no
Tkinter import, so they can be tested headless and reused by a later PySide6 port.
``apply()`` turns them into ttk styles; the caller passes in the ``ttk`` and
font modules of the standard GUI toolkit, so this module never imports Tk itself.

Design rules the window follows:

- ink controls on warm off-white, lists with hairline dividers instead of boxed cards;
- one vermilion signal colour, used only for progress, camera visits, caution and
  keyboard focus; everything else is ink, greys and white;
- an 8-px spacing grid (4 px only for a label and the line it belongs to);
- body text wraps at about ``LINE_LENGTH`` characters, everything left-aligned;
- the platform's own UI font (SF Pro on macOS, Segoe UI on Windows, Cantarell, Ubuntu
  or DejaVu Sans on Linux), resolved at runtime with fallbacks.
"""
from __future__ import annotations

from dataclasses import dataclass, fields
from math import hypot
import os
import subprocess
import sys

# -- fonts ---------------------------------------------------------------------------

NATIVE = "<native>"  # the family Tk itself uses for TkDefaultFont / TkFixedFont

UI_FONTS = {
    # On macOS Tk's TkDefaultFont is the system font (.AppleSystemUIFont, SF Pro), which
    # font.families() does not list, so the native family comes first there.
    "darwin": (NATIVE, "SF Pro Text", "SF Pro", "Helvetica Neue", "Helvetica"),
    "win32": ("Segoe UI Variable Text", "Segoe UI", NATIVE, "Tahoma", "Arial"),
    "linux": ("Cantarell", "Ubuntu", "Noto Sans", "DejaVu Sans", "Liberation Sans", NATIVE),
}
MONO_FONTS = {
    "darwin": ("SF Mono", "Menlo", "Monaco", NATIVE),
    "win32": ("Cascadia Mono", "Consolas", "Courier New", NATIVE),
    "linux": ("DejaVu Sans Mono", "Ubuntu Mono", "Liberation Mono", "Noto Sans Mono", NATIVE),
}
LAST_RESORT = {"ui": "Helvetica", "mono": "Courier"}  # Tk maps these on every platform


@dataclass(frozen=True)
class TextStyle:
    size: int  # pixels at a 13-px body; scaled to the platform's own body size
    bold: bool = False
    mono: bool = False


BODY_PX = 13
TYPE_SCALE = {
    "heading": TextStyle(24, bold=True),     # the step's name
    "title": TextStyle(14, bold=True),       # the app's name in the sidebar
    "subheading": TextStyle(13, bold=True),  # "What you do", section names, callout headlines
    "body": TextStyle(13),
    "caption": TextStyle(12),                # statuses, hints, details
    "eyebrow": TextStyle(11),                # sidebar group names, small marks
    "mono": TextStyle(12, mono=True),        # paths, hashes, logs
}
MIN_FONT_PX = 9


def platform_key(platform: str | None = None) -> str:
    platform = sys.platform if platform is None else platform
    if platform == "darwin":
        return "darwin"
    if platform.startswith("win") or platform == "cygwin":
        return "win32"
    return "linux"


def resolve_family(candidates, available, native: str | None, last_resort: str) -> str:
    """The first candidate that is installed; ``NATIVE`` stands for Tk's own family."""
    installed = {name.lower(): name for name in available}
    for candidate in candidates:
        if candidate == NATIVE:
            if native:
                return native
            continue
        if candidate.lower() in installed:
            return installed[candidate.lower()]
    return native or last_resort


def native_px(size: int, scaling: float) -> float:
    """Tk font sizes are points when positive and pixels when negative."""
    if size < 0:
        return float(-size)
    if size == 0:
        return float(BODY_PX)
    return size * scaling


def font_px(token: str, base_px: float) -> int:
    """Pixel size of a type-scale token; never smaller than the platform's own body size."""
    scale = max(base_px, BODY_PX) / BODY_PX
    return max(MIN_FONT_PX, round(TYPE_SCALE[token].size * scale))


# -- spacing and layout ----------------------------------------------------------------

SPACE = {"xs": 4, "s": 8, "m": 16, "l": 24, "xl": 32, "xxl": 48}
LINE_LENGTH = 72          # characters per line of body text
SIDEBAR_WIDTH = 248
MAIN_COLUMN = 580         # the step's own column; the side notes sit to its right
ASIDE_WIDTH = 200
MIN_WINDOW = (640, 480)
SIDEBAR_MIN_WINDOW = (940, 700)
DEFAULT_WINDOW = (1180, 820)
BUTTON_PADDING = (16, 5)
FIELD_PADDING = (8, 6)

# -- colour ------------------------------------------------------------------------------


@dataclass(frozen=True)
class Palette:
    bg: str              # the step area
    surface: str         # sidebar, details, log and read-only fields
    hover: str           # hovered sidebar row and secondary button
    border: str
    border_strong: str   # field and button outlines
    text: str
    text_muted: str
    text_disabled: str
    accent: str          # primary buttons and checked controls
    accent_hover: str
    accent_pressed: str
    accent_subtle: str   # current step background, info callouts
    accent_text: str     # links and the step eyebrow on bg
    on_accent: str       # text on accent
    focus: str           # keyboard focus on neutral controls
    warning: str
    danger: str
    field: str
    selection: str
    raised: str          # lists, fields and the current sidebar row, lifted off bg
    signal: str          # vermilion fills: progress and the camera-visit dot (never text)


LIGHT = Palette(
    bg="#FAFAF9", surface="#F4F4F2", hover="#ECEBE8", border="#E7E6E3", border_strong="#D4D3CF",
    text="#18181B", text_muted="#52525B", text_disabled="#A1A1A6",
    accent="#18181B", accent_hover="#3F3F46", accent_pressed="#000000", accent_subtle="#FFFFFF",
    accent_text="#18181B", on_accent="#FFFFFF", focus="#D9480F",
    warning="#B93E0B", danger="#B42318", field="#FFFFFF", selection="#E7E6E3",
    raised="#FFFFFF", signal="#D9480F",
)
DARK = Palette(
    bg="#191918", surface="#20201F", hover="#2A2A28", border="#2F2F2C", border_strong="#46453F",
    text="#F4F4F2", text_muted="#A9A9A3", text_disabled="#6A6A64",
    accent="#F4F4F2", accent_hover="#FFFFFF", accent_pressed="#D6D6D1", accent_subtle="#2A2A28",
    accent_text="#F4F4F2", on_accent="#18181B", focus="#F07A45",
    warning="#F29B6B", danger="#F59A90", field="#20201F", selection="#3A3935",
    raised="#222221", signal="#E8642C",
)
PALETTES = {"light": LIGHT, "dark": DARK}

# Kinds of status a line, a callout or a sidebar mark can show.
NEUTRAL, INFO, SUCCESS, WARNING, DANGER, BUSY = "neutral", "info", "success", "warning", "danger", "busy"
KINDS = (NEUTRAL, INFO, SUCCESS, WARNING, DANGER, BUSY)
GLYPHS = {NEUTRAL: "•", INFO: "i", SUCCESS: "✓", WARNING: "!", DANGER: "!", BUSY: "…"}


def kind_colours(p: Palette, kind: str) -> tuple[str, str, str]:
    """(foreground, background, border) of a status kind: a white block with a hairline border;
    only caution and errors colour the headline."""
    fg = {NEUTRAL: p.text_muted, INFO: p.accent_text, SUCCESS: p.accent_text,
          WARNING: p.warning, DANGER: p.danger, BUSY: p.text_muted}[kind]
    return fg, p.raised, p.border


def _luminance(hex_colour: str) -> float:
    channels = [int(hex_colour[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    lin = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
    return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]


def contrast(a: str, b: str) -> float:
    """WCAG contrast ratio of two #RRGGBB colours."""
    hi, lo = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def palette_colours(p: Palette) -> dict[str, str]:
    return {f.name: getattr(p, f.name) for f in fields(p)}


# -- light or dark ----------------------------------------------------------------------

APPEARANCE_ENV = "R5_ASSISTANT_APPEARANCE"  # "light" or "dark" overrides the detection


def detect_appearance(platform: str | None = None, *, environ=None, run=subprocess.run) -> str:
    """'dark' when the desktop asks for dark mode and we can tell; otherwise 'light'."""
    environ = os.environ if environ is None else environ
    forced = environ.get(APPEARANCE_ENV, "").strip().lower()
    if forced in PALETTES:
        return forced
    key = platform_key(platform)
    try:
        if key == "darwin":
            out = run(["/usr/bin/defaults", "read", "-g", "AppleInterfaceStyle"],
                      capture_output=True, text=True, timeout=2, check=False)
            return "dark" if out.stdout.strip().lower() == "dark" else "light"
        if key == "win32":
            import winreg  # noqa: PLC0415 - Windows only

            with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                                r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as handle:
                value, _ = winreg.QueryValueEx(handle, "AppsUseLightTheme")
            return "dark" if value == 0 else "light"
        if environ.get("GTK_THEME", "").lower().endswith(":dark"):
            return "dark"
        out = run(["gsettings", "get", "org.gnome.desktop.interface", "color-scheme"],
                  capture_output=True, text=True, timeout=2, check=False)
        return "dark" if "dark" in out.stdout.lower() else "light"
    except (OSError, ValueError, subprocess.SubprocessError, ImportError):
        return "light"


# -- ttk ------------------------------------------------------------------------------------


@dataclass
class Theme:
    appearance: str
    palette: Palette
    fonts: dict          # token -> Tk font object (plus "link": body, underlined)
    families: dict       # "ui"/"mono" -> resolved family
    text_wrap: int       # px for LINE_LENGTH characters of body text

    def colours(self, kind: str) -> tuple[str, str, str]:
        return kind_colours(self.palette, kind)


def _flat(style, name, colour, **extra):
    """Clam draws 3-D bevels from light/dark colours; set them flat."""
    style.configure(name, lightcolor=colour, darkcolor=colour, **extra)


# ttk repeats a button face's centre to fit each label, one paint per repeat. A one-pixel centre means
# thousands of paints per window, which takes Windows seconds; this one covers most buttons in one.
FACE_CENTRE = (256, 64)


def _button_face(root, name, radius, outside, edge, fill):
    """Anti-aliased corners around a flat centre of FACE_CENTRE pixels. ttk repeats the centre to fit each label."""
    def rgb(colour):
        return tuple(int(colour[i:i + 2], 16) for i in (1, 3, 5))

    outer, stroke, inner = map(rgb, (outside, edge, fill))
    side = 2 * radius + 1
    width, height = (2 * radius + n for n in FACE_CENTRE)
    rows = []
    for y in range(side):
        pixels = bytearray()
        for x in range(side):
            distance = hypot(abs(x - radius), abs(y - radius))
            coverage = max(0, min(1, radius + 0.5 - distance))
            interior = max(0, min(1, radius - 0.5 - distance))
            for a, b, c in zip(outer, stroke, inner):
                pixels.append(round(a * (1 - coverage) + b * (coverage - interior) + c * interior))
        left, middle, right = pixels[:3 * radius], pixels[3 * radius:3 * radius + 3], pixels[3 * radius + 3:]
        rows.append(bytes(left + middle * FACE_CENTRE[0] + right))
    data = b"".join(rows[:radius]) + rows[radius] * FACE_CENTRE[1] + b"".join(rows[radius + 1:])
    ppm = f"P6\n{width} {height}\n255\n".encode() + data
    root.tk.call("image", "create", "photo", name, "-format", "ppm", "-data", ppm)
    return name


def _segment_distance(px, py, ax, ay, bx, by):
    dx, dy = bx - ax, by - ay
    t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / (dx * dx + dy * dy)))
    return hypot(px - ax - t * dx, py - ay - t * dy)


def _check_face(root, name, size, outside, edge, fill, tick=None):
    """A checkbox: a rounded square, with an anti-aliased tick when it is ticked."""
    def rgb(colour):
        return tuple(int(colour[i:i + 2], 16) for i in (1, 3, 5))

    colours = [rgb(c) for c in (outside, edge, fill, tick or fill)]
    radius, stroke, half = size * 0.22, max(1.0, size / 15), size / 2
    tick_path = ((0.27, 0.53), (0.43, 0.69), (0.74, 0.35))
    pixels = bytearray()
    steps = 4
    for y in range(size):
        for x in range(size):
            weights = [0, 0, 0, 0]
            for sy in range(steps):
                for sx in range(steps):
                    px, py = x + (sx + 0.5) / steps, y + (sy + 0.5) / steps
                    qx, qy = max(abs(px - half) - (half - radius), 0), max(abs(py - half) - (half - radius), 0)
                    d = hypot(qx, qy) - radius  # signed distance to the rounded square
                    if d > 0:
                        weights[0] += 1
                    elif d > -stroke:
                        weights[1] += 1
                    elif tick and min(_segment_distance(px / size, py / size, *tick_path[i], *tick_path[i + 1])
                                      for i in range(2)) * size < size * 0.075:
                        weights[3] += 1
                    else:
                        weights[2] += 1
            for channel in range(3):
                pixels.append(round(sum(w * c[channel] for w, c in zip(weights, colours)) / steps ** 2))
    ppm = f"P6\n{size} {size}\n255\n".encode() + pixels
    root.tk.call("image", "create", "photo", name, "-format", "ppm", "-data", ppm)
    return name


def _checkboxes(root, style, p, appearance, size):
    """Ink checkboxes with a white tick, on the window background and inside white lists."""
    for prefix, outside in (("", p.bg), ("Row.", p.raised)):
        element = f"R5.{appearance}.{prefix}check.{size}"
        if element not in style.element_names():
            def face(state, edge, fill, tick=None):
                return _check_face(root, f"{element}.{state}", size, outside, edge, fill, tick)
            style.element_create(element, "image", face("off", p.border_strong, p.field),
                                 ("selected", "disabled", face("onDisabled", p.text_disabled, p.text_disabled, p.surface)),
                                 ("disabled", face("offDisabled", p.border, p.surface)),
                                 ("selected", "focus", face("onFocus", p.focus, p.accent, p.on_accent)),
                                 ("selected", face("on", p.accent, p.accent, p.on_accent)),
                                 ("focus", face("offFocus", p.focus, p.field)),
                                 ("active", face("offHover", p.text_muted, p.field)),
                                 sticky="w", width=size + SPACE["s"] + 2)
        for name in ((f"{prefix}TCheckbutton",) if prefix else ("TCheckbutton",)) + (
                ("Row.Strong.TCheckbutton",) if prefix else ()):
            style.layout(name, [("Checkbutton.padding", {"sticky": "nswe", "children": [
                (element, {"side": "left", "sticky": ""}),
                ("Checkbutton.label", {"side": "left", "sticky": "nswe"})]})])
            style.configure(name, padding=(0, SPACE["xs"]), compound="left")


def _push_buttons(root, style, p, appearance, radius):
    """Keep ttk's button bindings and label, replacing the square clam border."""
    for role, widget_style in (("standard", "TButton"), ("primary", "Primary.TButton")):
        primary = role == "primary"
        element = f"R5.{appearance}.{role}.{radius}"
        if element not in style.element_names():
            normal = p.accent if primary else p.field
            pressed = p.accent_pressed if primary else p.hover
            hover = p.accent_hover if primary else p.surface
            outline = p.accent if primary else p.border_strong

            def face(state, edge, fill):
                return _button_face(root, f"{element}.{state}", radius, p.bg, edge, fill)

            style.element_create(element, "image", face("normal", outline, normal),
                                 ("disabled", face("disabled", p.border, p.surface)),
                                 ("pressed", "focus", face("focusPressed", p.focus, pressed)),
                                 ("pressed", face("pressed", outline, pressed)),
                                 ("focus", face("focus", p.focus, normal)),
                                 ("active", face("hover", outline, hover)),
                                 border=radius, padding=2, sticky="nswe",
                                 width=2 * radius + 1, height=2 * radius + 1)  # the smallest button, not the image
        style.layout(widget_style, [(element, {"sticky": "nswe", "children": [
            ("Button.padding", {"sticky": "nswe", "children": [("Button.label", {"sticky": "nswe"})]})
        ]})])


def apply(root, ttk, tkfont, *, appearance: str | None = None, platform: str | None = None) -> Theme:
    """Configure fonts and ttk styles on ``root`` and return the resolved theme."""
    appearance = appearance or detect_appearance(platform)
    p = PALETTES[appearance]
    key = platform_key(platform)
    scaling = float(root.tk.call("tk", "scaling"))
    default, fixed = tkfont.nametofont("TkDefaultFont"), tkfont.nametofont("TkFixedFont")
    available = tkfont.families(root)
    families = {
        "ui": resolve_family(UI_FONTS[key], available, default.actual("family"), LAST_RESORT["ui"]),
        "mono": resolve_family(MONO_FONTS[key], available, fixed.actual("family"), LAST_RESORT["mono"]),
    }
    base = native_px(int(default.actual("size")), scaling)
    fonts = {}
    for token, ts in TYPE_SCALE.items():
        fonts[token] = tkfont.Font(root,
                                   family=families["mono" if ts.mono else "ui"],
                                   size=-font_px(token, base), weight="bold" if ts.bold else "normal")
    fonts["link"] = tkfont.Font(root, family=families["ui"], size=-font_px("body", base), underline=True)
    for name, token in (("TkDefaultFont", "body"), ("TkTextFont", "body"), ("TkMenuFont", "body"),
                        ("TkFixedFont", "mono")):
        tkfont.nametofont(name).configure(**{k: fonts[token].cget(k) for k in ("family", "size", "weight")})
    sample = "the quick brown fox jumps over a lazy dog "
    text_wrap = round(fonts["body"].measure(sample) / len(sample) * LINE_LENGTH)

    style = ttk.Style(root)
    style.theme_use("clam")  # the one built-in theme whose colours, borders and padding all follow the style
    root.configure(background=p.bg)
    style.configure(".", background=p.bg, foreground=p.text, font=fonts["body"], bordercolor=p.border,
                    lightcolor=p.bg, darkcolor=p.bg, troughcolor=p.border, focuscolor=p.focus,
                    selectbackground=p.selection, selectforeground=p.text, fieldbackground=p.field,
                    insertcolor=p.text, arrowcolor=p.text_muted)
    style.map(".", foreground=[("disabled", p.text_disabled)])

    # Frames
    style.configure("TFrame", background=p.bg)
    style.configure("Sidebar.TFrame", background=p.surface)
    # A list: white, one hairline border; its rows are divided by Inner separators.
    style.configure("List.TFrame", background=p.raised, bordercolor=p.border, relief="solid", borderwidth=1)
    _flat(style, "List.TFrame", p.raised)
    style.configure("Row.TFrame", background=p.raised)
    style.configure("Inner.TSeparator", background=p.hover)
    for name, font, fg in (("Row.TLabel", "body", p.text), ("Row.Strong.TLabel", "subheading", p.text),
                           ("Row.Muted.TLabel", "body", p.text_muted), ("Row.Caption.TLabel", "caption", p.text_muted),
                           ("Row.Warning.Caption.TLabel", "caption", p.warning),
                           ("Row.Warning.Strong.TLabel", "subheading", p.warning)):
        style.configure(name, background=p.raised, foreground=fg, font=fonts[font])
    style.configure("Card.TFrame", background=p.bg, bordercolor=p.border, relief="solid", borderwidth=1)
    _flat(style, "Card.TFrame", p.bg)
    style.configure("Details.TFrame", background=p.surface, bordercolor=p.border, relief="solid", borderwidth=1)
    _flat(style, "Details.TFrame", p.surface)
    # Equipment groups and capacity badges share one neutral surface.
    style.configure("Needs.TFrame", background=p.surface, bordercolor=p.border, relief="solid", borderwidth=1)
    _flat(style, "Needs.TFrame", p.surface)
    style.configure("Needs.Inner.TFrame", background=p.surface, borderwidth=0, relief="flat")
    for name, font, fg in (("Needs.TLabel", "body", p.text), ("Needs.Strong.TLabel", "subheading", p.text),
                           ("Needs.Title.TLabel", "subheading", p.text)):
        style.configure(name, background=p.surface, foreground=fg, font=fonts[font])
    for badge in ("small", "any"):
        style.configure(f"CardBadge.{badge}.TLabel", background=p.bg, foreground=p.text_muted,
                        font=fonts["caption"], padding=(0, 2))
    style.configure("TSeparator", background=p.border, bordercolor=p.border, lightcolor=p.border, darkcolor=p.border)


    # Labels
    for name, font, fg in (("TLabel", "body", p.text), ("Body.TLabel", "body", p.text),
                           ("Muted.TLabel", "body", p.text_muted), ("Heading.TLabel", "heading", p.text),
                           ("Subheading.TLabel", "subheading", p.text), ("Caption.TLabel", "caption", p.text_muted),
                           ("Hint.Caption.TLabel", "caption", p.text_muted),
                           ("Eyebrow.TLabel", "eyebrow", p.text_muted), ("Mono.TLabel", "mono", p.text),
                           ("Strong.TLabel", "subheading", p.text), ("Section.TLabel", "caption", p.text_muted),
                           ("Toolbar.TLabel", "subheading", p.text), ("Aside.TLabel", "caption", p.text_muted),
                           ("Aside.Title.TLabel", "caption", p.text), ("Aside.Warning.Title.TLabel", "caption", p.warning),
                           ("Signal.Caption.TLabel", "caption", p.warning)):
        style.configure(name, background=p.bg, foreground=fg, font=fonts[font])
    for name in ("Aside.Title.TLabel", "Aside.Warning.Title.TLabel"):
        style.configure(name, font=tkfont.Font(root, family=families["ui"], size=-font_px("caption", base),
                                               weight="bold"))
    style.configure("Badge.TLabel", background=p.surface, foreground=p.text_muted, font=fonts["eyebrow"],
                    padding=(SPACE["s"], 2))
    for name, font, fg in (("Sidebar.TLabel", "body", p.text), ("Sidebar.Title.TLabel", "title", p.text),
                           ("Sidebar.Caption.TLabel", "caption", p.text_muted),
                           ("Sidebar.Eyebrow.TLabel", "eyebrow", p.text_muted)):
        style.configure(name, background=p.surface, foreground=fg, font=fonts[font])
    style.configure("SidebarBadge.TLabel", background=p.surface, foreground=p.text_muted, font=fonts["caption"],
                    padding=(0, 2))
    style.configure("Details.TLabel", background=p.bg, foreground=p.text_muted, font=fonts["body"])
    for kind in KINDS:
        fg, bg, border = kind_colours(p, kind)
        style.configure(f"Callout.{kind}.TFrame", background=bg, bordercolor=border, relief="solid", borderwidth=1)
        _flat(style, f"Callout.{kind}.TFrame", bg)
        style.configure(f"Callout.{kind}.TLabel", background=bg, foreground=p.text, font=fonts["body"])
        style.configure(f"Callout.{kind}.Headline.TLabel", background=bg,
                        foreground=fg if kind in (WARNING, DANGER) else p.text, font=fonts["subheading"])
        style.configure(f"Callout.{kind}.Mono.TLabel", background=bg, foreground=p.text, font=fonts["mono"])
        style.configure(f"Status.{kind}.TLabel", background=p.bg, font=fonts["body"],
                        foreground=p.text_muted if kind in (NEUTRAL, BUSY) else p.text)
        style.configure(f"Status.{kind}.Icon.TLabel", background=p.bg, font=fonts["subheading"],
                        foreground=p.text_muted if kind in (NEUTRAL, BUSY) else fg)
        for prefix, bg in (("Row.", p.raised), ("", p.bg)):
            style.configure(f"{prefix}Status.{kind}.TLabel", background=bg, font=fonts["body"],
                            foreground=p.text_muted if kind in (NEUTRAL, BUSY) else p.text)
            style.configure(f"{prefix}Status.{kind}.Icon.TLabel", background=bg, font=fonts["subheading"],
                            foreground=p.text_muted if kind in (NEUTRAL, BUSY) else fg)
    style.configure("Selected.Card.TFrame", background=p.bg, bordercolor=p.text_muted, relief="solid", borderwidth=1)
    _flat(style, "Selected.Card.TFrame", p.bg)
    style.configure("Toolbar.TFrame", background=p.bg)

    # Buttons: secondary (default), primary, link and the Details toggle
    style.configure("TButton", padding=BUTTON_PADDING, anchor="center", foreground=p.text, font=fonts["body"], width=-6)
    style.map("TButton", foreground=[("disabled", p.text_disabled)])
    style.configure("Primary.TButton", foreground=p.on_accent)
    _push_buttons(root, style, p, appearance, max(6, round(0.52 * font_px("body", base))))
    # Text-only actions need a keyboard focus outline but no button face.
    text_layout = [("Button.focus", {"sticky": "nswe", "children": [
        ("Button.padding", {"sticky": "nswe", "children": [("Button.label", {"sticky": "nswe"})]})
    ]})]
    for name, bg, fg in (("Link.TButton", p.bg, p.accent_text), ("Row.Link.TButton", p.raised, p.accent_text),
                         ("Sidebar.Link.TButton", p.surface, p.accent_text), ("Toggle.TButton", p.bg, p.text_muted),
                         ("Ghost.TButton", p.bg, p.text_muted)):
        style.layout(name, text_layout)
        style.configure(name, background=bg, foreground=fg, bordercolor=bg, padding=(1, 3), anchor="w",
                        focuscolor=p.focus, focusthickness=1, focussolid=1,
                        font=fonts["link"] if "Link" in name else fonts["body"])
        _flat(style, name, bg)
        style.map(name, background=[("active", bg)], lightcolor=[("active", bg)], darkcolor=[("active", bg)],
                  bordercolor=[("focus", p.focus), ("active", bg)],
                  foreground=[("disabled", p.text_disabled), ("pressed", p.accent_pressed),
                              ("active", p.warning if "Link" in name else p.text)])
    style.configure("Ghost.TButton", padding=(SPACE["s"], 3))
    style.configure("Ghost.TMenubutton", background=p.bg, foreground=p.text_muted, bordercolor=p.bg, lightcolor=p.bg,
                    darkcolor=p.bg, arrowcolor=p.text_muted, padding=(SPACE["s"], 3), relief="flat",
                    focuscolor=p.focus, width=-2)
    style.layout("Ghost.TMenubutton", [("Menubutton.border", {"sticky": "nswe", "children": [
        ("Menubutton.focus", {"sticky": "nswe", "children": [
            ("Menubutton.padding", {"sticky": "nswe", "children": [("Menubutton.label", {"sticky": ""})]})]})]})])
    style.map("Ghost.TMenubutton", background=[("active", p.hover)], lightcolor=[("active", p.hover)],
              darkcolor=[("active", p.hover)], bordercolor=[("focus", p.focus), ("active", p.hover)],
              foreground=[("active", p.text)])
    # The toolbar's language menu: no field box until it is hovered or focused.
    style.configure("Ghost.TCombobox", fieldbackground=p.bg, background=p.bg, bordercolor=p.bg, lightcolor=p.bg,
                    darkcolor=p.bg, foreground=p.text_muted, arrowcolor=p.text_muted, padding=(6, 3))
    style.map("Ghost.TCombobox", fieldbackground=[("readonly", p.bg)], background=[("active", p.hover)],
              bordercolor=[("focus", p.focus), ("active", p.border)], foreground=[("readonly", p.text_muted)],
              selectbackground=[("readonly", p.bg)], selectforeground=[("readonly", p.text_muted)])

    # Choices
    for name in ("TCheckbutton", "TRadiobutton"):
        style.configure(name, background=p.bg, foreground=p.text, indicatorbackground=p.field,
                        indicatorforeground=p.on_accent, upperbordercolor=p.border_strong,
                        lowerbordercolor=p.border_strong, indicatormargin=(0, 2, SPACE["s"], 0),
                        padding=(0, SPACE["xs"]), focuscolor=p.focus, focusthickness=1, focussolid=1,
                        wraplength=text_wrap)
        style.map(name, background=[("active", p.bg)],
                  indicatorbackground=[("disabled", p.surface), ("selected", p.accent), ("pressed", p.accent_subtle)],
                  upperbordercolor=[("disabled", p.border), ("selected", p.accent), ("focus", p.focus)],
                  lowerbordercolor=[("disabled", p.border), ("selected", p.accent), ("focus", p.focus)],
                  foreground=[("disabled", p.text_disabled)])
    style.configure("Strong.TRadiobutton", font=fonts["subheading"])
    for name in ("Row.TCheckbutton", "Row.Strong.TCheckbutton", "Row.TRadiobutton"):
        style.configure(name, background=p.raised)
        style.map(name, background=[("active", p.raised)])
    style.configure("Row.Strong.TCheckbutton", font=fonts["subheading"])
    _checkboxes(root, style, p, appearance, max(14, round(1.15 * font_px("body", base))))
    for name in ("TCheckbutton", "Row.TCheckbutton", "Row.Strong.TCheckbutton"):
        style.configure(name, padding=(0, SPACE["xs"]))

    # Fields
    for name in ("TEntry", "TCombobox"):
        style.configure(name, fieldbackground=p.field, foreground=p.text, bordercolor=p.border_strong,
                        lightcolor=p.field, darkcolor=p.field, padding=FIELD_PADDING, insertcolor=p.text,
                        background=p.field, arrowcolor=p.text_muted, arrowsize=12)
        style.map(name,
                  fieldbackground=[("disabled", p.surface), ("readonly", p.surface if name == "TEntry" else p.field)],
                  bordercolor=[("focus", p.focus), ("disabled", p.border)],
                  lightcolor=[("focus", p.field)],
                  foreground=[("disabled", p.text_disabled)],
                  background=[("disabled", p.surface), ("active", p.hover)],
                  arrowcolor=[("disabled", p.text_disabled)],
                  selectbackground=[("readonly", "!focus", p.field), ("readonly", "focus", p.accent_subtle)],
                  selectforeground=[("readonly", p.text)])
    style.configure("Mono.TEntry", font=fonts["mono"])
    root.option_add("*TCombobox*Listbox.background", p.field)
    root.option_add("*TCombobox*Listbox.foreground", p.text)
    root.option_add("*TCombobox*Listbox.selectBackground", p.accent)
    root.option_add("*TCombobox*Listbox.selectForeground", p.on_accent)
    root.option_add("*TCombobox*Listbox.font", fonts["body"])
    root.option_add("*TCombobox*Listbox.borderWidth", 0)
    root.option_add("*TCombobox*Listbox.relief", "flat")

    # Progress and scrolling
    # A thin, flat bar: clam's own bar has a fixed 18-px height, the default theme's takes a thickness.
    for element in ("R5.pbar", "R5.trough"):
        if element not in style.element_names():
            style.element_create(element, "from", "default")
    style.layout("Accent.Horizontal.TProgressbar", [("R5.trough", {"sticky": "nswe", "children": [
        ("R5.pbar", {"side": "left", "sticky": "ns"})]})])
    style.configure("Accent.Horizontal.TProgressbar", thickness=3, background=p.signal, troughcolor=p.border,
                    borderwidth=0, troughborderwidth=0, pbarrelief="flat", troughrelief="flat")
    style.configure("Thin.Vertical.TScrollbar", background=p.border_strong, troughcolor=p.bg, bordercolor=p.bg,
                    lightcolor=p.border_strong, darkcolor=p.border_strong, arrowsize=10, gripcount=0)
    style.map("Thin.Vertical.TScrollbar", background=[("active", p.text_disabled)])
    style.layout("Thin.Vertical.TScrollbar", [("Vertical.Scrollbar.trough", {"sticky": "ns", "children": [
        ("Vertical.Scrollbar.thumb", {"expand": "1", "sticky": "nswe"})]})])
    return Theme(appearance, p, fonts, families, text_wrap)
