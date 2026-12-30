"""The extra files for the card, with a made-up update file: nothing of Canon's is needed or in here."""
import hashlib
import random
import struct
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import subject_files as s

KEY, IV = bytes(range(16)), b"\xff" * 15 + b"\xfe"  # the counter runs over


def update():
    r = random.Random(1)
    detection = bytearray(r.randbytes(s.FIRST + 21 * s.MODEL))
    pictures = bytearray(s.AUTO_TABLE + 4 + 0x4000)
    struct.pack_into("<I", pictures, s.AUTO_TABLE + 4 * s.AUTO, 0x3000)
    pictures[s.AUTO_TABLE + 4 + 0x3000:s.AUTO_TABLE + 4 + 0x3000 + 888] = r.randbytes(888)
    table, at = b"", 0x100
    for address, part in ((s.PICTURES, pictures), (s.DETECTION, detection)):
        table += struct.pack("<6I", 0, 0, at, len(part), address, 0)
        at += len(part)
    clear = (bytes(0x10) + struct.pack("<4I", 2, 0x40, 24, 0)).ljust(0x40, b"\0") + table
    clear = clear.ljust(0x100, b"\0") + pictures + detection
    count = (len(clear) + 15) // 16
    stream = s.aes_blocks(KEY, b"".join(((int.from_bytes(IV, "big") + i) % 2 ** 128).to_bytes(16, "big") for i in range(count)))
    locked = (int.from_bytes(clear, "big") ^ int.from_bytes(stream[:len(clear)], "big")).to_bytes(len(clear), "big")
    return bytes(0x30) + struct.pack("<I", 0x40 - 16) + bytes(0x40 - 0x34 + 8) + IV + bytes(8) + locked, bytes(detection), bytes(pictures)


@unittest.skipUnless(sys.platform in ("win32", "darwin"), "Windows or macOS does the calculation")
class SubjectFiles(unittest.TestCase):
    def test_aes(self):  # FIPS 197, C.1
        self.assertEqual(s.aes_blocks(KEY, bytes.fromhex("00112233445566778899aabbccddeeff")).hex(), "69c4e0d86a7b0430d8cdb78070b4c55a")

    def test_key(self):
        self.assertEqual(s.parse_key(" 000102030405060708090a0b 0c0d0e0f\n"), KEY)
        for wrong in ("", "00" * 15, "zz" * 16):
            self.assertRaises(s.SubjectError, s.parse_key, wrong)

    def test_files(self):
        data, detection, pictures = update()
        self.assertRaisesRegex(s.SubjectError, "not the update file", s.make, data, KEY)
        with mock.patch.object(s, "UPDATE", hashlib.sha256(data).hexdigest()):
            self.assertRaisesRegex(s.SubjectError, "did not come out right", s.make, data, KEY)
            self.assertRaisesRegex(s.SubjectError, "key does not open", s.make, data, bytes(16))
            real, seen = hashlib.sha256, {}
            with mock.patch.object(s, "RESULTS", seen):
                try:
                    with mock.patch.object(s, "closed", side_effect=s.closed) as made:
                        s.make(data, KEY)
                except s.SubjectError:
                    pass
                bodies = [s.closed(call.args[0]) for call in made.call_args_list]
                seen.update(zip([*s.SIZES, s.ENGINE], (real(b).hexdigest() for b in bodies)))
                files = s.make(data, KEY)
                with tempfile.TemporaryDirectory() as folder:
                    self.assertIsNone(s.saved(folder))
                    s.put(folder, files)
                    self.assertEqual(s.saved(folder), files)
                    self.assertFalse(list(Path(folder).glob("*.NEW")))
                    (Path(folder) / "R5AF14.BIN").write_bytes(b"x")
                    self.assertIsNone(s.saved(folder))
                    s.put(folder, files)
                    self.assertEqual(s.saved(folder), files)
        for number, slot in ((13, 13), (14, 14), (18, 18), (20, 19), (22, 21)):
            at, size = s.FIRST + s.MODEL * (slot - 1), 0x20800 if number == 13 else s.SIZES[number] - 4
            self.assertEqual(files[number][:size], detection[at:at + size])
        self.assertEqual(files[13][0x20800:0x20800 + 888], pictures[s.AUTO_TABLE + 4 + 0x3000:][:888])
        self.assertEqual(files[19][:0x5420] + files[19][0x5420:0x5640], detection[:0x5420] + detection[0x7800:0x7A20])
        for data in files.values():
            self.assertEqual(sum(struct.unpack(f"<{len(data) // 4}I", data)) & 0xFFFFFFFF, s.MAGIC)


if __name__ == "__main__":
    unittest.main()
