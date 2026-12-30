"""R5 mod card: puts the mod on SD cards for an EOS R5 (firmware 2.2.1), gets new versions from GitHub, and sets up a camera (Windows and Mac).

No Canon code is in the program: recipe.json (tools/make_mod_card.py) holds our own bytes, and says which pieces to take
from the firmware copy the camera makes of itself. The result must have the exact hash of the tested build.
Card writing: mod_card_write.py, on a Mac mod_card_mac.py. Camera scripts and the BootDisk check: cardprep/cbasic.py.
"""
import base64
import ctypes
import hashlib
import json
import os
import queue
import subprocess
import sys
import threading
import traceback
from pathlib import Path

import mod_card_online as online
import mod_card_write as boot
import subject_files
from cardprep import cbasic

HOME = Path.home() / "R5 focus stacking"
RECIPE = Path(getattr(sys, "_MEIPASS", boot.ROOT / "build" / "mod-card")) / "recipe.json"
BASE = 0xE0000000
MAC = sys.platform == "darwin"
FONT, SMALL, BIG = ("Helvetica Neue", 14, 20) if MAC else ("Segoe UI", 11, 17)
PROGRAM = 2  # an update that needs a newer program than this has a higher "needs"


class Problem(Exception):
    """Something the person can fix; the text says how."""


def top(card):
    """The card's folder, from a drive letter, or on a Mac (and in the tests) the folder itself."""
    return Path(f"{card}:/") if len(card) == 1 else Path(card)


def check_firmware(rom, recipe):
    if len(rom) != cbasic.ROM_BYTES or any(
            hashlib.sha256(rom[at - BASE:at - BASE + size]).hexdigest() != want for at, size, want in recipe["checks"]):
        raise Problem("This camera's firmware is not the original EOS R5 version 2.2.1, or the copy is damaged. "
                      "The mod can't be used with it. Nothing in the camera was changed by this check.")


def build(rom, recipe):
    """The mod for this camera: our bytes plus the camera's own, checked against the tested build."""
    return put_together(b"".join(rom[p[0]:p[0] + p[1]] for p in recipe["parts"] if not isinstance(p, str)), recipe)


def put_together(camera, recipe):
    """camera: the camera's own bytes, in the order the mod needs them."""
    image, at = b"", 0
    for p in recipe["parts"]:
        image += base64.b64decode(p) if isinstance(p, str) else camera[at:at + p[1]]
        at += 0 if isinstance(p, str) else p[1]
    if hashlib.sha256(image).hexdigest() != recipe["sha256"]:
        raise Problem("The mod did not come out right, so it was not saved. Nothing was written to the card.")
    return image


