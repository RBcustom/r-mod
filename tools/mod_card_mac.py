"""The card in a Mac, for mod_card.py: finds it, marks it and puts the mod on it, with the same checks as mod_card_write.py on Windows.

A card is named by its folder, like /Volumes/EOS_DIGITAL. diskutil finds, unmounts and mounts it; Apple's authopen asks for the
password and opens only that card (cardprep/devices.py and rawio.py, from R Mod). Nothing runs as root.
"""
import os
import time
from contextlib import contextmanager
from pathlib import Path

import mod_card_write as boot
from cardprep import devices, layout, rawio


class Ops(devices.MacOps):
    buses = ("Secure Digital", "USB")  # most Macs have no slot; a USB disk that isn't a removable card is still refused

    def raw_change(self, cand, make):
        """One password window: read the boot area, let make(mbr, area) plan, and write that plan. Returns (mbr, plan, result)."""
        self.refresh(cand)  # before opening: macOS shows no partitions while the whole card is open for writing
        fd = self.raw._open(self._device(cand), os.O_RDWR, None)
        try:
            start = cand.partition_offset
            mbr = rawio._read(fd, 0, layout.MBR_BYTES)
            rawio.check_start(mbr, None, start)
            area = rawio._read(fd, start, layout.AREA_BYTES)
            plan = make(mbr, area)
            if not plan.writes:
                return mbr, plan, None
            ranges = [(w.offset, len(w.after)) for w in plan.writes]
            problem = rawio.validate_ranges(ranges, plan.after_bytes)
            if problem:
                raise devices.DeviceError(problem)
            return mbr, plan, rawio._write_steps(fd, start, ranges, plan.after_bytes, layout.sha256(plan.expected_before),
                                                 layout.sha256(mbr), layout.sha256(area), [], [])
        except OSError as e:
            raise devices.DeviceError(f"The card could not be read: {e}") from e
        finally:
            os.close(fd)


@contextmanager
def plain():
    try:
        yield
    except devices.DeviceError as e:
        raise SystemExit(str(e)) from e


class Cards:
    def __init__(self, ops=None, find=None, wait=1.0):
        self.ops, self.wait = ops or Ops(), wait
        self.list = find or (lambda: devices.enumerate_macos(buses=Ops.buses))
        self.known, self.why = {}, ""

    def removable(self):
        """Folders of the cards that can be used. why: what is wrong with the others."""
        self.known, reasons = {}, []
        try:
            for c in self.list():
                if c.accepted and c.mounted:
                    self.known[c.mount_point] = c
                elif c.accepted:
                    reasons.append(f"The Mac has not opened {c.label()}. Take it out and put it back in.")
                elif c.bus in Ops.buses:
                    reasons.append(f"{c.label()} can't be used. " + " ".join(map(str, c.refusals)))
        except (devices.DeviceError, OSError) as e:
            reasons.append(f"The Mac could not look for cards: {e}")
        self.why = "\n".join(reasons)
        return list(self.known)

    def identify(self, folder):
        """The card and its facts, asked again; refuses anything that is not a card as the camera formats it."""
        folder = str(folder)
        if folder not in self.known:
            raise SystemExit("That card is no longer there. Press Look again.")
        cand = self.ops.refresh(self.known[folder])
        if cand.mounted and cand.mount_point != folder:
            raise SystemExit("The card has changed. Press Look again.")
        low, high = boot.SIZES.get(cand.filesystem, (0, 0))
        if not low < cand.disk_bytes < high:
            raise SystemExit(f"Refused: {cand.label()} is not a card formatted in the camera.")
        return cand, {"size": cand.disk_bytes, "offset": cand.partition_offset, "psize": cand.partition_bytes}

    def mount(self, cand):
        """Open the card's folder again. True if it is there under the same name."""
        for _ in range(5):
            self.ops.mount(cand)
            try:
                if self.ops.refresh(cand).mount_point == cand.mount_point:
                    return True
            except devices.DeviceError:
                pass
            time.sleep(self.wait)
        return False

    def look(self, folder, planner=boot.make_plan):
        """The plan for this card; writes nothing."""
        with plain():
            cand, card = self.identify(folder)
            self.ops.unmount(cand)
            try:
                mbr, area = self.ops.raw_read(cand, layout.AREA_BYTES)
            finally:
                back = self.mount(cand)
            plan = planner(mbr, area, card)
            if not back:
                raise SystemExit("The Mac did not open the card again. Nothing was written. Take it out, put it back in and press Look again.")
            return plan

    def mark(self, folder, planner, backups):
        """Back up the boot area, write the planned sectors and read them back. Returns the backup folder, or None if nothing to do."""
        with plain():
            cand, card = self.identify(folder)
            backup = Path(backups) / f"{time.strftime('%Y%m%d-%H%M%S')}-{time.time_ns() % 10**9:09}"

            def make(mbr, area):
                plan = planner(mbr, area, card)
                if plan.writes:
                    backup.mkdir(parents=True)
                    (backup / "mbr.bin").write_bytes(mbr)
                    (backup / "boot-area.bin").write_bytes(area)
                return plan

            self.ops.unmount(cand)
            try:
                mbr, plan, result = self.ops.raw_change(cand, make)
                if not plan.writes:
                    return None
                if not result["ok"]:
                    if not result["possibly_written"]:
                        raise SystemExit(f"Nothing was written to the boot area: {result['error']}")
                    raise SystemExit(f"The boot area was not written well ({result.get('error', 'it reads back differently')}). "
                                     "Do not use the card; format it in the camera.")
                problems = layout.verify_written(plan, mbr, bytes.fromhex(result["mbr_hex"]), bytes.fromhex(result["area_hex"]), disk_bytes=card["size"])
                if problems:
                    raise SystemExit(f"Read-back differs: {[str(p) for p in problems]}. Do not use the card; format it in the camera.")
                return backup
            finally:
                self.mount(cand)

    def install(self, folder, image, backups, replace=False):
        """The whole job: look first, then the program, then the markers. An update has them already: one password window less."""
        plan = self.look(folder)
        boot.copy_mod(Path(folder), image, replace)
        if plan.writes:
            backup = self.mark(folder, boot.make_plan, backups)
        else:
            backup = None
            with plain():
                cand, _ = self.identify(folder)
                self.ops.unmount(cand)  # so that the check below reads the card itself, not the Mac's memory
                self.mount(cand)
        target = Path(folder) / "AUTOEXEC.BIN"
        if not target.is_file():
            raise SystemExit("The mod was written, but the Mac did not open the card again for the last check. "
                             "Take the card out, put it back in and press the button again.")
        if target.read_bytes() != image:
            raise SystemExit("The mod no longer reads back correctly. Do not use the card; format it in the camera.")
        return backup

    def eject(self, folder):
        cand = self.known.get(str(folder))
        return bool(cand) and self.ops._diskutil("eject", cand.whole_id).returncode == 0
