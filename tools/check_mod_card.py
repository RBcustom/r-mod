"""mod_card.py against a pretend camera and card.

usage: python tools/check_mod_card.py PROGRAM_DIR BUILD_DIR ROM_BEFORE ROM_AFTER
PROGRAM_DIR: made by make_mod_card.py. ROM_BEFORE and ROM_AFTER: copies of the camera's firmware without and with the BootDisk setting.
"""
import http.server
import json
import shutil
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

import make_mod_card
import mod_card as t
import mod_card_online as online
import mod_card_write as boot

sys.path.insert(0, str(boot.ROOT / "tests"))
import cardprep_images as images  # noqa: E402
import pretend_mac  # noqa: E402

if len(sys.argv) != 5:
    raise SystemExit(__doc__)
PROGRAM, BUILD, BEFORE, AFTER = (Path(a).resolve() for a in sys.argv[1:])
RECIPE = json.loads((PROGRAM / "recipe.json").read_text())


class Cards:
    """mod_card_write with the raw sectors in memory; the planning, copying and read-back checks are the real ones."""

    def format(self, exfat=False):
        self.mbr, self.area, self.size = images.exfat_card() if exfat else images.fat32_card()
        start = images.LAB_EXFAT if exfat else images.LAB_FAT32
        self.card = {"size": self.size, "offset": start["start_lba"] * 512, "psize": start["sectors"] * 512}

    def look(self, letter, planner):
        planner(self.mbr, self.area, self.card)

    def mark(self, letter, planner, backups):
        plan = planner(self.mbr, self.area, self.card)
        self.area = plan.after_area
        assert not boot.layout.verify_written(plan, self.mbr, self.mbr, self.area, disk_bytes=self.size)
        return backups if plan.writes else None

    def install(self, letter, image, backups, replace=False):
        boot.make_plan(self.mbr, self.area, self.card)
        boot.copy_mod(Path(letter), image, replace)
        self.mark(letter, boot.make_plan, backups)


class MacCards(Cards):
    """The same card in a pretend Mac: mod_card_mac.py does the work."""

    def do(self, name, folder, *args, **kwargs):
        return getattr(pretend_mac.cards(self, folder), name)(folder, *args, **kwargs)

    def look(self, *args):
        self.do("look", *args)

    def mark(self, *args):
        return self.do("mark", *args)

    def install(self, *args, **kwargs):
        self.do("install", *args, **kwargs)


def refused(fn, text):
    try:
        fn()
    except (Exception, SystemExit) as e:
        assert text in str(e), e
        return
    raise AssertionError("not refused: " + text)


def check_updates():
    """GitHub, played by a small server here, with a key made for this test: a newer version, and everything that must not be accepted."""
    now = {"body": b"", "code": 200}

    class Site(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            assert self.path in ("/update.r5", "/stored") and not self.headers.get("Authorization")
            code = now["code"] if self.path == "/stored" or now["code"] != 200 else 302  # GitHub sends downloads on to another address
            self.send_response(code)
            if code == 302:
                self.send_header("Location", "/stored")
            self.end_headers()
            self.wfile.write(now["body"] if code == 200 else b"")

        def log_message(self, *args):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Site)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    online.SITE, real = f"http://127.0.0.1:{server.server_port}/", online.KEY
    with tempfile.TemporaryDirectory() as tmp:
        key, home, mine = Path(tmp) / "key.pem", Path(tmp) / "home", RECIPE["version"]
        subprocess.run(["openssl", "genrsa", "-out", str(key), "3072"], capture_output=True, check=True)
        online.KEY = int(subprocess.run(["openssl", "rsa", "-in", str(key), "-noout", "-modulus"], capture_output=True, text=True, check=True).stdout.split("=")[1], 16)
        make = lambda version: make_mod_card.signed(RECIPE | {"version": version}, key)
        news = online.Updates(home, RECIPE)
        now["body"] = make(mine)
        assert not news.check() and news.recipe == RECIPE and not home.exists()
        now["body"] = good = make(mine + 1)
        assert news.check() and news.recipe["version"] == mine + 1
        assert online.Updates(home, RECIPE).recipe["version"] == mine + 1  # kept for the next start
        now["body"] = make(mine)
        assert not news.check() and news.recipe["version"] == mine + 1  # never back
        line, body = good.split(b"\n", 1)
        for bad in (b"", b"hello", body, b"\n" + body, b"00" * 384 + b"\n" + body, line + b"\n" + body.replace(b"focus", b"f0cus", 1),
                    line[:-2] + b"\n" + body, b"<html>", b"x" * (online.LIMIT + 5)):
            now["body"] = bad
            refused(news.check, "not genuine")
        now["body"], now["code"] = good, 404
        refused(news.check, "unexpected answer (404)")
        server.shutdown()
        server.server_close()
        refused(news.check, "can't be reached")
        online.KEY = real  # an update signed with another key
        assert online.Updates(home, RECIPE).recipe == RECIPE
        update = PROGRAM / "update.r5"
        assert not update.exists() or online.opened(update.read_bytes()) == RECIPE


