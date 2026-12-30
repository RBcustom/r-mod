"""Pack the card program for a Mac, around a mod that is already released. Runs on a Mac (.github/workflows/mod-card-mac.yml).

usage: python tools/make_mod_card_mac.py OUTPUT_DIR [UPDATE_R5]     (without UPDATE_R5: the one in the latest release; OUTPUT_DIR must not exist)

The recipe comes out of update.r5, so it has our signature and no ROM is needed. Needs PyInstaller and Tkinter in the Python that runs it.
The program has no Apple signature: macOS warns, and the person allows it once in System Settings.
"""
import json
import platform
import plistlib
import subprocess
import sys
import tempfile
from pathlib import Path

import mod_card_online as online
from make_mod_card import READ_ME, ROOT

NAME = "R5 mod card"
CHANGES = (  # the READ ME for Windows, made right for a Mac
    ("For Windows 10 and 11.", "For Mac (TEST VERSION)."),
    ("features were tested in one camera only.\n", "features were tested in one camera only.\n"
     "THE MAC VERSION OF THIS PROGRAM IS NEW and not yet tried by its maker with a real card. Use a spare card without photos.\n"),
    ("""START: open "R5 mod card.exe". Windows may say it doesn't know the program, because it isn't signed: choose More info, Run
anyway. It asks for permission to make changes, because it writes to the SD card directly.
""", """START: put "R5 mod card.app" in Applications and open it. Your Mac says it can't check the program, because it isn't signed.
  macOS 15 or newer: click Done, open System Settings > Privacy & Security, scroll down, click Open Anyway.
  Older: Control-click the program, choose Open, then Open again.
Your Mac asks if it may use the SD card: allow it. It also asks for your password, once or twice for each card, because the
program writes to the card directly. That window is Apple's own; the program never sees your password.
"""),
)


def read_me():
    text = READ_ME
    for old, new in CHANGES:
        assert text.count(old) == 1, old
        text = text.replace(old, new)
    return text


def main():
    if len(sys.argv) not in (2, 3) or sys.platform != "darwin":
        raise SystemExit(__doc__)
    output = Path(sys.argv[1]).resolve()
    output.mkdir(parents=True)
    recipe = online.opened(Path(sys.argv[2]).read_bytes() if len(sys.argv) == 3 else online.download())
    folder, app = output / NAME, output / NAME / f"{NAME}.app"
    with tempfile.TemporaryDirectory() as work:
        data = Path(work) / "recipe.json"
        data.write_text(json.dumps(recipe))
        subprocess.run([sys.executable, "-m", "PyInstaller", "--windowed", "--clean", "--noconfirm", "--name", NAME,
                        "--osx-bundle-identifier", "io.github.rbcustom.r5-mod-card", "--paths", str(ROOT / "tools"),
                        "--add-data", f"{data}:.", "--distpath", f"{work}/dist", "--workpath", work, "--specpath", work,
                        "--log-level", "WARN", str(ROOT / "tools" / "mod_card.py")], check=True)
        folder.mkdir()
        subprocess.run(["ditto", f"{work}/dist/{NAME}.app", str(app)], check=True)
    info = app / "Contents" / "Info.plist"
    facts = plistlib.loads(info.read_bytes())
    facts |= {"NSRemovableVolumesUsageDescription": "R5 mod card reads and writes the SD card you choose.",
              "CFBundleShortVersionString": str(recipe["version"]), "CFBundleVersion": str(recipe["version"])}
    info.write_bytes(plistlib.dumps(facts))
    subprocess.run(["codesign", "--force", "--deep", "--sign", "-", str(app)], check=True)  # no name in it; needed after the change above
    subprocess.run(["codesign", "--verify", "--deep", "--strict", str(app)], check=True)
    (folder / "READ ME.txt").write_text(read_me(), encoding="utf-8")
    licenses = folder / "Licenses"
    licenses.mkdir()
    for source, to in ((ROOT / "LICENSE", "GPL-2.0.txt"), (ROOT / "THIRD_PARTY_NOTICES.md", "THIRD_PARTY_NOTICES.md")):
        (licenses / to).write_bytes(source.read_bytes())
    python = next(Path(sys.base_prefix).rglob("LICENSE.txt"))
    (licenses / "Python.txt").write_bytes(python.read_bytes())
    archive = output / f"R5-mod-card-mac-{'apple' if platform.machine() == 'arm64' else 'intel'}.zip"
    subprocess.run(["ditto", "-c", "-k", "--keepParent", str(folder), str(archive)], check=True)
    print(archive.name, archive.stat().st_size, "bytes, mod version", recipe["version"])


if __name__ == "__main__":
    main()