class Guide:
    """The steps without the window. do() runs the current step and moves on, or raises Problem."""

    def __init__(self, home=HOME, recipe=None, cards=None):
        self.home, self.cards = home, cards or CARDS
        self.recipe = recipe or json.loads(RECIPE.read_text())
        self.firmware = home / "camera-firmware.bin"
        self.file = home / "progress.json"
        self.state = json.loads(self.file.read_text()) if self.file.exists() else {"step": "start"}

    def go(self, step, **more):
        self.home.mkdir(parents=True, exist_ok=True)
        self.state |= {"step": step, **more}
        new = self.file.with_suffix(".new")
        new.write_text(json.dumps(self.state))
        os.replace(new, self.file)

    @property
    def step(self):
        return self.state["step"]

    def back(self):
        self.go({"copy": "script", "enable": "script", "enabled": "enable", "mod": "script", "done": "mod"}.get(self.step, "start"))

    def stage(self, root, letter, task):
        self.cards.look(letter, boot.plan_script)  # refuses a wrong card before anything is written
        info = cbasic.card.inspect_card(root)
        staged = cbasic.stage_script_files(root, task, self.home / "card-files", confirmed_warnings=info.warnings)
        self.cards.mark(letter, boot.plan_script, self.home / "card-backups")
        return staged.baseline_gang1

    def new_copy(self, root):
        """The firmware copy the camera has just written to the card."""
        old = self.state.get("baseline", {})
        for path in reversed(cbasic.scan_gang1_files(root)):
            rom = path.read_bytes()
            if old.get(path.name.casefold()) != hashlib.sha256(rom).hexdigest():
                return rom
        raise Problem("There is no new firmware copy on the card yet. Put it back in the camera and do the camera step again: "
                      "PLAY, then SET once, then wait until the card light has been off for a minute.")

    def do(self, letter):
        root = top(letter)
        step = self.step
        if step == "start":
            self.go("script")
        elif step == "script":
            self.go("copy", baseline=self.stage(root, letter, "dump"))
        elif step == "copy":
            rom = self.new_copy(root)
            check_firmware(rom, self.recipe)
            facts = cbasic.inspect_bootinfo(rom)
            build(rom, self.recipe)
            (self.home / "camera-firmware.bin").write_bytes(rom)
            self.go("mod" if facts.state == "enabled" else "enable")
        elif step == "enable":
            self.go("enabled", baseline=self.stage(root, letter, "enable_bootdisk"))
        elif step == "enabled":
            rom, before = self.new_copy(root), (self.home / "camera-firmware.bin").read_bytes()
            check_firmware(rom, self.recipe)
            if cbasic.inspect_bootinfo(rom, before_bytes=before).state != "enabled":
                raise Problem("The camera setting is still off. Go one step back and try again.")
            (self.home / "camera-firmware.bin").write_bytes(rom)
            self.go("mod")
        elif step == "mod":
            rom = self.firmware.read_bytes()
            check_firmware(rom, self.recipe)
            self.subjects_to(root)
            self.cards.install(letter, build(rom, self.recipe), self.home / "card-backups", replace=True)
            self.go("done")


    def subjects(self):
        """The extra files made from the person's own R6 Mark III update, for a version of the mod that uses them; or None."""
        return subject_files.saved(self.home / "subject files") if self.recipe.get("subjects") else None

    def make_subjects(self, update, key):
        try:
            files = subject_files.make(Path(update).read_bytes(), subject_files.parse_key(key))
            subject_files.put(self.home / "subject files", files)
            (self.home / "key.txt").write_text(key.strip())  # it opened the file: no need to type it again
        except subject_files.SubjectError as e:
            raise Problem(str(e))

    def key(self):
        """What the person filled in last time, on this computer only."""
        path = self.home / "key.txt"
        return path.read_text() if path.is_file() else ""

    def subjects_to(self, root):
        files = self.subjects()
        if files:
            subject_files.put(root, files)


class ModOnly(Guide):
    """Only the last step, for a camera that is set up already. Leaves the other program's progress alone."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.state = {"step": "mod"}

    def go(self, step, **more):
        self.state = {"step": step}

    def back(self):
        self.go("mod")

    def on_card(self, root):
        """(kind of card, version on it or None): "new", "old", "same", or "other" for a program this one does not know."""
        mod = Path(root) / "AUTOEXEC.BIN"
        if not mod.is_file():
            return "new", None
        sha = hashlib.sha256(mod.read_bytes()).hexdigest()
        if sha == self.recipe["sha256"]:
            return "same", self.recipe["version"]
        version = self.recipe["versions"].get(sha)
        return ("old", version) if version else ("other", None)

    def from_card(self, root):
        """The mod made with the camera's bytes in the version on the card, or None: then the firmware copy is needed."""
        if self.on_card(root)[0] not in ("same", "old"):
            return None
        old = (Path(root) / "AUTOEXEC.BIN").read_bytes()
        sha = hashlib.sha256(old).hexdigest()
        if sha == self.recipe["sha256"]:
            return old
        pieces = self.recipe["from"].get(sha)
        return pieces and put_together(b"".join(old[a:a + n] for a, n in pieces), self.recipe)

    def do(self, letter):
        root = top(letter)
        image = self.from_card(root)
        if image:
            self.subjects_to(root)
            self.cards.install(letter, image, self.home / "card-backups", replace=True)
            return self.go("done")
        if not self.firmware.is_file():
            raise Problem("Choose the copy of the camera's firmware first. It is a file of 64 MB, "
                          "usually called gang100.bin or camera-firmware.bin. "
                          "No copy yet? Choose \"Set up a camera for the first time\": the camera makes one.")
        if self.firmware.stat().st_size != cbasic.ROM_BYTES:
            raise Problem("That file is not a firmware copy of this camera: it should be exactly 64 MB (67,108,864 bytes). "
                          "Nothing was written to the card.")
        super().do(letter)
        keep = self.home / "camera-firmware.bin"
        if not keep.exists():  # so it is found by itself next time
            self.home.mkdir(parents=True, exist_ok=True)
            keep.write_bytes(self.firmware.read_bytes())


