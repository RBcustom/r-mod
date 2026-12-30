"""The card program on a Mac, with a pretend Mac and card (no Canon code, no card)."""
import sys
import tempfile
import types
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import pretend_mac
import cardprep_images as images
import mod_card_write as boot
from cardprep import devices, layout

IMAGE = b"a mod" * 1000


class MacCard(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home, self.folder = Path(tmp.name) / "home", str(Path(tmp.name) / "EOS_DIGITAL")
        (Path(self.folder) / "DCIM").mkdir(parents=True)
        self.insert(images.fat32_card())

    def insert(self, card):
        self.state = types.SimpleNamespace(**dict(zip(("mbr", "area", "size"), card)))
        self.clean = self.state.area
        self.cards = pretend_mac.cards(self.state, self.folder)
        self.ops = self.cards.ops

    def refused(self, text, fn, *args):
        with self.assertRaisesRegex(SystemExit, text):
            fn(*args)

    def install(self):
        return self.cards.install(self.folder, IMAGE, self.home, True)

    def mod(self):
        path = Path(self.folder) / "AUTOEXEC.BIN"
        return path.read_bytes() if path.exists() else None

    def test_new_card_and_update(self):
        for card in (images.fat32_card(), images.exfat_card()):
            self.insert(card)
            backup = self.install()
            self.assertEqual(((backup / "mbr.bin").read_bytes(), (backup / "boot-area.bin").read_bytes()), card[:2])
            self.assertTrue(layout.inspect(self.state.mbr, self.state.area, disk_bytes=self.state.size).markers_present)
            self.assertEqual((self.mod(), self.ops.mounted, self.ops.log.count("password")), (IMAGE, True, 2))
            done, self.ops.log = self.state.area, []
            self.assertIsNone(self.install())  # an update: one password window, nothing written to the boot area
            self.assertEqual((self.mod(), self.state.area, self.ops.log.count("password")), (IMAGE, done, 1))
            (Path(self.folder) / "AUTOEXEC.BIN").unlink()

    def test_script_marker_only_on_a_small_card(self):
        self.cards.mark(self.folder, boot.plan_script, self.home)
        self.assertTrue(layout.inspect(self.state.mbr, self.state.area, disk_bytes=self.state.size).script_present)
        self.refused("script marker", self.install)
        self.insert(images.exfat_card())
        self.refused("4 to 32 GB", self.cards.look, self.folder, boot.plan_script)
        self.assertEqual((self.state.area, self.ops.mounted, self.mod()), (self.clean, True, None))

    def test_usb_reader_but_no_usb_disk(self):
        self.ops.whole = {"BusProtocol": "USB"}
        self.assertEqual(self.cards.removable(), [self.folder])
        self.assertIn("not an SD card slot", str(devices.classify_macos(images.mac_whole(BusProtocol="USB"), [images.mac_part()], {"disk0"}).refusals))
        for wrong in ({"RemovableMedia": False}, {"Content": "GUID_partition_scheme"}, {"DeviceIdentifier": "disk0"}, {"WritableMedia": False},
                      {"BusProtocol": "Apple Fabric"}, {"VirtualOrPhysical": "Virtual"}):
            self.ops.whole = {"BusProtocol": "USB", **wrong}
            self.assertEqual(self.cards.removable(), [], wrong)
            self.assertEqual("can't be used" in self.cards.why, "BusProtocol" not in wrong)
            self.refused("no longer there", self.install)
        self.assertEqual((self.state.area, self.mod()), (self.clean, None))

    def test_another_card(self):
        self.ops.whole = {"Size": self.state.size - 512}
        self.refused("changed", self.install)
        self.ops.whole = {}
        self.ops.folder = self.folder + " 1"
        self.refused("changed", self.install)
        self.assertEqual((self.state.area, self.mod()), (self.clean, None))

    def test_password_cancelled(self):
        def cancel():
            raise devices.Cancelled("The password window was cancelled.")
        self.ops.at_open = cancel
        self.refused("cancelled", self.install)
        self.refused("cancelled", self.cards.mark, self.folder, boot.make_plan, self.home)
        self.assertEqual((self.state.area, self.mod(), self.ops.mounted), (self.clean, None, True))

    def test_stopped_while_writing(self):
        self.ops.stop = []
        self.refused("Nothing was written to the boot area", self.install)
        self.ops.stop = [0]
        self.refused("Do not use the card", self.install)
        self.assertTrue(self.ops.mounted)

    def test_card_not_opened_again(self):
        self.ops.back = False
        self.refused("Nothing was written", self.install)
        self.assertEqual((self.state.area, self.mod()), (self.clean, None))


if __name__ == "__main__":
    unittest.main()
