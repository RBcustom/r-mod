"""Pack a tested build as one Windows program for another EOS R5 owner, without Canon code.

usage: python tools/make_mod_card.py BUILD_DIR OUTPUT_DIR --rom gang100.bin [--key KEY.pem]     (Windows; OUTPUT_DIR must not exist)
BUILD_DIR ends in the version, like focus-bracket-36, and tools/mod_card_changes.json has an entry for it.
Needs PyInstaller and Tkinter in the Python that runs it. Test the result with tools/check_mod_card.py.
With --key (the private part of KEY in mod_card_online.py; needs openssl) it also makes update.r5. Put that in every release,
next to R5-mod-card.zip: the program looks for it in the latest release. Never put the private key in the repository.
"""
import argparse
import base64
import hashlib
import json
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

import mod_card_online as online

ROOT = Path(__file__).resolve().parents[1]
RUN = 12  # shorter runs than this are chance or single addresses
# Where the build takes bytes from the ROM: the startup code, and the step lists of the release sequences.
SOURCES = ((0x100000, 0x101000), (0x1F60000, 0x1F80000))


def parts(image, rom):
    """[text of our own bytes | [ROM offset, length], ...] in image order."""
    out, own, i = [], b"", 0
    while i < len(image):
        best = (0, 0)
        seed = image[i:i + RUN]
        if len(seed) == RUN and len(set(seed)) > 2:
            for start, end in SOURCES:
                at = rom.find(seed, start, end)
                while at >= 0:
                    n = RUN
                    while i + n < len(image) and at + n < end and image[i + n] == rom[at + n]:
                        n += 1
                    best = max(best, (n, at))
                    at = rom.find(seed, at + 1, end)
        if best[0]:
            if own:
                out.append(base64.b64encode(own).decode())
            own = b""
            out.append([best[1], best[0]])
            i += best[0]
        else:
            own += image[i:i + 1]
            i += 1
    return out + ([base64.b64encode(own).decode()] if own else [])


def from_card(made, rom, old):
    """The camera's bytes of the parts, in order, as [offset, length] in an older version: a card with that version needs no firmware copy."""
    want, out, i = b"".join(rom[p[0]:p[0] + p[1]] for p in made if not isinstance(p, str)), [], 0
    while i < len(want):
        n = 1
        while i + n < len(want) and want[i:i + n + 1] in old:
            n += 1
        out.append([old.index(want[i:i + n]), n])
        i += n
    assert b"".join(old[a:a + n] for a, n in out) == want
    return out


def recipe(build, rom):
    image, record = (build / "autoexec.bin").read_bytes(), json.loads((build / "build.json").read_text())
    sha = hashlib.sha256(image).hexdigest()
    admitted = record["rom_admission"]
    if sha != record["format"]["sha256"] or hashlib.sha256(rom).hexdigest() != admitted["sha256"]:
        raise SystemExit("The build, its record and the ROM do not belong together.")
    checks = [[int(f["address"], 16), f["bytes"], f["sha256"]] for f in admitted["code_fingerprints"] + admitted["xpan_fingerprints"]]
    this = int(build.name.rsplit("-", 1)[1])
    changes = [c for c in json.loads((ROOT / "tools" / "mod_card_changes.json").read_text(encoding="utf-8")) if c["version"] <= this]
    if not changes or changes[0]["version"] != this:
        raise SystemExit("tools/mod_card_changes.json has no entry for this build.")
    if this > 25 and f"R5 mod settings, v{this}\0".encode() not in image:
        raise SystemExit("The mod's menu shows another version number (title in focus_menu.c).")
    number = lambda path: int(path.name.rsplit("-", 1)[1])
    older = {(p / "autoexec.bin").read_bytes(): number(p) for p in build.resolve().parent.glob("focus-bracket-*")
             if p.name.rsplit("-", 1)[1].isdigit() and number(p) < number(build)}
    first = build.with_name(build.name + "-first") / "autoexec.bin"  # given out before under the same number
    if first.exists():
        older[first.read_bytes()] = this
    made, digest = parts(image, rom), lambda data: hashlib.sha256(data).hexdigest()
    return {"name": build.name, "sha256": sha, "checks": checks, "parts": made, "version": number(build),
            "versions": {digest(old): n for old, n in older.items()}, "from": {digest(old): from_card(made, rom, old) for old in older},
            "needs": 2 if this >= 119 else 1, "subjects": this >= 119, "changes": changes}


