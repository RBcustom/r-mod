"""mod_card_mac.py on a real Mac, with a card that is a disk image: real diskutil, real /dev/rdisk, a real FAT32 volume.

usage: python tests/real_mac_card.py     (only on a throw-away Mac such as GitHub's: it uses sudo)

Played: the password window (cardprep_fake_authopen.py), and that the image is an SD card. Not covered: a card reader, exFAT, a camera.
"""
import os
import plistlib
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import cardprep_images as images
import mod_card_mac
import mod_card_write as boot
from cardprep import cbasic, devices, layout, rawio


def camera_card(path):
    """An empty 16 GB card as the R5 formats it, with a DCIM folder; the file only takes the room that is used."""
    mbr, area, size = images.fat32_card()
    g, sector = images.LAB_FAT32, 512
    start, root = g["start_lba"] * sector, (g["reserved"] + g["fats"] * g["fat_sectors"]) * sector
    cluster = g["spc"] * sector
    end = b"\xff\xff\xff\x0f"
    with open(path, "wb") as f:
        f.truncate(size)
        for at, data in ((0, mbr), (start, area)):
            f.seek(at)
            f.write(data)
        for n in range(g["fats"]):
            f.seek(start + (g["reserved"] + n * g["fat_sectors"]) * sector)
            f.write(b"\xf8\xff\xff\x0f" + end * 3)  # 2: the root folder, 3: DCIM
        entry = lambda name, kind, first: name + bytes([kind]) + bytes(14) + first.to_bytes(2, "little") + bytes(4)
        f.seek(start + root)
        f.write(entry(b"EOS_DIGITAL", 8, 0) + entry(b"DCIM       ", 0x10, 3))
        f.seek(start + root + cluster)
        f.write(entry(b".          ", 0x10, 3) + entry(b"..         ", 0x10, 0))


def as_card(whole):
    """diskutil's own answers, but for this one disk it says what it would say about a card in a reader."""
    def run(argv, **kwargs):
        done = subprocess.run(argv, **kwargs)
        if "info" in argv and "-plist" in argv and argv[-1].startswith(whole):
            facts = plistlib.loads(done.stdout)
            facts.update(BusProtocol="USB", VirtualOrPhysical="Physical", Removable=True, RemovableMedia=True, Ejectable=True, SystemImage=False)
            done.stdout = plistlib.dumps(facts)
        return done
    return run


def main():
    with tempfile.TemporaryDirectory() as tmp:
        image, home = Path(tmp) / "card.img", Path(tmp) / "home"
        camera_card(image)
        out = subprocess.run(["hdiutil", "attach", "-imagekey", "diskimage-class=CRawDiskImage", "-plist", str(image)], capture_output=True, check=True).stdout
        whole = min((e["dev-entry"] for e in plistlib.loads(out)["system-entities"]), key=len).removeprefix("/dev/")
        try:
            subprocess.run(["sudo", "chown", str(os.getuid()), f"/dev/{whole}", f"/dev/r{whole}"], check=True)
            run = as_card(whole)
            ops = mod_card_mac.Ops(run=run, raw=rawio.RawAccess(command=images.fake_authopen()))

            def find():
                ask = lambda argv: plistlib.loads(run(argv, capture_output=True, check=True).stdout)
                root = devices.boot_wholes_macos(ask([devices.DISKUTIL, "info", "-plist", "/"]))
                return [devices.classify_macos(ask([devices.DISKUTIL, "info", "-plist", whole]), [ask([devices.DISKUTIL, "info", "-plist", whole + "s1"])], root, ops.buses)]

            cards = mod_card_mac.Cards(ops, find)
            found = cards.removable()
            assert len(found) == 1, (found, cards.why)
            folder = found[0]
            print("found", folder)
            boot_area = lambda: ops.raw.read(f"/dev/r{whole}", images.LAB_FAT32["start_lba"] * 512)
            facts = lambda: layout.inspect(*boot_area(), disk_bytes=images.LAB_FAT32["disk_bytes"])
            # The setup of a camera: the script files, then their marker.
            cards.look(folder, boot.plan_script)
            cbasic.stage_script_files(Path(folder), "dump", home / "card-files", confirmed_warnings=cbasic.card.inspect_card(Path(folder)).warnings)
            assert cards.mark(folder, boot.plan_script, home) and facts().script_present
            assert (Path(folder) / "extend.m").read_bytes() == cbasic.DUMP_SCRIPT
            print("script card ok")
            try:
                cards.install(folder, b"x", home)
                raise AssertionError("a script card was taken for the mod")
            except SystemExit as e:
                assert "script marker" in str(e), e
            # The camera formats the card again.
            ops.unmount(cards.known[folder])
            mbr, clean, _ = images.fat32_card()
            fd = os.open(f"/dev/r{whole}", os.O_RDWR)
            os.pwrite(fd, clean, images.LAB_FAT32["start_lba"] * 512)
            os.close(fd)
            assert cards.mount(cards.known[folder])
            # The mod, and an update of it.
            for mod, marks in ((os.urandom(114_080), True), (os.urandom(114_080), False)):
                assert bool(cards.install(folder, mod, home, replace=True)) == marks
                assert (Path(folder) / "AUTOEXEC.BIN").read_bytes() == mod and facts().markers_present
            print("mod card ok, update ok")
            cards.removable()
            assert cards.eject(folder) and not os.path.exists(folder)
            print("ejected; real Mac test passed")
        finally:
            subprocess.run(["hdiutil", "detach", "-force", f"/dev/{whole}"], capture_output=True)


if __name__ == "__main__":
    main()