def main(cards):
    with tempfile.TemporaryDirectory() as tmp:
        home, sd, cards = Path(tmp) / "home", Path(tmp) / "sd", cards

        def camera_format(exfat=False):
            shutil.rmtree(sd, ignore_errors=True)
            (sd / "DCIM").mkdir(parents=True)
            cards.format(exfat)

        def camera_script(rom):
            """PLAY, SET: only runs a script card, and does what its script says."""
            facts = boot.layout.inspect(cards.mbr, cards.area, disk_bytes=cards.size)
            assert facts.script_present and not facts.markers_present
            assert (sd / "script.req").read_bytes() == b"for DC_scriptdisk"
            assert (b"EnableBootDisk" in (sd / "extend.m").read_bytes()) == (rom == AFTER)
            shutil.copy(rom, sd / f"gang1{len(list(sd.glob('gang1*'))):02}.bin")

        guide = lambda: t.Guide(home, RECIPE, cards)  # a new one each time: the program may be closed between steps
        do = lambda: guide().do(str(sd))
        camera_format()
        do(), do()
        refused(do, "no new firmware copy")
        camera_script(BEFORE)
        do()
        assert guide().step == "enable"
        do()
        refused(do, "no new firmware copy")  # the first copy is still on the card
        camera_script(AFTER)
        do()
        assert guide().step == "mod"
        refused(do, "script marker")         # not formatted yet
        assert guide().step == "mod" and not (sd / "AUTOEXEC.BIN").exists()
        camera_format()
        do()
        tested = (BUILD / "autoexec.bin").read_bytes()
        good = lambda: ((sd / "AUTOEXEC.BIN").read_bytes() == tested and guide().step == "done" and
                        boot.layout.inspect(cards.mbr, cards.area, disk_bytes=cards.size).markers_present)
        assert good() and not (sd / "AUTOEXEC.NEW").exists()
        # An update: older mod and photos on the card.
        guide().back()
        (sd / "AUTOEXEC.BIN").write_bytes(b"older")
        (sd / "DCIM" / "photo.CR3").write_bytes(b"x")
        do()
        assert good() and (sd / "DCIM" / "photo.CR3").exists()
        # The mod on a larger (exFAT) card, again as an update, and after a run that stopped halfway.
        guide().back()
        camera_format(exfat=True)
        half = bytearray(cards.area)
        do()
        assert good() and boot.layout.inspect(cards.mbr, cards.area, disk_bytes=cards.size).filesystem == "exFAT"
        done = cards.area
        assert boot.layout.sha256(done) == images.LAB_EXFAT_ORACLE["after_sha256"]  # as on the card that booted a camera
        guide().back(), do()
        assert good() and cards.area == done
        half[12 * 512:] = done[12 * 512:]
        cards.area = bytes(half)
        guide().back(), do()
        assert good() and cards.area == done
        # The camera scripts need a small card; a larger one stays untouched.
        guide().go("script")
        camera_format(exfat=True)
        refused(do, "4 to 32 GB")
        assert [p.name for p in sd.iterdir()] == ["DCIM"] and guide().step == "script"
        # A camera whose setting is on already skips that step; one where it stayed off can't go on.
        for rom, before, after in ((AFTER, "copy", "mod"), (BEFORE, "enabled", None)):
            camera_format()
            guide().go(before, baseline={})
            shutil.copy(rom, sd / "gang100.bin")
            do() if after else refused(do, "still off")
            assert guide().step == (after or before)
        # Other firmware, or a damaged copy: refused, whichever checked place differs.
        rom = bytearray(BEFORE.read_bytes())
        for at, size, _ in RECIPE["checks"][::25] + RECIPE["checks"][-1:]:
            rom[at - t.BASE + size // 2] ^= 1
            refused(lambda: t.check_firmware(rom, RECIPE), "not the original EOS R5 version 2.2.1")
            rom[at - t.BASE + size // 2] ^= 1
        t.check_firmware(rom, RECIPE)
        refused(lambda: t.check_firmware(rom[:-1], RECIPE), "not the original")
        at = next(p[0] for p in RECIPE["parts"] if isinstance(p, list))
        rom[at] ^= 1
        refused(lambda: t.build(rom, RECIPE), "did not come out right")
        # The program with only the last step: a 128 GB card, the firmware copy chosen by hand, and nothing kept from another program.
        home2, picked = Path(tmp) / "home2", Path(tmp) / "gang100.bin"
        home2.mkdir()
        (home2 / "progress.json").write_text('{"step": "script"}')
        only = t.ModOnly(home2, RECIPE, cards)
        camera_format(exfat=True)
        assert only.step == "mod" and cards.size > 126 * 10**9
        clean = cards.area
        for data, text in ((None, "Choose the copy"), (b"x" * 100, "exactly 64 MB"), (bytes(rom), "not the original"), (bytes(t.cbasic.ROM_BYTES), "not the original")):
            if data:
                picked.write_bytes(data)
                only.firmware = picked
            refused(lambda: only.do(str(sd)), text)
            assert cards.area == clean and [p.name for p in sd.iterdir()] == ["DCIM"] and only.step == "mod" and not (home2 / "camera-firmware.bin").exists()
        shutil.copy(AFTER, picked)
        only.do(str(sd))
        assert (sd / "AUTOEXEC.BIN").read_bytes() == tested and only.step == "done" and cards.area == done
        assert (home2 / "progress.json").read_text() == '{"step": "script"}' and (home2 / "camera-firmware.bin").read_bytes() == AFTER.read_bytes()
        # What it says about a card: same, older, unknown, new.
        assert only.on_card(sd) == ("same", RECIPE["version"])
        for number in set(RECIPE["versions"].values()):
            (sd / "AUTOEXEC.BIN").write_bytes((BUILD.parent / f"focus-bracket-{number}{'-first' * (number == RECIPE['version'])}" / "autoexec.bin").read_bytes())
            assert only.on_card(sd) == ("old", number) and number <= RECIPE["version"]  # the same: "-first", given out before under this number
            bare = t.ModOnly(Path(tmp) / "home3", RECIPE, cards)  # an update needs no firmware copy
            bare.do(str(sd))
            assert bare.step == "done" and (sd / "AUTOEXEC.BIN").read_bytes() == tested and not (Path(tmp) / "home3").exists()
            bare.back(), bare.do(str(sd))  # the same version again
            assert (sd / "AUTOEXEC.BIN").read_bytes() == tested
        (sd / "AUTOEXEC.BIN").write_bytes(b"older")
        assert only.on_card(sd) == ("other", None)
        refused(lambda: t.ModOnly(Path(tmp) / "home3", RECIPE, cards).do(str(sd)), "Choose the copy")
        assert (sd / "AUTOEXEC.BIN").read_bytes() == b"older"
        (sd / "AUTOEXEC.BIN").unlink()
        assert only.on_card(sd) == ("new", None) and set(t.FOUND) == {"same", "old", "other", "new"}
        (sd / "R5FPS.CFG").write_bytes(b"settings")
        again = t.ModOnly(home2, RECIPE, cards)  # finds the copy by itself; an update keeps the photos
        (sd / "DCIM" / "photo.CR3").write_bytes(b"x")
        (sd / "AUTOEXEC.BIN").write_bytes(b"older")
        again.do(str(sd))
        again.back()
        assert again.step == "mod" and (sd / "AUTOEXEC.BIN").read_bytes() == tested and (sd / "DCIM" / "photo.CR3").exists() and cards.area == done
        assert (sd / "R5FPS.CFG").read_bytes() == b"settings"
        # The extra subject files: only for a version that uses them, only when all are there, and before the mod itself.
        files, keep = {n: bytes([n]) * 100 for n in t.subject_files.RESULTS}, t.subject_files.saved
        for uses, there in ((False, files), (True, None), (True, files)):
            t.subject_files.saved = lambda folder: there
            extra = t.ModOnly(home2, {**RECIPE, "subjects": uses}, cards)
            (sd / "AUTOEXEC.BIN").write_bytes(b"older")
            extra.do(str(sd))
            assert {p.name for p in sd.glob("R5AF*")} == ({t.subject_files.name(n) for n in files} if uses and there else set()), (uses, there is None)
            assert (sd / "AUTOEXEC.BIN").read_bytes() == tested
        t.subject_files.saved = keep
        # The key: kept only when it opened the file.
        make, t.subject_files.make = t.subject_files.make, lambda data, key: files
        update = home2 / "update.fir"
        update.write_bytes(b"x")
        refused(lambda: extra.make_subjects(update, "zz"), "32 characters")
        assert extra.key() == ""
        extra.make_subjects(update, " " + "0f" * 16 + "\n")
        assert extra.key() == "0f" * 16
        t.subject_files.make = make
        for n in files:
            (sd / t.subject_files.name(n)).unlink()
        camera_format()                          # a small card works too
        again.do(str(sd))
        assert (sd / "AUTOEXEC.BIN").read_bytes() == tested
        cards.area = boot.layout.plan_script(cards.mbr, images.fat32_area(images.fat32_sector(**images.LAB_FAT32)), disk_bytes=cards.size).after_area
        again.back()
        refused(lambda: again.do(str(sd)), "script marker")
    assert set(t.TEXT_MOD_ONLY) == {"mod", "done"}
    assert set(t.TEXT) == {"start", "script", "copy", "enable", "enabled", "mod", "done"}
    print("card tool: all steps, update, large card, wrong card, wrong firmware, mod only, updates: ok")


if __name__ == "__main__":
    for kind in (Cards, MacCards):
        main(kind())
    check_updates()
