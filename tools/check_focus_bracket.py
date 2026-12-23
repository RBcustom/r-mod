"""Run the built mod's machine code together with Canon's ROM code on this computer and compare it with stock.

usage: python3 tools/check_focus_bracket.py BUILD_DIR --rom gang100.bin   (needs the package capstone)
Emulates only the shooting-control code around the patches. Lens, sensor, flash and timing are not modelled.
"""
import argparse
import heapq
import json
import random
import struct
import sys
import time
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path

from capstone import CS_ARCH_ARM, CS_MODE_THUMB, Cs
from capstone.arm import (ARM_CC_AL, ARM_OP_IMM, ARM_OP_MEM, ARM_OP_REG, ARM_REG_LR, ARM_REG_PC, ARM_REG_SP,
                          ARM_SFT_ASR, ARM_SFT_INVALID, ARM_SFT_LSL, ARM_SFT_LSR, ARM_SFT_ROR)

BASE, M32, STOP, STACK = 0xE0000000, 0xFFFFFFFF, 0x0FFFFFF0, 0x0E000000
CTX, STROBO, CHECKER, RELEASE_MANAGER = 0x01000000, 0x01010000, 0x01020000, 0x01030000
MD = Cs(CS_ARCH_ARM, CS_MODE_THUMB)
MD.detail = True
CC = {1: lambda n, z, c, v: z, 2: lambda n, z, c, v: not z, 3: lambda n, z, c, v: c, 4: lambda n, z, c, v: not c,
      5: lambda n, z, c, v: n, 6: lambda n, z, c, v: not n, 7: lambda n, z, c, v: v, 8: lambda n, z, c, v: not v,
      9: lambda n, z, c, v: c and not z, 10: lambda n, z, c, v: not c or z, 11: lambda n, z, c, v: n == v,
      12: lambda n, z, c, v: n != v, 13: lambda n, z, c, v: not z and n == v, 14: lambda n, z, c, v: z or n != v}
signed = lambda x: x - (1 << 32) if x >> 31 else x