IN_CAMERA = ("1. Camera off. Take out the CFexpress card. Put in this SD card. Use a full battery.\n"
             "2. Switch the camera on and press PLAY (the blue triangle button).\n"
             "3. Press SET once. The screen may not change.\n"
             "4. Wait until the card light goes out, then one more minute. Keep the doors closed.\n"
             "5. Switch the camera off and put the card back in this computer.\n\n")
TEXT = {  # step: title, text, button; "" as button: none
    "start": ("Before you start",
              "This sets up a Canon EOS R5 for focus bracketing with the mechanical shutter and flash, "
              "a frame rate you choose for Low-speed continuous, zebras, long electronic exposures and shortcut buttons.\n\n"
              "You need:\n"
              "  •  The original EOS R5 (not the R5 C or Mark II) with firmware 2.2.1. See Setup menu > Firmware.\n"
              "  •  An SD card of 4 to 32 GB. It will be erased. Copy its photos off first.\n"
              "     A larger card (64 GB or more) can be used for the mod itself, in step 5.\n"
              "  •  About 15 minutes and a full battery.\n\n"
              "Please know:\n"
              "  •  This is an experimental, home-made mod, tested on two cameras. It is not made or supported by Canon. Use it at your own risk.\n"
              "  •  The mod runs from the SD card. Without that card the camera starts as normal.\n"
              "  •  One small camera setting stays on for good: it lets the camera start a program from a card. "
              "The tool asks again before that step.", "I understand, start"),
    "script": ("Step 1 of 5: prepare the card",
               "Format the SD card in the camera: Setup menu > Format card. This erases the card.\n\n"
               "Then switch the camera off, put the card in this computer, choose it below and press the button.", "Prepare the card"),
    "copy": ("Step 2 of 5: let the camera copy its firmware",
             IN_CAMERA + "The tool then checks that the mod fits this camera. Nothing in the camera is changed in this step.", "Check the card"),
    "enable": ("Step 3 of 5: prepare the permanent setting",
               "The camera is the right one and the mod fits.\n\n"
               "The next card switches on the camera setting that lets it start a program from a card. "
               "It stays on, also without the mod. A normal card then still works as always.\n\n"
               "Leave the card in this computer and press the button.", "Prepare the card"),
    "enabled": ("Step 4 of 5: switch the setting on in the camera", IN_CAMERA, "Check the card"),
    "mod": ("Step 5 of 5: put the mod on the card",
            "This can be the same card or another one, also 64 GB or larger.\n"
            "First time, or a card without the mod: format the SD card in the camera again.\n"
            "Card already has an older version of the mod: do not format it, it is updated and keeps its photos.\n\n"
            "Put the card in this computer, choose it below and press the button.", "Put the mod on the card"),
    "done": ("Ready",
             "The mod is on the card and has been checked. Put the card in the camera and switch it on.\n\n"
             "  •  Working? The Setup menu shows the shutter count.\n"
             "  •  Focus bracketing now works with the mechanical shutter and flash. Use manual flash power and 1/200 or slower.\n"
             "  •  RATE button while shooting: next shutter mode (MS, 1st or ES on the screen). "
             "Trash button: next subject to detect.\n"
             "  •  Focus bracketing with 999 shots goes on for as long as you hold the shutter button.\n"
             "  •  Settings of the mod: Setup menu, select Firmware, press INFO. There you choose the frame rate, "
             "zebras and what the two buttons do.\n\n"
             "Format card in the camera erases the photos and keeps the mod. Do not tick Low level format there: that removes it. Do not delete AUTOEXEC.BIN from it either: "
             "a mod card without it can stop the camera from starting.\n"
             "If the camera ever freezes: take out the battery and this card, then start without the card.", "Make another card"),
}


