"""The extra subjects of the mod (trains, planes, horses, learned tracker), made on this computer from YOUR OWN copy of Canon's firmware update for the EOS R6 Mark III.

usage: python tools/subject_files.py R6311200.FIR OUTPUT_DIR --key KEYFILE     (Windows or Mac)

Nothing of Canon's is in here, and neither is the key that opens the update file: KEYFILE is a text file with its 32 characters (0-9, a-f).
This file only says where the pieces are and what they must look like. Please don't share the files it makes: they are Canon's.
Only version 1.1.2 is known. The camera's own firmware is not changed: the mod reads the files from the card at every start.
"""
import argparse
import ctypes
import hashlib
import os
import struct
import sys
from pathlib import Path

UPDATE = "5b9dc299cdef468e9a5c432d00fa977216b08647af1e0ad9144fbdd1a53668cd"  # R6311200.FIR, version 1.1.2
MAGIC = 0x52354146
DETECTION, PICTURES = 0xF3880000, 0xE33C0000  # addresses of the two parts that are used
MODEL, FIRST = 0x27000, 0x8000
SIZES = {13: 0x21000, 14: 0x1C700, 15: 0x1D000, 16: 0x1D000, 17: 0x1D000, 18: 0x1C700, 20: 0x1D600, 21: 0x1D600, 22: 0x1D600}
AUTO_TABLE, AUTO = 0x46C7B0, 0xABA  # the picture for "Auto" goes behind model 13
ENGINE = 19
RESULTS = {  # what the tested files look like
    13: "46f883116a27ba8c7ad5e501cc5848fc47a9be85ed7a8636e08cde57640d358f",
    14: "4661e90ae96c663d5bbdf942b45fd37d49f29da937d4966bd93f22369073e5f8",
    15: "994c1ebf20e10fe6adc0684a77915f99ab8276344b2d9af689861547a397073e",
    16: "28732bb055ec3c8860688a95adcf7363af6888a65a92f9c0bd3267851fe9c80d",
    17: "f53b70eee99183d95500a62d320a5932ed0f8fbba4b9898722fea2bf219dc178",
    18: "0bc3313a168f60e07778e9617fdb6d40ce16cdcabbf774f8b4e1a350e3a6bd60",
    19: "58dcd9c3004dbd423498cba4ce75939851663c8d97dc9d259d8e09f83642ab66",
    20: "420081409c644d1edb4692a0dbb6aa9ac1934fb5035b1e5bc00e61fcdc1c7731",
    21: "a60446d6c5644921aa755b79b07daf353aafaf255e061b81aaa04d351a5343d5",
    22: "f65f04fed9dd310abf2dfdd3a1455b3f23acf5a7c5e7475bdf6a05cd83e0b09d",
}
name = "R5AF{}.BIN".format


class SubjectError(Exception):
    """Something the person can fix; the text says how."""


def parse_key(text):
    text = "".join(text.split())
    try:
        key = bytes.fromhex(text)
    except ValueError:
        key = b""
    if len(key) != 16:
        raise SubjectError("The key must be 32 characters: only 0-9 and a-f.")
    return key


def aes_blocks(key, blocks):
    """AES-128, block by block, by Windows or macOS itself."""
    if sys.platform == "darwin":
        out, done, size = ctypes.create_string_buffer(len(blocks)), ctypes.c_size_t(), ctypes.c_size_t
        crypt = ctypes.CDLL("/usr/lib/libSystem.B.dylib").CCCrypt
        crypt.argtypes = [ctypes.c_uint32] * 3 + [ctypes.c_char_p, size, ctypes.c_char_p, ctypes.c_char_p, size, ctypes.c_void_p, size, ctypes.c_void_p]
        crypt.restype = ctypes.c_int32
        status = crypt(0, 0, 2, key, len(key), None, blocks, len(blocks), out, len(blocks), ctypes.byref(done))  # encrypt, AES, ECB
        if status or done.value != len(blocks):
            raise OSError(f"macOS could not do the calculation ({status}).")
        return out.raw
    dll, algorithm, handle, done = ctypes.WinDLL("bcrypt"), ctypes.c_void_p(), ctypes.c_void_p(), ctypes.c_ulong()

    def ok(status):
        if status:
            raise OSError(f"Windows could not do the calculation ({status & 0xFFFFFFFF:#x}).")

    ok(dll.BCryptOpenAlgorithmProvider(ctypes.byref(algorithm), "AES", None, 0))
    try:
        mode = "ChainingModeECB"
        ok(dll.BCryptSetProperty(algorithm, "ChainingMode", ctypes.c_wchar_p(mode), 2 * len(mode) + 2, 0))
        ok(dll.BCryptGenerateSymmetricKey(algorithm, ctypes.byref(handle), None, 0, key, len(key), 0))
        try:
            out = ctypes.create_string_buffer(len(blocks))
            ok(dll.BCryptEncrypt(handle, blocks, len(blocks), None, None, 0, out, len(blocks), ctypes.byref(done), 0))
            return out.raw
        finally:
            dll.BCryptDestroyKey(handle)
    finally:
        dll.BCryptCloseAlgorithmProvider(algorithm, 0)