class Camera:
    def __init__(self, rom, build=None):
        self.rom, self.ram, self.code, self.cache = rom, {}, {}, {}
        self.posts, self.sync, self.stubs, self.sym = [], [], {}, {}
        self.r, self.cleaned = [0] * 16, {}
        self.flags = (0, 0, 0, 0)
        if build:
            self.sym = json.loads((build / "symbols.json").read_text())
            image = (build / "autoexec.bin").read_bytes()
            start, load = self.sym["_resident_start"], self.sym["_resident_load_offset"]
            self.code[start] = image[load:load + self.sym["_resident_data_end"] - start]
            for h in json.loads((build / "feature-contract.json").read_text())["hooks"]:
                self.patch(int(h["va"], 16), h["length"], self.sym[h["destination"]] | 1)
        self.stub(0xE0773046, lambda c: 0)                                             # log level
        self.stub(0xE080A2D4, lambda c: 0)                                             # log
        self.stub(0xE07E8100, lambda c: 0)                                             # request to another processor
        self.stub(0xE06B143A, lambda c: c.posts.append(tuple(c.r[:4])) or 0)           # post an event
        self.stub(0xE06B151A, lambda c: c.sync.append(tuple(c.r[:4])) or 0)            # send an event now
        self.stub(0xE07CEE48, lambda c: 0)                                             # clock
        self.stub(0xE0C970BA, lambda c: 0)                                             # SendStroboBusyState
        self.stub(0xE080B0EC, lambda c: [c.w(c.r[0] + i, 0, 1) for i in range(c.r[1])] and 0)  # clear memory (ARM code)
        self.stub(0xE080B070, lambda c: [c.w(c.r[0] + i, c.byte(c.r[1] + i), 1) for i in range(c.r[2])] and c.r[0])
        self.stub(0xE093AAA4, self.canon_assert)
        for slot, at in ((0x1259C, CTX), (0x125D0, STROBO), (0x12594, CHECKER), (0x125F8, RELEASE_MANAGER)):
            self.w(slot, at)

    def canon_assert(self, c):
        raise AssertionError(f"Canon assert from {self.r[14]:#x}")

    def patch(self, va, length, destination):
        """What code_patch.c does: ldr.w pc,[literal], padded with nop."""
        lit = 6 if va & 2 else 4
        out = bytearray(bytes.fromhex("dff804f000bf" if va & 2 else "dff800f0") + struct.pack("<I", destination))
        out += b"\x00\xbf" * ((length - len(out)) // 2)
        assert len(out) == length and lit in (4, 6)
        self.code[va] = bytes(out)

    def stub(self, va, fn):
        self.stubs[va] = fn

    def byte(self, a):
        if a in self.ram:
            return self.ram[a]
        for start, data in self.code.items():
            if start <= a < start + len(data):
                return data[a - start]
        if BASE <= a < BASE + len(self.rom):
            return self.rom[a - BASE]
        return 0

    lowest = 0

    def rd(self, a, n=4):
        assert a >= self.lowest, f"read from {a:#x}"
        return sum(self.byte(a + i & M32) << 8 * i for i in range(n))

    def w(self, a, v, n=4):
        assert a >= self.lowest, f"write to {a:#x}"
        assert a < BASE and not any(s <= a < s + len(d) for s, d in self.code.items()), f"write to code at {a:#x}"
        for i in range(n):
            self.ram[a + i] = v >> 8 * i & 255

    def reg(self, i, insn):
        n = REGS[i]
        return (insn.address + 4) if n == 15 else self.r[n]

    def value(self, op, insn):
        if op.type == ARM_OP_IMM:
            return op.imm & M32
        v = self.reg(op.reg, insn)
        s, k = op.shift.type, op.shift.value
        if s == ARM_SFT_INVALID:
            return v
        return {ARM_SFT_LSL: v << k, ARM_SFT_LSR: v >> k, ARM_SFT_ASR: signed(v) >> k, ARM_SFT_ROR: v >> k | v << 32 - k}[s] & M32

    def address(self, op, insn):
        m = op.mem
        a = self.reg(m.base, insn)
        if m.base == ARM_REG_PC:
            a &= ~3
        if m.index:
            i = self.reg(m.index, insn) << (op.shift.value if op.shift.type == ARM_SFT_LSL else 0)
            a += i if not op.subtracted else -i
        return a + m.disp & M32

    def nz(self, v, c=None, o=None):
        self.flags = (v >> 31 & 1, int(v == 0), self.flags[2] if c is None else c, self.flags[3] if o is None else o)

    def add(self, a, b, carry, set_flags):
        t = a + b + carry
        v = t & M32
        if set_flags:
            self.nz(v, int(t > M32), int((signed(a) + signed(b) + carry) != signed(v)))
        return v

    def call(self, va, *args, stop=(), limit=60000, **regs):
        """Run until the function returns or reaches an address in stop."""
        for i in range(13):
            self.r[i] = 0x5A5A0000 + i
        for i, v in enumerate(args):
            self.r[i] = v & M32
        for k, v in regs.items():
            self.r[int(k[1:])] = v & M32
        self.r[13], self.r[14], pc = STACK, STOP | 1, va & ~1
        self.saved = self.r[4:12]
        while pc != STOP and pc not in stop:
            limit -= 1
            assert limit, f"endless loop at {pc:#x}, lr {self.r[14]:#x}"
            if pc in self.stubs:
                value = self.stubs[pc](self)
                if value is not ...:  # else: only looked at, Canon's code goes on
                    self.r[0] = (value or 0) & M32
                    pc = self.r[14] & ~1
                    continue
            pc = self.step(pc)
        if pc == STOP:
            assert self.r[13] == STACK and self.r[4:12] == self.saved, f"{va:#x} breaks the caller's registers"
        self.pc = pc
        return self.r[0]

    def step(self, pc):
        insn = self.cache.get(pc)
        if insn is None:
            raw = bytes(self.byte(pc + i) for i in range(4))
            insn = next(MD.disasm(raw, pc, 1), None)
            assert insn, f"not code: {pc:#x}"
            self.cache[pc] = insn
        nxt, ops, r = pc + insn.size, insn.operands, self.r
        m = insn.mnemonic.split(".")[0]
        if m.startswith("it") and set(m[1:]) <= {"t", "e"}:
            # Capstone reports each instruction of the block with its own condition when decoded together.
            n = len(m) - 1
            raw = bytes(self.byte(pc + i) for i in range(2 + 4 * n))
            for i in list(MD.disasm(raw, pc, n + 1))[1:]:
                self.cache[i.address] = i
                self.block = getattr(self, "block", set()) | {i.address}
            return nxt
        cc = insn.cc
        if cc != ARM_CC_AL and cc and not CC[cc](*self.flags):
            return nxt
        in_it = pc in getattr(self, "block", ())
        name = insn.insn_name() if hasattr(insn, "insn_name") else m
        s = insn.update_flags and not in_it
        if insn.update_flags and name.endswith("s") and name not in ("vmrs",):
            name = name[:-1]
        put = lambda i, v: r.__setitem__(REGS[i], v & M32)
        if name in ("b",):
            return ops[0].imm & M32
        if name in ("cbz", "cbnz"):
            return ops[1].imm & M32 if (self.reg(ops[0].reg, insn) == 0) == (name == "cbz") else nxt
        if name in ("bl", "blx"):
            r[14] = nxt | 1
            return ops[0].imm & ~1 & M32 if ops[0].type == ARM_OP_IMM else self.target(self.reg(ops[0].reg, insn))
        if name == "bx":
            return self.target(self.reg(ops[0].reg, insn))
        if name in ("tbb",):
            m = ops[0].mem
            return pc + 4 + 2 * self.rd(self.reg(m.base, insn) + self.reg(m.index, insn) & M32, 1)  # base not aligned
        if name == "mcr":
            assert insn.op_str.replace(" ", "").endswith(("c7,c10,#1", "c7,c10,1")), insn.op_str  # clean one line of the data cache
            line = self.r[REGS[ops[2].reg]] & ~31
            self.cleaned.update({line + i: self.byte(line + i) for i in range(32)})
            return nxt
        if name in ("nop", "hint", "dmb", "dsb") or m == "nop":
            return nxt
        if name in ("push", "pop", "ldm", "stm", "stmdb"):
            regs = ops if name in ("push", "pop") else ops[1:]
            at = 13 if name in ("push", "pop") else REGS[ops[0].reg]
            down = name in ("push", "stmdb")
            a = r[at] - (4 * len(regs) if down else 0)
            end, base_loaded = a if down else a + 4 * len(regs), False
            for i, o in enumerate(sorted(regs, key=lambda o: REGS[o.reg])):
                n = REGS[o.reg]
                if name in ("push", "stm", "stmdb"):
                    self.w(a + 4 * i, r[n])
                else:
                    v = self.rd(a + 4 * i)
                    base_loaded |= n == at
                    if n == 15:
                        nxt = self.target(v)
                    else:
                        r[n] = v
            if (name in ("push", "pop") or insn.writeback) and not base_loaded:
                r[at] = end
            return nxt
        if name in ("ldr", "ldrb", "ldrh", "ldrsh", "ldrsb", "ldrd", "str", "strb", "strh", "strd"):
            k = 2 if name.endswith("d") else 1
            a = self.address(ops[k], insn)
            post = len(ops) > k + 1
            size = 1 if "b" in name[3:] else 2 if "h" in name[3:] else 4
            base = ops[k].mem.base
            data = [self.reg(o.reg, insn) for o in ops[:k]]
            if post:
                put(base, a + ops[k + 1].imm)
            elif insn.writeback:
                put(base, a)
            for i in range(k):
                if name.startswith("str"):
                    self.w(a + 4 * i, data[i], size)
                    continue
                v = self.rd(a + 4 * i, size)
                if name in ("ldrsh", "ldrsb") and v >> 8 * size - 1:
                    v |= M32 << 8 * size & M32
                if ops[i].reg == ARM_REG_PC:
                    return self.target(v)
                put(ops[i].reg, v)
            return nxt
        v = [self.value(o, insn) for o in ops]
        d = ops[0].reg
        if name in ("cmp", "cmn", "tst"):
            if name == "tst":
                self.nz(v[0] & v[1])
            else:
                self.add(v[0], v[1] ^ M32 if name == "cmp" else v[1], int(name == "cmp"), True)
            return nxt
        if name in ("umull", "umlal"):
            out = v[2] * v[3] + (v[0] | v[1] << 32 if name == "umlal" else 0)
            put(ops[1].reg, out >> 32)
        elif name in ("mov", "movw"):
            out = v[1]
        elif name == "movt":
            out = v[0] & 0xFFFF | v[1] << 16
        elif name == "mvn":
            out = ~v[1] & M32
        elif name == "adr":
            out = (pc + 4 & ~3) + v[1]
        elif name in ("and", "orr", "eor", "bic", "orn"):
            a, b = (v[0], v[1]) if len(v) == 2 else v[1:]
            out = {"and": a & b, "orr": a | b, "eor": a ^ b, "bic": a & ~b, "orn": a | ~b}[name] & M32
        elif name in ("lsl", "lsr", "asr"):
            a, b = (v[0], v[1]) if len(v) == 2 else v[1:]
            b &= 255
            out = {"lsl": a << b, "lsr": a >> b, "asr": signed(a) >> b}[name] & M32
            if b and s:
                carry = (a << b) >> 32 & 1 if name == "lsl" else a >> b - 1 & 1
                self.flags = (*self.flags[:2], carry, self.flags[3])
        elif name in ("add", "addw", "sub", "subw", "adc", "sbc", "rsb"):
            a, b = (v[0], v[1]) if len(v) == 2 else v[1:]
            if name == "rsb":
                a, b = b, a
            carry = self.flags[2] if name in ("adc", "sbc") else int(name in ("sub", "subw", "rsb"))
            out = self.add(a, b if name.startswith("ad") else b ^ M32, carry, s)
            s = False
        elif name == "ubfx":
            out = v[1] >> v[2] & (1 << v[3]) - 1
        elif name == "bfi":
            mask = (1 << v[3]) - 1 << v[2]
            out = v[0] & ~mask | v[1] << v[2] & mask
        elif name == "clz":
            out = 32 - v[1].bit_length()
        elif name == "uxth":
            out = v[1] & 0xFFFF
        elif name == "sxth":
            out = (v[1] & 0xFFFF ^ 0x8000) - 0x8000 & M32
        elif name == "uxtb":
            out = v[1] & 255
        elif name in ("mul", "mla"):
            out = (v[1] * v[2] + (v[3] if name == "mla" else 0) if len(v) > 2 else v[0] * v[1]) & M32
        else:
            raise NotImplementedError(f"{pc:#x} {insn.mnemonic} {insn.op_str}")
        if s:
            self.nz(out)
        if d == ARM_REG_PC:
            return out & ~1
        put(d, out)
        return nxt

    def target(self, v):
        assert v & 1 or v in self.stubs, f"jump to non-Thumb {v:#x}"
        return v & ~1


REGS = {}
for _n in range(13):
    REGS[next(i for i in range(1, 200) if MD.reg_name(i) == (f"r{_n}" if _n not in (9, 10, 11, 12) else
                                                          {9: "sb", 10: "sl", 11: "fp", 12: "ip"}[_n]))] = _n
REGS.update({ARM_REG_SP: 13, ARM_REG_LR: 14, ARM_REG_PC: 15})


FIELDS = {0x4: (0, 1, 2, 3, 4, 5, 0x32, 0x36, 0x3A, 0x3C, 0x3D), 0x64: (0, 0, 0, 0, 1), 0x6C: (0, 0, 0, 0, 1),
          0x108: (0, 0, 0, 1), 0x56C: (0, 0, 0, 0, 1), 0x5C0: (0, 0, 0, 0, 1), 0x5C8: (0, 0, 1, 2),
          0x5CC: (0, 1, 2, 3), 0x5F4: (0, 0, 0, 0, 1), 0x6CC: (0, 0, 0, 1), 0xE38: (0, 0, 0, 0, 1),
          0xE5C: (0, 1, 1), 0xE90: (0, 0, 1), 0xE94: (0, 1), 0xF90: (0, 0, 1), 0xE40: (0, 2), 0x2F0: (0, 1, 2, 3),
          0x14: (0, 1, 4, 5, 7, 8, 0x12), 0x1C: (0, 1, 2), 0x264: (0, 1), 0x368: (0, 0x80), 0x480: (0, 0x100),
          0x5DC: (0, 1), 0x5F0: (0, 1), 0xF9C: (0, 0x600, 0xDF00), 0xFA4: (0, 0x600), 0x2C0: (0, 1), 0x2D8: (0, 2),
          0x1A74: (0, 0, 0, 1), 0x1A78: (0, 1), 0x1A2C: (0, 1, 2), 0x5C4: (0, 1, 2)}


def check_shutter_choice(rom, build, rounds, seed):
    """Canon's whole mode-and-sequence function E0771596, stock against patched, over random camera settings."""
    stock, mod, rng = Camera(rom), Camera(rom, build), random.Random(seed)
    refused, chosen, long, dark = 0, {}, 0, 0
    for _ in range(rounds):
        # Half the rounds stay close to an ordinary bracketing setup, so that few of them end in another mode.
        plain = rng.random() < 0.5
        setting = {k: v[0] if plain and rng.random() < 0.85 else rng.choice(v) for k, v in FIELDS.items()}
        if plain:
            setting |= {0xE5C: 1, 0x4: rng.choice((1, 2, 3, 4))}
        got = []
        for cam in (stock, mod):
            for a in [a for a in cam.ram if CTX <= a < CTX + 0x3000]:
                del cam.ram[a]
            for k, v in setting.items():
                cam.w(CTX + k, v)
            try:
                cam.call(0xE0771596)
            except AssertionError as e:  # a combination Canon has no sequence for
                assert "Canon assert" in str(e), e
                got.append(str(e))
                continue
            got.append((cam.rd(CTX + 0x5C4), cam.call(0xE077137C), cam.rd(CTX + 0x1A34 + 0x2C)))
        if got[0] != got[1] and setting[0x2F0]:  # electronic with a flash, which stock never has: the sequence it would have without
            for a in [a for a in mod.ram if CTX <= a < CTX + 0x3000]:
                del mod.ram[a]
            for k, v in (setting | {0x2F0: 0}).items():
                mod.w(CTX + k, v)
            mod.call(0xE0771596)
            if got[1][0] == 2:
                assert got[1] == (mod.rd(CTX + 0x5C4), mod.call(0xE077137C), mod.rd(CTX + 0x1A34 + 0x2C)), (setting, got)
                dark += 1
                continue
        # The mod may only differ where the focus-moving bracketing sequence is chosen, and only in the shutter mode.
        if isinstance(got[0], str):
            assert got[0] == got[1], (setting, got)
            refused += 1
            continue
        assert not isinstance(got[1], str), ("the mod causes a Canon assert", setting, got)
        if got[1][1] == 0x41 and setting[0xF9C] != 0xDF00:  # the mode Canon picks without bracketing
            for a in [a for a in stock.ram if CTX <= a < CTX + 0x3000]:
                del stock.ram[a]
            for k, v in (setting | {0xE5C: 0}).items():
                stock.w(CTX + k, v)
            stock.call(0xE0771596)
            assert got[0][1:] == got[1][1:] and got[1][0] == stock.rd(CTX + 0x5C4), (setting, got)
            chosen.setdefault(setting[0x5CC], {}).setdefault(got[1][0], 0)
            chosen[setting[0x5CC]][got[1][0]] += 1
        elif got[0] != got[1]:  # focus_long.c: electronic at 1 s or longer, where stock has LvNormal
            assert got[0] == (2, 0, 0) and got[1] == (2, 13, 0) and not 0 < setting[0xFA4] < 0x8000, (setting, got)
            assert setting[0xF9C] != 0xDF00 and "focus_long_key" in mod.sym, setting
            long += 1
    assert all(max(chosen[t], key=chosen[t].get) == want for t, want in ((0, 1), (1, 1), (2, 0), (3, 2)) if sum(chosen.get(t, {}).values()) >= 10), chosen  # fewer: chance
    return f"{rounds} random settings ({refused} impossible, refused alike); while bracketing, setting -> mode used (1 first curtain, 0 mechanical, 2 electronic): {chosen}; {long} long electronic exposures, {dark} electronic with a flash"


def check_lookups(rom, build):
    """Every sequence, phase and shutter mode: only bracketing with a non-electronic shutter changes."""
    stock, mod = Camera(rom), Camera(rom, build)
    ids = [struct.unpack_from("<I", rom, 0x1CD92D8 + 0x124 * i)[0] for i in range(0x90)]
    ids = ids[:ids.index(0x83)]
    lists = changed = 0
    rates = {}
    for mode in (0, 1, 2, 3):
        mod.w(CTX + 0x5C4, mode)
        for i in ids:
            for phase in range(6):  # ENTER first, as in the camera
                try:
                    a = stock.call(0xE0C9CEB6, i, phase)
                except AssertionError as e:  # a phase this sequence does not have
                    assert "Canon assert" in str(e)
                    try:
                        mod.call(0xE0C9CEB6, i, phase)
                    except AssertionError as f:
                        assert str(f) == str(e)
                        continue
                    raise SystemExit("stock asserts, mod does not")
                b = mod.call(0xE0C9CEB6, i, phase)
                if i == 0x41 and mode != 2:
                    first, count, name = (mod.rd(b + 4 * k) for k in range(3))
                    want = ("ENTER", "AFTER", "CONTI", "AFTER", "EXIT", "CANCEL")[phase]
                    assert rom[name - BASE:].split(b"\0")[0].decode().endswith(want) and count <= 64
                    lists += count
                else:
                    assert a == b, (hex(i), phase, mode)
            for third in range(4):
                for drive in (0, 1, 4, 5, 7, 8, 0x10, 0x12) if i == 0x41 else (4,):
                    mod.w(CTX + 0x14, drive)
                    a, b = stock.call(0xE0C9C210, i, mode, third), mod.call(0xE0C9C210, i, mode, third)
                    if i != 0x41 or mode == 2:
                        assert a == b
                        continue
                    slow, fast = (stock.call(0xE0C9C210, n, mode, third) for n in (3, 1 if drive == 0x12 else 2))
                    want = [stock.rd(slow + 4 * k) for k in range(9)]
                    if drive in (4, 8, 0x12):
                        want[0] = stock.rd(fast)
                    assert [mod.rd(b + 4 * k) for k in range(9)] == want and 3000 <= want[0] <= 12000, (mode, drive, want)
                    rates[mode, drive] = max(want[0], rates.get((mode, drive), 0))
                    changed += 1
    assert changed
    return f"{len(ids)} sequences x 6 phases x 4 modes; {lists} merged steps served; frames/s limit (mode, drive): { {k: v // 1000 for k, v in rates.items() if k[0] < 2 and k[1] in (0, 4, 0x12)} }"


STORE, LIVE, USER = 0x02000000, 0x02010000, 0x02020000


def settings_store(cam, setting):
    """Canon's settings store with only these values set."""
    cam.told = []
    for a in [a for a in cam.ram if STORE <= a < STORE + 0x30000 or 0x12670 <= a < 0x12690]:
        del cam.ram[a]
    cam.stub(0xE073C0A8, lambda c: c.told.append(tuple(c.r[:2])) or 0)  # tell the other modules
    cam.stub(0xE0365380, lambda c: 0)
    cam.stub(0xE080A04C, lambda c: [c.w(c.r[0] + i, c.byte(c.r[1] + i), 1) for i in range(c.r[2])] and c.r[0])
    for at, v in {0x12680: STORE, 0x12684: 1, STORE + 0x3534: LIVE, STORE + 0x3538: USER, STORE + 0x34B0: 0x02028000,
                  STORE + 0x35B8: 0x02029000}.items():
        cam.w(at, v)
    for (base, off), v in setting.items():
        cam.w(base + off, v)


def check_rules(rom, build, rounds, seed):
    """Canon's rules for shutter type, drive mode and flash firing: while bracketing, the mod must give exactly what stock
    gives without bracketing; otherwise what stock gives."""
    stock, mod, rng = Camera(rom), Camera(rom, build), random.Random(seed)
    ram = lambda cam: {a: v for a, v in cam.ram.items() if STORE <= a < STORE + 0x30000 and v}
    fields = {(LIVE, 8): (0, 1, 2, 3, 4, 5, 0xA, 0x16, 0x32, 0x3A, 0x3D), (LIVE, 0xB98): (0, 1, 2, 3), (LIVE, 0x918): (0, 1, 1),
              (LIVE, 0x4EC): (0, 0, 0, 1), (LIVE, 0x4F4): (0, 0, 0, 4), (LIVE, 0x5F4): (0, 0, 0, 1), (LIVE, 0xA34): (0, 0, 1),
              (LIVE, 0x670): (0, 1, 2), (USER, 0x670): (0, 1, 2), (LIVE, 0x4C0): (0, 4, 5, 0x10, 0x12), (LIVE, 0xB78): (0, 4, 5, 0x10, 0x12),
              (0x02029000, 0): (0, 0, 0, 1), (0x02028000, 0x23C): (0, 0, 0, 1), (STORE, 0x9EC): (0, 1, 3, 3, 3),
              (STORE, 0x31C): (0, 0, 0, 1), (STORE, 0x2C0): (0, 0, 0, 1), (STORE, 0x89C): (0, 1, 3), (STORE, 0x5E8): (0, 0, 1),
              (STORE, 0x2E0): (0, 0, 1)}
    out = []
    for label, rule, off, flag, aside, new_values in (
            ("shutter type", 0xE03CD148, 0xB98, 0x2B20, 0x33D0, (None, 0, 1, 2, 3)),
            ("drive mode", 0xE03AE810, 0x4C0, 0x2B2C, 0x33E8, (None, 0, 4, 5, 0x10, 0x12)),
            ("flash firing", 0xE03E4F6C, 0x670, 0x2A58, 0x31BC, (None, 0, 1, 2))):
        changed = same = 0
        for _ in range(rounds):
            setting = {k: rng.choice(v) for k, v in fields.items()}
            if rng.random() < 0.5:  # ordinary bracketing
                setting |= dict.fromkeys([(LIVE, 0x4EC), (LIVE, 0x4F4), (LIVE, 0x5F4), (LIVE, 0xA34), (0x02029000, 0),
                                          (0x02028000, 0x23C), (STORE, 0x31C), (STORE, 0x2C0)], 0)
                setting |= {(LIVE, 8): rng.choice((0, 1, 2, 3)), (LIVE, 0x918): 1, (STORE, 0x9EC): 3}
            if rng.random() < 0.3:  # a value Canon put aside earlier
                setting |= {(STORE, flag): 1, (STORE, aside): rng.choice(new_values[1:])}
            new, tell = rng.choice(new_values), rng.randrange(2)
            on = setting[LIVE, 0x918] == 1 and not (off == 0x670 and setting[LIVE, 8] == 4)  # firing: bulb as stock
            got = []
            for cam, s in ((stock, setting), (mod, setting), (stock, setting | {(LIVE, 0x918): 0})):
                settings_store(cam, s)
                cam.w(0x0202A000, new or 0)
                cam.call(rule, STORE, LIVE + off if new is None else 0x0202A000, 0, tell)
                assert cam.rd(LIVE + 0x918) == s[LIVE, 0x918]
                cam.w(LIVE + 0x918, 0)  # the third run only pretends
                got.append((ram(cam), cam.told))
            assert got[1] == got[2 if on else 0], (label, setting, new)
            changed += got[0] != got[1]
            same += got[0] == got[1]
        assert changed > rounds // 50 and same > rounds // 5, (label, changed, same)
        out.append(f"{label}: {changed} freed, {same} as stock")
    # Bracketing on and off, a change in the menu while it is on, and a camera that stock left with values put aside.
    ordinary = {(LIVE, 8): 3, (STORE, 0x9EC): 3}

    def run_rules(shutter=None, drive=None):
        for rule, off, value in ((0xE03AE810, 0x4C0, drive), (0xE03CD148, 0xB98, shutter), (0xE03E4F6C, 0x670, None)):
            mod.w(0x0202A000, value or 0)
            mod.call(rule, STORE, LIVE + off if value is None else 0x0202A000, 0, 1)
        return mod.rd(LIVE + 0xB98), mod.rd(LIVE + 0x4C0), mod.rd(LIVE + 0x670)

    for shutter in range(4):
        for drive in (0, 4, 5, 0x10, 0x12):
            for firing in (0, 1):
                want = lambda s, d: (s, d, 1 if s == 3 else firing)
                base = ordinary | {(LIVE, 0x670): firing, (USER, 0x670): firing}
                settings_store(mod, base | {(LIVE, 0xB98): shutter, (LIVE, 0x4C0): drive, (LIVE, 0xB78): drive})
                for on in (1, 0, 1, 1, 0):
                    mod.w(LIVE + 0x918, on)
                    assert run_rules() == want(shutter, drive), (shutter, drive, firing, on)
                mod.w(LIVE + 0x918, 1)
                for s, d in ((2, 0x12), (3, 4), (0, 0), (1, 5), (shutter, drive)):
                    assert run_rules(s, d) == want(s, d), (s, d, firing)
                settings_store(mod, base | {(LIVE, 0x918): 1, (LIVE, 0xB98): 3, (STORE, 0x2B20): 1, (STORE, 0x33D0): shutter,
                                            (STORE, 0x2B2C): 1, (STORE, 0x33E8): drive, (STORE, 0x2988): 1, (STORE, 0x3058): drive})
                assert run_rules() == want(shutter, drive), ("after stock", shutter, drive, firing)
    out.append("values survive on/off, can be changed while on, and come back after stock put them aside")
    return "\n  ".join(out)


def check_menus(rom, build):
    """Every main menu line and every drive mode, bracketing on and off: only the shutter line and three drive modes change."""
    table, gui, line = 0x1FDCEA4, 0x03000000, 0x03010000
    stock, mod = Camera(rom), Camera(rom, build)
    for cam in (stock, mod):
        cam.stub(0xE080A04C, lambda c: [c.w(c.r[0] + i, c.byte(c.r[1] + i), 1) for i in range(c.r[2])] and c.r[0])
        cam.w(0x171DC, gui)
    ids = [struct.unpack_from("<I", rom, table + 0x8C * i)[0] for i in range(0xAA)]
    freed, compared, skipped = [], 0, 0
    for on in (0, 1):
        for shutter in (0, 2, 3):
            for n in ids:
                got = []
                for cam in (stock, mod):
                    for a in [a for a in cam.ram if gui <= a < gui + 0x20000]:
                        del cam.ram[a]
                    cam.w(gui + 0x20C4, on)
                    cam.w(gui + 0x2100, shutter)
                    try:
                        cam.call(0xE0B19B0E, n, 0, 0, line, limit=20000)
                        got.append({a - line: v for a, v in cam.ram.items() if line <= a < line + 0x400 and v})
                    except (AssertionError, NotImplementedError, IndexError, KeyError) as e:
                        got.append(type(e).__name__ + str(e)[:40])
                if isinstance(got[0], str):  # a condition of this line needs more of the camera than is modelled
                    assert isinstance(got[1], str) or n == 0x118, (hex(n), got)
                    skipped += 1
                    continue
                compared += 1
                if got[0] != got[1]:
                    freed.append((n, on))
                    assert got[0].get(0) == 1 and not got[1], (hex(n), got)
    assert freed == [(0x118, 1)] * 3, freed
    drives = []
    for on in (0, 1):
        for value in range(0x18):
            got = []
            for cam in (stock, mod):
                cam.w(gui + 0x20C4, on)
                got.append(cam.call(0xE07A48D4, value))
            if got[0] != got[1]:
                assert on and got[0] and not got[1]
                drives.append(value)
    assert drives == [4, 5, 0x12], drives
    return f"shutter mode line open while bracketing, {compared} other cases as stock ({skipped} not modelled); drive modes opened: {drives}"


LIMITS = (*range(1, 13), 15)
OPTIONS, NO_ICON, NO_ISO, NO_LONG, NO_FORMAT, TRASH, RATE_BUTTON, FLASH = 72, 1, 2, 4, 8, 4, 7, 11  # state.options: a set bit is a switch that is off
RATE = 4 * 7  # focus_bracket_state.rate
ZEBRA = 4 * (8 + 9)  # focus_bracket_state.zebra
ZEBRAS = 7
GUI = 0x02030000  # Canon's GUI copy of the settings; +0x9D8: only Low-speed allowed


def check_drive(rom, build, rounds, seed):
    """Canon's whole chooser with a rate for Low-speed: over 3 frames/s everything it stores must be what High-speed + stores."""
    mod, rng = Camera(rom, build), random.Random(seed)
    mod.w(0x171DC, GUI)
    raised = kept = refused = 0
    for n in range(rounds):
        setting = {k: v[0] if rng.random() < 0.7 else rng.choice(v) for k, v in FIELDS.items()}
        setting[0x4] = rng.choice((1, 2, 3, 4, 0x2D))
        setting[0x5CC] = rng.choice((1, 2, 3))
        setting[0x14] = 5 if n % 4 else rng.choice((0, 1, 4, 7, 8, 0x10, 0x12))
        rate, low = rng.randrange(len(LIMITS) + 1), rng.choice((0, 0, 0, 1))
        plus = setting[0x14] == 5 and rate > 3 and not low
        got = []
        for r, drive in ((rate, setting[0x14]), (0, 0x12 if plus else setting[0x14])):
            for a in [a for a in mod.ram if CTX <= a < CTX + 0x3000]:
                del mod.ram[a]
            for k, v in (setting | {0x14: drive}).items():
                mod.w(CTX + k, v)
            mod.w(mod.sym["focus_bracket_state"] + RATE, r)
            mod.w(GUI + 0x9D8, low)
            try:
                mod.call(0xE0771596)
            except AssertionError as e:
                assert "Canon assert" in str(e), e
                got.append(str(e))
                continue
            assert mod.rd(CTX + 0x14) == drive
            got.append({a: v for a, v in mod.ram.items() if CTX <= a < CTX + 0x3000 and not CTX + 0x14 <= a < CTX + 0x18})
        assert got[0] == got[1], (setting, rate, low)
        refused += isinstance(got[0], str)
        raised, kept = raised + plus, kept + (not plus)
    assert raised > rounds // 4 and kept > rounds // 4 and refused < rounds // 2, (raised, kept, refused)
    return f"{rounds} random settings: {raised} exactly as High-speed +, {kept} exactly as without a rate ({refused} impossible, refused alike)"


def check_rate(rom, build, rounds, seed):
    """The frame rate limit: the INFO key that changes it, the names that show it, the rates Canon then works with."""
    stock, mod = Camera(rom), Camera(rom, build)
    rate_at = mod.sym["focus_bracket_state"] + RATE
    drawn = []
    # Key: whatever the event, Canon's handler must go on exactly as before.
    for cam in (stock, mod):
        cam.stub(0xE0B451F6, lambda c: drawn.append((c.r[0], c.rd(0x3C260))) or 0)
    used, rng = 0, random.Random(seed)
    for event in (0x1000000E, 0x1000000F, 0x10000014, 0x800, 0x42, 0):
        for item in (0, 9, 10, 11, 52):
            for drive in (0, 4, 5, 0x10, 0x11, 0x12):
                for dialog, fade in ((1, 0), (0, 0), (1, 1)):
                    got = []
                    for cam in (stock, mod):
                        for at, v in {0x359C0: dialog, 0x359C4: item, 0x359E0: fade, 0x192180: drive, 0x3C260: rng.choice((0x10AA, 0x109A, 0x1087))}.items():
                            cam.w(at, v)
                        cam.w(STACK + 0, 0x77)  # the handler's fifth argument
                        if cam is mod:
                            cam.w(rate_at, 3)
                        cam.call(0xE0B44620, 0x1111, 0x2222, event, 0x3333, stop=(0xE0B44630,))
                        got.append((cam.r[2:12], cam.r[13]))
                    assert got[0] == got[1], (event, item, got)
                    use = event == 0x1000000E and item == 10 and drive == 5 and dialog and not fade
                    assert mod.rd(rate_at) == (4 if use else 3) and drawn == ([(1, 0)] if use else []), (event, item, drive)
                    used += bool(use)
                    drawn.clear()
    for at, v in {0x359C0: 1, 0x359C4: 10, 0x359E0: 0, 0x192180: 5}.items():
        mod.w(at, v)
    mod.w(rate_at, 0)
    seen = []
    for _ in range(len(LIMITS) + 1):
        mod.call(0xE0B44620, 1, 0, 0x1000000E, 0, stop=(0xE0B44630,))
        seen.append(mod.rd(rate_at))
    assert seen == [*range(1, len(LIMITS) + 1), 0], seen
    # Names
    for cam in (stock, mod):
        cam.stub(0xE018FC20, lambda c: 0)
        cam.stub(0xE07E14A6, lambda c: 7)
        cam.stub(0xE026AD38, lambda c: 0 if c.r[1] == 0x999 else 0x05000000 + c.r[1] * 16 + c.r[0])
    for rate in range(len(LIMITS) + 1):
        mod.w(rate_at, rate)
        want = f"Low speed max {LIMITS[rate - 1]} fps" if rate else "Low speed stock fps"
        assert len(want) <= len("Low speed continuous")
        for dialog, item, drive in ((1, 10, 5), (0, 10, 5), (1, 9, 5), (1, 10, 4), (1, 10, 0x12), (1, 10, 0)):
            for at, v in {0x359C0: dialog, 0x359C4: item, 0x192180: drive}.items():
                mod.w(at, v)
            for string in (0, 1, 271, 0x899, 0x999, 0x1086, 0x1087, 0x1088, 0x1094, 0x109A, 0x10A0, 0x10AA, 0x10B4, 0x150A, 0x21C1, 0xFFFF):
                a, b = stock.call(0xE0B5D22C, string), mod.call(0xE0B5D22C, string)
                if string in (0x10AA, 0x109A) or (string == 0x1087 and (dialog, item, drive) == (1, 10, 5)):
                    assert bytes(mod.byte(b + i) for i in range(24)).split(b"\0")[0].decode() == want, (rate, hex(string))
                elif string not in (0x899, 0x150A):  # the shutter counts
                    assert a == b, (rate, hex(string), hex(a), hex(b))
    # Whatever Canon asks for on that item, turned dial (0) or not (1), is one of the served names.
    for cam in (stock, mod):
        cam.stub(0xE07D8586, lambda c: 3)
        cam.w(0x192180, 5)
        assert [cam.call(0xE061D79E, 10, level) for level in (0, 1)] == [0x10AA, 0x1087]
    # Rates
    lowered = same = 0
    fast = (1, 2, 3, 4, 5, 6, 0x0E, 0x41, 0x42, 0x47)  # the ones a continuous drive mode uses most
    for n in range(4 * rounds):
        sequence, mode = rng.choice(fast) if n % 2 else rng.randrange(0x49), rng.randrange(3)
        if sequence == 0x41:
            mode = 2  # the others: check_lookups and below
        drive, rate, tv = rng.choice((0, 4, 5, 8, 0x10, 0x11, 0x12, 4, 5, 0x12)), rng.randrange(len(LIMITS) + 1), rng.choice((0x1800, 0x0C00))
        for cam in (stock, mod):
            cam.w(CTX + 0x14, drive)
            cam.w(CTX + 0xF9C, tv, 2)
        mod.w(rate_at, rate)
        a, b = (c.call(0xE0C9C210, sequence, mode, rng.randrange(1)) for c in (stock, mod))
        want = [stock.rd(a + 4 * i) for i in range(9)]
        if rate and drive == 5 and want[0] != M32 and want[0] > LIMITS[rate - 1] * 1000:
            want[0] = LIMITS[rate - 1] * 1000
            lowered += 1
        else:
            assert a == b, (sequence, mode, drive, rate)
            same += 1
        assert [mod.rd(b + 4 * i) for i in range(9)] == want, (sequence, mode, drive, rate)
    assert lowered > rounds // 8 and same > rounds // 2, (lowered, same)
    for cam in (stock, mod):
        cam.w(CTX + 0xF9C, 0x1800, 2)
    mod.w(CTX + 0x14, 5)
    mod.w(0x171DC, GUI)
    for rate in range(1, len(LIMITS) + 1):  # merged bracketing, Low-speed
        mod.w(rate_at, rate)
        fps = mod.rd(mod.call(0xE0C9C210, 0x41, 0, 0))
        assert fps == min(12, LIMITS[rate - 1]) * 1000, (rate, fps)
        mod.w(GUI + 0x9D8, 1)  # only Low-speed allowed
        assert mod.rd(mod.call(0xE0C9C210, 0x41, 0, 0)) == min(3, LIMITS[rate - 1]) * 1000, rate
        mod.w(GUI + 0x9D8, 0)
        # Canon's own time between two frames (E0C9C2B4: sequence, Tv, shutter mode, ...), in microseconds, before it adds a long exposure
        for sequence, mode, top in ((1, 0, 12), (1, 1, 12), (0x0E, 2, 20), (0x41, 0, 12)):
            mod.stub(0xE0D4CB1C, lambda c: c.r.__setitem__(1, 0) or (c.r[1] << 32 | c.r[0]) // c.r[2])
            for i, v in enumerate((sequence, 0x1800, mode, 0, 0, 0, 0, 0)):
                mod.w(0x0202B000 + 4 * i, v)
            mod.call(0xE0C9C2B4, 0x0202B000, stop=(0xE0C9C310,))
            got, want = mod.r[5], 1000000 // min(top, LIMITS[rate - 1])
            assert abs(got - want) <= 1, (sequence, rate, got, want)
    mod.w(rate_at, 0)
    return (f"INFO used in {used} of 540 cases, the others as stock; 14 steps and back to Canon's own; {lowered} rates lowered, "
            f"{same} as stock; time between frames follows the limit")


class Burst:
    """Canon's between-frames wait, flash status and wait-bit code driven event by event."""

    def __init__(self, rom, build, external=1, mode=0, charged=1, firing=0):
        self.c = c = Camera(rom, build)
        self.t = 0
        for off, v in ((0x5C4, mode), (0xE5C, 1), (0x2C4, firing)):
            c.w(CTX + off, v)
        self.flash(external, charged)
        c.call(0xE0C9CEB6, 0x41, 0)

    def flash(self, external, charged):
        """A flash status report, as E0C99028 handles it."""
        self.c.w(CTX + 0x264, external, 1)
        self.c.w(CTX + 0x265, 0, 1)
        self.c.w(CTX + 0x28C, 4 * charged, 1)
        self.c.call(0xE0C98DA0)
        self.pump()

    def pump(self):
        """Deliver events posted to the wait-bit module; return whether the next frame was released."""
        released = False
        while self.c.posts:
            module, event, _, bits = self.c.posts.pop(0)
            if module == 6:
                self.c.call(0xE0CA1F62, self.c.rd(0x12594), event, 0, bits)
            released |= (module, event) == (5, 8)
        self.released = getattr(self, "released", False) or released
        return released

    def ask_next(self):
        self.released = False
        self.c.call(0xE0C7D692, stop=(0xE0C7D70A,), r4=RELEASE_MANAGER, r8=1, r9=0)
        self.pump()
        return self.released

    def ticks(self, n):
        for _ in range(n):
            self.t += 1
            if "focus_bracket_step" in self.c.sym:
                self.c.call(self.c.sym["focus_bracket_step"])
                self.pump()

    bits = property(lambda s: s.c.rd(CHECKER + 4))
    ignored = property(lambda s: s.c.rd(CHECKER + 0x80))


class Stack:
    """Canon's own decision after each frame of a stack (E0C7DB7C) and its own shutter button code (E029AF0A)."""
    SWITCHES, EVENTS, ANSWER = 0x01040000, 0x01041000, 0x01042000

    def __init__(self, rom, build, shots, mode=0):
        self.c = c = Camera(rom, build)
        c.w(0x128C8, self.SWITCHES)
        c.w(0x125B0, self.EVENTS)
        c.stub(0xE0287CAE, lambda c: 0)  # tells the camera control task
        c.stub(0xE0771EA8, lambda c: 0)  # works out the sequence of the next frame: check_shutter_choice
        for off, v in ((0x5C4, mode), (0xE5C, 1), (0xE70, 1), (0xE60, shots)):
            c.w(CTX + off, v)
        c.w(RELEASE_MANAGER + 0x88, shots)
        self.taken = 0

    def button(self, down):
        self.c.call(0xE029AF0A, down)

    def start(self):
        self.taken = 0
        self.c.w(CTX + 0x5D0, 0)
        self.c.call(0xE0C9CEB6, 0x41, 0)

    def tick(self):
        if "focus_bracket_step" in self.c.sym:
            self.c.call(self.c.sym["focus_bracket_step"])

    def frame(self, lens_end=0):
        """One more frame; what Canon does next: (answer, its second word, the reason it notes, registers kept)."""
        self.taken += 1
        self.c.w(CTX + 0x5D0, self.taken + 1)
        self.c.w(CHECKER + 4, 0x4000 * lens_end)
        for a in (self.ANSWER, self.ANSWER + 4, self.EVENTS + 0x94):
            self.c.w(a, 0xAA)
        self.c.call(0xE0C7DB7C, self.ANSWER, 0, 0)
        return tuple(self.c.rd(a) for a in (self.ANSWER, self.ANSWER + 4, self.EVENTS + 0x94))


def check_hold(rom, build, rounds, seed):
    rng = random.Random(seed)
    stock = Stack(rom, None, 999)
    stock.start()
    go, lens = stock.frame(), stock.frame(lens_end=1)
    stock.taken = 998
    full = stock.frame()
    assert go[0] != 4 and lens[0] == full[0] == 4 and lens != full, (go, lens, full)
    for mode in (0, 1, 2):
        # Held: goes on for as long as that lasts, up to 999. Let go: the next answer is the one for the end of the lens' travel.
        for let_go in (1, 2, 7, *(rng.randrange(1, 999) for _ in range(rounds // 100)), 999):
            s = Stack(rom, build, 999, mode)
            s.button(1)
            s.start()
            for n in range(1, 999):
                if n == let_go:
                    s.button(0)
                answer = s.frame()
                assert answer == (lens if n >= let_go else go), (mode, let_go, n, answer)
                if n >= let_go:
                    break
            else:
                assert s.frame() == full
        # The lens at its end while held: as stock.
        s = Stack(rom, build, 999, mode)
        s.button(1)
        s.start()
        assert s.frame() == go and s.frame(lens_end=1) == lens
        # Started without the button held: as stock. Pressing it goes on; letting go then ends it, also a tap between two frames.
        s = Stack(rom, build, 999, mode)
        s.button(1)
        s.button(0)
        s.start()
        for _ in range(20):
            s.tick()
            assert s.frame() == go
        s.button(1)
        s.tick()
        assert s.frame() == go
        s.button(0)
        s.tick()
        assert s.frame() == lens
        s.start()  # the next one starts afresh
        s.tick()
        assert s.frame() == go
        # Any other number of shots: exactly as stock, whatever the button does.
        for shots in (2, 3, 100, 998):
            a, b = Stack(rom, None, shots, mode), Stack(rom, build, shots, mode)
            for x in (a, b):
                x.button(1)
                x.start()
            for n in range(1, shots + 1):
                down = rng.randrange(2)
                for x in (a, b):
                    x.button(down)
                    x.tick()
                end = rng.randrange(50) == 0
                assert a.frame(end) == b.frame(end), (mode, shots, n)
    # Without bracketing the new code is not reached at all.
    for held in (0, 1):
        pair = [Stack(rom, x, 999) for x in (None, build)]
        for x in pair:
            x.c.w(CTX + 0xE70, 0)
            x.button(1)
            x.start()
            x.button(held)
        assert pair[0].frame() == pair[1].frame()
    return "with 999 shots a stack ends after the frame during which the button is let go, as at the end of the lens' travel; any other number as stock"


def check_order(rom, build, rounds, seed):
    """Run the step lists the mod serves with random step times, as Canon's runner does: a step starts when all it waits for are done."""
    rng = random.Random(seed)
    mod = Camera(rom, build)
    mod.w(CTX + 0xE5C, 1)
    must = {1: (("ShootTransendCheck", "LvAfFocusShiftNextPosition"),     # the lens moves only when the frame is off the sensor
                ("LvAeGetSimpleLvAv", "AeReCalcOrLockExposureParam"),     # live view has its exposure before the next one is written
                ("LvAfFocusShiftNextPosition", "LvAfPredictDriveStartForLv"),  # one focus drive at a time
                ("AeReCalcOrLockExposureParam", "PoEventShootEnd"),       # the next frame starts from here
                ("LensSimpleLvEmdClose", "LvGo"), ("LvGo", "PoEventShootEnd"))}
    must[3] = must[1]
    overlap = 0
    for mode in (0, 1):
        mod.w(CTX + 0x5C4, mode)
        for phase in range(6):
            row = mod.call(0xE0C9CEB6, 0x41, phase)
            first, count = mod.rd(row), mod.rd(row + 4)
            steps = [[mod.rd(first + 32 * i + 4 * k) for k in range(8)] for i in range(count)]
            names = [rom[r[6] - BASE:].split(b"\0")[0].decode() for r in steps]
            before = [r[2] | r[3] << 32 for r in steps]
            after = [r[4] | r[5] << 32 for r in steps]
            assert all((after[i] >> j & 1) == (before[j] >> i & 1) for i in range(count) for j in range(count))
            for _ in range(max(rounds // 10, 20)):
                start, end, left, now = {}, {}, [m.bit_count() for m in before], 0.0
                ready, running = [i for i in range(count) if not left[i]], []
                while ready or running:
                    for i in ready:
                        start[i], end[i] = now, now + rng.choice((0.01, 1, 10, 60)) * rng.random()
                        heapq.heappush(running, (end[i], i))
                    now, i = heapq.heappop(running)
                    ready = [j for j in range(count) if after[i] >> j & 1]
                    for j in ready:
                        left[j] -= 1
                    ready = [j for j in ready if not left[j]]
                assert len(end) == count, (mode, phase, "the list stops")
                at = {n: (start[i], end[i]) for i, n in enumerate(names)}
                for a, b in must.get(phase, ()):
                    assert at[a][1] <= at[b][0], (mode, phase, a, b)
                if phase == 1:
                    overlap += at["LvSet"][0] < at["AeReCalcOrLockExposureParam"][1]
    assert overlap  # live view does not wait for the focus move any more
    return "every list ends whatever the steps take; focus moves after the read-out, and the next frame waits for focus, exposure and live view"


def check_flash_wait(rom, build):
    out = []
    # 999 frames: each waits for the flash, none is skipped, and nothing is left behind.
    b = Burst(rom, build)
    for n in range(999):
        b.flash(1, 0)
        assert not b.ask_next(), n
        b.ticks(5)
        assert not b.released
        b.flash(1, 1)
        assert b.released and not b.bits & 0x40, n
        b.c.call(0xE0C9CEB6, 0x41, 2)
    b.c.call(0xE0C9CEB6, 0x41, 4)
    b.ticks(5)
    assert (b.bits, b.ignored) == (0, 0)
    out.append("999 frames each waited for the flash; clean at the end")
    # Flash dies mid-stack: released after 60 s, later frames do not wait, and it recovers when the flash does.
    b = Burst(rom, build)
    b.flash(1, 0)
    assert not b.ask_next()
    b.ticks(3000)
    assert not b.released
    b.ticks(1)
    assert b.released and b.ask_next()
    b.flash(1, 1)
    b.ticks(1)
    assert (b.bits, b.ignored) == (0, 0)
    b.flash(1, 0)
    assert not b.ask_next()
    out.append("dead flash: released after 3000 ticks, waits again once it recharges")
    # Flash taken off while waiting: released at once.
    b.flash(0, 0)
    assert b.released
    out.append("flash removed while waiting: released")
    # Canon resets its ignore mask while the mod needs it: set again, and only once per reset.
    b = Burst(rom, build)
    b.flash(1, 0)
    b.c.call(0xE0C9CEB6, 0x41, 4)
    b.ticks(3)
    for _ in range(2):
        b.c.w(CHECKER + 0x80, 0)
        b.c.call(b.c.sym["focus_bracket_step"])
        b.c.call(b.c.sym["focus_bracket_step"])
        assert len(b.c.posts) == 1, b.c.posts
        b.pump()
        b.ticks(1)
        assert b.ignored == 0x40 and not b.c.posts
    out.append("Canon resets the ignore mask: restored")
    # Bulb, for which Canon picks a non-electronic mode by itself: stock lists and timing.
    stock, mod = Camera(rom), Camera(rom, build)
    for c in (stock, mod):
        c.w(CTX + 0x5C4, 1)
        c.w(CTX + 0xF9C, 0xDF00, 2)
    for phase in range(6):
        assert stock.call(0xE0C9CEB6, 0x41, phase) == mod.call(0xE0C9CEB6, 0x41, phase)
    assert stock.call(0xE0C9C210, 0x41, 1, 0) == mod.call(0xE0C9C210, 0x41, 1, 0)
    out.append("bulb: same as stock")
    # Stack ends with the flash still charging: the next photo is not blocked.
    b = Burst(rom, build)
    b.flash(1, 0)
    b.c.call(0xE0C9CEB6, 0x41, 4)
    b.ticks(1)
    assert b.c.call(0xE0CA20C0, 0x30) == 1
    b.flash(1, 1)
    b.ticks(1)
    assert (b.bits, b.ignored) == (0, 0)
    out.append("stack ends while charging: next photo not blocked, state restored")
    # Same for a burst cut off without any end phase, followed by a normal photo.
    b = Burst(rom, build)
    b.flash(1, 0)
    b.c.call(0xE0C9CEB6, 0, 0)
    b.ticks(1)
    assert b.c.call(0xE0CA20C0, 0x30) == 1
    out.append("interrupted stack: next photo not blocked")
    # Where the mod must behave exactly like stock.
    for label, kw in (("no flash", {"external": 0}), ("flash never reports charged", {"charged": 0}),
                      ("electronic shutter", {"mode": 2}), ("flash firing disabled", {"firing": 1})):
        pair = [Burst(rom, x, **kw) for x in (None, build)]
        for b in pair:
            b.seen = []
            for ext, charged in ((kw.get("external", 1), 0), (kw.get("external", 1), 1), (kw.get("external", 1), 0)):
                b.flash(ext, charged)
                b.seen.append((b.ask_next(), b.bits, b.ignored))
                b.ticks(3)
        assert pair[0].seen == pair[1].seen, (label, pair[0].seen, pair[1].seen)
        out.append(f"{label}: same as stock")
    return "\n  ".join(out)


class Card:
    """The built settings-file code (focus_store.c) on a pretend card; every step() is one 20 ms worker tick."""
    PATH = "B:/R5FPS.CFG"

    def __init__(self, rom, build, files):
        self.c = c = Camera(rom, build)
        self.files, self.log, self.fail, self.open = files, [], None, None
        self.at = c.sym["focus_bracket_state"] + RATE
        text = lambda a: bytes(c.byte(a + i) for i in range(16)).split(b"\0")[0].decode()

        def call(name, fn):
            def run(c):
                assert not c.rd(0xA0D4), "a file call while a photo is being written"
                self.log.append(name)
                return -1 if self.fail == name else fn(c)
            return run

        def opened(c, mode):
            assert text(c.r[0]) == self.PATH and self.open is None
            if mode == "open" and self.PATH not in files:
                return -1
            if mode == "create":
                assert self.PATH not in files
                files[self.PATH] = b""
            self.open = mode
            return 5

        def read(c):
            assert c.r[0] == 5 and self.open == "open" and c.r[1] & 0x40000000 and c.r[2] == 512
            for i, v in enumerate(files[self.PATH][:512]):
                c.w(c.r[1] + i, v, 1)
            return len(files[self.PATH][:512])

        def write(c):
            size = c.rd(c.r[13])
            assert (c.r[0], c.r[3], size, self.open) == (5, 0, 512, "create")
            files[self.PATH] = bytes(c.byte(c.r[2] + i) for i in range(size))
            return size

        def mapped(c):
            assert c.r[1] % 64 == 0 and c.r[2:4] == [512, 0] and c.rd(c.r[13]) == 1
            c.w(c.r[0], c.r[1])
            c.w(c.r[0] + 4, 0)
            return 0

        def close(c):
            assert c.r[0] == 5 and self.open
            self.open = None
            return 0

        def flush(c):
            assert text(c.r[0]) == "B:/" and not self.open
            return 0

        def remove(c):
            assert text(c.r[0]) == self.PATH
            return 0 if files.pop(self.PATH, None) is not None else -1

        for va, name, fn in ((0xE07E1E4A, "open", lambda c: opened(c, "open")), (0xE07E1F0A, "create", lambda c: opened(c, "create")),
                             (0xE07E2110, "read", read), (0xE07E2D6E, "close", close), (0xE07E207C, "remove", remove),
                             (0xE07F068A, "map", mapped), (0xE07E283E, "write", write), (0xE07F0718, "unmap", lambda c: 0),
                             (0xE07E40EE, "flush", flush)):
            c.stub(va, call(name, fn))
        c.stub(0xE0808DD8, lambda c: 0)
        self.ready, self.asked = 1, 0

        def mount(c):
            assert text(c.r[0]) == "B:/" and not c.rd(0xA0D4)
            self.asked += 1
            return self.ready
        c.stub(0xE07E4860, mount)
        c.stub(c.sym["root_mod_active"] & ~1, lambda c: 1)

    rate = property(lambda s: s.c.rd(s.at), lambda s, v: s.c.w(s.at, v))
    options = property(lambda s: s.c.rd(s.at - RATE + OPTIONS), lambda s, v: s.c.w(s.at - RATE + OPTIONS, v))
    zebra = property(lambda s: s.c.rd(s.at - RATE + ZEBRA), lambda s, v: s.c.w(s.at - RATE + ZEBRA, v))

    def step(self, n=1):
        for _ in range(n):
            self.c.call(self.c.sym["focus_store_step"])
        log, self.log = self.log, []
        assert self.open is None
        return log


def check_store(rom, build):
    """The frame rate survives power-off, and nothing on the card can make it anything but a rate INFO offers."""
    load = ["open", "read", "close"]
    save = ["remove", "create", "map", "write", "unmap", "close", "flush"]
    files = {}
    on = lambda: Card(rom, build, files)
    k = on()
    assert k.step(47) == [] and k.step() == ["open"] and k.rate == 0 and k.step(300) == [] and not files
    for rate in (*range(1, len(LIMITS) + 1), 0):
        k.rate = rate
        assert k.step(25) == [] and k.step(1) == save and k.step(200) == [], rate
        k = on()  # power-off and on
        assert k.step(47) == [] and k.rate == 0 and k.step() == load and k.rate == rate and k.step(200) == [], rate
    # Pressing on: saved once, half a second after the last press. Back to the stored one: not at all.
    for rate in range(1, 9):
        k.rate = rate
        assert k.step(20) == []
    assert k.step(120) == save
    k.rate = 3
    k.step(20)
    k.rate = 8
    assert k.step(300) == []
    # A choice made before the file is read stays and is stored.
    k = on()
    k.rate = 5
    assert k.step(48) == load and k.rate == 5 and k.step(150) == save
    # The zebra look is kept as well, alone and together with a rate; a file of build 9 has none.
    for zebra, rate in ((1, 0), (7, 13), (3, 5), (0, 5)):
        k.zebra, k.rate = zebra, rate
        assert k.step(60) == save
        k = on()
        assert k.step(48) == load and (k.zebra, k.rate) == (zebra, rate)
    for words, want in (((5, 5 ^ M32, 0, 0), (5, 0)), ((5, 5 ^ M32, 8, 8 ^ M32), (5, 0)), ((5, 5 ^ M32, 2, 2), (5, 0)), ((5, 5 ^ M32, 7, 7 ^ M32), (5, 7))):
        k = Card(rom, build, {Card.PATH: struct.pack("<5I", 0x31535046, *words) + bytes(492)})
        assert k.step(48) == load and (k.rate, k.zebra) == want, words
    # The switches of the settings page; a file from before build 19 has zeros there, which means all on.
    if "focus_menu_info" in k.c.sym:
        k = on()
        assert k.step(48) == load and k.options == 0
        for options, zebra, rate in ((1, 0, 5), (0x36F, 7, 13), (0x10, 0, 0), (0x300, 1, 0), (0x60, 0, 2), (0x800, 0, 5), (0xB6F, 7, 13), (0, 3, 5), (0x0F, 0, 5), (0, 0, 5)):
            k.options, k.zebra, k.rate = options, zebra, rate
            assert k.step(60) == save, options
            k = on()
            assert k.step(48) == load and (k.options, k.zebra, k.rate) == (options, zebra, rate) and k.step(200) == []
        for words, want in ((0x470, 0), (0x780, 0), (0x800, 0x800), (0xC00, 0x800), (0xC25, 0x825), (0x1425, 0), (0xD425, 0), (0xDC25, 0), (0xFC25, 0), (0x10425, 0), (0x80000425, 0), (0x55F, 0x15F), (0x425, 0x25), (0x400, 0), (0x70, 0), (0x380, 0), (0x25, 0x25)):
            k = Card(rom, build, {Card.PATH: struct.pack("<7I", 0x31535046, 5, 5 ^ M32, 2, 2 ^ M32, words, words ^ M32) + bytes(484)})
            assert k.step(48) == load and (k.rate, k.zebra, k.options) == (5, 2, want), hex(words)
        for words in ((5, 5), (0x405, 0x405), (0, 0)):
            k = Card(rom, build, {Card.PATH: struct.pack("<7I", 0x31535046, 5, 5 ^ M32, 2, 2 ^ M32, *words) + bytes(484)})
            assert k.step(48) == load and k.options == 0, words
        # Builds 20 to 22 counted RATE's jobs from "off" (2), now from the shutter mode (4): a chosen job stays the same job, their default becomes the new one.
        for old in range(7):
            k = Card(rom, build, {Card.PATH: struct.pack("<7I", 0x31535046, 5, 5 ^ M32, 2, 2 ^ M32, (w := old << RATE_BUTTON | 0x35), w ^ M32) + bytes(484)})
            job = (old + 2) % 7 if old else 4
            assert k.step(48) == load and k.options == ((job - 4) % 7 << RATE_BUTTON | 0x35), old
        k = on()
        k.options = 4  # chosen before the file is read: stays and is stored
        assert k.step(48) == load and k.options == 4 and k.step(150) == save
        k.options = 0
        assert k.step(150) == save
    # A card that is not ready yet: only asked about, three times a second; the stored choice is not lost.
    k = on()
    k.ready = 0
    assert k.step(1000) == [] and k.asked == 60 and k.rate == 0
    k.ready = 1
    assert k.step(16) == load and k.rate == 5
    # While anything is recorded, written or developed: no file call (Card.call checks that too).
    for busy in (0xA0D4, 0xA0D8, 0x16DD4, 0x17454):
        k = on()
        k.c.w(busy, 1)
        assert k.step(400) == [] and k.rate == 0
        k.c.w(busy, 0)
        assert k.step(16) == load and k.rate == 5
        k.rate = 6
        k.c.w(busy, 1)
        assert k.step(400) == []
        k.c.w(busy, 0)
        assert k.step() == save
        k.rate = 5
        assert k.step(150) == save
    good = files[Card.PATH]
    assert len(good) == 512
    # Damaged files: Canon's own rate, unless the damage is outside the three words that count.
    rng = random.Random(1)
    bad = [good[:n] for n in (0, 1, 11, 12, 511)] + [bytes(512), b"\xff" * 512, struct.pack("<3I", 0x31535046, 14, 14 ^ M32) + bytes(500)]
    bad += [good[:i] + bytes([good[i] ^ 1 << rng.randrange(8)]) + good[i + 1:] for i in range(12)]
    for data in bad:
        files[Card.PATH] = data
        k = on()
        assert k.step(250) == load and k.rate == 0, data[:12]
    # A card that refuses: one attempt per change, everything opened is closed, and the choice still works until power-off.
    for fail, want in (("create", ["remove", "create"]), ("map", ["remove", "create", "map", "close", "flush"]), ("write", save), ("flush", save)):
        files.clear()
        k = on()
        k.step(250)
        k.fail = fail
        k.rate = 7
        assert k.step(150) == want and k.step(300) == [] and k.rate == 7, fail
        k.fail = None
        k.rate = 4
        assert k.step(150) == save and struct.unpack_from("<3I", files[Card.PATH]) == (0x31535046, 4, 4 ^ M32)
    files[Card.PATH] = good
    k = on()
    k.fail = "read"
    assert k.step(250) == load and k.rate == 0
    return f"{len(LIMITS) + 1} choices kept over power-off; {len(bad)} damaged files ignored; busy camera and refusing card handled"


def check_info_key(rom, build):
    """INFO on the drive mode screen of the info-only display: only on Low-speed, and Canon's handler goes on as before."""
    stock, mod = Camera(rom), Camera(rom, build)
    rate_at, drawn, used, modes = mod.sym["focus_bracket_state"] + RATE, [], 0, (0, 5, 4, 0x12, 0x10)
    for cam in (stock, mod):
        cam.stub(0xE07D8586, lambda c: 3)
        cam.stub(0xE07C3274, lambda c: drawn.append(tuple(c.r[:4])) or 0)
        cam.stub(0xE07C8328, lambda c: drawn.append((c.r[0],)) or 0)
        cam.w(0x18C774, 0x04000000)
        for i, v in enumerate(modes):
            cam.w(0x04000000 + 4 * i, v)
    for event in (0x1000000E, 0x1000000F, 0x813, 0x81F, 0x30, 0):
        for line in range(7):
            for dialog, closing, count in ((0x600, 0, 5), (0, 0, 5), (0x600, 1, 5), (0x600, 0, 1)):
                got = []
                for cam in (stock, mod):
                    for at, v in {0x36454: dialog, 0x36460: closing, 0x36468: line, 0x18C778: count, STACK: 0x77}.items():
                        cam.w(at, v)
                    if cam is mod:
                        cam.w(rate_at, 13)
                    cam.call(0xE0B9622A, 0x1111, 0x2222, event, 0x3333, stop=(0xE0B96238,))
                    got.append((cam.r[0:12], cam.r[13]))
                assert got[0] == got[1], (event, line, got)
                use = event == 0x1000000E and line == 1 and dialog and not closing and count == 5
                assert mod.rd(rate_at) == (0 if use else 13) and drawn == ([(0x600, 11, 0x10AA, 6), (0x600,)] if use else []), (event, line, drawn)
                used += bool(use)
                drawn.clear()
    return f"used in {used} of 168 cases, the others as stock"


def check_zebra(rom, build):
    """What reaches Canon's display call and its registers: stock with the look off, the look's values otherwise."""
    stock, mod = Camera(rom), Camera(rom, build)
    at = mod.sym["focus_bracket_state"] + ZEBRA
    sent, cases = [], 0
    for cam in (stock, mod):
        cam.stub(0xE07E1212, lambda c: sent.append(tuple(c.rd(c.r[0] + 4 * i) for i in range(5))) or 0)
        cam.stub(0xE07544C6, lambda c: c.rd(0x05000000))
        cam.stub(0xE07545F4, lambda c: c.rd(0x05000004))
        cam.stub(0xE0754506, lambda c: c.rd(0x05000008))
        cam.stub(0xE0754604, lambda c: [c.w(c.r[0] + 4 * i, c.rd(0x05000010 + 4 * i)) for i in range(4)] and 1)
    for zebra in range(8):
        for shown in (0x10, 1, 0x1000):
            for state in (0, 1, 2):
                for movie in (0, 1, 2):
                    for setting in ((0, 0, 13, 19), (1, 2, 9, 20), (1, 1, 1, 10)):
                        got = []
                        for cam in (stock, mod):
                            for a, v in {0x05000000: shown, 0x05000004: state, 0x05000008: movie, 0x10C5C: 0, 0x10C60: 0}.items():
                                cam.w(a, v)
                            for i, v in enumerate(setting):
                                cam.w(0x05000010 + 4 * i, v)
                            if cam is mod:
                                cam.w(at, zebra)
                            for i, v in enumerate((0x8003007C, state, 1)):
                                cam.w(0x05000100 + 4 * i, v)
                            sent.clear()
                            cam.call(0xE0819A08, 0x05000100)
                            got.append(list(sent))
                            assert [cam.rd(0x05000010 + 4 * i) for i in range(4)] == [*setting], "Canon's own setting changed"
                        want = got[0]
                        if zebra and movie != 2 and state != 2:
                            want = [(*w[:1], 1, *w[2:]) for w in want]
                        assert got[1][-1] == want[-1] and len(got[1]) == len(want), (zebra, shown, state, movie, setting, got)
                        assert got[1][-1][2:] == (setting[1], setting[2] * 5 + 5, setting[3] * 5)
                        cases += 1
    # The worker: nothing before Canon's first setting, then one message per change, even when only the look differs.
    for a, v in {0x05000000: 0x10, 0x05000004: 1, 0x05000008: 0, 0x10C5C: 0, 0x10C60: 0}.items():
        mod.w(a, v)
    step = lambda: (sent.clear(), mod.call(mod.sym["focus_zebra_step"]), list(sent))[2]
    mod.w(at, 3)
    assert step() == [] and step() == []
    mod.w(0x10C5C, 1)
    for zebra in (3, 4, 5, 7, 0, 1):
        mod.w(at, zebra)
        out = step()
        assert len(out) == 1 and out[0][1] == bool(zebra) and step() == [] and mod.rd(0x10C5C) == 1, (zebra, out)
    # Registers: width, then colour; everything else as Canon passes it.
    looks = {0: (2, 0x10, 0x80, 0x80), 1: (1, 0x90, 0x80, 0x80), 2: (2, 0x50, 0x80, 0x80), 3: (2, 0x10, 0x80, 0x80), 4: (5, 0x10, 0x80, 0x80),
             5: (2, 0x51, 0x5A, 0xF0), 6: (5, 0x51, 0x5A, 0xF0), 7: (2, 0x29, 0xF0, 0x6E)}
    for zebra, (width, *colour) in looks.items():
        for device in range(5):
            for slot in (6, 7):
                got = []
                for cam in (stock, mod):
                    calls = []
                    for va in (0xE01F4A2A, 0xE01F50BC):
                        cam.stub(va, lambda c, va=va, calls=calls: calls.append((va, *c.r[:4], *(c.rd(c.r[13] + 4 * i) for i in range(4)))) or 9)
                    for va in (0xE01F4B12, 0xE01F51A4):
                        cam.stub(va, lambda c, va=va, calls=calls: calls.append((va, *c.r[:4], c.rd(c.r[13]))) or 9)
                    if cam is mod:
                        cam.w(at, zebra)
                    for i, v in enumerate((3, 2, 0x111, 0x222)):
                        cam.w(STACK + 4 * i, v)
                    a = cam.call(0xE01BDBA2, device, slot, 2, 1)
                    cam.w(STACK, 0x80)
                    b = cam.call(0xE01BDC16, device, slot, 0x10, 0x80)
                    got.append((a, b, calls))
                want = [list(c) for c in got[0][2]]
                if device < 4:
                    want[0][6] = width
                    want[1][3:] = colour
                assert got[1][:2] == got[0][:2] and [list(c) for c in got[1][2]] == want, (zebra, device, got)
    # Quick Control: INFO on the metering item, and its title.
    for cam in (stock, mod):
        cam.stub(0xE0B451F6, lambda c: 0)
        cam.stub(0xE018FC20, lambda c: 0)
        cam.stub(0xE07E14A6, lambda c: 7)
        cam.stub(0xE026AD38, lambda c: 0x05000000 + c.r[1] * 16)
        for a, v in {0x359C0: 1, 0x359C4: 8, 0x359E0: 0, 0x192180: 5, STACK: 0}.items():
            cam.w(a, v)
    title = lambda c: c.call(0xE0B5D22C, 0x1039)
    word = lambda a: bytes(mod.byte(a + i) for i in range(24)).split(b"\0")[0].decode()
    mod.w(at, 0)
    shown = [word(title(mod))]
    for _ in range(8):
        mod.w(0x3C260, 0x1039)
        mod.call(0xE0B44620, 1, 0, 0x1000000E, 0, stop=(0xE0B44630,))
        assert mod.rd(0x3C260) == 0 and mod.rd(at - ZEBRA + RATE) == 0
        shown.append(word(title(mod)))
    assert len(set(shown[:8])) == 8 and shown[8] == shown[0] == "Zebra off" and max(map(len, shown)) <= 20, shown
    mod.w(0x359E0, 1)
    mod.call(0xE0B44620, 1, 0, 0x1000000E, 0, stop=(0xE0B44630,))
    assert mod.rd(at) == 0
    for item, dialog in ((10, 1), (8, 0), (7, 1)):
        mod.w(0x359C4, item)
        mod.w(0x359C0, dialog)
        assert title(mod) == title(stock)
    return f"{cases} settings sent as expected; looks: {', '.join(shown[1:8])}"


def check_long(rom, build, off=0):
    """Electronic exposures over 0.5 s: the limit, Canon's own timing code, and the release type for every drive mode."""
    stock, mod = Camera(rom), Camera(rom, build)
    signed = lambda v: ((v & M32) ^ 0x80000000) - 0x80000000
    mod.w(mod.sym["focus_bracket_state"] + OPTIONS, NO_LONG * off)
    base, table, forced, bulb = 0x04000000, 0x04010000, 0x04020000, 0x8800
    changed = 0
    for cam in (stock, mod):
        cam.stub(0xE0746686, lambda c: 0)
        cam.stub(0xE0746BCA, lambda c: 0)
        cam.w(0x1266C, base)
        cam.w(base + 0x3534, table)
        cam.w(base + 0x35B8, forced)
    for slowest in (0xF100, 0xFD00, 0, 0x300, 0x600, bulb):
        for shutter in range(4):
            for view in (3, 4, 0):
                for slow30 in (0, 1):
                    for other in (0, 1):
                        for high_res in (0, 1, 2):
                            got = []
                            for cam in (stock, mod):
                                for a, v in {table + 0x110: slowest << 16 | 0x2700, table + 0xB98: shutter, table + 0x92C: slow30, table + 0x918: other,
                                             table + 8: 7, base + 0x9EC: view, forced: high_res}.items():
                                    cam.w(a, v)
                                cam.r[4:12] = [0x44, 0x55, 0x66, 0x77, 0x88, 0x99, 0xAA, 0xBB]
                                got.append((signed(cam.call(0xE038AC78)), signed(cam.call(0xE038AC40))))
                            lift = shutter == 3 and view == 3 and not slow30 and not off
                            want = (signed(slowest | (0xFFFF0000 if slowest & 0x8000 else 0)), got[0][1]) if lift else got[0]
                            assert got[1] == want, (hex(slowest), shutter, view, slow30, other, high_res, got)
                            changed += got[0] != got[1]
    if off:
        assert not changed
        return "as stock"
    # Canon's timing code: no complaint from 30 s to 1/8000, and the time asked for plus the readout of one frame.
    def divide(c):
        a, b = signed(c.r[0]), signed(c.r[1])
        q = abs(a) // abs(b) * (1 if (a < 0) == (b < 0) else -1)
        c.r[1] = (a - q * b) & M32
        return q & M32

    def unsigned(c):
        q, c.r[1] = divmod(c.r[0], c.r[1])
        return q
    errors = []
    mod.stub(0xE0726BC4, divide)
    mod.stub(0xE0726BCC, unsigned)
    mod.stub(0xE093AAA4, lambda c: errors.append(c.r[2]) or 0)
    mod.stub(0xE080A2D4, lambda c: 0)
    for sensor in (1, 2, 3, 4):
        for tv in range(-0xF00, 0x2701, 0x80):
            for i in range(0x18):
                mod.w(0x05000000 + 4 * i, 0)
            for a, v in {0x05000004: 1, 0x05000008: sensor, 0x0500000C: 0x05000100, 0x05000100: tv & 0xFFFF}.items():
                mod.w(a, v)
            micros = mod.call(0xE0BF6DB8, tv & M32)
            mod.call(0xE084F192, 0x05000000, 0x05000200)
            v = [mod.rd(0x05000200 + 4 * i) for i in range(8)]
            total = (v[0] + v[1] + v[2] + v[3] * (v[4] - 1)) * v[7] / 100
            assert not errors and abs(total - max(micros + 14000, 15000)) < 60, (sensor, tv, micros, total, errors)
    # Release type: (row, sequence) for each key; only electronic, 1 s or longer, other than single and self-timer differ.
    ctx, rows = 0x04030000, 0
    for cam in (stock, mod):
        cam.w(0x1259C, ctx)
        cam.stub(0xE080B070, lambda c: [c.w(c.r[0] + 4 * i, c.rd(c.r[1] + 4 * i)) for i in range(9)] and c.r[0])
    for mode in (0, 1, 2):
        for special in (0, 5, 25, 26):
            plain = {}
            for strobo in (0, 1, 6, 7) if mode == 2 else (0, 1):
                for tv in (0, 1):
                    for af in (0, 1):
                        for drive in (0, 4, 5, 6, 7, 8, 0x10, 0x12, 0x13):
                            got = []
                            key = (0, strobo, 0, tv, af, drive, 0, 0, special)
                            for cam in (stock, mod):
                                cam.w(ctx + 0x5C4, mode)
                                cam.w(0x202F4, 0)
                                for i, k in enumerate(key):
                                    cam.w(0x05000300 + 4 * i, k)
                                row = cam.call(0xE0C8D55C, 0x05000300)
                                assert row and [cam.rd(0x05000300 + 4 * i) for i in range(9)] == [*key]
                                got.append((cam.rd(row + 0x24), cam.rd(row + 0x28)))
                            if mode == 2 and special == 0 and strobo:  # as the same release without a flash
                                assert got[1] == plain[tv, af, drive], (key, got)
                                continue
                            plain[tv, af, drive] = got[1]
                            use = mode == 2 and special == strobo == 0 and tv == 1 and drive not in (0, 0x10)
                            assert got[1] == ((0, 13) if use else got[0]), (mode, key, got)
                            assert not (mode == 2 and special == strobo == 0) or got[1][1] in (13, 14), (key, got)
                            rows += use
    return f"limit lifted in {changed} of 864 cases, the others as stock; 30 s to 1/8000 timed right on 4 sensor modes; {rows} long releases electronic"


def check_format(rom, build, off=0):
    """The format screen, from its start to its last message, for both cards: which job starts, and what the screen is told."""
    dialog, tags, state = 0x05000100, 0x05000200, 0x3D290
    PROGRESS, FAILED = 0xF, 0x10

    def run(cam, drive, low, on_card, refuse=0, reports=()):
        jobs, posts, opened = [], [], []

        def job(kind):
            def start(c):
                jobs.append((kind, c.r[0], c.r[1], c.r[2], c.r[3]))
                return refuse if kind == "erase" and refuse else 0x05001000
            return start

        def path(c):
            opened.append(bytes(c.rd(c.r[0] + i, 1) for i in range(15)))
            return 3 if on_card else M32
        for a in (0xE080A2D4, 0xE07E8BF6, 0xE07E8BD4, 0xE0C11168, 0xE0C0547A, 0xE0C05D44, 0xE07C993C, 0xE07E8BEE, 0xE07E8BDC, 0xE07D4254, 0xE07C4A38, 0xE0750D92):
            cam.stub(a, lambda c, a=a: posts.append(hex(a)) or 0 if a in (0xE07C4A38, 0xE0750D92) else 0)
        cam.stub(0xE07D4234, lambda c: dialog)
        cam.stub(0xE07D420E, lambda c: 0)
        cam.stub(0xE07D57AC, lambda c: low)
        cam.stub(0xE0A04D98, job("format"))
        cam.stub(0xE0A047EA, job("erase"))
        cam.stub(0xE07E1E4A, path)
        cam.stub(0xE07E2D6E, lambda c: opened.append(c.r[0]) or 0)
        cam.stub(0xE04A787A, lambda c: posts.append((c.r[1], c.r[2])) or 0)
        for a, v in {state: drive, state + 4: dialog, state + 0x10: 100, 0x548C: 0, tags + 4: 0}.items():
            cam.w(a, v)
        cam.call(0xE0C11308, 0, tags)
        kind, card, *rest = jobs[0]
        assert len(jobs) == 1 and card == drive << 30 | 0x10000000
        callback, argument = (rest[0], rest[1]) if kind == "erase" else (rest[1], rest[2])
        assert argument == 0 and (kind == "erase" or rest[0] == low) and [p for p in posts if isinstance(p, str)] == ["0xe07c4a38", "0xe0750d92"]
        for percent, result in reports:
            cam.call(callback & ~1, argument, percent, result)
        return kind, [p for p in posts if not isinstance(p, str)], opened
    stock, mod = Camera(rom), Camera(rom, build)
    mod.w(mod.sym["focus_bracket_state"] + OPTIONS, NO_FORMAT * off)
    done = ((0, 0), (40, 0), (100, 0))
    for drive in (1, 2):
        for low in (0, 1):
            for on_card in (0, 1):
                a, b = run(stock, drive, low, on_card, reports=done), run(mod, drive, low, on_card, reports=done)
                erase = drive == 2 and not low and on_card and not off
                assert a[0] == "format" and b[0] == ("erase" if erase else "format") and a[1] == b[1] == [(PROGRESS, p) for p, _ in done], (a, b)
                assert a[2] == [] and b[2] == ([] if drive == 1 or low or off else [b"B:/AUTOEXEC.BIN"] + [3] * on_card), b
    if off:
        return "as stock"
    protected = 0x82100007
    assert run(mod, 2, 0, 1, reports=((50, protected), (100, 0)))[1] == [(PROGRESS, 0), (PROGRESS, 50), (PROGRESS, 100)]
    assert run(mod, 2, 0, 1, reports=((100, 0),))[1] == [(PROGRESS, 0), (PROGRESS, 100)]  # an empty card, twice
    assert run(mod, 2, 0, 1, reports=((100, 1),))[1] == [(PROGRESS, 0), (FAILED, 100)]
    assert run(mod, 2, 0, 1, refuse=0x8210400D)[1] == [(PROGRESS, 0), (FAILED, 100)]
    return "photos erased only on the SD card with the mod, without low level; CFexpress and all others: Canon's format; empty card, protected photo and refusal end properly"


class Items:
    """Canon's window system as live view's item 0x126 sees it: records what is set, runs everything above it."""
    WINDOW, ITEM = 0x111, 0x126

    def __init__(self, cam, lens=0, info=3, screen=0, posture=0):
        self.cam, self.seen, self.flushed = cam, {}, 0
        word = lambda a: cam.rd(a)
        # As in the camera in photo mode: rule 0x4A (a small extra symbol, item 0xBA) is off although the information is shown.
        cam.stub(0xE0778DAE, lambda c: {0x8A: lens, 0x4A: 0}[c.r[0]])
        cam.stub(0xE07D8586, lambda c: 3)                     # shooting mode
        cam.stub(0xE07D9496, lambda c: 0)
        cam.w(0x229F4, 2)                                     # INFO screen number, and what that screen shows: bit 0 the exposure
        for i in range(8):
            cam.w(0x173690 + 8 * i + 4, info if i == 2 else 1 - (info & 1))
        cam.stub(0xE07B9D9A, lambda c: 1)                     # item type: picture
        cam.stub(0xE0AEBCE0, lambda c: [c.w(c.r[1], 1160 if c.r[0] == 0x400003CF else 1000, 2), c.w(c.r[1] + 2, 800, 2)] and 0)
        cam.stub(0xE0726BC4, lambda c: c.r[0] // c.r[1])
        cam.stub(0xE0793676, lambda c: [c.w(c.r[2], 2), c.w(c.r[3], 2)] and 0)  # the outline
        cam.stub(0xE07935BC, lambda c: 0)
        cam.stub(0xE0B917D4, lambda c: [c.w(c.r[1] + 4 * i, v) for i, v in enumerate((12, 66, 40, 40))] and 0)
        cam.stub(0xE07C8328, self.flush)  # Canon's redraw of one window; what calls it runs for real
        cam.lowest = 0x1000               # on the camera a read or write below this is a wrong pointer
        cam.stub(0xE07CA42C, lambda c: self.put(word(c.r[13]), c.r[1], c.rd(c.r[2], c.r[3])))
        cam.stub(0xE07CA132, lambda c: self.put(c.r[3], "at", (c.r[1], c.r[2])))
        cam.stub(0xE07CA22E, lambda c: self.put(c.r[3], "size", (c.r[1], c.r[2])))
        cam.w(0x8EE0, screen)
        cam.w(0x22284 + 0x38, posture)

    def put(self, item, what, value):
        assert self.cam.r[0] == self.WINDOW and item == self.ITEM, (hex(self.cam.r[0]), hex(item))
        self.seen[what] = value
        return 0

    def flush(self, c):
        assert c.r[0] == self.WINDOW, f"redraw of window {c.r[0]:#x}"
        self.flushed += 1
        return 0


def check_icon(rom, build):
    """The subject's icon, through Canon's draw function for the item and Canon's own picture code."""
    PICTURE, SHOW, WIDTH, HEIGHT, store = 0x80C0E00, 1, 0xA0C1900, 0xA0C1A00, 0x700000

    def draw(cam, subject, force, **state):
        items = Items(cam, **state)
        cam.w(0x171DC, store)
        cam.w(store + 0x1A4, subject)
        cam.call(0xE0628472, items.WINDOW, force)
        return items.seen
    mod = Camera(rom, build)
    for screen, posture, at, height in ((0, 0, (484, 60), 32), (0, 1, (484, 60), 32), (1, 0, (52, 60), 28), (1, 1, (60, 46), 28), (1, 2, (60, 46), 28)):
        for subject, picture in enumerate((0x400003CF, 0x4000087D, 0x4000087C, 0x4000087E)):
            got = draw(mod, subject, 1, screen=screen, posture=posture)
            assert got[PICTURE] == picture and got[SHOW] == 1 and got[HEIGHT] == height and got[0x20C1D00] == 0, got
            assert got["at"] == (at[0] - 2, at[1] - 2) and got["size"] == (52, height + 8) and got[WIDTH] <= 48, got
            assert draw(mod, subject, 0, screen=screen, posture=posture) == {}, "drawn again without a change"
        assert draw(mod, 1, 0, screen=screen, posture=posture)[PICTURE] == 0x4000087D  # changed in the menu
        assert draw(mod, 1, 0, screen=screen, posture=posture, info=2) == {SHOW: 0}    # INFO: no information
        assert draw(mod, 1, 0, screen=screen, posture=posture)[SHOW] == 1
    for screen in (2, 4, 5, 6):
        assert draw(mod, 1, 1, screen=screen) == {SHOW: 0}
    assert draw(mod, 9, 1) == {SHOW: 0}  # a subject this firmware does not have
    options = mod.sym["focus_bracket_state"] + OPTIONS
    if "focus_menu_info" in mod.sym:  # switched off on the settings page, and on again
        for screen in (0, 1):
            draw(mod, 1, 1, screen=screen)
            mod.w(options, NO_ICON)
            assert draw(mod, 1, 0, screen=screen) == {SHOW: 0} and draw(mod, 1, 1, screen=screen) == {SHOW: 0}
            mod.w(options, 0)
            assert draw(mod, 1, 0, screen=screen)[PICTURE] == 0x4000087D
    # A dual fisheye lens: Canon's own drawing, to the last value; and back.
    for screen, posture in ((0, 0), (1, 0), (1, 1), (1, 2)):
        stock = Camera(rom)
        draw(mod, 1, 1, screen=screen, posture=posture)
        a, b = (draw(c, 1, 0, lens=1, screen=screen, posture=posture) for c in (stock, mod))
        assert a == b and a[PICTURE] == 0x40000400, (a, b)
        assert draw(mod, 1, 0, screen=screen, posture=posture)[PICTURE] == 0x4000087D
    return "right picture, place and size on both screens; hidden with INFO; Canon's R with a dual fisheye lens as stock"


def check_icon_place(rom, build):
    """The icon's rectangle against every place Canon's own code gives an item of live view or one of the 12 quick menu slots."""
    def copy(c):
        for i in range(c.r[2]):
            c.w(c.r[0] + i, c.rd(c.r[1] + i, 1), 1)
        return c.r[0]

    def signed(v):
        return v - (1 << 32) if v >> 31 else v
    mod, compared = Camera(rom, build), 0
    for screen, posture in ((0, 0), (1, 0), (1, 1), (1, 2)):
        items = Items(mod, screen=screen, posture=posture)
        mod.w(0x171DC, 0x700000)
        mod.w(0x7001A4, 1)
        mod.call(0xE0628472, items.WINDOW, 1)
        (x, y), (w, h) = items.seen["at"], items.seen["size"]
        for shown in (0, 1):
            cam = Camera(rom)
            cam.stub(0xE080A04C, copy)
            cam.stub(0xE027ACD4, lambda c: 0)
            cam.stub(0xE0778DAE, lambda c: shown)
            cam.w(0x8EE0, screen)
            cam.w(0x22284 + 0x38, posture)
            # 0x125, 0x126: the letters of a dual fisheye lens; 0x85, 0x112: invisible touch areas
            todo = [("item", i, (0xE0B917D4, i, 0x600000)) for i in range(2, 0x12E) if i not in (0x125, 0x126, 0x85, 0x112)]
            todo += [("slot", i, (0xE0B9185E, i, 0x600000, kind)) for i in range(1, 13) for kind in (1, 2)]
            for what, number, call in todo:
                for i in range(4):
                    cam.w(0x600000 + 4 * i, 0)
                cam.call(*call)
                a, b, c, d = (signed(cam.rd(0x600000 + 4 * i)) for i in range(4))
                assert what == "item" or (c > 0 and d > 0), "a slot without a place"
                if c > 0 and d > 0:
                    compared += 1
                    assert x + w <= a or a + c <= x or y + h <= b or b + d <= y, \
                        f"screen {screen} posture {posture}: icon {x, y, w, h} over {what} {number:#x} {a, b, c, d}"
    return f"clear of Canon's items and quick menu slots on both screens and upright ({compared} compared)"


def check_shutter_icon(rom, build):
    """The icons for mechanical and 1st curtain, through Canon's draw function for "ES" and Canon's picture lookup; everything else as stock."""
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src/experimental/xpan/tools"))
    import menu_vector
    PICTURE, SHOW, HEAP, ES, OURS, DRAW, COPY = 0x80C0E00, 1, 0x012C9000, 0x400004AA, {2: 0x400004AB, 0: 0x400004AC}, 0xE062D5BC, 0x01300004

    def camera(build=None, room=COPY, heap=HEAP):
        cam, cam.takes = Camera(rom, build), []
        cam.w(0x5350, heap)
        cam.stub(0xE08093C0, lambda c: c.takes.append(tuple(c.r[:2])) or room)
        cam.w(0x68D0 + 0x1C, 0xE026AF47)  # what Canon's start-up puts there: it returns the table
        cam.stub(0xE026AF46, lambda c: 0xE3896C10)
        return cam

    def draw(cam, shutter, force=0, shown=1, movie=0, **state):
        items = Items(cam, **state)
        items.ITEM = 0x67
        rule = lambda c: {0xC: shown, 0x4A: 0}[c.r[0]]
        cam.stub(0xE0778DAE, rule)
        cam.stub(0xE07DB6B8, lambda c: shutter)
        cam.stub(0xE07D84B2, lambda c: 2 if movie else 1)
        cam.call(DRAW, items.WINDOW, force, 0xC)
        return items.seen
    mod, stock, drawn = camera(build), camera(), 0
    for screen, posture in ((0, 0), (1, 0), (1, 1), (1, 2)):
        at = dict(screen=screen, posture=posture)
        es = draw(stock, 3, 1, **at)
        assert es[SHOW] == 1 and PICTURE not in es and draw(stock, 2, **at) == {SHOW: 0}
        for turn, shutter in enumerate((2, 0, 3, 0, 2, 3, 2)):  # every change from one mode to another, without Canon asking for it
            got = draw(mod, shutter, turn == 0, **at)
            assert got == es | {PICTURE: OURS.get(shutter, ES)}, (shutter, got, es)
            assert draw(mod, shutter, **at) == {}, "drawn again without a change"
            drawn += 1
        for shutter in (0, 2, 3):
            assert draw(mod, shutter, shown=0, **at) == {SHOW: 0} and draw(mod, shutter, 1, shown=0, **at) == {SHOW: 0}      # INFO: no information
            assert draw(mod, shutter, **at)[PICTURE] == OURS.get(shutter, ES)
            movie = draw(mod, shutter, 1, movie=1, **at)
            assert movie == (es | {PICTURE: ES} if shutter == 3 else {SHOW: 0}), movie
        assert draw(mod, 1, 1, **at) == draw(mod, 77, 1, **at) == {SHOW: 0}  # not a mode of this camera
        draw(mod, 2, 1, **at)
    assert len(mod.takes) == 1 and mod.takes[0][0] == HEAP and mod.takes[0][1] < 1200, mod.takes
    for broken in (camera(build, room=0), camera(build, room=COPY + 1), camera(build, room=0x1000), camera(build, heap=0x1234000)):  # no memory: stock
        for shutter in (2, 0, 3, 2):
            got = draw(broken, shutter, 1)
            assert got == ({**draw(stock, 3, 1), PICTURE: ES} if shutter == 3 else {SHOW: 0}), got
        assert len(broken.takes) <= 1 and broken.call(0xE026AD98, OURS[2]) == stock.call(0xE026AD98, OURS[2])
    # The lookup of every picture there is, and of numbers that are none.
    count = stock.rd(0xE3896C10)
    numbers = [0x40000000 | n for n in range(count + 3)] + [0, 1, 0x4AB, 0x4AC, 0xFFFFFFFF, 0x50000000, 0x800004AB]
    early = camera(build)  # before live view
    for n in numbers:
        want = stock.call(0xE026AD98, n)
        assert early.call(0xE026AD98, n) == want and (n in OURS.values() or mod.call(0xE026AD98, n) == want), hex(n)
    taken = mod.takes[0][1]
    canon = bytes(rom[(a := stock.call(0xE026AD98, ES) - BASE):a + stock.rd(a + BASE - 4)])
    shape = lambda f: [(len(p["segments"]), len(p["coordinates"])) for p in f["paths"]]
    for n in OURS.values():
        at = mod.call(0xE026AD98, n)
        data = bytes(mod.cleaned[at + i] for i in range(mod.rd(at - 4)))  # what has left the data cache
        facts = menu_vector.decode(data)  # refuses a path whose copy on the graphics processor would run past the picture
        assert COPY <= at - 4 and at + len(data) <= COPY + taken and len(data) <= len(canon) and data[36:44] == canon[36:44]
        assert all(a <= b for mine, his in zip(shape(facts), shape(menu_vector.decode(canon)), strict=True) for a, b in zip(mine, his)) and data[-80:] == canon[-80:]
    return f"{drawn} changes on both screens and upright, at Canon's place and size; none in movies, with INFO off or without memory; {len(numbers) - 2} other pictures as stock"


def check_subject(rom, build):
    """The erase button in the two shooting screens. Runs each handler from its real entry, so an event that Canon sorts out
    before the hook shows up here."""
    ERASE, store, movie = 0x10000014, 0x700000, [0]
    SCREENS = {"live": (0xE0600728, 0xE060086A, 0xE0600874), "info": (0xE0AAB13A, 0xE0AAB154, 0xE0AAB15C)}

    pictures = 0x400003CF, 0x4000087D, 0x4000087C, 0x4000087E

    def run(cam, screen, event, setting=(1, 7, 9), recording=0, whole=False):
        sets = []
        items = Items(cam)
        start, _, resume = SCREENS[screen]
        cam.w(0x171DC, store)
        for i, v in enumerate(setting):
            cam.w(store + 0x1A4 + 4 * i, v)
        cam.stub(0xE07C6FB8, lambda c: recording)
        cam.stub(0xE0B15E02, lambda c: 0)  # asked by live view during a recording
        cam.stub(0xE07F2098, lambda c: sets.append((c.r[0], c.r[1], c.r[2])) or 0)
        result = cam.call(start, 0x111, 0x222, event, 0x333, stop=() if whole else (resume,))
        want = pictures[cam.rd(store + 0x1A4)] if sets and sets[0][0] == 0x8004008E and screen == "live" else None
        assert (items.seen.get(0x80C0E00), items.flushed) == (want, int(want is not None)), (screen, items.seen)
        state = result if whole else (cam.r[0] if screen == "live" else 0, cam.r[1], cam.r[4:12], cam.r[13], cam.flags if screen == "info" else 0)
        return tuple(cam.rd(store + 0x1A4 + 4 * i) for i in range(3)), sets, state
    stock, mod = Camera(rom), Camera(rom, build)
    for screen in SCREENS:
        for event in (ERASE, ERASE + 1, 0x1000000E, 0x10000001, 0x10000018, 0x841, 0x851, 0x811, 0x819, 0x10000047, 0x5000):
            for recording in (0, 1, 2):
                for subject in range(4):
                    a, b = (run(c, screen, event, (subject, 7, 9), recording) for c in (stock, mod))
                    step = event == ERASE and not recording
                    assert a[2] == b[2] and a[:2] == ((subject, 7, 9), []), (screen, hex(event), a, b)
                    assert b[0] == ((subject + 1) % 4 if step else subject, 7, 9), (screen, hex(event), b)
                    assert b[1] == ([(0x8004008E, store + 0x1A4, 12)] if step else []), b
        # The whole handler: the press and the release end as Canon's own do, and only the press changes the setting, once.
        for event in (ERASE, ERASE + 1):
            a, b = (run(c, screen, event, whole=True) for c in (stock, mod))
            assert a[2] == b[2] and len(b[1]) == (event == ERASE) and b[0][0] == (2 if event == ERASE else 1), (screen, a, b)
        # Other jobs chosen on the settings page, for both buttons. The other button's job must not matter.
        for button, shift, first in ((ERASE, TRASH, 0), (0x10000032, RATE_BUTTON, 4)):
            for job in range(7):
                options = (job - first) % 7 << shift | 5 << (TRASH + RATE_BUTTON - shift)
                mod.w(mod.sym["focus_bracket_state"] + OPTIONS, options)
                for cam in (stock, mod):
                    cam.stub(0xE07545F4, lambda c: movie[0])
                for movie[0], recording, grey in ((0, 0, 0), (1, 0, 0), (2, 0, 0), (0, 1, 0), (0, 0, 1)):
                    if grey:
                        mod.stub(0xE0B19B0E, lambda c: c.w(c.r[3], 1) or 0)
                    for before in range(8 if job == 1 else 4):
                        subject = before if job == 0 else 1
                        mod.w(mod.sym["focus_bracket_state"] + ZEBRA, before if job == 1 else 0)
                        at, prop, size, step = {3: (0x20C4, 0x8002006D, 16, lambda v: int(v != 1)), 4: (0x2100, 0x80020066, 4, lambda v: {2: 0, 3: 2}.get(v, 3)),
                                                5: (0x2100, 0x80020066, 4, lambda v: 2 if v == 3 else 3), 6: (0xEA4, 0x80000034, 4, lambda v: int(v != 1))}.get(job, (0,) * 4)
                        for cam in (stock, mod):
                            for a in (0x20C4, 0x2100, 0xEA4):
                                cam.w(store + a, before if a == at else 0)
                        a, b = (run(c, screen, button, (subject, 7, 9), recording) for c in (stock, mod))
                        acts = not recording and (job < 3 or movie[0] != 2 and not grey)
                        assert a[2] == b[2] and a[1] == [], (screen, job)
                        assert mod.rd(mod.sym["focus_bracket_state"] + ZEBRA) == ((before + acts) % 8 if job == 1 else 0)
                        assert b[0] == ((subject + 1) % 4 if job == 0 and acts else subject, 7, 9)
                        now = [mod.rd(store + a) for a in (0x20C4, 0x2100, 0xEA4)]
                        assert now == [(step(before) if acts else before) if a == at else 0 for a in (0x20C4, 0x2100, 0xEA4)], (screen, hex(button), job, before, now)
                        assert b[1] == ([(0x8004008E, store + 0x1A4, 12)] if job == 0 and acts else [(prop, store + at, size)] if at and acts else []), (job, b[1])
                    mod.stubs.pop(0xE0B19B0E, None)
                a, b = (run(c, screen, button + 1) for c in (stock, mod))
                assert a == b, "the release does nothing"
        mod.w(mod.sym["focus_bracket_state"] + OPTIONS, 5 << RATE_BUTTON)
        a, b = (run(c, screen, 0x10000032, whole=True) for c in (stock, mod))
        assert a == b and not b[1], "RATE is stock when switched off"
        mod.w(mod.sym["focus_bracket_state"] + OPTIONS, 0)
    return "7 jobs on two buttons, not where Canon's menu refuses; people > animals > vehicles > none, from the real start of both screens' handlers; other buttons and movie recording as stock"


def check_iso(rom, build, off=0):
    """Canon's whole step function for a dial that sets ISO, with its own ISO tables."""
    ctx, copy, step = 0x710000, 0x720000, 0x600000

    def run(cam, clicks, iso, lowest, size, turned=0, locked=0, movie=0, mode=3, state=2):
        """size 1: full steps, 2: 1/3 steps. Returns the new ISO, the two marks Canon keeps, and whether Canon's own code asserted."""
        def div(c):
            a, b = c.r[0], c.r[1]
            c.r[1] = a % b
            return a // b
        cam.stub(0xE0726BCC, div)
        cam.stub(0xE06D837A, lambda c: 0)
        for a, v in {0x1266C: ctx, 0x12694 + 4: ctx, 0x20314: 0x99, ctx + 0x294: state, ctx + 0x2C0: movie, ctx + 0x9EC: 0, ctx + 0xAA0: locked, ctx + 0xC48: turned,
                     ctx + 0xBB4: turned, ctx + 0xA94: 0, ctx + 0x3534: copy, copy + 8: mode, copy + 0x510: iso, copy + 0xA94: 1,
                     ctx + 0x699: 0, ctx + 0x616: 0x1500, ctx + 0x6A8: 0x15000000, ctx + 0xCD8: 0}.items():
            cam.w(a, v, 1 if a == ctx + 0x699 else 4)
        for i, v in enumerate((clicks, iso, 0x2D00, lowest, size)):
            cam.w(step + 4 * i, v)
        return cam.call(0xE038A822, step) & 0xFFFF, cam.rd(ctx + 0xC48), cam.rd(ctx + 0xBB4)
    stock, mod = Camera(rom), Camera(rom, build)
    mod.w(mod.sym["focus_bracket_state"] + OPTIONS, NO_ISO * off)
    autos = 0
    for lowest in (0xC00, 0xF00, 0x1200):
        for size in (1, 2):
            for mode in (3, 1, 0x37):
                for movie in (0, 1):
                    for turned, locked in ((0, 0), (1, 0), (0, 1), (1, 1)):
                        for iso in (0, lowest, lowest + 0x300, 0x2100):
                            for clicks in (-3, -1, 1, 2):
                                args = clicks, iso, lowest, size, turned, locked, movie, mode
                                a, b = run(stock, *args), run(mod, *args)
                                if clicks < 0 and iso == lowest and not movie and not locked and not off:
                                    assert b == (0, 0, 0), ([hex(x) for x in args], a, b)
                                    assert a[0] == (lowest if turned or mode == 0x37 else 0), ([hex(x) for x in args], a)
                                    autos += a[0] != 0
                                else:
                                    assert a == b, ([hex(x) for x in args], a, b)
    if off:
        return "as stock"
    # The user's case, click by click: ISO 400 turned down while metering, then up again.
    seen, iso = [], 0x1500
    while iso:
        iso = run(mod, -1, iso, 0xF00, 1, turned=1)[0]
        seen.append(iso)
    assert seen == [0x1200, 0xF00, 0], [hex(x) for x in seen]
    assert run(stock, -1, 0xF00, 0xF00, 2, turned=1)[0] == 0xF00 and run(mod, 1, 0, 0xF00, 2)[0] == 0xF00
    return f"one click below the lowest gives Auto, also after turning while metering ({autos} settings where Canon stays at the lowest); the rest, movies and AE lock as stock"


# Where Canon registers the item types of the settings page's layout: picture, frame, touch area, box, text, menu row.
LAYOUTS = 0xE0E37BCC
ITEM_TYPES = 0xE03F8F38, 0xE03FA29C, 0xE03FCA9A, 0xE0409DB4, 0xE040C44A, 0xE040D88C


def window_system(c):
    """Canon's own dialog code and item types, with memory of its own; no task, no timer, no drawing."""
    heap, handle = [0x06000000], [0x05000000]

    def alloc(c):
        at, heap[0] = heap[0], heap[0] + (c.r[0] + 15 & ~7)
        return at

    def number(c):
        handle[0] += 2
        return handle[0]
    c.stub(0xE080A04C, lambda c: [c.w(c.r[0] + i, c.byte(c.r[1] + i), 1) for i in range(c.r[2])] and c.r[0])
    c.stub(0xE0808F64, lambda c: [c.w(c.r[0] + i, 0, 1) for i in range(c.r[1])] and 0)
    c.stub(0xE07CD5CC, alloc)
    for a in (0xE07CD670, 0xE018FC20, 0xE07E1402, 0xE0AB7450, 0xE0AB73AE, 0xE0AB73B4):  # free, locks, callbacks
        c.stub(a, lambda c: 0)
    for a in (0xE07E8292, 0xE0AB7002, 0xE07E13B8, 0xE0349D2A):  # handles
        c.stub(a, number)
    c.w(0x198F4, 0x4D4D4D4D)
    c.w(0x2E228, 0x49494949)
    c.w(0x6900, LAYOUTS)
    c.w(0x68D0, 0x730000)  # the language: every text of Canon's is "?"
    c.w(0x730000, 0x730004)
    c.w(0x730004, ord("?"))
    for a in ITEM_TYPES:
        c.call(a)


# Canon's drawing calls: a filled box, its three kinds of border, a row's name (it can scroll), other texts, a picture.
FILL, BORDERS, NAME, TEXT, PICTURE = 0xE07B0F9C, (0xE07B1160, 0xE07B1268, 0xE07B1366), 0xE07B109C, 0xE07B102E, 0xE03F8BF5
MENU_PALETTES, NO_COLOUR = (0x17, 0x18), 0x50000000  # the light and the dark menu


def palette(rom, number):
    at = 0x3883334 + number * 3072
    return {struct.unpack_from("<H", rom, at + 6 * i)[0]: tuple(rom[at + 6 * i + 3:at + 6 * i + 6]) for i in range(512)}


def paint(c, window):
    """What Canon's own painters draw, in its order: (item, call, x, y, width, height, colours, text)."""
    drawn, item, saved = [], [0], dict(c.stubs)

    def draw(c, at):
        a = [signed(v) for v in c.r[1:4]] + [c.rd(c.r[13] + 4 * i) for i in range(12)]
        h, rest, text = signed(a[3]), a[4:], None
        if at in (NAME, TEXT):
            text = bytes(iter(lambda i=iter(range(rest[0], rest[0] + 128)): c.byte(next(i)), 0)).decode("latin1")
            rest = [rest[2]]
        elif at == FILL:
            rest = rest[:1]
        else:
            rest = rest[1:3] if at == BORDERS[0] else []
        drawn.append((item[0], at, *a[:3], h, tuple(rest), text))
        return 0
    for at in (FILL, *BORDERS, NAME, TEXT):
        c.stub(at, lambda c, at=at: draw(c, at))
    c.stub(PICTURE & ~1, lambda c: drawn.append((item[0], PICTURE, *(signed(c.rd(c.r[1] + a)) for a in (0xC, 0x10, 0x14, 0x18)), (c.rd(c.r[1] + 0x60),), None)) or 0)
    # The MENU button: a box with a picture for its corners (the pictures are not in the dump's memory).
    c.stub(0xE0236676, lambda c: 0x740000)
    c.stub(0xE07B18DA, lambda c: c.r[1])
    c.stub(0xE07B171E, lambda c: drawn.append((item[0], FILL, signed(c.r[2]), signed(c.r[3]), c.rd(c.rd(c.r[13] + 12) + 2, 2), c.rd(c.rd(c.r[13] + 12) + 4, 2),
                                               (c.rd(c.r[13]),), None)) or 0)
    c.stub(0xE07B9824, lambda c: c.r[0])                                                      # colour number to RGB
    c.stub(0xE0238190, lambda c: c.w(c.r[3], 200, 2) or c.w(c.rd(c.r[13]), 30, 2) or 0)        # size of a text
    node = c.rd(window + 0x4C)
    while c.rd(node + 4):
        item[0] = c.rd(node, 2)
        c.w(STACK, 720)
        c.w(STACK + 4, 480)
        c.call(0xE07B9A9E, window, c.rd(node + 4), 0, 0)
        node = c.rd(node + 8)
    c.stubs = saved
    return drawn


def check_paint(rom, drawn):
    """Nothing drawn off the screen or with a negative size, no text painted over or too long, every colour real in both menu palettes, texts readable."""
    colours = [palette(rom, n) for n in MENU_PALETTES]
    for n, (item, at, x, y, w, h, used, text) in enumerate(drawn):
        assert w > 0 and h > 0 and x >= 0 and y >= 0 and x + w <= 720 and y + h <= 480, f"item {item:#x} is drawn at {x},{y} {w}x{h}"
        for colour in used:
            assert colour == NO_COLOUR or all(p.get(colour & 0xFFFF, (255, 0, 255)) != (255, 0, 255) for p in colours), f"item {item:#x}: colour {colour:#x}"
        if text:
            assert 17 * len(text) <= w and h >= 38, (hex(item), text, w, h)  # 17: the widest average of a letter
            over = [d for d in drawn[n + 1:] if d[1] == FILL and d[6][0] != NO_COLOUR and d[2] < x + w and x < d[2] + d[4] and d[3] < y + h and y < d[3] + d[5]]
            assert not over, f"{text!r} is painted over by item {over[0][0]:#x}"
            under = [d[6][0] for d in drawn[:n] if d[1] == FILL and d[6][0] != NO_COLOUR and d[2] <= x and x + w <= d[2] + d[4] and d[3] <= y + h // 2 < d[3] + d[5]]
            for p in colours:
                ground = p[under[-1] & 0xFFFF] if under else p[2]
                assert not under or abs(sum(p[used[0] & 0xFFFF]) - sum(ground)) > 200, f"{text!r} cannot be read"


class Page:
    """The settings page on Canon's own menu handler, window code, rows and event dispatcher: opens it with INFO, presses keys and touches the screen."""
    MENU, LAYOUT = 0x700000, 0xD0
    UP, DOWN = (0x80E, 0x815, 0x81D, 0x81F, 0x821, 0x826), (0x810, 0x817, 0x81C, 0x81E, 0x820, 0x82A)
    LEFT, RIGHT, SET, LEAVE = (0x80C, 0x813, 0x824, 0x82C), (0x80A, 0x819, 0x825, 0x828), (0x816, 0x83C), (0x83E, 0x1000000E)
    ROWS, BUTTON = (0xA, 0xB, 0xC, 0xD, 0xE, 0xF, 4, 5), 0x10

    def __init__(self, rom, build, function=0x7D, refuse=None, touch=1, layout=LAYOUT):
        self.c = c = Camera(rom, build)
        window_system(c)
        self.rom, self.log, self.alive, self.callback, self.window, self.shown, self.palettes = rom, [], 0, 0, 0, [], 0
        c.lowest = 0x1000
        held = lambda: c.rd(0x199F4 + 8) and c.rd(0x199F4 + 0x10)
        alloc = c.stubs[0xE07CD5CC]

        def allocate(c):
            size, at = c.r[0], alloc(c)
            if size == 0x128:
                self.window = at
            return at

        def create(c):
            assert c.r[:2] == [0, 0] and c.r[3] == layout and c.rd(c.r[13]) == 0 and c.r[2] & 1 and held() and not self.alive
            self.callback = c.r[2] & ~1
            self.log.append("create")
            if refuse is not None:
                return refuse
            self.alive = 1
            return ...  # go on with Canon's code

        def on_window(name, keep=1, needs_hold=False, result=0):
            def run(c):
                assert c.r[0] == self.window and self.alive and (held() or not needs_hold), name
                self.alive = keep
                if not keep:
                    c.w(self.window, 0)  # as Canon does; its dispatcher looks at this afterwards
                if name:
                    self.log.append(name)
                return result
            return run

        def push(by):
            def run(c):
                self.palettes += by
                assert self.palettes in (0, 1) and self.alive
                return 0
            return run
        c.stub(0xE07CD5CC, allocate)
        real = 0xE07CA8B6
        c.stub(real, lambda c: ... if c.r[0] == self.window != 0 else c.w(c.r[1], 0x44, 2) or 0)
        c.stub(0xE0A56382, lambda c: [c.w(0x720000, function if c.r[0] == 3 else 0x7A + c.r[0]), c.w(0x720004, 0x44 if c.r[0] == 3 else c.r[0], 2)] and 0x720000)
        c.stub(0xE0A36E44, lambda c: self.log.append("guide") or 0)
        c.stub(0xE07C9910, create)
        c.stub(0xE07CA42C, on_window("", result=...))
        c.stub(0xE07C993C, on_window("show", needs_hold=True))
        c.stub(0xE07C8328, on_window("redraw"))
        c.stub(0xE07C8BB0, on_window("delete", 0))
        c.stub(0xE07B9F72, push(1))
        c.stub(0xE07B97A8, push(-1))
        c.stub(0xE02636FE, lambda c: 0)
        c.stub(0xE040C67C, lambda c: c.w(c.r[1], 200, 2) or c.w(c.r[2], 30, 2) or 0)  # size of a text: the fonts are not in the ROM dump's memory
        # The dispatcher: the window is on the screen; its timers, the list of touches and the sound of a tap are not modelled.
        c.stub(0xE07E8D92, lambda c: 1)
        for at in (0xE07CBA3A, 0xE07C82E6, 0xE07C8D7E, 0xE07C83CA, 0xE07C8464, 0xE08D0AFC, 0xE0A0D774, 0xE0A0D942):
            c.stub(at, lambda c: 0)
        c.stub(0xE07CBA78, lambda c: 1)
        for i in range(0x1A * 2):  # what each kind of touch does (0x23B34), from Canon's start values
            c.w(0x23B34 + 4 * i, struct.unpack_from("<I", rom, 0x20CD30C + 4 * i)[0])
        c.stub(0xE07D8E4A, lambda c: touch)
        c.w(0x8ED0 + 0x70, 0x2003)  # the camera shows the menu
        c.w(0x23910 + 4, self.MENU)
        c.w(0x23910 + 0xC, 0x23)
        self.state = c.sym["focus_bracket_state"]

    def look(self):
        self.shown = paint(self.c, self.window)
        return self.shown

    def object(self, item):
        c, node = self.c, self.c.rd(self.window + 0x4C)
        while c.rd(node, 2) != item:
            node = c.rd(node + 8)
        return c.rd(c.rd(node + 4) + 4)

    def string(self, item, at):
        a = self.object(item) + at
        return bytes(iter(lambda i=iter(range(a, a + 128)): self.c.byte(next(i)), 0)).decode("ascii")

    names = property(lambda s: [s.string(i, 0x50) for i in s.ROWS])
    value = property(lambda s: [s.string(i, 0x1A0) for i in s.ROWS])

    @property
    def marked(self):
        """The selected row: Canon's focus of the window and the only row that has it."""
        self.c.call(0xE07CA8B6, self.window, 0x721000)
        item = self.c.rd(0x721000, 2)
        assert [i for i in self.ROWS if self.c.rd(self.object(i) + 0x40)] == [item]
        return self.ROWS.index(item)

    def send(self, va, window, event, source):
        c, self.log = self.c, []
        c.w(STACK, source)
        result = c.call(va, window, 0x222, event, 0x333, limit=900000)
        assert (c.rd(0x199F4 + 8), c.rd(0x199F4 + 0x10)) == (0, 0), "drawing stays held"
        return result

    def menu(self, event):
        return self.send(0xE09F33EC, self.MENU, event, 0)

    def raw(self, event, source=0):
        return self.send(self.callback, self.window, event, source)

    def key(self, event):
        """A key as Canon hands it out: first to the selected row, then to the page."""
        c, self.log = self.c, []
        c.w(STACK, 0)
        return c.call(0xE07C8FD2, self.window, event, 0, 0, limit=900000)

    def touch(self, event, x, y):
        """The screen is touched (0x841), the finger moves (0x843) or is lifted (0x842) at x, y."""
        c, self.log = self.c, []
        for i in range(8):
            c.w(0x722000 + 4 * i, 0)
        c.w(0x722010, x, 2)
        c.w(0x722012, y, 2)
        c.w(0x722014, 1)
        c.w(0x722040, 0)
        c.w(0x722044, 0x722000)
        return c.call(0xE07C8FD2, self.window, event, 0, 0x722040, limit=900000)

    def centre(self, item):
        a = self.object(item)
        x, y, w, h = (self.c.rd(a + o) for o in (0xC, 0x10, 0x14, 0x18))
        return x + w // 2, y + h // 2

    values = property(lambda s: tuple(s.c.rd(s.state + a) for a in (OPTIONS, RATE, ZEBRA)))


def check_boot(rom, build):
    """The mod's own start-up code: the patched copies of Canon's pages, and the page table that puts them in place."""
    c = Camera(rom, build)
    for h in [a for a in c.code if a >= BASE]:
        del c.code[h]  # nothing is patched yet
    image, root = c.sym["_resident_start"], c.sym["private_root"]
    image_end = image + len(c.code[image])
    for a in range(root, image_end):  # the page table and the first copy: the image carries them, start-up writes them
        c.ram[a] = c.code[image][a - image]
    assert image_end - root == 5 * 4096 and not any(c.ram[a] for a in range(root, root + 16384))
    c.code[image] = c.code[image][:root - image]
    hooks = json.loads((build / "feature-contract.json").read_text())["hooks"]
    pages = sorted({int(h["va"], 16) & ~4095 for h in hooks})
    table = {c.rd(c.sym["feature_targets"] + 8 * i): c.rd(c.sym["feature_targets"] + 8 * i + 4) for i in range(len(pages))}
    assert sorted(table) == pages and len({*table.values()}) == len(pages)
    start, end = c.sym["_resident_start"], c.sym["_bss_objects_end"]
    owned = [(c.sym["private_root"], 16384), (c.sym["children"], 1024 * 10), *((pa, 4096) for pa in table.values())]
    owned.sort()
    assert all(a + n <= b for (a, n), (b, _) in zip(owned, owned[1:])) and start <= owned[0][0] and sum(owned[-1]) <= end, "memory overlaps"
    layout = lambda count: c.call(c.sym["multi_layout_supported"], c.sym["private_root"], c.sym["children"], c.sym["feature_targets"], count, limit=10 ** 7)
    original, parents, shape, children = 0x03000000, c.sym["private_root"], 0x03001000, c.sym["children"]
    for i in range(16):
        c.w(original + 4 * i, 0xE005D406)

    def more(*words):  # arguments after the fourth
        for i, v in enumerate(words):
            c.w(STACK + 4 * i, v)
    more(start, end)
    assert layout(len(pages)) == 1 and layout(30) == 0
    more(parents, children, shape)
    assert c.call(c.sym["multi_plan_build"], original, c.sym["feature_targets"], len(pages), children, limit=10 ** 7) == 0
    for section in range(16):  # as the processor walks it: 1 MB sections, or 4 KB pages through a second table
        top = c.rd(parents + 4 * section)
        if top & 3 == 2:
            assert top == BASE + (section << 20) | 0x1D406 and not any(p >> 20 == BASE + (section << 20) >> 20 for p in pages)
            continue
        assert top & 3 == 1 and children <= top & ~1023 < children + 10240
        for page in range(256):
            va, entry = BASE + (section << 20) + (page << 12), c.rd((top & ~1023) + 4 * page)
            assert entry & 2 and entry & ~4095 == table.get(va, va), hex(va)
            assert entry & 0x230 == 0x230 or entry & 0x200, hex(entry)  # read-only
    more(children, shape)
    assert c.call(c.sym["multi_plan_matches"], parents, children, c.sym["feature_targets"], len(pages), limit=10 ** 7) == 1
    # Copying and patching: each copy is Canon's page with exactly the listed windows changed.
    assert c.call(c.sym["feature_prepare_pages"], limit=10 ** 8) == 0
    want = {va: bytearray(rom[va - BASE:va - BASE + 4096]) for va in pages}
    for h in hooks:
        va, copy = int(h["va"], 16), Camera(rom)
        copy.patch(va, h["length"], c.sym[h["destination"]] | 1)
        want[va & ~4095][va & 4095:(va & 4095) + h["length"]] = copy.code[va]
    for va, pa in table.items():
        assert bytes(c.byte(pa + i) for i in range(4096)) == want[va], hex(va)
    return f"{len(pages)} pages with {len(hooks)} patches copied right and mapped alone; the other {4096 - len(pages)} pages of that memory stay Canon's"


def check_flash_exposure(stock, mod, options):
    """Canon's own limits for a flash (E09930E0, E09931B2) and its exposure calculation (E0959F1A) in every mode, slow synchro setting and light:
    with the switch never faster than 1/50; without it as stock."""
    ctx, entry, limits, state, held, done = CTX, 0x14C7F0, 0x03000000, 0x14C8C4, 0, set()
    divide = lambda c, a, b: int(a / b) if b else 0
    for cam in (stock, mod):
        cam.stub(0xE0726BC4, lambda c: (c.r.__setitem__(1, signed(c.r[0]) - divide(c, signed(c.r[0]), signed(c.r[1])) * signed(c.r[1]) & M32), divide(c, signed(c.r[0]), signed(c.r[1])) & M32)[1])
        cam.stub(0xE0726BCC, lambda c: divide(c, signed(c.r[0]), signed(c.r[1])) & M32)
        cam.w(0x518C, 3)
    s16 = lambda v: (v & 0xFFFF ^ 0x8000) - 0x8000
    # mode of the camera, mode of the calculation: Fv becomes the one that fits what the user left on Auto
    for mode, sort in ((0, 0), (1, 1), (2, 2), (3, 3), (0x37, 0), (0x37, 1), (0x37, 2), (0x37, 3)):
        for slow in (0, 1, 2):                      # slow synchro: 30 s, 1/60 or fixed
            for high in (0, 1):                     # high-speed sync
                for bits in (0, 1, 0x40, 0x41, 0x80, 0x81):
                    for own_slow, own_fast in ((-0xF00, 0x2700), (0x1500, 0x2700), (-0xF00, 0xF00)):  # the user's own range
                        for field in (0, 1):
                            mod.w(options, field << FLASH)
                            bounds = []
                            for cam in (stock, mod):
                                cam.w(ctx + 4, mode)
                                for at, v in {0: mode, 4: 0, 8: slow, 0x24: 0}.items():
                                    cam.w(limits + at, v)
                                cam.w(limits + 0xC, 0x1100, 2)
                                cam.w(limits + 0xE, 0x1100 if field else 0x1800, 2)
                                for at, v in {0x10: -0xF00, 0x12: 0x2700, 0x14: own_slow, 0x16: own_fast}.items():
                                    cam.w(limits + at, v, 2)
                                cam.w(limits + 0x28, 0, 1)
                                cam.w(limits + 0x29, bits | high << 5, 1)
                                bounds.append([cam.call(at, limits) & 0xFFFF for at in (0xE09930E0, 0xE09931B2)])
                            assert field or bounds[0] == bounds[1]
                            held += field and s16(max(bounds[1], key=s16)) > 0x1100
                            case = mode, sort, high, field, str(bounds)  # all that the calculation gets to see
                            if case in done:
                                continue
                            done.add(case)
                            for light in (-0x600, 0x600, 0x1200, 0x1E00):
                                got = []
                                for cam, (least, most) in zip((stock, mod), bounds):
                                    for a in range(entry, entry + 0x180, 4):
                                        cam.w(a, 0)
                                    for at, v in {0: sort, 4: mode, 0x9C: 0}.items():
                                        cam.w(entry + at, v)
                                    chosen = 0x1800 if sort in (1, 3) else 0
                                    for at, v in {0x10: 0x500, 0x12: chosen, 0x14: 0xF00, 0x18: 0x500, 0x22: least, 0x24: most, 0x26: 0x300, 0x28: 0x900, 0x2A: 0xF00, 0x2C: 0x2A00,
                                                  0x2E: -0x2400, 0x32: 0x300, 0x34: 0x900, 0x36: -0xF00, 0x38: 0x2700, 0x1E: 0xF00, 0x20: 0x1B00, 0x3A: -0xF00, 0x3C: 0x2700}.items():
                                        cam.w(entry + at, v, 2)
                                    cam.w(entry + 0x78, 1, 1)
                                    cam.w(entry + 0x7D, high << 2, 1)
                                    for at, v in {0xE: 0x300, 0x10: 0x900}.items():
                                        cam.w(state + at, v, 2)
                                    cam.w(state + 0x14, 0x100)
                                    cam.call(0xE0959F1A, light, light, 1, stop=(0xE095A6BC,))
                                    got.append(s16(cam.r[14]))
                                if field:
                                    assert got[1] <= 0x1100, (mode, sort, slow, high, bits, own_slow, own_fast, light, [hex(v) for v in got], bounds)
                                else:
                                    assert got[0] == got[1]
    assert held
    return held


def check_flash_rows(stock, mod, options, allowed):
    """External Speedlite control (E0BA0BF2): the electronic shutter greys no row with the switch, and focus bracketing none outside Bulb;
    everything else that does, still does."""
    gui, row_state, opened = 0x07000000, 0x07010000, [0, 0]
    # GUI copies that this function reads: HDR (byte), two bytes that belong to other shooting functions, bracketing, high resolution, drive mode, slow synchro
    others = ((), (0x18F8, 1), (0x106C, 1), (0x20C4, 1), (0x2104, 1), (0x21C, 0x12), (0x1CF8, 8), (0x1CF4, 1))
    for cam in (stock, mod):
        cam.stub(0xE080B0EC, lambda c: [c.w(c.r[0] + i, 0, 1) for i in range(c.r[1])] and c.r[0])
        cam.stub(0xE080B070, lambda c: [c.w(c.r[0] + i, c.byte(c.r[1] + i), 1) for i in range(c.r[2])] and c.r[0])
        cam.stub(0xE0B5D190, lambda c: int(c.r[0] == 0x105))
        cam.stub(0xE080A2D4, lambda c: 0)
        cam.w(0x171DC, gui)

    def look(cam, shutter, mode, row, *more):
        for a in [a for a in cam.ram if gui <= a < gui + 0x20000]:
            del cam.ram[a]
        cam.w(gui + 0x2100, shutter)
        cam.w(CTX + 4, mode)
        for other in filter(None, more):
            cam.w(gui + other[0], other[1], 4 if other[0] in (0x20C4, 0x2104, 0x21C, 0x1CF8) else 1)
        cam.call(0xE0BA0BF2, row, row_state, 0, limit=20000)
        return {a - row_state: v for a, v in cam.ram.items() if row_state <= a < row_state + 0x1C8 and v}

    for field in (0, 1):
        mod.w(options, field << FLASH)
        for mode in (0, 1, 2, 3, 4, 0x16, 0x37):
            for shutter in range(4):
                for row in (8, 0xB, 0xE):
                    for other in others:
                        for stack in ((), (0x20C4, 1)):
                            if stack and stack == other:
                                continue
                            free = shutter == 3 and allowed(field, mode)
                            bracketing = 0x20C4 in (*other, *stack)
                            keep = [x for x in (other, stack) if not (x and x[0] == 0x20C4 and mode != 4)]
                            want = look(stock, 0 if free else shutter, mode, row, *keep)
                            assert look(mod, shutter, mode, row, other, stack) == want, (field, mode, shutter, row, other, stack)
                            opened[bracketing] += look(stock, shutter, mode, row, other, stack) != want
    assert all(opened)
    return "%d and %d with focus bracketing" % tuple(opened)


def check_flash(rom, build):
    """Flash with the electronic shutter: Canon's flash rule, sync speed and main flash step, for every delay; without the switch, in other modes and with other shutters as stock."""
    stock, mod = Camera(rom), Camera(rom, build)
    ctx, shot, job, start = CTX, 0x04000000, 0x05000000, 0x1_2345_6000
    options = mod.sym["focus_bracket_state"] + OPTIONS
    allowed = lambda field, mode: field and mode in (0, 1, 2, 3, 0x37)
    # Firing rule: with the switch, what stock gives with a mechanical shutter and without bracketing.
    ram = lambda c: {a: v for a, v in c.ram.items() if STORE <= a < STORE + 0x30000 and v}
    freed = 0
    for field in (0, 1):
        for mode in (0, 1, 2, 3, 4, 5, 0x16, 0x32, 0x37):
            for shutter in range(4):
                for bracketing in (0, 1):
                    for before in (0, 1, 2):
                        for multi, hdr, high_res in ((0, 0, 0), (1, 0, 0), (0, 4, 0), (0, 0, 1)):
                            setting = {(LIVE, 8): mode, (LIVE, 0xB98): shutter, (LIVE, 0x918): bracketing, (LIVE, 0x670): before, (USER, 0x670): before,
                                       (LIVE, 0x4EC): multi, (LIVE, 0x4F4): hdr, (0x02029000, 0): high_res, (STORE, 0x9EC): 3}
                            got = []
                            use = shutter == 3 and allowed(field, mode)
                            for cam, more in ((mod, {}), (stock, {(LIVE, 0xB98): 0} if use else {})):
                                settings_store(cam, setting | more | ({(LIVE, 0x918): 0} if cam is stock and mode != 4 else {}))
                                mod.w(options, field << FLASH)
                                cam.call(0xE03E4F6C, STORE, LIVE + 0x670, 0, 1)
                                cam.w(LIVE + 0xB98, 0)
                                cam.w(LIVE + 0x918, 0)
                                got.append((ram(cam), cam.told))
                            assert got[0] == got[1], (field, mode, shutter, bracketing, before, multi, hdr, high_res)
                            freed += use
    # Sync speed
    for field in range(2):
        for mode in (*range(6), 0x16, 0x36, 0x37, 0x38):
            for shutter in range(4):
                for other in (0, 1):
                    for cam in (stock, mod):
                        cam.w(ctx + 4, mode)
                        cam.w(0x518C, shutter)
                    mod.w(options, field << FLASH | 0x3F)
                    a, b = stock.call(0xE0A78ED0, other), mod.call(0xE0A78ED0, other)
                    assert b == (0x1100 if shutter == 3 and allowed(field, mode) else a), (field, mode, shutter, other)
    # The exposure calculation (E0959F1A) up to its limit for a flash: with the switch, 1/50 also for a flash in high-speed sync.
    entry = 0x14C7F0
    for cam in (stock, mod):
        cam.w(0x518C, 3)
    for shutter in (2, 3):
        for field, mode in ((0, 3), (1, 3), (1, 1), (1, 2), (1, 0x16)):
            for flags in (0, 4, 0xB8, 0xBC):
                for tv in (0, 0x1000, 0x1100, 0x1200, 0x2700):
                    for fires in (0, 1):
                        got = []
                        mod.w(options, field << FLASH)
                        for cam in (stock, mod):
                            cam.w(0x518C, shutter)
                            cam.w(ctx + 4, mode)
                            cam.w(entry, mode)
                            cam.w(entry + 0x12, tv, 2)
                            cam.w(entry + 0x7D, flags, 1)
                            cam.call(0xE0959F1A, 0, 0, fires, stop=(0xE0959FDA,))
                            got.append((cam.rd(entry + 0x12) & 0xFFFF, cam.byte(entry + 0x7D)))
                        use = shutter == 3 and allowed(field, mode)
                        want = (min(tv, 0x1100) if fires and mode in (1, 3) else tv, flags & ~4) if use else got[0]
                        assert got[1] == want, (shutter, field, mode, flags, tv, fires, got)
    held = check_flash_exposure(stock, mod, options)
    rows = check_flash_rows(stock, mod, options, allowed)
    # Canon's choice of the kind of sync (E07726E4): 2 high-speed, 1 second curtain. High-speed at every speed when the flash is set to it.
    speeds = {-0xF00: 32000000, 0: 1000000, 0x800: 157490, 0xF00: 31250, 0x1000: 24803, 0x1100: 19686, 0x1200: 15625, 0x1300: 12402, 0x1400: 9843,
              0x1500: 7813, 0x1800: 3906, 0x2700: 122}
    for cam in (stock, mod):
        for name in (0xE06B151A, 0xE0773046, 0xE080A2D4):
            cam.stub(name, lambda c: 0)
    choose = lambda cam, tv, high, rear, shutter, mode=3: [cam.w(ctx + at, v) for at, v in {4: mode, 0x5C4: 2 if shutter == 3 else 0, 0x2D8: 2, 0x264: 1, 0x25C: 1,
              0x2E4: 0, 0x2C0: 0, 0x2C4: 0, 0x2F0: 0}.items()] + [cam.w(0x518C, shutter), cam.w(ctx + 0x28C, 0x47 | high << 3, 1), cam.w(ctx + 0x276, rear, 1),
              cam.w(ctx + 0x1D0, tv, 2), cam.call(0xE07726E4), cam.rd(ctx + 0x2C8)]
    for tv in speeds:
        for high, rear in ((0, 0), (1, 0), (0, 1)):
            for shutter in (0, 2, 3):
                for field, mode in ((0, 3), (1, 3), (1, 1), (1, 0), (1, 0x37), (1, 0x16)):
                    mod.w(options, field << FLASH)
                    a, b = (choose(cam, tv, high, rear, shutter, mode)[-1] for cam in (stock, mod))
                    use = shutter == 3 and allowed(field, mode)
                    assert b == ((2 if high else rear) if use else a), (tv, high, rear, shutter, field, mode, a, b)
    # Ready and the main flash step together: what the flash is told, its two times, and the end that the later steps read.
    sent, times = [], {0x88: start - 9000, 0xA8: start - 50, 0x1F0: start, 0x1F8: start + 777, 0x210: 11, 0x218: 22}
    exposure = [0]
    for cam in (stock, mod):
        cam.stub(0xE06F070A, lambda c: shot if c.r[0] == job else 1 / 0)
        cam.stub(0xE07E8100, lambda c: sent.append((c.r[0], c.r[2], c.r[3], *(c.rd(c.r[1] + 4 * i) & (0xFFFF if i == 5 and c.r[0] == 0x60003 else M32) for i in (range(11) if c.r[0] == 0x60003 else range(4))))) or 0)
        cam.stub(0xE0771062, lambda c: 0x07000000)
        cam.stub(0xE0BF6DB8, lambda c: exposure[0])
        cam.w(ctx + 4, 3)
        cam.w(ctx + 0x2FC, 0xABCD)
    spread = {}
    for field in (0, 1):
        for mode in (0, 1, 2):
            for sync in (0, 1, 2):
                for curtains in (0, 3300):
                    for tv, micros in speeds.items():
                        sent.clear()
                        ends = []
                        exposure[0] = micros
                        for cam in (stock, mod):
                            cam.w(ctx + 0x5C4, mode)
                            cam.w(ctx + 0xF9C, tv, 2)
                            cam.w(0x518C, (1, 0, 3)[mode] if mode else 2)
                            for at, v in times.items():
                                cam.w(shot + at, v & M32)
                                cam.w(shot + at + 4, v >> 32)
                            for at, v in {0x18: 0, 0x104: mode, 0x31C: 5000, 0xB8: 5000, 0xF8: 2, 0xFC: sync, 0x100: 1, 0x228: curtains, 0x320: 0}.items():
                                cam.w(shot + at, v)
                            mod.w(options, field << FLASH)
                            cam.call(0xE0CA917A, job)
                            cam.call(0xE0CA9358, job, stop=(0xE0CA90A0,))
                            ends.append(tuple(cam.rd(shot + a) | cam.rd(shot + a + 4) << 32 for a in times))
                        a, a2, b, b2 = sent
                        assert a[0] == 0x60003 and a2[0] == 0x60004 and a[9] == micros + curtains and a[13] == 0xABCD, a
                        if not field or mode != 2:
                            assert (a, a2, ends[0]) == (b, b2, ends[1]), (field, mode, sync, tv)
                            continue
                        first, last = b2[3] | b2[4] << 32, b2[5] | b2[6] << 32
                        assert b2[:3] == a2[:3] and last - first == 1000 and ends[1][:4] == ends[0][:4] and ends[1][4] == ends[1][5]
                        if sync != 2:  # the pulse is the last 8 us
                            assert a == b and last - 8 == start + 17200, (sync, b, last - start)
                            continue
                        assert b[4] == 2 and a[:4] == b[:4] and a[5:9] == b[5:9] and a[10:] == b[10:], (a, b)
                        # Canon's own code: one byte, in 0.1 ms (E0BAB7C4), and the signal 0.5 ms before its start (E0BABB2C).
                        told, on = ((b[9] + 100) // 100 + 15) * 100, first - 500 - start
                        assert 1600 <= told <= 8000 and on == 17200 and b[9] < 1 << 31 and 0 <= ends[1][4] - start - on - told < 100, (tv, told)
                        light = [min(on + told, y * 16900 / 50 + micros) - max(on, y * 16900 / 50) for y in range(51)]
                        spread[tv] = min(light) / max(light), told, on
                        assert min(light) == max(light) or tv > 0x1100, (tv, told, on, light[::10])
    fields = ", ".join(f"1/{1e6 / speeds[tv]:.0f}: {on / 1000:+.1f} ms for {told / 1000:.1f} ms, edges {low:.0%}" for tv, (low, told, on) in spread.items() if 0 < tv <= 0x1100)
    # Canon's own steps in normal sync, from its look at the contact (E0BAB794) to what the flash is told (D9003814), and on to the timer (E0BABB0E).
    flash, message, seen = 0x06000000, 0x06001000, []
    for cam in (stock, mod):
        cam.stub(0xE0BF4750, lambda c: 0x07000000)
        for name in (0xE07CE9F8, 0xE07CEA60, 0xE07CE532, 0xE07CECBC, 0xE07CEBC4, 0xE07CEB2C, 0xE07CEB78, 0xE07CE6C2, 0xE07CE70E, 0xE07CE75A):
            cam.stub(name, lambda c, name=name: seen.append((name, c.r[0], c.r[1] if name != 0xE07CE75A else 0)) or 0)
    for field in (0, 1):
        for mode in (0, 1, 2):
            for failed in (0, 0x10):
                got = []
                for cam in (stock, mod):
                    mod.w(options, field << FLASH)
                    cam.w(ctx + 0x5C4, mode)
                    cam.w(0xD90038F1, 0xEF & ~0x10 | failed, 1)
                    cam.call(0xE0BAB794, stop=(0xE0BAB708,), r4=message, r6=flash, r7=0, r8=0xD90038F1)
                    way = cam.rd(0xD9003814)
                    assert way == cam.rd(0x10008 + 0xC)
                    for at, v in {0x10: 50000, 0x14: 0, 0x18: 51000, 0x1C: 0, 0x28: 40000, 0x2C: 0, 0x30: 700000}.items():
                        cam.w(message + at, v)
                    seen.clear()
                    cam.call(0xE0BABB0E, flash, message)
                    on, off = (next(c for a, b, c in seen if a == name) for name in (0xE07CE6C2, 0xE07CE70E))
                    got.append((way, on, off))
                signal = field == 1 and mode == 2 or failed
                assert got[0] == ((3, 710992, 711000) if failed else (0, 710000, 711000)), got
                assert got[1] == ((3, 710992, 711000) if signal else got[0]), (field, mode, failed, got)
    # Canon's rule runs again when the switch changes: once, on Electronic only, not in movies.
    told, live = [], [1]
    mod.stub(0xE07545F4, lambda c: live[0])
    mod.stub(0xE07F2098, lambda c: told.append((c.r[0], c.rd(c.r[1]))) or 0)
    mod.w(0x171DC, GUI)
    for shutter in range(4):
        mod.w(GUI + 0x2100, shutter)
        mod.w(options, 0)
        mod.call(mod.sym["focus_flash_refresh"])
        told.clear()
        for field, view, want in ((0, 1, 0), (1, 2, 0), (1, 1, 1), (1, 1, 0), (0, 1, 1), (0, 1, 0)):
            mod.w(options, field << FLASH)
            live[0] = view
            mod.call(mod.sym["focus_flash_refresh"])
            assert told == [(0x80020066, 3)] * (want and shutter == 3), (shutter, field, view, told)
            told.clear()
    # Frame rate: at most 8 with a flash that fires; everything else as stock.
    mod.stub(0xE07E8100, lambda c: 0)
    slowed = 0
    for field in (0, 1):
        for mode in (0, 1, 2, 3, 0x16, 0x37):
            for sequence in (0xD, 0xE, 0x41, 0x42, 0):
                for shutter in (0, 1, 2) if sequence != 0x41 else (2,):  # stacks with the other shutters: check_rate
                    for external in (0, 1):
                        for off in (0, 1):
                            for cam in (stock, mod):
                                for at, v in {4: mode, 0x5C4: shutter, 0x2C4: off, 0x14: 4, 0x264: external, 0xF9C: 0x1100, 0xE5C: 0}.items():
                                    cam.w(ctx + at, v)
                            mod.w(options, field << FLASH)
                            a, b = (tuple(c.rd(c.call(0xE0C9C210, sequence, shutter, 0) + 4 * i) for i in range(9)) for c in (stock, mod))
                            use = allowed(field, mode) and shutter == 2 and external and not off and a[0] != M32 and a[0] > 8000
                            assert b == ((8000, *a[1:]) if use else a), (field, mode, sequence, shutter, external, off, a, b)
                            slowed += bool(use)
    # A silent stack waits for the flash with Canon's own steps, and only with the switch on.
    for field, mode, want in ((1, 3, 1), (1, 1, 1), (1, 0, 1), (1, 2, 1), (1, 0x37, 1), (0, 3, 0), (0, 0x37, 0), (1, 0x16, 0)):
        b = Burst(rom, build, mode=2)
        b.c.w(ctx + 4, mode)
        b.c.w(options, field << FLASH)
        plain = Burst(rom, None, mode=2)
        for phase in range(1, 6):
            assert b.c.call(0xE0C9CEB6, 0x41, phase) == plain.c.call(0xE0C9CEB6, 0x41, phase), phase
        assert b.c.call(0xE0C9CEB6, 0x41, 0) == plain.c.call(0xE0C9CEB6, 0x41, 0)
        for _ in range(20):
            b.flash(1, 0)
            assert b.ask_next() != want, (field, mode)
            b.ticks(3)
            b.flash(1, 1)
            assert b.released
        b.c.call(0xE0C9CEB6, 0x41, 4)
        b.ticks(5)
        assert (b.bits & 0x40 * want, b.ignored) == (0, 0)
    assert freed and len(spread) == len(speeds) and slowed
    print("  light:", fields)
    return f"high-speed sync light at {len(spread)} speeds, {freed} settings freed, 1/50 at most in P, Tv, Av, M and Fv ({held} cases where Canon's own limits lie above that), Flash firing open in the menu ({rows} cases), {slowed} rates kept at 8 fps, stacks wait for the flash; the rest as stock"


def check_page(rom, build):
    """The settings page, from INFO on the menu line to the last key and touch; events that are not its own go where Canon's page lets them go."""
    page = Page(rom, build)
    opened, jobs, limits = ["guide", "create", "show"], 7, len(LIMITS) + 1
    names = ["RATE button", "Trash button", "Subject icon", "ISO dial to Auto", "Elec. shutter 30 s", "Format keeps mod", "Flash with ES", "Low-speed rate", "Zebras"]
    rows, shown, top = len(names), len(page.ROWS), 0
    assert page.menu(0x1000000E) == 0 and page.log == opened and page.palettes == 1
    first = page.look()
    assert page.names == names[:shown]
    check_paint(rom, first)
    assert {d[7] for d in first if d[7]} == {"R5 mod settings, v36", *page.names, *page.value}, "every text is drawn, no other text is"
    assert page.marked == 0 and page.menu(0x1000000E) == 0 and page.log == [], "opened twice"
    # Every way up and down, round both ends: only the frame of the selected row moves.
    frame = lambda: {d[0] for d in page.look() if d[1] == BORDERS[0] and d[0] in page.ROWS}
    at = 0
    for keys, step in ((page.DOWN, 1), (page.UP, -1)):
        for n in range(2 * rows + 2):
            assert page.key(keys[n % len(keys)]) == 0 and page.log
            at = (at + step) % rows
            top = max(min(top, at), at - shown + 1)  # the page scrolls no further than it must
            assert page.marked == at - top and page.names == names[top:top + shown] and page.values == (0, 0, 0)
            if n < rows:
                assert frame() == {page.ROWS[at - top]}
                check_paint(rom, page.shown)
    # Every line: SET, right and a tap go forward through all its values, left goes back; only its own value changes and shows.
    counts = jobs, jobs, 2, 2, 2, 2, 2, limits, ZEBRAS + 1
    want = lambda line, v: ((v << RATE_BUTTON, 0, 0), (v << TRASH, 0, 0), (v, 0, 0), (v << 1, 0, 0), (v << 2, 0, 0), (v << 3, 0, 0), (v << FLASH, 0, 0), (0, v, 0), (0, 0, v))[line]
    texts = []
    for line, count in enumerate(counts):
        top = max(min(top, line), line - shown + 1)
        row = line - top
        assert page.marked == row
        seen, start = {}, page.value
        for keys, step in ((page.SET, 1), (page.RIGHT, 1), (page.LEFT, -1), ("tap", 1)):
            value = 0
            for n in range(2 * count):
                if keys == "tap":
                    x, y = page.centre(page.ROWS[row])
                    page.touch(0x841, x, y)
                    assert page.values == want(line, value), "changed before the finger is lifted"
                    page.touch(0x842, x, y)
                else:
                    assert page.key(keys[n % len(keys)]) == 0 and page.log
                value = (value + step) % count
                assert page.values == want(line, value) and page.marked == row, (line, value, page.values)
                assert seen.setdefault(value, page.value[row]) == page.value[row]
                assert [v for i, v in enumerate(page.value) if i != row] == [v for i, v in enumerate(start) if i != row]
                if n < count and keys == page.SET:
                    check_paint(rom, page.look())
        assert len(set(seen.values())) == count
        texts.append(seen)
        page.key(page.DOWN[0])
    assert page.value == [t[0] for t in texts][:shown] and page.names == names[:shown] and page.marked == 0
    assert [texts[6][i] for i in range(2)] == ["Disable", "Enable"]
    # The two buttons' lists: the same jobs, one starting at the shutter mode and the other at the subject.
    assert [texts[0][i] for i in range(jobs)] == [texts[1][(i + 4) % jobs] for i in range(jobs)] and texts[0][0] == "Shutter mode" and texts[1][0] == "Subject to detect"
    # A finger that slides off a row or the MENU button changes nothing; a touch between them does nothing; a tap selects its row.
    before = page.values
    for item in (page.ROWS[3], page.BUTTON):
        page.touch(0x841, *page.centre(item))
        page.touch(0x843, 20, 450)
        page.touch(0x842, 20, 450)
        assert page.alive and page.values == before
    assert page.marked == 3
    page.touch(0x841, 20, 450)
    page.touch(0x842, 20, 450)
    assert page.alive and page.values == before and page.marked == 3
    check_paint(rom, page.look())
    # Closing: MENU, INFO, a tap on MENU; Canon's request to close, for this window or for all; the end of the window system. Then it opens again.
    for event, source, result, log in ((0x83E, 0, 0, ["delete"]), (0x1000000E, 0, 0, ["delete"]), (0x805, 1, 0, ["delete"]), (0x805, 0, 1, ["delete"]),
                                       (0x804, 0, 1, []), ("tap", 0, 0, ["delete"])):
        if event == "tap":
            page.touch(0x841, *page.centre(page.BUTTON))
            assert page.alive
            page.touch(0x842, *page.centre(page.BUTTON))
            assert page.log == log
        else:
            assert (page.raw(event, source and page.window), page.log) == (result, log), hex(event)
        assert page.palettes == (event == 0x804)
        page.alive = page.palettes = 0
        assert page.menu(0x1000000E) == 0 and page.log == opened and page.look() == first
    # Everything else, against Canon's own page with the same rule.
    ours = {*page.UP, *page.DOWN, *page.LEFT, *page.RIGHT, *page.LEAVE, *page.ROWS, page.BUTTON, 0x804, 0x805}
    canon, passed = Camera(rom), 0
    for a in (0xE055C824, 0xE055C49A, 0xE055C272):  # a tap: that page turns to its next sheet
        canon.stub(a, lambda c: 0)
    for event in (*range(0x900), *range(0x10000000, 0x10000100), 0x10100000, 0x10200000, 0x10500000):
        if event not in ours and event not in page.SET:
            canon.w(0x23B0C + 4, page.window)
            canon.w(STACK, 0)
            a, b = canon.call(0xE055C4FE, page.window, 0x222, event, 0x333), page.raw(event)
            assert a == b and page.log == [], (hex(event), a, b, page.log)
            passed += b
    # Touch control switched off in the camera: no MENU button to touch, the rest as before.
    off = Page(rom, build, touch=0)
    assert off.menu(0x1000000E) == 0 and off.log == opened
    check_paint(rom, off.look())
    assert not [d for d in off.shown if d[0] in (0x10, 0x11)] and [d for d in first if d[0] == 0x11]
    # Other lines and other events of the menu: as stock. A window Canon cannot make: nothing opens, and the menu goes on.
    for function in (0x7A, 0x7C, 0xB9, 1, 0x118):
        other, stock = Page(rom, build, function), Camera(rom)
        for cam in (other.c, stock):
            cam.stub(0xE07CAD28, lambda c: 0)
        stock.w(0x23910 + 4, page.MENU)
        stock.w(0x23910 + 0xC, 0x23)
        for event in (0x1000000E, 0x1000000F, 0x801, 0x831, 0x84F, 0x10100000):
            stock.w(STACK, 0)
            assert other.menu(event) == stock.call(0xE09F33EC, page.MENU, 0x222, event, 0x333) and other.log == [], (hex(function), hex(event))
    for error in (5, 0):
        page = Page(rom, build, refuse=error)
        assert page.menu(0x1000000E) == 0 and page.log == ["guide", "create"] and page.menu(0x1000000E) == 0 and page.log == ["guide", "create"]
        assert page.palettes == 0
    for name, seen in zip(names, texts):
        print("    |", name, "|", ", ".join(seen[i] for i in sorted(seen)))
    return f"opens on Firmware only; {sum(counts)} values on {rows} lines by SET, dial and touch, each saved in its own place; {passed} foreign events passed on, the rest swallowed, as Canon's page does"


def timed(check, *args):
    start = time.monotonic()
    return check(*args), time.monotonic() - start


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("build", type=Path)
    ap.add_argument("--rom", default="gang100.bin")
    ap.add_argument("--seed", type=int, default=5)
    ap.add_argument("--rounds", type=int, default=1000)
    args = ap.parse_args()
    rom = Path(args.rom).read_bytes()
    has, repeat = Camera(rom, args.build).sym, (args.rounds, args.seed)
    jobs = [("start-up", check_boot, ()), ("lookups", check_lookups, ()), ("settings rules", check_rules, repeat), ("menus", check_menus, ()),
            ("frame rate", check_rate, repeat), ("Low-speed over 3 fps", check_drive, repeat),
            ("flash wait", check_flash_wait, ()), ("shutter choice", check_shutter_choice, repeat)]
    for symbol, more in (("focus_store_step", [("rate after power-off", check_store, ())]),
                         ("focus_zebra_step", [("INFO on the info-only screen", check_info_key, ()), ("zebras", check_zebra, ())]),
                         ("focus_long_key", [("long electronic exposures", check_long, ())]),
                         ("focus_flash_on", [("flash with the electronic shutter", check_flash, ())]),
                         ("focus_format", [("format card", check_format, ())]),
                         ("focus_subject_key", [("subject button", check_subject, ()), ("subject icon", check_icon, ()),
                                                ("icon place", check_icon_place, ()), ("ISO dial", check_iso, ())]),
                         ("focus_shutter_icon", [("shutter icons", check_shutter_icon, ())]),
                         ("focus_menu_info", [("settings page", check_page, ()), ("switched off: ISO", check_iso, (1,)),
                                              ("switched off: long exposures", check_long, (1,)),
                                              ("switched off: Format card", check_format, (1,))]),
                         ("focus_bracket_let_go", [("order of the steps", check_order, repeat), ("shoot while held", check_hold, repeat)])):
        jobs += more if symbol in has else []
    failed = []
    with ProcessPoolExecutor() as pool:
        running = {pool.submit(timed, check, rom, args.build, *extra): name for name, check, extra in jobs}
        for done in as_completed(running):
            try:
                print("{}: {} ({:.0f} s)".format(running[done], *done.result()), flush=True)
            except Exception as error:  # the others go on, so one run shows every failure
                failed.append(running[done])
                print(f"{running[done]}: FAILED\n{error.__cause__ or error!r}", flush=True)
    if failed:
        sys.exit("FAILED: " + ", ".join(failed))
    print("all checks passed")


if __name__ == "__main__":
    main()