def signed(recipe, key):
    """The update file the program accepts: our signature, then the recipe."""
    body = json.dumps(recipe, ensure_ascii=False).encode()
    data = subprocess.run(["openssl", "dgst", "-sha256", "-sign", str(key)], input=body, capture_output=True, check=True).stdout.hex().encode() + b"\n" + body
    assert online.opened(data) == recipe
    return data


READ_ME = """R5 mod card

Focus stacking with flash and other extras for the original Canon EOS R5 with firmware 2.2.1. For Windows 10 and 11.

THIS IS EXPERIMENTAL AND AT YOUR OWN RISK. It is a home-made mod, not made or supported by Canon, and the newest
features were tested in one camera only.
Setting up a camera turns on one camera setting (BootDisk) that stays on for good. The program asks before that step.

START: open "R5 mod card.exe". Windows may say it doesn't know the program, because it isn't signed: choose More info, Run
anyway. It asks for permission to make changes, because it writes to the SD card directly.

FIRST TIME: choose "Set up a camera for the first time" and follow the five steps.
You need an SD card of 4 to 32 GB that may be erased, a full battery and about 15 minutes.
NEW VERSIONS: the program looks for them on GitHub by itself and checks that they are ours. Nothing about you is sent.
UPDATE A CARD: put it in the computer. Don't format it. Photos and settings stay.
ANOTHER CARD: format it in the camera first (Setup menu > Format card), which erases it. Any size from 4 GB, also 128 GB.

In the setup your camera copies its firmware to the card. The program needs that copy to make the mod, and keeps it in the
folder "R5 focus stacking" in your user folder. Please don't share it or a finished card: they contain Canon's code.

DON'T delete AUTOEXEC.BIN from a card with the mod: the camera may not start with that card in it.
IF THE CAMERA FREEZES: take out the battery and the card, then start without the card.

MORE SUBJECTS (optional): the button Add makes files for horses, trains, planes and a tracker from your own copy of the EOS R6
Mark III firmware 1.1.2. How: docs/subject-files.md at the address below. Those files are Canon's too: don't share them.

In the camera: the mod's own page is in the Setup menu: select Firmware, press INFO. The autofocus, pre-continuous shooting and
C-Log2 are in Canon's own menus. Quick guide: docs/quick-guide.md at the address below.

Guide, source code and new versions: https://github.com/RBcustom/r-mod
By RBcustom together with Claude (AI), based on R Mod by WhiteAvocad0 (https://github.com/WhiteAvocad0/r-mod). Licence: GPL-2.0.
"""


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("build", type=Path)
    ap.add_argument("output", type=Path)
    ap.add_argument("--rom", type=Path, required=True)
    ap.add_argument("--key", type=Path)
    args = ap.parse_args()
    name = "R5 mod card"
    args.output.mkdir(parents=True)
    made = recipe(args.build, args.rom.read_bytes())
    with tempfile.TemporaryDirectory() as work:
        data = Path(work) / "recipe.json"
        data.write_text(json.dumps(made))
        subprocess.run([sys.executable, "-m", "PyInstaller", "--onefile", "--windowed", "--uac-admin", "--clean", "--noconfirm",
                        "--name", name, "--paths", str(ROOT / "tools"),
                        "--add-data", f"{data};.", "--distpath", str(args.output.resolve()), "--workpath", work, "--specpath", work,
                        "--log-level", "WARN", str(ROOT / "tools" / "mod_card.py")], check=True)
    (args.output / "recipe.json").write_text(json.dumps(made))  # for check_mod_card.py; the same as in the program
    if args.key:
        (args.output / "update.r5").write_bytes(signed(made, args.key))
    with zipfile.ZipFile(args.output / "R5-mod-card.zip", "w", zipfile.ZIP_DEFLATED) as z:
        z.write(args.output / f"{name}.exe", f"{name}.exe")
        z.writestr("READ ME.txt", READ_ME.replace("\n", "\r\n"))
        z.write(ROOT / "LICENSE", "Licenses/GPL-2.0.txt")
        z.write(ROOT / "THIRD_PARTY_NOTICES.md", "Licenses/THIRD_PARTY_NOTICES.md")
        z.write(Path(sys.base_prefix) / "LICENSE.txt", "Licenses/Python.txt")
    print(json.dumps({"sha256": made["sha256"], "from_camera": sum(p[1] for p in made["parts"] if isinstance(p, list)),
                      "checks": len(made["checks"])}))


if __name__ == "__main__":
    main()
