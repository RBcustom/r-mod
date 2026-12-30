"""Put the built mod on a camera-formatted card (FAT32 or exFAT) and add Canon's two boot markers (Windows, as administrator).

usage: python tools/mod_card_write.py DRIVE_LETTER BUILD_DIR [--write]     (without --write it only looks)

Order: copy autoexec.bin and check it, back up the boot area, then write the marker sectors (FAT32: one, exFAT: four) and read them back.
A card therefore never has the markers without a program. The checks and the plan are in tools/cardprep/layout.py.
"""
import argparse
import ctypes
import hashlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
from cardprep import layout  # noqa: E402

# The only sector lists that may be written: all of them, or for exFAT the main half after an interrupted run.
SECTORS = {layout.FAT32: ([], [0]), layout.EXFAT: ([], [12, 23, 0, 11], [0, 11])}
SIZES = {"FAT32": (2 * 10**9, 34 * 10**9), "exFAT": (34 * 10**9, 2 * 10**12)}
QUIET = getattr(subprocess, "CREATE_NO_WINDOW", 0)
LOCK, UNLOCK, DISMOUNT = 0x90018, 0x9001C, 0x90020


def control(f, code):
    import msvcrt  # here, so that a Mac can use the rest of this file (mod_card_mac.py)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.DeviceIoControl.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_uint32,
                                       ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_void_p]
    done = ctypes.c_uint32()
    return bool(kernel.DeviceIoControl(msvcrt.get_osfhandle(f.fileno()), code, None, 0, None, 0,
                                       ctypes.byref(done), None))


def identify(letter):
    """The card's facts from Windows; refuses anything that is not a removable card as the camera formats it."""
    script = (f"$p=Get-Partition -DriveLetter {letter}; $d=Get-Disk -Number $p.DiskNumber; $v=Get-Volume -DriveLetter {letter};"
              "[pscustomobject]@{disk=$d.Number;size=$d.Size;bus=[string]$d.BusType;boot=$d.IsBoot;system=$d.IsSystem;"
              "sector=$d.LogicalSectorSize;offset=$p.Offset;psize=$p.Size;type=[string]$v.DriveType;fs=$v.FileSystem;"
              "parts=@(Get-Partition -DiskNumber $d.Number).Count} | ConvertTo-Json")
    out = subprocess.run(["powershell", "-NoProfile", "-Command", script], capture_output=True, text=True, check=True,
                         creationflags=QUIET)
    c = json.loads(out.stdout)
    low, high = SIZES.get(c["fs"], (0, 0))
    ok = (c["type"] == "Removable" and c["bus"] in ("USB", "SD") and not c["boot"]
          and not c["system"] and c["sector"] == 512 and c["parts"] == 1 and low < c["size"] < high)
    if not ok:
        raise SystemExit(f"Refused: {letter}: is not a card formatted in the camera: {c}")
    return c


def read_card(disk, volume, size):
    with open(disk, "rb", buffering=0) as f:
        mbr = f.read(512)
    volume.seek(0)
    area = volume.read(layout.AREA_BYTES)
    return mbr, area


def make_plan(mbr, area, card):
    layout.check_partition_start(mbr, area, disk_bytes=card["size"], reported_bytes=card["offset"],
                                 reported_size=card["psize"])
    plan = layout.plan_markers(mbr, area, disk_bytes=card["size"])
    if [w.sector for w in plan.writes] not in SECTORS[plan.filesystem]:
        raise SystemExit("Refused: unexpected plan.")
    if plan.volume.script_present:
        raise SystemExit("Refused: the card still has the script marker. Format it in the camera first.")
    return plan


def write_plan(disk, volume, card, plan, mbr):
    for w in plan.writes:
        volume.seek(w.offset)
        if volume.write(w.after) != len(w.after):
            raise SystemExit("The sector was not written completely. Do not use the card; format it in the camera.")
    os.fsync(volume.fileno())
    problems = layout.verify_written(plan, mbr, *read_card(disk, volume, card["size"]), disk_bytes=card["size"])
    if problems:
        raise SystemExit(f"Read-back differs: {[str(p) for p in problems]}. Do not use the card; format it in the camera.")


def plan_script(mbr, area, card):
    """The marker that makes the camera offer the card's Canon Basic script (PLAY, then SET)."""
    layout.check_partition_start(mbr, area, disk_bytes=card["size"], reported_bytes=card["offset"],
                                 reported_size=card["psize"])
    if layout.detect_filesystem(area[:512]) != layout.FAT32:
        raise SystemExit("This step needs a card of 4 to 32 GB. A larger card can only be used in step 5.")
    return layout.plan_script(mbr, area, disk_bytes=card["size"])