# What the program found on the chosen card: text, button. {v}: this program's version, {c}: the card's.
FOUND = {
    "new": ("New card: the mod is not on it yet. Did you format it in the camera?", "Prepare new card with version {v}"),
    "old": ("This card has version {c}. Version {v} is ready.", "Update card to version {v}"),
    "same": ("This card already has the latest version of this program ({v}). There is nothing to do.", "Write version {v} again"),
    "other": ("This card has a version, or another program, that this program does not know. It may be newer than version {v}.",
              "Replace it with version {v}"),
}
TEXT_MOD_ONLY = {
    "mod": ("Put the mod on an SD card",
            "First time with this camera? Choose \"Set up a camera for the first time\" below.\n\n"
            "Update a card that has the mod: just put it in this computer. Do not format it. Its photos and your settings stay.\n\n"
            "Prepare a new card: format it in the camera first (Setup menu > Format card), which erases it. "
            "Any size from 4 GB, also 128 GB. Then put it in this computer.\n\n"
            "Only for an original Canon EOS R5 with firmware 2.2.1 that has been set up for the mod.", ""),
    "done": (TEXT["done"][0], TEXT["done"][1] +
             "\nNo shutter count in the Setup menu? Then the camera's setting is not on yet. "
             "Choose \"Set up a camera for the first time\".", TEXT["done"][2]),
}


def removable():
    """Letters of the removable drives that hold a card."""
    kernel = ctypes.windll.kernel32
    return [c for i, c in enumerate("ABCDEFGHIJKLMNOPQRSTUVWXYZ") if i > 2 and kernel.GetLogicalDrives() >> i & 1
            and kernel.GetDriveTypeW(f"{c}:\\") == 2 and os.path.exists(f"{c}:\\")]


def eject(letter):
    subprocess.run(["powershell", "-NoProfile", "-Command",
                    f"(New-Object -ComObject Shell.Application).Namespace(17).ParseName('{letter}:').InvokeVerb('Eject'); Start-Sleep 4"],
                   creationflags=boot.QUIET, timeout=60)
    return not os.path.exists(f"{letter}:\\")


def describe(letter):
    try:
        size = cbasic.shutil.disk_usage(top(letter)).total / 1e9
        photos = sum(p.suffix.lower() in (".cr3", ".jpg", ".hif", ".mp4", ".crm") for p in (top(letter) / "DCIM").rglob("*"))
    except OSError:
        return f"{top(letter).name or letter}:  (can't be read)"
    return f"{top(letter).name or letter}:  {size:.0f} GB, {photos} photos and videos"


CARDS = boot
if MAC:
    import mod_card_mac
    CARDS = mod_card_mac.Cards()
    removable, eject = CARDS.removable, CARDS.eject


