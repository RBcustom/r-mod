"""A Mac with one card, for the tests of tools/mod_card_mac.py: diskutil and the raw sectors are played, the rest is real."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import cardprep_images as images
import mod_card_mac
from cardprep import devices, layout


class Ops(mod_card_mac.Ops):
    """state: an object with mbr, area and size, the card's own bytes."""

    def __init__(self, state, folder):
        self.state, self.folder, self.mounted, self.log = state, str(folder), True, []
        self.whole, self.part = {}, {}  # what this Mac says differently
        self.stop = self.at_open = None  # a failure while writing; something that happens while the password window is open
        self.back = True  # the Mac opens the card again

    def now(self):
        exfat = self.state.area[3:11] == b"EXFAT   "
        whole = images.mac_whole(size=self.state.size, **self.whole)
        part = (images.mac_exfat_part if exfat else images.mac_part)(mount="/Volumes/CARD" if self.mounted else "", **self.part)
        found = devices.classify_macos(whole, [part], {"disk0"}, self.buses)
        # A test folder is not under /Volumes: put it in after the check.
        return devices.Candidate(**{**found.__dict__, "mount_point": self.folder if self.mounted else ""})

    def refresh(self, cand):
        now = self.now()
        if not now.accepted or not devices.same_card(cand, now):
            raise devices.DeviceError("The card changed since you chose it")
        return now

    def unmount(self, cand):
        assert self.mounted
        self.mounted = False
        self.log.append("unmount")

    def mount(self, cand):
        self.mounted = self.back
        return self.mounted, ""

    def raw_read(self, cand, length):
        assert not self.mounted and length == layout.AREA_BYTES
        self.password()
        return self.state.mbr, self.state.area

    def raw_change(self, cand, make):
        assert not self.mounted
        self.password()
        before = self.state.area
        plan = make(self.state.mbr, before)
        if not plan.writes:
            return self.state.mbr, plan, None
        if self.stop is not None:
            return self.state.mbr, plan, {"ok": False, "error": "stopped", "possibly_written": self.stop}
        self.state.area = plan.after_area
        return self.state.mbr, plan, {"ok": True, "possibly_written": [w.offset for w in plan.writes],
                                      "mbr_hex": self.state.mbr.hex(), "area_hex": self.state.area.hex()}

    def password(self):
        self.log.append("password")
        if self.at_open:
            self.at_open()


def cards(state, folder):
    ops = Ops(state, folder)
    made = mod_card_mac.Cards(ops, lambda: [ops.now()], wait=0)
    made.removable()
    return made