def look(letter, planner=make_plan):
    """(card, MBR, boot area, plan) of the card in this drive; writes nothing."""
    card = identify(letter)
    with open(rf"\\.\{letter}:", "rb", buffering=0) as volume:
        mbr, area = read_card(rf"\\.\PhysicalDrive{card['disk']}", volume, card["size"])
    return card, mbr, area, planner(mbr, area, card)


def mark(letter, planner, backups):
    """Back up the boot area, write the planned sector and read it back. Returns the backup folder, or None if nothing to do."""
    card, mbr, area, plan = look(letter, planner)
    if not plan.writes:
        return None
    backup = backups / time.strftime("%Y%m%d-%H%M%S")
    backup.mkdir(parents=True)
    (backup / "mbr.bin").write_bytes(mbr)
    (backup / "boot-area.bin").write_bytes(area)
    disk = rf"\\.\PhysicalDrive{card['disk']}"
    with open(rf"\\.\{letter}:", "r+b", buffering=0) as volume:
        for _ in range(20):
            if control(volume, LOCK):
                break
            time.sleep(0.5)
        else:
            raise SystemExit("Another program is using the card. Close Explorer windows showing it and try again. "
                             "The markers were not written.")
        try:
            now_mbr, now_area = read_card(disk, volume, card["size"])
            if not identify_disk(letter, card) or now_mbr != mbr:
                raise SystemExit("Refused: the card changed. The markers were not written.")
            write_plan(disk, volume, card, planner(now_mbr, now_area, card), mbr)
            control(volume, DISMOUNT)
        finally:
            control(volume, UNLOCK)
    return backup


def copy_mod(root, image, replace=False):
    """Put the mod on the card by way of a checked temporary copy, so a bootable card always has a whole program."""
    target, new = root / "AUTOEXEC.BIN", root / "AUTOEXEC.NEW"
    if target.exists() and not replace and target.read_bytes() != image:
        raise SystemExit("Refused: another AUTOEXEC.BIN is on the card.")
    with open(new, "wb") as f:
        f.write(image)
        f.flush()
        os.fsync(f.fileno())
    if new.read_bytes() != image:
        raise SystemExit("The copy on the card differs. The mod was not installed.")
    os.replace(new, target)
    if target.read_bytes() != image:
        raise SystemExit("The mod does not read back correctly. Do not use the card; format it in the camera.")


def install(letter, image, backups, replace=False):
    """The whole job: look first, then the program, then the markers. Returns mark()'s result."""
    look(letter)
    root = Path(f"{letter}:/")
    copy_mod(root, image, replace)
    backup = mark(letter, make_plan, backups)
    if (root / "AUTOEXEC.BIN").read_bytes() != image:
        raise SystemExit("The mod no longer reads back correctly. Do not use the card; format it in the camera.")
    return backup


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("letter")
    ap.add_argument("build", type=Path)
    ap.add_argument("--write", action="store_true")
    args = ap.parse_args()
    letter = args.letter.rstrip(":").upper()
    if len(letter) != 1 or letter not in "DEFGHIJKLMNOPQRSTUVWXYZ":
        raise SystemExit("Refused: drive letter.")
    image = (args.build / "autoexec.bin").read_bytes()
    want = json.loads((args.build / "build.json").read_text())["format"]["sha256"]
    if hashlib.sha256(image).hexdigest() != want:
        raise SystemExit("Refused: autoexec.bin does not match build.json.")
    for line in layout.describe_plan(look(letter)[3]):
        print(line)
    if not args.write:
        print("Only looked; nothing was written.")
        return
    print("Boot area backed up to", install(letter, image, ROOT / "card-backups"))
    print("Done and verified: the card is bootable and holds the mod.")


def identify_disk(letter, card):
    """Same disk as before; asks only for facts that Windows can give while the volume is locked."""
    out = subprocess.run(["powershell", "-NoProfile", "-Command",
                          f"$p=Get-Partition -DriveLetter {letter}; \"$($p.DiskNumber) $($p.Offset) $($p.Size)\""],
                         capture_output=True, text=True, creationflags=QUIET)
    return out.stdout.split() == [str(card["disk"]), str(card["offset"]), str(card["psize"])]


if __name__ == "__main__":
    main()