class Update:
    """Canon's update file; reads any piece of it without opening the rest."""

    def __init__(self, data, key):
        block = struct.unpack_from("<I", data, 0x30)[0] + 16
        self.key, self.start = key, int.from_bytes(data[block + 8:block + 24], "big")
        self.data = memoryview(data)[block + 32:]
        count, table, stride, _ = struct.unpack("<4I", self.read(0x10, 16))
        if stride != 24 or not 0 < count <= 256 or table + count * stride > len(self.data):
            raise SubjectError("The key does not open this file. Check that it was copied whole.")
        self.parts = {}
        for i in range(count):
            _, _, at, size, address, _ = struct.unpack("<6I", self.read(table + i * stride, stride))
            self.parts.setdefault(address, (at, size))

    def read(self, at, size):
        first, last = at // 16, (at + size + 15) // 16
        counters = b"".join(((self.start + i) % 2 ** 128).to_bytes(16, "big") for i in range(first, last))
        locked = bytes(self.data[16 * first:16 * last])
        if not size or len(locked) < at + size - 16 * first:
            raise SubjectError("The key does not open this file. Check that it was copied whole.")
        stream = aes_blocks(self.key, counters)[:len(locked)]
        clear = (int.from_bytes(locked, "big") ^ int.from_bytes(stream, "big")).to_bytes(len(locked), "big")
        return clear[at - 16 * first:at - 16 * first + size]

    def part(self, address, at, size):
        if address not in self.parts or at + size > self.parts[address][1]:
            raise SubjectError("The key does not open this file. Check that it was copied whole.")
        return self.read(self.parts[address][0] + at, size)


def closed(body):
    """With the last word that the mod checks: all words together are MAGIC."""
    return body + struct.pack("<I", (MAGIC - sum(struct.unpack(f"<{len(body) // 4}I", body))) & 0xFFFFFFFF)


def make(data, key):
    """{number: bytes of the file}, each exactly as tested, or a SubjectError."""
    if hashlib.sha256(data).hexdigest() != UPDATE:
        raise SubjectError("This is not the update file of the EOS R6 Mark III version 1.1.2 (R6311200.FIR), or the download is damaged.")
    update, out = Update(data, key), {}
    for number, size in SIZES.items():
        slot = number if number < ENGINE else number - 1
        model = update.part(DETECTION, FIRST + MODEL * (slot - 1), size)
        if number == 13:
            at, = struct.unpack("<I", update.part(PICTURES, AUTO_TABLE + 4 * AUTO, 4))
            head = update.part(PICTURES, AUTO_TABLE + 4 + at, 888)
            model = model[:0x20800] + head + model[0x20800 + 888:]
        out[number] = closed(model[:-4])
    engine = update.part(DETECTION, 0, 0x7A20)
    out[ENGINE] = closed((engine[:0x5420] + engine[0x7800:]).ljust(0x567C, b"\0"))
    if {n: hashlib.sha256(d).hexdigest() for n, d in out.items()} != RESULTS:
        raise SubjectError("The files did not come out right, so nothing was saved.")
    return dict(sorted(out.items()))


def put(folder, files):
    """Whole files only; one that is right already is left alone."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    for number, data in files.items():
        to = folder / name(number)
        if to.is_file() and to.read_bytes() == data:
            continue
        new = to.with_suffix(".NEW")
        try:
            with open(new, "wb") as f:
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
            if new.read_bytes() != data:
                raise SubjectError(f"{to.name} could not be written well. Try another card.")
            os.replace(new, to)
        finally:
            new.unlink(missing_ok=True)


def saved(folder):
    """The files of an earlier time, or None when one is missing or changed."""
    files = {}
    for number, want in RESULTS.items():
        path = Path(folder) / name(number)
        if not path.is_file():
            return None
        files[number] = path.read_bytes()
        if hashlib.sha256(files[number]).hexdigest() != want:
            return None
    return files


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("update", type=Path)
    ap.add_argument("output", type=Path)
    ap.add_argument("--key", type=Path, required=True)
    args = ap.parse_args()
    try:
        files = make(args.update.read_bytes(), parse_key(args.key.read_text()))
        put(args.output, files)
    except (SubjectError, OSError) as e:
        raise SystemExit(str(e))
    print(f"{len(files)} files made in {args.output}. Copy them to the card, next to AUTOEXEC.BIN. Please don't share them.")


if __name__ == "__main__":
    main()