class Window:
    def __init__(self, guide, updates):
        import tkinter as tk
        from tkinter import messagebox, ttk
        self.guide, self.box, self.results = guide, messagebox, queue.Queue()
        self.only = isinstance(guide, ModOnly)
        self.root = root = tk.Tk()
        self.then = None  # the window to open after this one
        self.why = ""
        root.title("R5 mod card")
        root.minsize(760, 620)
        ttk.Style().configure(".", font=(FONT, SMALL))
        frame = ttk.Frame(root, padding=24)
        frame.pack(fill="both", expand=True)
        self.title = ttk.Label(frame, font=(FONT, BIG, "bold"))
        if self.only:
            line = ttk.Frame(frame)
            line.pack(fill="x", pady=(0, 16))
            self.news = ttk.Label(line, wraplength=430)
            self.news.pack(side="left")
            self.again_online = ttk.Button(line, text="Check for updates", command=self.check)
            self.again_online.pack(side="right")
            ttk.Button(line, text="What's new", command=self.changes).pack(side="right", padx=8)
        self.title.pack(anchor="w", pady=(0, 12))
        self.text = ttk.Label(frame, wraplength=700, justify="left")
        self.text.pack(anchor="w", fill="x")
        self.status = ttk.Label(frame, wraplength=700, justify="left")
        self.status.pack(anchor="w", pady=12)
        self.found = ttk.Label(frame, wraplength=700, justify="left", font=(FONT, SMALL, "bold"))
        self.found.pack(anchor="w")
        row = ttk.Frame(frame)
        row.pack(side="bottom", fill="x")
        self.previous = ttk.Button(row, text="One step back", command=lambda: self.other_window() if self.only else self.go_back())
        self.previous.pack(side="left")
        self.cards = ttk.Button(row, text="Update or add a card", command=self.other_window)
        if not self.only:
            self.cards.pack(side="left", padx=8)
        self.next = ttk.Button(row, command=self.press)
        self.next.pack(side="right")
        self.pick = ttk.Frame(frame)
        self.pick.pack(side="bottom", fill="x", pady=12)
        ttk.Label(self.pick, text="SD card:").pack(side="left")
        self.choice = ttk.Combobox(self.pick, state="readonly", width=46, font=(FONT, SMALL))
        self.choice.pack(side="left", padx=8)
        self.again = ttk.Button(self.pick, text="Look again", command=self.find)
        self.again.pack(side="left")
        if self.only:
            source = ttk.Frame(frame)
            source.pack(side="bottom", fill="x")
            ttk.Label(source, text="Firmware copy:").pack(side="left")
            self.file = ttk.Label(source, wraplength=430)
            self.file.pack(side="left", padx=8)
            self.browse = ttk.Button(source, text="Choose file", command=self.choose_file)
            self.browse.pack(side="right")
            self.choice.bind("<<ComboboxSelected>>", lambda event: self.look_at_card())
            self.extra = ttk.Frame(frame)
            self.has = ttk.Label(self.extra, wraplength=430)
            self.has.pack(side="left")
            self.add = ttk.Button(self.extra, text="Add", command=self.add_subjects)
            self.add.pack(side="right")
            self.show_subjects()
        root.protocol("WM_DELETE_WINDOW", self.close)
        self.busy = False
        self.updates = updates
        self.show()
        if self.only:
            self.check()

    def changes(self):
        self.box.showinfo("What's new", "\n\n".join(
            f"Version {c['version']}  ({c['date']})\n" + "\n".join("•  " + n for n in c["notes"]) for c in self.guide.recipe["changes"][:6]))

    def check(self):
        """Ask GitHub for a newer version, without holding up the window."""
        self.again_online["state"] = "disabled"
        self.news["text"] = f"Version {self.guide.recipe['version']}. Looking for a new version..."
        answer = queue.Queue()

        def work():
            try:
                newer = self.updates.check()
                answer.put("New version found." if newer else "This is the latest version.")
            except (online.Offline, OSError) as e:
                answer.put(f"Could not look for updates: {e}")

        def wait():
            if answer.empty() or self.busy:  # not while a card is being written
                self.root.after(200, wait)
                return
            self.again_online["state"] = "normal"
            self.guide.recipe = self.updates.recipe
            self.news["text"] = f"Version {self.guide.recipe['version']}. {answer.get()}"
            self.show_subjects()
            if self.guide.step == "mod":
                self.look_at_card()
        threading.Thread(target=work, daemon=True).start()
        self.root.after(200, wait)

    def show(self, message=""):
        title, text, button = (TEXT_MOD_ONLY if self.only else TEXT)[self.guide.step]
        if self.only:
            self.file["text"] = self.guide.firmware if self.guide.firmware.is_file() else "not chosen yet (only needed for a new card)"
            self.browse["state"] = "normal"
        self.title["text"], self.text["text"], self.next["text"], self.status["text"] = title, text, button, message
        self.previous["state"] = "disabled" if not self.only and self.guide.step == "start" else "normal"
        self.cards["state"] = "normal"
        self.previous["text"] = "Set up a camera for the first time" if self.only else "One step back"
        self.next["state"] = self.again["state"] = "normal"
        self.found["text"] = ""
        self.find()

    def find(self):
        self.letters = removable()
        self.choice["values"] = [describe(c) for c in self.letters]
        # One card: chosen. More than one: the person must choose.
        self.choice.set(self.choice["values"][0] if len(self.letters) == 1 else "")
        why = "" if self.letters else getattr(CARDS, "why", "")  # a Mac says why it does not offer a card
        if self.guide.step not in ("start", "done") and self.status["text"] in ("", self.why):
            self.status["text"] = why
        self.why = why
        if self.only and self.guide.step == "mod":
            self.look_at_card()

    def look_at_card(self):
        """Name the button after what it will do to the chosen card."""
        self.kind, text, button = None, "Put the SD card in and press Look again, or choose it.", "Choose a card first"
        if self.choice.current() >= 0:
            try:
                self.kind, version = self.guide.on_card(top(self.letters[self.choice.current()]))
                text, button = (x.format(v=self.guide.recipe["version"], c=version) for x in FOUND[self.kind])
            except OSError:
                text = "This card can't be read. Take it out, put it back in and press Look again."
        self.found["text"], self.next["text"] = text, button
        if self.guide.recipe["needs"] > PROGRAM:
            self.kind, self.found["text"] = None, f"Version {self.guide.recipe['version']} needs a newer copy of this program. Download it from {online.RELEASES}"
        self.next["state"] = "normal" if self.kind else "disabled"

    def choose_file(self):
        from tkinter import filedialog
        name = filedialog.askopenfilename(title="The copy of the camera's firmware", filetypes=[("Firmware copy", "*.bin"), ("All files", "*.*")])
        if name:
            self.guide.firmware = Path(name)
            self.file["text"] = name

    def show_subjects(self):
        """Only for a version of the mod that uses the extra files."""
        if not self.guide.recipe.get("subjects"):
            return self.extra.pack_forget()
        self.extra.pack(side="bottom", fill="x", pady=(0, 8))
        there = self.guide.subjects()
        self.has["text"] = "Extra subjects from the R6 Mark III: " + ("ready, they go on the card with the mod." if there else "not added (you can do without).")
        self.add["text"] = "Make again" if there else "Add"

    def add_subjects(self):
        from tkinter import filedialog, simpledialog
        if self.busy:
            return
        update = filedialog.askopenfilename(title="Your own R6 Mark III update file, version 1.1.2 (R6311200.FIR)", filetypes=[("Canon update file", ("*.fir", "*.FIR")), ("All files", "*.*")])
        key = update and simpledialog.askstring("Key", "The key that opens Canon's update file: 32 characters, 0-9 and a-f.\nIt is not in this program. Yours is kept on this computer only.", initialvalue=self.guide.key(), parent=self.root)
        if not key:
            return
        try:
            self.guide.make_subjects(update, key)
            self.status["text"] = "The extra files are ready on this computer. Now press the button to put the mod on a card."
        except (Problem, OSError) as e:
            self.status["text"] = str(e)
        self.show_subjects()

    def other_window(self):
        self.then = Guide if self.only else ModOnly
        self.root.destroy()

    def go_back(self):
        self.guide.back()
        self.show()

    def close(self):
        if self.busy:
            self.box.showwarning("Please wait", "The card is being used. Close the window when this step is done.")
        else:
            self.root.destroy()

    def press(self):
        step = self.guide.step
        if step == "done":
            return self.go_back()
        letter = ""
        if step != "start":
            if self.choice.current() < 0:
                self.status["text"] = "Choose the SD card first. If it is not in the list, put it in and press Look again."
                return
            letter = self.letters[self.choice.current()]
            if not top(letter).exists():
                return self.show("That card is no longer there. Put it back in.")
        if step == "enable" and not self.box.askyesno(
                "Permanent setting", "The camera step after this switches on a setting that stays on for good. Continue?",
                default="no", icon="warning"):
            return
        if step == "mod" and self.only:
            before = self.kind
            self.look_at_card()
            if self.kind != before:  # another card in the same drive
                self.status["text"] = "The card has changed. Look at the button again before you press it."
                return
        what = self.next["text"] + "?" if self.only else "Write to this card?"
        if step in ("script", "mod") and not self.box.askyesno("Right card?", f"{what}\n\n{self.choice.get()}", default="no"):
            return
        self.busy = True
        for b in (self.next, self.previous, self.cards, self.again, *([self.browse] if self.only else [])):
            b["state"] = "disabled"
        self.status["text"] = "Working. This can take a minute. Do not take the card out." + (
            " Your Mac asks for your password, because the program writes to the card directly." if MAC and step not in ("start", "copy", "enabled") else "")
        threading.Thread(target=self.work, args=(step, letter), daemon=True).start()
        self.root.after(200, self.poll)

    def work(self, step, letter):
        try:
            self.guide.do(letter)
            message = ""
            if step in ("script", "enable", "mod"):
                message = ("Done. You can take the card out now." if eject(letter) else
                           f"Done. Now eject the card in {'Finder' if MAC else 'Windows Explorer'} before you take it out.")
        except (Exception, SystemExit) as e:
            message = "That did not work.\n" + str(e)
            if not isinstance(e, (Problem, SystemExit, cbasic.CBasicError, boot.layout.CardPrepError)):
                self.guide.home.mkdir(parents=True, exist_ok=True)
                (self.guide.home / "error.txt").write_text(traceback.format_exc(), encoding="utf-8")
                message += f"\nDetails are in {self.guide.home / 'error.txt'}"
        self.results.put(message)

    def poll(self):
        if self.results.empty():
            self.root.after(200, self.poll)
            return
        self.busy = False
        self.show(self.results.get())


def self_test():
    """For the packed program: everything that can be missing in it, without a card."""
    recipe = json.loads(RECIPE.read_text())
    assert subject_files.aes_blocks(bytes(range(16)), bytes.fromhex("00112233445566778899aabbccddeeff")).hex() == "69c4e0d86a7b0430d8cdb78070b4c55a"
    assert online.opened(online.download())["version"] >= 150
    Window.check = lambda window: None  # the update was looked at just now
    for kind in (ModOnly, Guide):
        window = Window(kind(HOME / "no such folder", recipe), online.Updates(HOME / "no such folder", recipe))
        window.root.update()
        window.root.destroy()
    print("self-test ok, version", recipe["version"], "cards:", removable(), getattr(CARDS, "why", ""))


if __name__ == "__main__" and "--self-test" in sys.argv:
    self_test()
elif __name__ == "__main__":
    news, kind = online.Updates(HOME, json.loads(RECIPE.read_text())), ModOnly
    while kind:
        window = Window(kind(recipe=news.recipe), news)
        window.root.mainloop()
        kind = window.then
