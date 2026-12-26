"""Run the built mod's machine code together with Canon's ROM code on this computer and compare it with stock.

usage: python3 tools/check_focus_bracket.py BUILD_DIR --rom gang100.bin   (needs the package capstone)
Emulates only the shooting-control code around the patches. Lens, sensor, flash and timing are not modelled.
"""
import argparse
import heapq
import itertools
import json
import random
import re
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


VOID = re.findall(r"^void (focus_\w+)\(", next(Path(__file__).resolve().parents[1].glob("**/src/experimental/xpan/focus_bracket.h")).read_text(), re.M)


class Camera:
    def __init__(self, rom, build=None):
        self.rom, self.ram, self.code, self.cache = rom, {}, {}, {}
        self.posts, self.sync, self.stubs, self.sym = [], [], {}, {}
        self.r, self.cleaned = [0] * 16, {}
        self.hooks, self.back = range(0), {}
        self.flags = (0, 0, 0, 0)
        if build:
            self.sym = json.loads((build / "symbols.json").read_text())
            image = (build / "autoexec.bin").read_bytes()
            start, load = self.sym["_resident_start"], self.sym["_resident_load_offset"]
            self.code[start] = image[load:load + self.sym["_resident_data_end"] - start]
            # The mod's assembly, and which of its C functions return nothing: after a call from there r0 to r3 and r12 hold anything (AAPCS).
            mine = [v & ~1 for k, v in self.sym.items() if k.startswith("focus_") and k.endswith("_entry")]
            self.hooks = range(min(mine), max(mine) + 0x100)
            self.nothing = {self.sym[k] & ~1 for k in VOID if k in self.sym}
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
            if pc in self.back and self.r[13] == self.back[pc][1]:  # Canon's code must not need what a call may have changed
                nothing = self.back.pop(pc)[0]
                for i in (*((0,) if nothing else ()), 1, 2, 3, 12):
                    self.r[i] = 0xBAD00001 + 0x1000 * i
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
        if name == "ldrex":  # nothing comes between here
            put(ops[0].reg, self.rd(self.address(ops[1], insn)))
            return nxt
        if name == "strex":
            self.w(self.address(ops[2], insn), self.reg(ops[1].reg, insn))
            put(ops[0].reg, 0)
            return nxt
        if name in ("b",):
            return ops[0].imm & M32
        if name in ("cbz", "cbnz"):
            return ops[1].imm & M32 if (self.reg(ops[0].reg, insn) == 0) == (name == "cbz") else nxt
        if name in ("bl", "blx"):
            to = ops[0].imm & ~1 & M32 if ops[0].type == ARM_OP_IMM else self.target(self.reg(ops[0].reg, insn))
            r[14] = nxt | 1
            if pc in self.hooks and to not in self.hooks:
                self.back[nxt] = to in self.nothing, r[13]
            return to
        if name == "bx":
            return self.target(self.reg(ops[0].reg, insn))
        if name in ("tbb", "tbh"):
            m, size = ops[0].mem, 1 + (name == "tbh")
            return pc + 4 + 2 * self.rd(self.reg(m.base, insn) + size * self.reg(m.index, insn) & M32, size)  # base not aligned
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
        elif name == "smull":
            out = signed(v[2]) * signed(v[3]) & (1 << 64) - 1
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
        elif name == "bfc":
            out = v[0] & ~((1 << v[2]) - 1 << v[1]) & M32
        elif name == "ubfx":
            out = v[1] >> v[2] & (1 << v[3]) - 1
        elif name == "bfi":
            mask = (1 << v[3]) - 1 << v[2]
            out = v[0] & ~mask | v[1] << v[2] & mask
        elif name == "clz":
            out = 32 - v[1].bit_length()
        elif name in ("smlabb", "smulbb"):
            low = lambda x: (x & 0xFFFF ^ 0x8000) - 0x8000
            out = low(v[1]) * low(v[2]) + (v[3] if name == "smlabb" else 0) & M32
        elif name == "uxtah":
            assert ops[2].shift.type == ARM_SFT_INVALID
            out = v[1] + (v[2] & 0xFFFF) & M32
        elif name == "mls":
            out = v[3] - v[1] * v[2] & M32
        elif name == "uxth":
            out = v[1] & 0xFFFF
        elif name == "sxth":
            out = (v[1] & 0xFFFF ^ 0x8000) - 0x8000 & M32
        elif name == "uxtb":
            out = v[1] & 255
        elif name == "uxtab":
            out = v[1] + (v[2] & 255) & M32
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
BUTTONS, TICKS = 4 * (8 + 9 + 4), 4 * (8 + 9 + 5)  # focus_bracket_state: a byte per press (RATE, RATE long, trash, trash long), job XOR default; 20 ms each
DEFAULTS, JOBS = (4, 2, 0, 34), 35


def stored(job, press):
    """A job's byte in the file. Trash, long press: until build 44 the default was "off" (2), so 2 and the new default, the mod's page (34), have changed places."""
    return ({2: 34, 34: 2}.get(job, job) if press == 3 else job) ^ (4, 2, 0, 2)[press]


word = lambda jobs: sum(stored(job, i) << 8 * i for i, job in enumerate(jobs))
SENSOR, EYES = 4 * (8 + 9 + 6), 4 * (8 + 9 + 7)  # focus_bracket_state.sensor: reading, limit above it; .eyes: ten bits each
BULB_CLICKS = 4 * (8 + 9 + 8)
FAR = 4 * (8 + 9 + 9)  # focus_bracket_state, after .bulb_clicks: lens_ask, lens_good, lens_position, far_set, far, goal_set, left, frames, moves, steps, front, pull, later, noted, notes
FRONT = FAR + 4 * 10
TIMES = (0, 1000, 500, 333, 200, 125, 100, 66)  # time per photo, as a rate in thousandths
EXTRAS = 4 * (8 + 9 + 3)  # focus_bracket_state.extras: bit 0 1/16000, then 3 bits each for the zone's width and height and the eye sensor, bit 10 the eye in the zone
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


class Lens:
    """A lens for Canon's E0A2D860 as it is, down to the order it sends to the lens processor, and the mod's worker while others sleep."""

    def __init__(self, c, at=0, rf=1):
        self.c, self.at, self.rf, self.answers, self.asked, self.slept = c, at, rf, 1, 0, 0
        self.stale, self.last, self.zero = 0, at, 0  # zero: where the lens was when it began to count
        c.w(0x134B60, 1)         # a lens with a focus motor
        c.w(0x134B60 + 0x94, rf)
        c.w(0x11DE4, 1)          # the way to the lens is open
        for a in (0xE07F564E, 0xE07F56A6, 0xE0553588):
            c.stub(a, lambda c: 0)
        c.stub(0xE099FFB4, self.order)
        c.stub(0xE07F1702, self.sleep)

    def focused(self, calls=0):
        """The end of Canon's One-Shot AF."""
        c, called = self.c, []
        c.stub(0xE0123456, lambda c: called.append(1))
        c.w(0x1212C + 0x20, 1)
        c.w(0x1212C + 4, 0xE0123457 * calls)
        c.call(0xE0A2D0D6)
        assert len(called) == calls and c.r[13] == STACK

    def order(self, c):
        if c.r[1] == 0x23:  # LensIf_ResetFpc
            self.zero, self.at, self.last = self.zero + self.at, 0, 0
            return 0
        assert c.r[1] == (0x5A if self.rf else 0x25) and not self.answers < 0, hex(c.r[1])
        self.asked += 1
        now, self.last = self.at if not self.stale else self.last, self.at
        c.w(0x130DE4 if self.rf else 0x130DD0, now & M32, 4 if self.rf else 2)
        return 0

    def sleep(self, c):
        self.slept += 1
        if self.answers:
            keep = c.r[:], c.flags, c.saved, {a: v for a, v in c.ram.items() if STACK - 0x1000 <= a < STACK + 0x100}  # another task, with its own stack
            c.call(c.sym["focus_lens_step"])
            c.r[:], c.flags, c.saved = keep[:3]
            c.ram.update(keep[3])
        return 0


def check_far(rom, build, part=0):
    """A stack between two points: Canon's own number of shots, decision after each frame, step and way to ask the lens. Part 0: the user's step, 1 to 3: a chosen number of photos."""
    SHOTS, MESSAGE, PARAMETERS, DONE = 0x01050000, 0x01050100, 0x01050200, 0xE0123457
    rng, ends, passed, even, gaps, restarts = random.Random(56 + part), 0, 0, 0, 0, 0

    class Two(Stack):
        def __init__(self, build, shots, mode, rf=1):
            super().__init__(rom, build, shots, mode)
            c, self.shots, self.moves, self.lens = self.c, shots, [], None
            if build:
                self.lens = Lens(c, 0, rf)
            for a in (0xE0A2DC54, 0xE0A9DDF8, 0xE0736780, 0xE07381B2):
                c.stub(a, lambda c: 1)
            c.stub(0xE0A9EC22, lambda c: 1)
            c.stub(0xE0726BCC, lambda c: c.r[0] // 10 if c.r[1] == 10 else c.r[0])
            c.stub(0xE07238A4, lambda c: 10 * self.size if c.rd(PARAMETERS) else 0)
            c.stub(0xE0A9EB82, lambda c: self.most)
            c.stub(0xE0A2D556, self.move)
            self.most = rng.choice((5000, 0x7FFF))  # Canon's two limits

        def move(self, c):
            assert c.r[1] == DONE and c.r[4:12] == c.saved and c.r[13] == STACK and c.r[14] == STOP | 1, "Canon's own end of the step"
            self.moves.append(signed(c.r[0]))
            return 0

        def begin(self):
            self.start()
            c = self.c
            c.stub(0xE0770E44, lambda c: CTX)
            c.w(SHOTS, RELEASE_MANAGER)
            c.call(0xE0C7DA28, CTX, stop=(0xE0C7DA32,), r4=SHOTS)
            assert c.r[13] == STACK and c.r[4] == SHOTS
            return c.rd(RELEASE_MANAGER + 0x88)

        def step(self, width=3, slip=0):
            c = self.c
            c.w(MESSAGE + 8, PARAMETERS)
            for n, v in enumerate((width, 0x400, DONE)):
                c.w(PARAMETERS + 4 * n, v)
            self.moves.clear()
            c.call(0xE09BB644, MESSAGE)
            assert len(self.moves) == 1
            if self.lens:
                self.lens.at += self.moves[0] + (slip if self.moves[0] else 0)
            return self.moves[0]

        def photo(self, **how):
            """As the log of build 59 showed it: the photo starts, the step after it is ordered, and only then Canon asks, twice, whether to go on."""
            self.c.w(CTX + 0x5D0, self.taken + 2)
            self.step(**how)
            first = self.frame()
            self.taken -= 1
            assert self.frame() == first, "the second question gets the same answer"
            return first

    for mode, rf, case in itertools.product((part - 1,) if part else (0, 1, 2), (1, 0), range(3 if part else 12)):
        shots = rng.choice((5, 100, 999))
        plain = Two(None, shots, mode)
        assert plain.begin() == shots
        go, end = plain.frame(), plain.frame(lens_end=1)
        plain.size = size = rng.randrange(4, 60)
        canon = plain.step(), plain.step(0), plain.step(11 - 1)
        assert canon == (size, 0, size), canon
        s = Two(build, shots, mode, rf)
        s.size, lens = size, s.lens
        at = s.c.sym["focus_bracket_state"]
        read = lambda i: s.c.rd(at + FAR + 4 * i)
        # Not chosen, or nothing marked: as stock, and the lens is not asked.
        for _ in range(2):
            s.button(1)
            assert s.begin() == shots and s.frame() == go and (s.step(), s.step(0)) == canon[:2] and lens.asked == 0
            s.c.call(s.c.sym["focus_far_choose"])
        s.c.call(s.c.sym["focus_far_choose"])
        assert s.c.rd(at + EXTRAS) == 1 << 29 and read(3) == 0
        shots = 999  # Canon's highest: with the user's own steps, as many as it takes
        s.c.w(CTX + 0xE60, shots)
        a, count = rng.choice((-900, 0, 700)), rng.randrange(1, 40)
        way = rng.choice((-1, 1)) * (size * (count - 1) + rng.choice((0, 0, rng.randrange(size), size // 4, size // 4 + 1, size - 1)) * (case > 1))
        b, rest = a - way, abs(way) % size
        photos = 1 if not way else abs(way) // size + 1 + (4 * rest > size or (not abs(way) // size and rest > 0))
        lens.at, lens.asked = a, 0
        s.c.call(s.c.sym["focus_far_mark"])
        assert read(3) == 1 and read(4) == a * 10 & M32 and lens.asked == 2 and read(0) == 0, "Canon gives ten times the count"
        for again in range(0 if part else 2):  # A stays for the next stack
            lens.at = b
            s.button(1)
            assert s.begin() == 999
            assert s.step(0) == 0  # Canon's first one never moves the lens
            s.button(case & 1)  # held or let go: no difference
            silent = rng.randrange(2, photos) if case in (4, 5) and photos > 3 else 0
            for n in range(1, photos + 1):
                lens.answers = n != silent
                before = lens.slept, lens.asked
                answer = s.photo()
                lens.answers = 1
                assert (lens.slept, lens.asked) == before, "nothing is asked on the way"
                assert answer == (end if n == photos else go), (mode, rf, case, n, photos, size, way, lens.at, answer)
            assert lens.at == a, (lens.at, a, size, rest)
            ends += 1
        # The first answer is the one to the question before: the second counts, for A and for the beginning.
        if not part:
            lens.stale = 1
            lens.at = b
            s.c.call(s.c.sym["focus_lens_step"])
            lens.at = a
            s.c.call(s.c.sym["focus_far_mark"])
            assert read(4) == a * 10 & M32
            lens.at = b
            s.begin()
            for n in range(1, photos + 1):
                assert s.photo() == (end if n == photos else go)
            assert lens.at == a
            lens.stale = 0
            passed += 1
            # What happened is noted, and where the lens ended 2 s later, once.
            asked, ticks = lens.asked, s.c.sym["focus_bracket_state"] + 4 * 22
            for _ in range(3):
                s.c.call(s.c.sym["focus_lens_step"])
            assert lens.asked == asked
            s.c.w(ticks, s.c.rd(ticks) + 101)
            for _ in range(3):
                s.c.call(s.c.sym["focus_lens_step"])
            assert lens.asked == asked + 2 * (photos > 1)
            count_ = read(13)
            notes = [read(14 + i % 64) for i in range(max(0, count_ - 64), count_)]
            signed28 = lambda v: (v & 0xFFFFFFF ^ 0x8000000) - 0x8000000
            tail = [(v >> 28, signed28(v)) for v in notes]
            if photos > 1:
                assert tail[-1] == (7, a * 10) and tail[-2][0] != 7, tail[-4:]
            if photos < 20:
                begin = max(i for i, v in enumerate(tail) if v[0] == 2)
                assert tail[begin - 1] == (1, b * 10) and tail[begin] == (2, 999) and tail[begin + 1] == (3, a * 10)
                assert sum(v for kind, v in tail[begin:] if kind == 6) == a - b and [v for kind, v in tail[begin:] if kind == 5] == [n for n in range(1, photos + 1) for _ in "12"]
            # Canon starts the count of the lens anew after each One-Shot AF: between A and B, more than once, and between two stacks.
            s.c.call(s.c.sym["focus_far_mark"])
            goal = lens.zero + lens.at
            for again in range(3):
                for _ in range(rng.randrange(1, 4)):
                    lens.at += rng.randrange(-900, 900)
                    lens.focused(calls=again & 1)
                    assert lens.at == 0 and read(3) == 1
                lens.at = goal - way - lens.zero  # B, in the new count
                if again:
                    lens.focused()
                assert s.begin() == 999 and s.step(0) == 0
                for n in range(1, photos + 1):
                    assert s.photo() == (end if n == photos else go), (n, photos)
                assert lens.zero + lens.at == goal, (lens.zero, lens.at, goal)
                restarts += 1
            lens.zero = 0
            s.c.w(at + FAR + 4 * 7, 0)
            # A lens that does not answer then: A is forgotten, and Canon goes on. Without A the lens is asked nothing more than by Canon.
            s.c.w(0x11DE4, 0)  # no way to the lens
            lens.focused()
            assert read(3) == 0
            s.c.w(0x11DE4, 1)
            before = lens.asked
            lens.focused()
            assert lens.asked == before and read(7) == 0
            s.c.w(at + FAR + 4 * 3, 1)
        # No answer as the stack begins: it is Canon's, after 0.4 s at most.
        lens.at, lens.answers, before = b, 0, lens.slept
        assert s.begin() == shots and lens.slept - before <= 40
        lens.answers = 1
        assert s.step() == size and s.frame() == go
        # Canon's own ends come as before.
        lens.at = b
        s.begin()
        assert s.frame(lens_end=1) == end
        # Any other number of shots: that many, evenly from B to A, whatever the user's step is.
        for photos in (2, 3, 10, rng.randrange(4, 60), *([998] if case + rf == 0 else [])) if part else ():
            for far in (0, 1, 2, photos - 2, photos - 1, photos, rng.randrange(1, 5000), 32767, s.most * (photos - 1) + 50):
                if far > 400000 or photos == 998 and far != photos:
                    continue
                direction = rng.choice((-1, 1))
                if not rf and abs(a - direction * far) > 32000:  # an EF lens counts in 16 bits
                    direction = -direction
                    if abs(a - direction * far) > 32000:
                        continue
                lens.at, moves = a - direction * far, []
                s.c.w(CTX + 0xE60, photos)
                s.button(1)
                assert s.begin() == photos and s.step(0) == 0
                s.button(case & 1)
                for n in range(1, photos + 1):
                    answer = s.photo()
                    moves.append(s.moves[0] * direction)
                    if answer != go:
                        break
                want = min(photos, far + 1)
                assert not moves.pop() or n == photos and far > s.most * (photos - 1), "past A there is no step"
                assert answer != go and n == want, (photos, far, n, answer)
                if far <= s.most * (photos - 1):
                    assert lens.at == a and sum(moves) == far and max(moves, default=0) - min(moves, default=0) <= 1, (photos, far, moves)
                else:
                    assert set(moves) == {s.most}, "no further at once than Canon lets a lens move"
                even += 1
                # A lens that is off by up to a third of a step each time, or silent: the same number of photos.
                step = far // (photos - 1)
                if step >= 6 and photos > 3 and far <= s.most * (photos - 1) and photos < 150:
                    lens.at, n, off = a - direction * far, 0, 0
                    s.begin()
                    lens.answers = 0
                    for n in range(1, photos + 1):
                        slip = rng.randrange(-(step // 3), step // 3 + 1)
                        done = s.photo(slip=slip) != go
                        off += slip if s.moves[0] else 0
                        if done:
                            break
                    lens.answers = 1
                    assert n == photos and lens.at == a + off, (photos, far, n, lens.at, a)
                    gaps += 1
        s.c.w(CTX + 0xE60, shots)
        # A lens that does not answer, or none: nothing is marked, and the stack is Canon's.
        for bad in range(2):
            lens.answers = bad
            s.c.w(0x134B60, 1 - bad)
            s.c.call(s.c.sym["focus_far_mark"])
            s.c.call(s.c.sym["focus_lens_step"])
            s.button(1)
            assert read(3) == 0 and s.begin() == shots and s.frame() == go and s.step() == size
        s.c.w(0x134B60, 1)
        # Switched off: A is forgotten.
        lens.at = a
        s.c.call(s.c.sym["focus_far_mark"])
        s.c.call(s.c.sym["focus_far_choose"])
        assert read(3) == 0 and s.c.rd(at + EXTRAS) == 0
    if part:
        return f"{even} stacks with a chosen number of photos take that many in equal steps and end on A, {gaps} also with an inexact lens; no move longer than Canon's limit"
    return f"{ends} stacks from either side end on A, RF and EF lens, three shutter modes; {passed} with a first answer that is an old one, {restarts} after Canon's autofocus has started the lens' count anew; nothing is asked on the way; a silent lens is waited for 0.4 s"


def check_front(rom, build):
    """The steps back before the first photo, from Canon's own function that asks for that move (E0AB7FDC) to the order for the lens."""
    PARAMETERS, WORDS, MESSAGE, n = 0x01050200, 0x01050300, 0x01050100, 0

    def camera(build, size, most, front=0, extras=0, far_set=0):
        c = Camera(rom, build)
        c.moves, c.asked = [], []
        for a in (0xE0A2DC54, 0xE0A9DDF8, 0xE0736780, 0xE07381B2, 0xE0A9EC22):
            c.stub(a, lambda c: 1)
        c.stub(0xE0726BCC, lambda c: c.r[0] // 10 if c.r[1] == 10 else c.r[0])
        c.stub(0xE07238A4, lambda c: 10 * size * c.rd(PARAMETERS))
        c.stub(0xE0A9EB82, lambda c: most)
        c.stub(0xE0A2D556, lambda c: c.moves.append(signed(c.r[0])) or 0)
        c.stub(0xE09BAE88, lambda c: c.asked.append(tuple(c.rd(c.r[0] + 4 * i) for i in range(3))) or 0)  # hands the words to the autofocus task
        if build:
            at = c.sym["focus_bracket_state"]
            c.w(at + FRONT, front)
            c.w(at + EXTRAS, extras)
            c.w(at + FAR + 12, far_set)
        return c

    def move(c, first, width, aperture=0x480):
        c.w(WORDS, width, 1)
        c.w(WORDS + 2, aperture, 2)
        c.asked.clear()
        c.moves.clear()
        c.call(0xE0AB7FDC if first else 0xE0AB8056, 0xE0123457, 0, WORDS)
        assert len(c.asked) == 1
        got = c.asked[0]
        for i, v in enumerate(got):
            c.w(PARAMETERS + 4 * i, v)
        c.w(MESSAGE + 8, PARAMETERS)
        c.call(0xE09BB644, MESSAGE)
        assert len(c.moves) == 1
        return got[0], got[1] & 0xFFFF, got[2], c.moves[0]
    for size, most, width in itertools.product((1, 60, 900), (0x7FFFFFFF, 4660), (1, 3, 10)):
        stock = camera(None, size, most)
        first, later = move(stock, 1, width), move(stock, 0, width)
        assert first == (0, 0x480, 0xE0123457, 0) and later == (width, 0x480, 0xE0123457, size * width), (first, later)
        for front in range(11):
            for extras, far_set in ((0, 0), (1 << 29, 0), (1 << 29, 1), (0, 1)):
                c = camera(build, size, most, front, extras, far_set)
                for stack in range(2):
                    got = move(c, 1, width)
                    if front and not (extras and far_set):
                        assert got == (width, 0x480, 0xE0123457, -min(front * size * width, most)), (size, most, width, front, got)
                    else:
                        assert got == first
                    assert move(c, 0, width) == later and move(c, 0, width) == later, "the steps to the next photos stay Canon's"
                    n += 1
    return f"{n} stacks begin 0 to 10 of the user's steps nearer, no further than the lens may move at once; from A to B, and every later step, as before"


def check_bulb(rom, build):
    """Past 30 s: from the event of a dial through Canon's own code to its Bulb timer, its mode and its text."""
    times = [0, 60, 90, 120, 180, 240, 300, 480, 600, 720, 900]
    OUT, EVENTS = 0x02060000, {0: (0x35, 0xE0605882, 0x1AC), 1: (0x37, 0xE060597C, 0x1BC), 2: (0x36, None, 0x1B4)}
    TV, AV, S30 = 0x0D, 0x0E, -0xF00 & 0xFFFF
    rng, n = random.Random(56), 0

    def camera(build, mode, option, chosen=None, functions=(TV, AV), tv=S30, movie=0):
        c = Camera(rom, build)
        settings_store(c, {(LIVE, 8): mode, (LIVE, 0xD4): 1})
        c.ctx = 0x02040000
        for a in (0x126D4, 0x1266C, 0x126E0, 0x12694, 0x20324, 0x1269C, 0x12690):
            c.w(a, c.ctx)
        c.w(0x12698, c.ctx)  # E06D6B22 and others have it one word later
        c.w(c.ctx + 0x3534, LIVE)
        c.w(c.ctx + 0x34B0, 0x02028000)
        c.w(c.ctx + 0x2C0, movie)
        c.w(LIVE + 0x61E, tv, 2)
        c.w(LIVE + 0x1AC, functions[0])
        c.w(LIVE + 0x1BC, functions[1])
        c.w(0x171DC, 0x02050000)
        c.w(0x93D4 - 0x50 + 0x14, mode if chosen is None else chosen)
        c.log, c.late = [], 0
        c.stub(0xE071B45E, lambda c: 1)
        for a in (0xE07F7178, 0xE07F718A, 0xE06522A4, 0xE0747696, 0xE06554FA):
            c.stub(a, lambda c: 0)
        c.stub(0xE06554FA, lambda c: {0x35: 0, 0x36: 2, 0x37: 1}[c.r[0]])

        def divide(c):
            x, y = signed(c.r[0]), signed(c.r[1])
            q = abs(x) // abs(y) * (1 if x * y >= 0 else -1)
            c.r[1] = x - q * y & M32
            return q
        for a in (0xE0726BC4, 0xE0726BCC):
            c.stub(a, divide)
        c.stub(0xE038AC40, lambda c: 0x1800)
        c.stub(0xE038AC78, lambda c: S30)
        for a in (0xE0651B02, 0xE0651AE0):
            c.stub(a, lambda c: 0)
        c.stub(0xE0287CD0, lambda c: c.log.append(("told", c.r[0], signed(c.r[1]))) or 0)

        def speed(c):
            v = c.rd(c.r[0], 2)
            c.log.append(("speed", v))
            c.w(LIVE + 0x61E, v, 2)
            return 0
        c.stub(0xE06D9BC6, speed)

        def request(c):
            c.log.append(("set", c.r[0], bytes(c.byte(c.r[1] + i) for i in range(c.r[2]))))
            if c.r[0] == 0x80000001 and not c.late:
                arrive(c)
            return 0
        c.stub(0xE07F2098, request)
        c.stub(0xE07C4A38, lambda c: 0)
        c.stub(0xE062C5A0, lambda c: c.log.append(("time", c.r[0], c.r[1])) or 0)
        c.stub(0xE06024A6, lambda c: c.log.append(("redraw", c.r[0])) or 0)
        copy = lambda c: [c.w(c.r[0] + i, c.byte(c.r[1] + i), 1) for i in range(c.r[2])] and c.r[0]
        c.stub(0xE080A048, copy)
        c.stub(0xE080A04C, copy)
        c.stub(0xE0651BC0, lambda c: c.log.append(("aperture", c.r[0])) or 0)
        for a in (0xE0651C98, 0xE0651D70):
            c.stub(a, lambda c, a=a: c.log.append(("canon", hex(a), c.r[0])) or 0)
        if build:
            c.w(c.sym["focus_bracket_state"] + EXTRAS, option << 28)
        return c

    def arrive(c):
        """The camera has the mode the screen asked for; Canon keeps M's own shutter speed. In B its dials have the aperture."""
        mode = c.rd(0x02050000 + 0x1F8)
        c.w(LIVE + 8, mode)
        c.w(0x93D4 - 0x50 + 0x14, mode)

    def turn(c, dial, clicks, function=None, ticks=0):
        """From E0707E0C, which the handlers of all dials call with the event and its function."""
        c.w(c.ctx + 0x10E + dial, clicks & 0xFF, 1)
        c.log.clear()
        event = EVENTS[dial][0]
        c.stub(0xE0651900, lambda c: ...)
        c.call(0xE0707E0C, event, function, stop=(0xE0707F0A, 0xE0707E98))
        return c.log[:]

    def refresh(c, ticks=0):
        at = c.sym["focus_bracket_state"] + TICKS
        c.w(at, c.rd(at) + ticks & M32)
        c.log.clear()
        c.call(c.sym["focus_bulb_refresh"], 0x777)
        return c.log[:]

    def timer(c):
        on, h, m, s = (c.byte(0x02050000 + 0x9D4 + i) for i in range(4))
        return h * 3600 + m * 60 + s if on == 1 else 0

    def set_timer(c, value, on=1):
        for i, v in enumerate((on, value // 3600, value // 60 % 60, value % 60)):
            c.w(0x02050000 + 0x9D4 + i, v, 1)

    def text(c):
        for i in range(0x24):
            c.w(OUT + i, 0xEE, 1)
        end = c.call(0xE062C4C0, OUT, 1, stop=(0xE0B3DD98,))
        return bytes(c.byte(OUT + i) for i in range(0x24)).split(b"\0")[0].decode("latin1") if c.pc == STOP and end == 1 else None
    # Canon's own dials, whatever is chosen: every mode, both functions, both ways, three speeds. Only two cases are the mod's.
    for mode, option, dial, function, clicks, tv, movie in itertools.product((0, 1, 2, 3, 4, 0x37), (0, 1), (0, 1), (TV, AV), (-1, 1), (S30, S30 + 0x100, 0x600), (0, 1)):
        stock, mod = (camera(b, mode, option, tv=tv, movie=movie) for b in (None, build))
        a, b = turn(stock, dial, clicks, function), turn(mod, dial, clicks, function)
        taken = mode == 4 and option and (function == TV or dial == 0)
        assert (b == [("told", 0x35, clicks)] * (dial == 0)) if taken else a == b, (mode, option, dial, function, clicks, tv, a, b)
        counted = signed(mod.rd(mod.sym["focus_bracket_state"] + BULB_CLICKS))
        past = mode == 3 and option and function == TV and clicks < 0 and tv == S30 and not movie
        assert counted == (-clicks if taken else 1 if past else 0), (mode, option, dial, function, clicks, tv, counted)
        set_timer(mod, 300)
        assert text(mod) == ("300\"" if mode == 4 and option else None)
        n += 1
    # The whole way as the user has it: M, slower past 30 s, B with a time, and back. The dial may be the other one.
    for dial, late in itertools.product((0, 1), (0, 1)):
        c = camera(build, 3, 1, tv=0x600)
        c.late, at, here = late, 0, 3
        seen = set()
        for _ in range(400):
            clicks = rng.choice((-6, -3, -2, -1, -1, -1, 1, 1, 1, 2, 5))
            before = signed(c.rd(LIVE + 0x61E, 2) << 16) >> 16
            in_b = c.rd(LIVE + 8) == 4
            assert in_b == (at > 0)
            log = turn(c, dial, clicks, AV if in_b else TV)
            got = refresh(c, 3)
            if not in_b:
                assert ("speed", c.rd(LIVE + 0x61E, 2)) in log
                want = -clicks if before == -0xF00 and clicks < 0 else 0
            else:
                want = at - clicks
            want = max(0, min(10, want))
            mode = 4 if want else 3
            if want == at:
                assert not got, got
            elif mode != (4 if at else 3):
                assert [x[1] for x in got] == [0x8004005B, 0x80000001] and got[1][2] == bytes((mode, 0, 0, 0)), got
                if late:  # Canon needs some time for it: clicks in between are not lost
                    assert refresh(c, 3) == []
                    turn(c, dial, -1, TV if want else AV)
                    assert refresh(c, 3) == []
                    arrive(c)
                    got = refresh(c, 3)
                    if want:
                        want = min(10, want + 1)
                    else:  # M at its own speed again
                        assert got and got[-1][1] == 0x80000001
                        arrive(c)
                        want = 1
            else:
                assert [x[0] for x in got] == ["set", "time", "redraw"] and got[0][1] == 0x8004005B and got[1][1:] == (0x777, 1), got
            at = want
            seen.add(at)
            assert timer(c) == times[at] and c.rd(LIVE + 8) == (4 if at else 3) and text(c) == (f'{times[at]}"' if at else None), (at, timer(c))
            assert not refresh(c, 3)
            if not at and in_b:
                assert c.rd(LIVE + 0x61E, 2) == S30, "back at 30 s"
        assert seen == set(range(11)), seen
    # C1 to C3 with M: no change of the mode; with B, or B on the dial where M is not allowed: no timer instead of M.
    for chosen in (7, 0x10, 0x11):
        c = camera(build, 3, 1, chosen=chosen)
        turn(c, 0, -2, TV)
        assert refresh(c) == [] and refresh(c, 3) == []
        c = camera(build, 4, 1, chosen=chosen)
        set_timer(c, 60)
        turn(c, 0, 1, AV)
        assert [x[0] for x in refresh(c)] == ["set", "time", "redraw"] and timer(c) == 0 and text(c) is None
    for allowed in range(16, 32):  # "Restrict shooting modes": bit 3 is M, bit 4 is B
        for mode, clicks in ((3, -1), (4, 1)):
            c = camera(build, mode, 1)
            c.w(0x3544C + 0x4C, 1)
            c.stub(0xE0728984, lambda c, v=allowed - 16 << 2: v)
            set_timer(c, 60)
            turn(c, 0, clicks, TV if mode == 3 else AV)
            log = refresh(c)
            word_ = allowed - 16 << 2
            may = not word_ or word_ >> (4 if mode == 3 else 3) & 1
            assert (0x80000001 in [x[1] for x in log]) == bool(may), (allowed, mode, log)
            assert may or (log == [] if mode == 3 else timer(c) == 0)
    # From a time chosen in Canon's menu: the next one up or down. From BULB: 60 s; the other way nothing.
    for value, clicks, want in ((45, -1, 60), (100, 1, 90), (100, -1, 120), (7200, 1, 900), (7200, -1, 7200), (0, -1, 60), (0, 1, 0)):
        c = camera(build, 4, 1)
        set_timer(c, value, on=int(value > 0))
        assert text(c) == (f'{value}"' if value else None)
        turn(c, 0, clicks, AV)
        refresh(c)
        assert timer(c) == want and c.rd(LIVE + 8) == 4, (value, clicks, timer(c))
    # Turned where no live view is drawn, and seen much later; another mode in between; a mode that never comes: forgotten.
    c = camera(build, 3, 1)
    turn(c, 0, -1, TV)
    assert refresh(c, 101) == [] and refresh(c) == []
    turn(c, 0, -1, TV)
    c.w(LIVE + 8, 2)
    assert refresh(c) == []
    c.w(LIVE + 8, 3)
    assert refresh(c) == []
    c.late = 1
    turn(c, 0, -1, TV)
    assert len(refresh(c)) == 2 and refresh(c, 49) == []
    turn(c, 0, -1, TV)
    assert refresh(c) == [] and len(refresh(c, 1)) == 2, "asked again after a second"
    return f"{n} dials, functions, modes and speeds: only the shutter speed's dial at 30 s in M and in B; 1600 turns from M through 60 to 900 s in B and back; C1 to C3 and restricted modes stay"


def check_time(rom, build):
    """The time per photo: Canon's own time between two frames (E0C9C2B4), in microseconds."""
    stock, mod = Camera(rom), Camera(rom, build)
    extras = mod.sym["focus_bracket_state"] + EXTRAS
    for cam in (stock, mod):
        cam.stub(0xE0D4CB1C, lambda c: c.r.__setitem__(1, 0) or (c.r[1] << 32 | c.r[0]) // c.r[2])
        cam.w(CTX + 0xF9C, 0x1800, 2)
        cam.w(CTX + 0x14, 0x12)

    def gap(cam, sequence, mode):
        for i, v in enumerate((sequence, 0x1800, mode, 0, 0, 0, 0, 0)):
            cam.w(0x0202B000 + 4 * i, v)
        cam.call(0xE0C9C2B4, 0x0202B000, stop=(0xE0C9C310,))
        return cam.r[5], cam.r[4]
    n = 0
    for sequence, mode in itertools.product((1, 2, 3, 0xD, 0xE, 0x41, 0x47), range(3)):
        if stock.rd(stock.call(0xE0C9C210, sequence, mode, 0) or 0x700000) in (0, M32):
            continue
        base = None
        for i, rate in enumerate(TIMES):
            mod.w(extras, i << 25 | 0x5B)
            got = gap(mod, sequence, mode)
            base = base or got
            seconds = (0, 1, 2, 3, 5, 8, 10, 15)[i]
            assert got[1] == 0 and (abs(got[0] - seconds * 1000000) <= 0.011 * seconds * 1000000 if sequence == 0x41 and i else got == base), (sequence, mode, i, got)
            n += 1
    mod.w(CTX + 0xF9C, -0x2100 & 0xFFFF, 2)  # bulb: as stock
    mod.w(extras, 3 << 25)
    assert mod.call(0xE0C9C210, 0x41, 2, 0) == stock.call(0xE0C9C210, 0x41, 2, 0)
    return f"{n} cases: 1 to 15 s from photo to photo in stacks with every shutter mode, all else as before"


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
    extras = property(lambda s: s.c.rd(s.at - RATE + EXTRAS), lambda s, v: s.c.w(s.at - RATE + EXTRAS, v))
    buttons = property(lambda s: s.c.rd(s.at - RATE + BUTTONS), lambda s, v: s.c.w(s.at - RATE + BUTTONS, v))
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
    # The notes of a test: saved 5 s after the last one, kept over power-off, and nothing else is touched.
    if "focus_far_mark" in k.c.sym:
        at = k.c.sym["focus_bracket_state"] + FAR + 4 * 13
        for i, v in enumerate((3, 0x10000001, 0x57FFFFFF, 0x60000009)):
            k.c.w(at + 4 * i, v)
        assert k.step(249) == [] and k.step(3) == save and k.step(400) == [] and k.rate == 5
        k = on()
        assert k.step(48) == load and k.rate == 5 and [k.c.rd(at + 4 * i) for i in range(5)] == [3, 0x10000001, 0x57FFFFFF, 0x60000009, 0] and k.step(400) == []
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
        for options, zebra, rate in ((1, 0, 5), (0xF, 7, 13), (8, 0, 0), (2, 1, 0), (4, 0, 2), (0x800, 0, 5), (0x1000, 0, 5), (0x80F, 7, 13), (0, 3, 5), (0x0F, 0, 5), (0, 0, 5)):
            k.options, k.zebra, k.rate = options, zebra, rate
            assert k.step(60) == save, options
            k = on()
            assert k.step(48) == load and (k.options, k.zebra, k.rate) == (options, zebra, rate) and k.step(200) == []
        for words, want in ((0x470, 0), (0x780, 0), (0x800, 0x800), (0xC00, 0x800), (0xC25, 0x825), (0x1425, 0x1025), (0x1C25, 0x825), (0x2425, 0), (0xD425, 0), (0xDC25, 0), (0xFC25, 0), (0x10425, 0), (0x80000425, 0), (0x55F, 0x15F), (0x425, 0x25), (0x400, 0), (0x70, 0), (0x380, 0), (0x25, 0x25)):
            k = Card(rom, build, {Card.PATH: struct.pack("<7I", 0x31535046, 5, 5 ^ M32, 2, 2 ^ M32, words, words ^ M32) + bytes(484)})
            assert k.step(48) == load and (k.rate, k.zebra, k.options) == (5, 2, want & ~0x3F0), hex(words)
            assert k.buttons == (want >> 7 & 7) + 4 - 7 * ((want >> 7 & 7) > 2) ^ 4 | (want >> 4 & 7) << 16, hex(words)
        for words in ((5, 5), (0x405, 0x405), (0, 0)):
            k = Card(rom, build, {Card.PATH: struct.pack("<7I", 0x31535046, 5, 5 ^ M32, 2, 2 ^ M32, *words) + bytes(484)})
            assert k.step(48) == load and k.options == 0, words
        # Builds 20 to 22 counted RATE's jobs from "off" (2), now from the shutter mode (4): a chosen job stays the same job, their default becomes the new one.
        for old in range(7):
            k = Card(rom, build, {Card.PATH: struct.pack("<7I", 0x31535046, 5, 5 ^ M32, 2, 2 ^ M32, (w := old << RATE_BUTTON | 0x35), w ^ M32) + bytes(484)})
            job = (old + 2) % 7 if old else 4
            assert k.step(48) == load and k.options == 5 and k.buttons == (job ^ 4 | 3 << 16), old
        k = on()
        k.options = 4  # chosen before the file is read: stays and is stored
        assert k.step(48) == load and k.options == 4 and k.step(150) == save
        k.options = 0
        assert k.step(150) == save
    # 1/16000 and the zone's size: alone and together with the rest; a file from before build 37, a damaged or an impossible value means stock.
    k = on()
    assert k.step(48) == load and k.extras == 0
    for extras, options in ((1, 0), (0x5D, 0x80F), (0x0C, 0x80F), (0x50, 0), (0x3DD, 0x80F), (0x80, 0), (0x400, 0), (0x7DD, 0x80F), (0x1800, 0), (0x1FDD, 0x80F), (60 << 13 | 0x1FDD, 0x80F), (5 << 13, 0), (0x80000, 0), (0x80000 | 60 << 13 | 0x1FDD, 0x80F), (0x100000, 0), (0x180000 | 60 << 13 | 0x1FDD, 0x80F), (1 << 23, 0), (5 << 25, 0), (2 << 23 | 0x180000 | 60 << 13 | 0x1FDD, 0x80F), (0, 0)):
        k.extras, k.options = extras, options
        assert k.step(60) == save, extras
        k = on()
        assert k.step(48) == load and (k.extras, k.options, k.rate) == (extras, options, 5) and k.step(200) == []
    k.extras = 3
    k.step(20)
    k.extras = 0
    assert k.step(300) == []
    for words, want in (((0, 0), 0), ((0x5D, 0x5D), 0), ((0x5D, 0x5D ^ M32), 0x5D), ((0x0E, 0x0E ^ M32), 0), ((0x60, 0x60 ^ M32), 0), ((0x80, 0x80 ^ M32), 0x80), ((0x400, 0x400 ^ M32), 0x400), ((0x1C00, 0x1C00 ^ M32), 0x1C00), ((0x2000, 0x2000 ^ M32), 0x2000), ((60 << 13, 60 << 13 ^ M32), 60 << 13), ((61 << 13, 61 << 13 ^ M32), 0), ((63 << 13, 63 << 13 ^ M32), 0), ((0x80000, 0x80000 ^ M32), 0x80000), ((0x100000, 0x100000 ^ M32), 0x100000), ((0x200000, 0x200000 ^ M32), 0x200000), ((0x300000, 0x300000 ^ M32), 0), ((0x400000, 0x400000 ^ M32), 0x400000), ((0x600000, 0x600000 ^ M32), 0x600000), ((0x700000, 0x700000 ^ M32), 0), ((1 << 23, 1 << 23 ^ M32), 1 << 23), ((2 << 23, 2 << 23 ^ M32), 2 << 23), ((3 << 23, 3 << 23 ^ M32), 0), ((7 << 25, 7 << 25 ^ M32), 7 << 25), ((1 << 28, 1 << 28 ^ M32), 1 << 28), ((1 << 29, 1 << 29 ^ M32), 1 << 29), ((1 << 30, 1 << 30 ^ M32), 0), ((M32, 0), 0)):
        k = Card(rom, build, {Card.PATH: struct.pack("<9I", 0x31535046, 5, 5 ^ M32, 2, 2 ^ M32, 0x425, 0x425 ^ M32, *words) + bytes(476)})
        assert k.step(48) == load and (k.rate, k.zebra, k.options, k.extras) == (5, 2, 5, want), words
    k = on()
    k.extras = 0x13  # chosen before the file is read: stays and is stored
    assert k.step(48) == load and k.extras == 0x13 and k.step(150) == save
    k.extras = 0
    assert k.step(150) == save
    # The steps before the focus: with the rest; a file from before build 57, a damaged or an impossible value means none.
    if "focus_far_width" in k.c.sym:
        at = k.c.sym["focus_bracket_state"] + FRONT
        for front, rate, zebra in ((10, 13, 7), (1, 5, 0), (7, 5, 7), (0, 5, 0)):
            k = on()
            assert k.step(48) == load
            k.c.w(at, front)
            k.rate, k.zebra = rate, zebra
            assert k.step(60) == save, front
            k = on()
            assert k.step(48) == load and (k.c.rd(at), k.rate, k.zebra, k.options, k.extras, k.buttons) == (front, rate, zebra, 0, 0, 0) and k.step(200) == []
        for words, want in (((0, 0), 0), ((3, 3), 0), ((3, 3 ^ M32), 3), ((10, 10 ^ M32), 10), ((11, 11 ^ M32), 0), ((16, 16 ^ M32), 0), ((M32, 0), 0)):
            k = Card(rom, build, {Card.PATH: struct.pack("<13I", 0x31535046, 5, 5 ^ M32, 2, 2 ^ M32, 0x425, 0x425 ^ M32, 1, 1 ^ M32, 0, M32, *words) + bytes(460)})
            assert k.step(48) == load and (k.c.rd(at), k.rate, k.zebra, k.options, k.extras, k.buttons) == (want, 5, 2, 5, 1, 0), words
        k = on()
        k.c.w(at, 4)  # chosen before the file is read: stays and is stored
        assert k.step(48) == load and k.c.rd(at) == 4 and k.step(150) == save
        k.c.w(at, 0)
        assert k.step(150) == save
    # The four presses' jobs: every job for each, together with the rest; a damaged or impossible word leaves the older file's jobs (options 0x4B5: trash 3, RATE 5).
    k = on()
    assert k.step(48) == load and k.buttons == 0
    for n in (*range(JOBS), 4):
        k.buttons = word((n, (n + 9) % JOBS, (n + 18) % JOBS, (n + 27) % JOBS) if n != 4 else DEFAULTS)
        if k.buttons:
            chosen = k.buttons
            assert k.step(60) == save, n
            k = on()
            assert k.step(48) == load and (k.buttons, k.options, k.extras, k.rate) == (chosen, 0, 0, 5) and k.step(200) == [], n
    assert k.step(60) == save
    for words, want in (((0, M32), 0), *(((word((n,) * 4), word((n,) * 4) ^ M32), word((n,) * 4)) for n in (2, 33, 34)), ((0, 0), None), ((1, 1), None), ((M32, 0), None),
                        *(((v := word([JOBS if i == j else 2 for j in range(4)]), v ^ M32), None) for i in range(4))):
        k = Card(rom, build, {Card.PATH: struct.pack("<11I", 0x31535046, 5, 5 ^ M32, 2, 2 ^ M32, 0x4B5, 0x4B5 ^ M32, 1, 1 ^ M32, *words) + bytes(468)})
        assert k.step(48) == load and (k.rate, k.zebra, k.options, k.extras) == (5, 2, 5, 1)
        assert k.buttons == (word((5, 2, 3, 34)) if want is None else want), words
    for job in range(34):  # a file of build 44: every job of a long press of trash stays, only "off" becomes the mod's page
        old = (job ^ 2) << 24
        k = Card(rom, build, {Card.PATH: struct.pack("<11I", 0x31535046, 5, 5 ^ M32, 2, 2 ^ M32, 0x400, 0x400 ^ M32, 1, 1 ^ M32, old, old ^ M32) + bytes(468)})
        assert k.step(48) == load and k.buttons == old == (word((4, 2, 0, job)) if job != 2 else 0) and word(DEFAULTS) == 0, job
    k = on()
    k.buttons = 7  # chosen before the file is read: stays and is stored
    assert k.step(48) == load and k.buttons == 7 and k.step(150) == save
    k.buttons = 0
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
    mod.w(mod.sym["focus_bracket_state"] + BUTTONS, word((4, 2, 0, 2)))  # no long presses here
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
        for button, press in ((ERASE, 2), (0x10000032, 0)):
            for job in range(7):
                mod.w(mod.sym["focus_bracket_state"] + BUTTONS, word((job, 2, 5, 2) if press == 0 else (5, 2, job, 2)))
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
        mod.w(mod.sym["focus_bracket_state"] + BUTTONS, word((2, 2, 0, 2)))
        a, b = (run(c, screen, 0x10000032, whole=True) for c in (stock, mod))
        assert a == b and not b[1], "RATE is stock when switched off"
        mod.w(mod.sym["focus_bracket_state"] + BUTTONS, word((4, 2, 0, 2)))
    return "7 jobs on two buttons, not where Canon's menu refuses; people > animals > vehicles > none, from the real start of both screens' handlers; other buttons and movie recording as stock"


# Canon's button functions on our list, in its order, and what each must end in when nothing stands in its way: the screen it asks for, or the function it calls.
CANON_JOBS = ((0x51, 0xE07D855C), (0x07, 0xE0B39F3E), (0x5A, "f094"), (0x45, 0xE07D72F6), (0x52, 0xE07D74F0), (0x3E, 0xE07D896E), (0x44, 0xE07D8E94), (0x23, 0xE05F32AA),
              (0x0A, "9083"), (0x40, "907e"), (0x42, "9086"), (0x1A, "9070"), (0x3F, "9084"), (0x10, "9072"), (0x43, "9087"), (0x2F, "200f"), (0x24, "2009"), (0x60, "202d"),
              (0x36, "100ad"), (0x35, "9089"), (0x46, 0xE0A926A2), (0x33, 0xE07D46A0), (0x28, 0xE0AB659A), (0x53, "2024"), (0x25, "c049"), (0x22, "2002"), (0x1E, "2003"))


def check_mark(rom, build):
    """RATE marks point A while the A to B mode and focus bracketing are on, in both screens; the icon; else the button keeps its job."""
    RATE_KEY, PICTURE, SHOW, store = 0x10000032, 0x80C0E00, 1, 0x700000
    STACK_ICON, PERSON = 0x400004FF, 0x4000087D
    screens = {"live": (0xE0600728, 0xE0600874), "info": (0xE0AAB13A, 0xE0AAB15C)}
    n = 0
    for screen, chosen, bracket, movie, recording, jobs, screen_ in itertools.product(screens, (0, 1), (0, 1), (0, 1), (0, 1), ((8, 9), (8, 2), (2, 2)), (0, 1)):
        c, started = Camera(rom, build), []
        state = c.sym["focus_bracket_state"]
        items, lens = Items(c, screen=screen_), Lens(c, 321)
        c.w(0x171DC, store)
        c.w(store + 0x1A4, 1)
        c.w(store + 0x20C4, bracket)
        c.stub(0xE07545F4, lambda c: 2 if movie else 0)
        c.stub(0xE07C6FB8, lambda c: recording)
        c.stub(0xE0B15E02, lambda c: 0)
        c.stub(0xE0B16410, lambda c: started.append(c.r[0]) or 0)
        c.w(state + BUTTONS, word((*jobs, 2, 2)))
        c.w(state + EXTRAS, chosen << 29)

        def key(event, at):
            started.clear()
            items.seen.clear()
            c.w(state + TICKS, at)
            start, resume = screens[screen]
            c.call(start, items.WINDOW, 0x222, event, 0x333, stop=(resume,))
            return list(started)

        def draw(at, **more):
            items.seen.clear()
            c.w(state + TICKS, at)
            c.call(0xE0628472, items.WINDOW, 0)
            return dict(items.seen)
        assert draw(90)[PICTURE] == PERSON
        marks = chosen and bracket and not movie and not recording
        far = lambda: (c.rd(state + FAR + 12), c.rd(state + FAR + 16))
        ends = key(RATE_KEY, 100), far(), key(RATE_KEY + 1, 180), far()
        if marks:
            assert ends == ([], (1, 3210), [], (1, 3210)), ends  # once, when it is pressed; the button's own jobs do not come
            assert lens.asked == 2, "twice for a mark: the second answer counts"
            assert draw(101).get(SHOW, 0) == 0 and draw(114) == {}, "goes away for 0.3 s"
            seen = draw(115)
            assert seen[PICTURE] == STACK_ICON and seen[SHOW] == 1 and draw(130) == {}, seen
            c.w(state + OPTIONS, NO_ICON)  # without the subject's icon as well
            assert draw(140) == {}
            c.w(state + OPTIONS, 0)
            lens.at = -5
            key(RATE_KEY, 200)
            assert far() == (1, -50 & M32) and draw(201).get(SHOW, 0) == 0 and draw(216)[PICTURE] == STACK_ICON, "a new mark"
            c.w(store + 0x20C4, 0)  # bracketing off: the subject again
            assert draw(220)[PICTURE] == PERSON and key(RATE_KEY, 230) + key(RATE_KEY + 1, 231) == [c_ for c_ in codes_of(jobs)[:1] if c_] and lens.asked == 4
            c.w(store + 0x20C4, 1)
            assert draw(240)[PICTURE] == STACK_ICON
            lens.answers = 0  # a silent lens: nothing is marked, and the icon says so
            key(RATE_KEY, 300)
            assert far()[0] == 0 and {**items.seen, **draw(320)}[PICTURE] == PERSON
        else:
            assert lens.asked == 0 and far() == (0, 0)
            short, long_ = codes_of(jobs)
            assert ends[0] + ends[2] == ([] if recording else [x for x in [long_ or short] if x]), (jobs, ends)
            assert draw(400) == {}
        n += 1
    return f"{n} cases: A is marked only with the mode and focus bracketing on, not in movies; then the button does nothing else"


def codes_of(jobs):
    """Canon's functions behind these jobs; 0: none."""
    return [CANON_JOBS[j - 8][0] if j >= 8 else 0 for j in jobs]


def check_presses(rom, build):
    """Short and long presses in both shooting screens, Canon's own functions behind them, and the next AF method."""
    RATE_KEY, ERASE, STARTER, screens = 0x10000032, 0x10000014, 0xE0B16410, {"live": (0xE0600728, 0xE0600874), "info": (0xE0AAB13A, 0xE0AAB15C)}
    mod, started, recording = Camera(rom, build), [], [0]
    state = mod.sym["focus_bracket_state"]
    mod.w(0x171DC, 0x700000)
    items = Items(mod)
    mod.stub(0xE07C6FB8, lambda c: recording[0])
    mod.stub(0xE0B15E02, lambda c: 0)
    mod.stub(STARTER, lambda c: started.append(tuple(c.r[:3])) or 0)

    def key(screen, event, at):
        started.clear()
        start, resume = screens[screen]
        mod.w(state + TICKS, at & M32)
        mod.call(start, 0x111, 0x222, event, 0x333, stop=(resume,))  # from the handler's real entry: its own tests let press and release through
        return list(started)
    codes, n = [f for f, _ in CANON_JOBS], 0
    assert len(codes) + 8 == JOBS
    # Every one of Canon's jobs on each of the four presses, with other jobs on the other three.
    for screen in screens:
        for button, slot in ((RATE_KEY, 0), (ERASE, 2)):
            for i, code in enumerate(codes):
                other = codes[(i + 5) % len(codes)]
                jobs = [8 + (i + 11) % len(codes)] * 4
                jobs[slot], jobs[slot + 1] = 8 + i, 8 + (i + 5) % len(codes)
                mod.w(state + BUTTONS, word(jobs))
                for at in (0, 1000, M32 - 10):  # the counter may go round
                    for held, want in ((0, code), (24, code), (25, other), (500, other)):
                        assert key(screen, button, at) == [] and key(screen, button + 1, at + held) == [(want, button, 0)], (screen, hex(button), i, held)
                        assert key(screen, button + 1, at + held + 1) == [], "acts once"
                        n += 1
                # Without a job for the long press: at once, and the release does nothing.
                jobs[slot + 1] = 2
                mod.w(state + BUTTONS, word(jobs))
                assert key(screen, button, 50) == [(code, button, 0)] and key(screen, button + 1, 51) == key(screen, button + 1, 500) == []
                # Only a long press.
                jobs[slot:slot + 2] = 2, 8 + i
                mod.w(state + BUTTONS, word(jobs))
                assert key(screen, button, 50) == key(screen, button + 1, 60) == [] and key(screen, button, 70) == [] and key(screen, button + 1, 100) == [(code, button, 0)]
            # A release of a button pressed on another screen, of the other button, or during a recording.
            other = RATE_KEY + ERASE - button
            mod.w(state + BUTTONS, word((8, 9, 10, 11)))
            assert key(screen, button + 1, 10) == [] and key(screen, button, 20) == [] and key(screen, other + 1, 90) == []
            assert len(key(screen, button + 1, 90)) == 1
            for recording[0] in (1, 2):
                assert key(screen, button, 100) == key(screen, button + 1, 200) == []
            recording[0] = 0
            assert key(screen, button + 1, 300) == []
    # Nobody has chosen anything: a long press of trash opens the menu for the mod's page, a short one takes the next subject (check_open).
    mod.w(state + BUTTONS, 0)
    for screen in screens:
        assert key(screen, ERASE, 100) == [] and key(screen, ERASE + 1, 125) == [(0x1E, ERASE, 0)]
    # Held on: the worker sends one "let go" after half a second, and the long job starts then; the real one does nothing any more.
    HANDLER, DEPTH, DIRECT, sent = 0x92D4, 0x5478, 0xE08ABFF5, []
    mod.stub(0xE04A787A, lambda c: sent.append(tuple(c.r[:4])) or 0)

    def worker(at):
        sent.clear()
        mod.w(state + TICKS, at & M32)
        mod.call(mod.sym["focus_key_step"])
        return list(sent)
    mod.w(HANDLER, DIRECT)
    mod.w(DEPTH, 0)
    held = 0
    for screen in screens:
        for button, slot in ((RATE_KEY, 0), (ERASE, 2)):
            jobs = [8, 9, 10, 11]
            short, long, let_go = codes[slot], codes[slot + 1], (0, (button & 0xFF) + 1, 0, 1)
            mod.w(state + BUTTONS, word(jobs))
            for at in (0, 1000, M32 - 10):
                assert key(screen, button, at) == [] and [n for n in range(60) if worker(at + n)] == [25], (screen, hex(button), at)
                assert key(screen, button, at) == [] and all(worker(at + n) == [] for n in range(25)) and worker(at + 25) == [let_go]
                assert key(screen, 0x10000000 + let_go[1], at + 25) == [(long, button, 0)] and worker(at + 26) == key(screen, button + 1, at + 90) == []
                # Let go before that, or right between the worker's look and the message.
                assert key(screen, button, at) == [] and key(screen, button + 1, at + 24) == [(short, button, 0)] and worker(at + 25) == worker(at + 500) == []
                assert key(screen, button, at) == [] and worker(at + 25) == [let_go] and key(screen, button + 1, at + 25) == [(long, button, 0)] and key(screen, button + 1, at + 25) == []
                # Canon keeps keys back, or its queue is busy: wait, and send it afterwards; or the real "let go" does the long job.
                for word_at, bad, good in ((HANDLER, 0xE08ABFA7, DIRECT), (DEPTH, 5, 4), (DEPTH, M32, 0)):
                    mod.w(word_at, bad)
                    assert key(screen, button, at) == [] and worker(at + 25) == worker(at + 40) == []
                    mod.w(word_at, good)
                    assert worker(at + 41) == [let_go] and key(screen, button + 1, at + 41) == [(long, button, 0)]
                    mod.w(word_at, bad)
                    assert key(screen, button, at) == [] and worker(at + 25) == [] and key(screen, button + 1, at + 60) == [(long, button, 0)]
                    mod.w(word_at, good)
                    assert worker(at + 61) == []
                # The other button takes over.
                other = RATE_KEY + ERASE - button
                assert key(screen, button, at) == key(screen, other, at + 10) == [] and worker(at + 25) == [] and worker(at + 35) == [(0, (other & 0xFF) + 1, 0, 1)]
                assert key(screen, button + 1, at + 35) == [] and key(screen, other + 1, at + 35) == [(codes[3 - slot], other, 0)]
                held += 1
            # A movie begins while the button is held.
            assert key(screen, button, 0) == []
            recording[0] = 1
            assert worker(25) == [let_go] and key(screen, button + 1, 25) == []
            recording[0] = 0
            # Without a long job nothing is sent.
            jobs[slot + 1] = 2
            mod.w(state + BUTTONS, word(jobs))
            assert key(screen, button, 50) == [(short, button, 0)] and worker(75) == worker(500) == [] and key(screen, button + 1, 501) == []
    assert held == 12
    # Damaged jobs in memory: nothing.
    for job in (JOBS, 100, 255):
        mod.w(state + BUTTONS, word((job, 2, job, 2)))
        assert key("live", RATE_KEY, 1) == key("live", ERASE, 1) == []

    # Canon's starter itself: with nothing in the way it asks for the screen or calls the function above; with a reason against it only the hint for that reason.
    def start(code, reason=0xFFFF, movie=0):
        c, seen = Camera(rom), []
        answers = {0xE07C6FB8: movie, 0xE07C6902: 1, 0xE07C6324: 1, 0xE07C50FC: 1, 0xE07D8586: 3, 0xE07D84B2: 1, 0xE076FA8E: 1, 0xE0AE05D4: reason}
        ours, step = lambda a: 0xE0B15C00 <= a < 0xE0B16D80, c.step

        def one(pc):
            to = step(pc)
            if not ours(pc) or ours(to) or to == STOP & ~1:
                return to
            seen.append((to, c.r[0]))  # leaves Canon's file: answered, not run
            c.r[0] = answers.get(to, 0)
            return c.r[14] & ~1
        c.step = one
        c.call(STARTER, code, RATE_KEY, 0)
        return seen
    ends = [(0xE07C65CC, int(e, 16)) if isinstance(e, str) else e for _, e in CANON_JOBS]
    hits = lambda seen: [i for i, e in enumerate(ends) if (e in seen if isinstance(e, tuple) else e in [at for at, _ in seen])]
    for i, (code, _) in enumerate(CANON_JOBS):
        assert hits(start(code)) == [i], hex(code)
        assert hits(start(code, reason=0x1036)) in ([], [i] if code == 0x0A else []) and hits(start(code, movie=1)) == hits(start(code, movie=2)) == [], hex(code)

    # The next AF method with Canon's own rules: only methods that "Limit AF methods" leaves, in Canon's order, and none where Canon's screen would refuse.
    METHODS, bit = (1, 2, 4, 5, 6, 7, 8, 10), {}
    rules = Camera(rom)
    rules.w(0x171DC, 0x700000)
    masks = lambda c, m: [c.w(0x701000 + a, m, 2) for a in (0xC28, 0xC2A)]
    for b in range(16):
        masks(rules, 1 << b)
        for m in range(11):
            if rules.call(0xE07A3098, 10, m) == 1:
                assert m not in bit
                bit[m] = 1 << b
    assert tuple(sorted(bit)) == METHODS
    moved, sets = 0, []
    mod.stub(0xE07F2098, lambda c: sets.append((c.r[0], c.r[1], c.r[2])) or 0)
    mod.w(state + BUTTONS, word((7, 2, 7, 2)))
    for limit in range(1, 256):
        allowed = [m for i, m in enumerate(METHODS) if limit >> i & 1]
        masks(mod, sum(bit[m] for m in allowed))
        for method in (*METHODS, 0, 3, 9, 11, M32) if limit in (1, 7, 0x81, 255) else (METHODS[limit % 8],):
            mod.w(0x700EB4, method)
            sets.clear()
            key(("live", "info")[limit & 1], (RATE_KEY, ERASE)[limit >> 1 & 1], 5)
            later = [m for m in allowed if m > method] + [m for m in allowed if m < method]
            want = later[0] if later and method < 11 else method
            assert mod.rd(0x700EB4) == want and sets == ([(0x8004001D, 0x700EB4, 12)] if want != method else []), (limit, method)
            moved += want != method
    masks(mod, 0xFFFF)
    mod.w(0x700EB4, 1)
    mod.stub(0xE07A2B1C, lambda c: 0x1035)
    sets.clear()
    assert key("live", RATE_KEY, 5) == [] and mod.rd(0x700EB4) == 1 and not sets
    return f"{n} short and long presses, both buttons and screens; a long one acts after half a second, still held; {len(codes)} of Canon's functions end where they should and are refused where Canon refuses; {moved} steps to the next allowed AF method"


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
    c.pictures, c.sizes = {}, {}
    c.stub(0xE0236676, lambda c: c.pictures.__setitem__(item[0], c.r[0]) or 0x740000)
    c.stub(0xE07B18DA, lambda c: c.r[1])
    size_at = lambda c: c.rd(c.r[13] + 0x1C)  # how large: a way, width, height
    c.stub(0xE07B16E4, lambda c: c.sizes.__setitem__(item[0], (c.byte(size_at(c)), c.rd(size_at(c) + 2, 2), c.rd(size_at(c) + 4, 2))) or drawn.append((item[0], PICTURE, signed(c.r[2]), signed(c.r[3]), *(c.rd(c.r[13] + 4 * i) for i in (0, 1)), (c.rd(c.r[13] + 8),), None)) or 0)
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
    UP, DOWN = (0x80E, 0x815, 0x81D, 0x81F, 0x826), (0x810, 0x817, 0x81C, 0x81E, 0x82A)
    BEFORE, NEXT = (0x821,), (0x820, 0x1000002B)  # the tabs, as Canon's menu has it (E1726D34)
    LEFT, RIGHT, SET, LEAVE = (0x80C, 0x813, 0x824, 0x82C), (0x80A, 0x819, 0x825, 0x828), (0x816, 0x83C), (0x83E, 0x1000000E)
    ROWS, BUTTON = (0xA, 0xB, 0xC, 0xD, 0xE, 0xF, 4), 0x10
    TABS, AREAS = (5, 6, 7, 8, 9), range(0x300, 0x305)
    BOXES = range(0x200, 0x200 + 2 * JOBS, 2)  # the pictures of the jobs; the area that is touched has the next number

    def __init__(self, rom, build, function=0x7D, refuse=None, touch=1, layout=LAYOUT):
        self.c = c = Camera(rom, build)
        window_system(c)
        self.rom, self.log, self.alive, self.callback, self.window, self.shown, self.palettes = rom, [], 0, 0, 0, [], 0
        c.lowest = 0x1000
        if "focus_far_choose" in c.sym:
            Lens(c, 1234)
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

    seen = property(lambda s: [i for i in s.ROWS if s.c.rd(s.object(i) + 0x24)])  # the rows that are not hidden
    names = property(lambda s: [s.string(i, 0x50) for i in s.seen])
    value = property(lambda s: [s.string(i, 0x1A0) for i in s.seen])

    @property
    def tab(self):
        """The tab that is painted in the colour of the menu, the only one."""
        grounds = [next(d[6] for d in self.look() if d[0] == i and d[1] == FILL) for i in self.TABS]
        one = [i for i, g in enumerate(grounds) if grounds.count(g) == 1]
        assert len(one) == 1
        return one[0]

    @property
    def marked(self):
        """The selected row: Canon's focus of the window and the only row that has it."""
        self.c.call(0xE07CA8B6, self.window, 0x721000)
        item = self.c.rd(0x721000, 2)
        assert [i for i in self.ROWS if self.c.rd(self.object(i) + 0x40)] == [item]
        return self.ROWS.index(item)

    title = property(lambda s: s.string(3, 0x48))

    @property
    def box(self):
        """The selected picture."""
        self.c.call(0xE07CA8B6, self.window, 0x721000)
        item = self.c.rd(0x721000, 2)
        assert [i for i in self.BOXES if self.c.rd(self.object(i) + 0x40)] == [item]
        return self.BOXES.index(item)

    def tap(self, item):
        self.touch(0x841, *self.centre(item))
        self.touch(0x842, *self.centre(item))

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

    values = property(lambda s: tuple(s.c.rd(s.state + a) for a in (OPTIONS, RATE, ZEBRA, EXTRAS, BUTTONS)))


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
    owned = [(c.sym["private_root"], 16384), (c.sym["children"], 1024 * 15), *((pa, 4096) for pa in table.values())]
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
    assert layout(len(pages)) == 1 and layout(97) == 0
    more(parents, children, shape)
    assert c.call(c.sym["multi_plan_build"], original, c.sym["feature_targets"], len(pages), children, limit=10 ** 7) == 0
    for section in range(16):  # as the processor walks it: 1 MB sections, or 4 KB pages through a second table
        top = c.rd(parents + 4 * section)
        if top & 3 == 2:
            assert top == BASE + (section << 20) | 0x1D406 and not any(p >> 20 == BASE + (section << 20) >> 20 for p in pages)
            continue
        assert top & 3 == 1 and children <= top & ~1023 < children + 1024 * 15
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
    freed = nine = 0
    for field in (0, 1):
        for mode in (0, 1, 2, 3, 4, 5, 0x16, 0x32, 0x37):
            for shutter in range(4):
                for bracketing in (0, 1):
                    for before in (0, 1, 2):
                        for multi, hdr, high_res in ((0, 0, 0), (1, 0, 0), (0, 4, 0), (0, 0, 1)):
                            setting = {(LIVE, 8): mode, (LIVE, 0xB98): shutter, (LIVE, 0x918): bracketing, (LIVE, 0x670): before, (USER, 0x670): before,
                                       (LIVE, 0x4EC): multi, (LIVE, 0x4F4): hdr, (0x02029000, 0): high_res, (STORE, 0x9EC): 3}
                            got = []
                            use = (shutter == 3 or high_res) and allowed(field, mode)
                            for cam, more in ((mod, {}), (stock, {(LIVE, 0xB98): 0, (0x02029000, 0): 0} if use else {})):
                                settings_store(cam, setting | more | ({(LIVE, 0x918): 0} if cam is stock and mode != 4 else {}))
                                mod.w(options, field << FLASH)
                                cam.call(0xE03E4F6C, STORE, LIVE + 0x670, 0, 1)
                                cam.w(LIVE + 0xB98, 0)
                                cam.w(LIVE + 0x918, 0)
                                cam.w(0x02029000, 0)
                                got.append((ram(cam), cam.told))
                            assert got[0] == got[1], (field, mode, shutter, bracketing, before, multi, hdr, high_res)
                            freed += use
                            nine += bool(use and high_res and mod.rd(LIVE + 0x670) == before == 0)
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
    # When the first line opens: Canon tells the sensor, which needs 2 ms (measured with one photo, where Canon tells it 2 ms before the plan).
    opens, told = {}, []
    stock.stub(0xE06F070A, lambda c: shot)
    stock.stub(0xE07E8100, lambda c: told.append((c.r[0], c.rd(c.r[1]) | c.rd(c.r[1] + 4) << 32)) or 0)
    for sequence in (0xD, 0x41, 0xE, 0x1F, 0x42, 0x47):
        for at, v in {8: 0, 0x7C: sequence, 0xA8: start & M32, 0xAC: start >> 32}.items():
            stock.w(shot + at, v)
        stock.call(0xE0CA88AC, job)
        assert told[-1][0] == 0x20002
        opens[sequence] = told[-1][1] + 2000 - start
    assert opens == {0xD: 0, 0xE: 0, 0x41: 2000, 0x1F: 2000, 0x42: 2000, 0x47: 2000}
    turn = itertools.cycle(opens)  # the odd number of delays below makes every speed meet every sequence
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
    kept, tenths = set(), (*range(2, 51), *range(51, 61))  # as the setting is stored; here as a negative field
    for field, mode in ((f, m) for f in (0, 1, *(-t for t in tenths)) for m in ((0, 1, 2) if f in (0, 1) else (0, 2))):
            for sync in (0, 1, 2):
                for curtains in (0, 3300):
                    for tv, micros in speeds.items():
                        sent.clear()
                        ends = []
                        exposure[0] = micros
                        sequence = next(turn)
                        lag = opens[sequence]
                        for cam in (stock, mod):
                            cam.w(ctx + 0x5C4, mode)
                            cam.w(ctx + 0xF9C, tv, 2)
                            cam.w(0x518C, (1, 0, 3)[mode] if mode else 2)
                            for at, v in times.items():
                                cam.w(shot + at, v & M32)
                                cam.w(shot + at + 4, v >> 32)
                            for at, v in {0x18: 0, 0x104: mode, 0x31C: 5000, 0xB8: 5000, 0xF8: 2, 0xFC: sync, 0x100: 1, 0x228: curtains, 0x320: 0, 0x7C: sequence}.items():
                                cam.w(shot + at, v)
                            mod.w(options, bool(field) << FLASH)
                            mod.w(options - OPTIONS + EXTRAS, max(0, -field) << 13)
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
                        # The chosen delay, or as much of it as the exposure allows: the signal 0.3 ms before the first line closes, in high-speed sync 1.6 ms of light more.
                        chosen = -field if field < 0 else 0
                        chosen = 100 * (chosen if chosen <= 50 else chosen - 61)
                        late = min(chosen, max(0, micros - 17500 - 1600 * (sync == 2)))
                        kept.add((field, tv, late)) if sync != 2 and tv in (0x1100, 0x1000) else None
                        if sync != 2:  # the pulse is the last 8 us
                            assert a == b and last - 8 == start + lag + 17200 + late and ends[1][4] == start + lag + 17200 + 1600 + late, (sync, b, last - start)
                            continue
                        assert b[4] == 2 and a[:4] == b[:4] and a[5:9] == b[5:9] and a[10:] == b[10:], (a, b)
                        # Canon's own code: one byte, in 0.1 ms (E0BAB7C4), and the signal 0.5 ms before its start (E0BABB2C).
                        told, on = ((b[9] + 100) // 100 + 15) * 100, first - 500 - start - lag
                        assert 1600 <= told <= 8000 and on == 17200 + late and b[9] < 1 << 31 and 0 <= ends[1][4] - start - lag - on - told < 100, (tv, told)
                        light = [min(on + told, y * 16900 / 50 + micros) - max(on, y * 16900 / 50) for y in range(51)]
                        if field == 1:
                            spread[tv] = min(light) / max(light), told, on
                        assert min(light) == max(light) or tv > 0x1100 or late < -300, (tv, told, on, light[::10])
    mod.w(options - OPTIONS + EXTRAS, 0)
    assert {late for field, tv, late in kept if tv == 0x1000} == {0, *(100 * t for t in (*range(2, 51), *range(-10, 0)))} and max(late for field, tv, late in kept if tv == 0x1100) == 19686 - 17500
    fields = ", ".join(f"1/{1e6 / speeds[tv]:.0f}: {on / 1000:+.1f} ms for {told / 1000:.1f} ms, edges {low:.0%}" for tv, (low, told, on) in spread.items() if 0 < tv <= 0x1100)
    # Canon's own steps in normal sync, from its look at the contact (E0BAB794) to what the flash is told (D9003814), and on to the timer (E0BABB0E).
    flash, message, seen = 0x06000000, 0x06001000, []
    for cam in (stock, mod):
        cam.stub(0xE0BF4750, lambda c: 0x07000000)
        for name in (0xE07CE9F8, 0xE07CEA60, 0xE07CE532, 0xE07CECBC, 0xE07CEBC4, 0xE07CEB2C, 0xE07CEB78, 0xE07CE6C2, 0xE07CE70E, 0xE07CE75A):
            cam.stub(name, lambda c, name=name: seen.append((name, c.r[0], c.r[1] if name != 0xE07CE75A else 0)) or 0)
    for field in (0, 1, 2):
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
                signal = field and mode == 2 or failed
                assert got[0] == ((3, 710992, 711000) if failed else (0, 710000, 711000)), got
                assert got[1] == ((3, 710992, 711000) if signal else got[0]), (field, mode, failed, got)
    # The orders a flash is told with (D900381C, 2: the newer ones, which cannot say "on the signal"). With "Enable for X2T" and way 3: all that Canon does for
    # a flash that has only the older ones. Anything else as stock.
    older = 0
    for cam in (stock, mod):
        cam.w(0x06002000 + 0xC, 0x1234)
        cam.stub(0xE0A2BD62, lambda c: seen.append(tuple(c.r[:4])) or 0)
    for field, mode, way, newer, kind, there in itertools.product((0, 1, 2), (0, 1, 2), range(5), (0, 2), (0, 1), (0x06002000, 0)):
        got, use = [], field == 2 and mode == 2 and way == 3
        for cam in (stock, mod):
            mod.w(options, field << FLASH)
            for at, v, *size in ((ctx + 0x5C4, mode), (0xFFA0 + 0x2C, there), (0xFFA0 + 8, 0), (0xD9003911, 0 if cam is stock and use else newer, 1), (0xD9003901, kind, 1), (0xD900381C, 9),
                                 (0xD900384B, 0x11, 1), (0xD900385F, 0x31, 1), (0xD9003814, way), (0xD900394C, 0), (0xD9003950, 0), (message + 0x44, 1), (STACK, way)):
                cam.w(at, v, *size)
            seen.clear()
            cam.call(0xE0BAB740, 0x55, stop=(0xE0BAB74A,), r2=0x66, r3=0x77, r4=message, r5=way, r6=flash, r7=0, r8=0x40000100)
            got.append(([cam.rd(at, *size) for at, *size in ((0xD900381C,), (0xD900384B, 1), (0xD900385F, 1), (0xD9003814,), (0xD900394C,), (0xD9003950,), (0xFFA0 + 8,))], list(seen), cam.r[4:12], cam.r[13]))
        assert got[0] == got[1] and got[0][3] == STACK, (field, mode, way, newer, kind, there, got)
        older += bool(use and newer and there and got[1][0][0] == kind)
    assert older == 2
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
            for sequence in (0xD, 0xE, 0x41, 0x42, 0x47, 0):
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
    # A silent stack and a high-resolution shot wait for the flash with Canon's own steps, and only with the switch on.
    for sequence, (field, mode, want) in itertools.product((0x41, 0x47), ((1, 3, 1), (1, 1, 1), (1, 0, 1), (1, 2, 1), (1, 0x37, 1), (0, 3, 0), (0, 0x37, 0), (1, 0x16, 0))):
        b = Burst(rom, build, mode=2)
        b.c.w(ctx + 4, mode)
        b.c.w(options, field << FLASH)
        plain = Burst(rom, None, mode=2)
        for phase in range(1, 6):
            assert b.c.call(0xE0C9CEB6, sequence, phase) == plain.c.call(0xE0C9CEB6, sequence, phase), phase
        assert b.c.call(0xE0C9CEB6, sequence, 0) == plain.c.call(0xE0C9CEB6, sequence, 0)
        for _ in range(20):
            b.flash(1, 0)
            assert b.ask_next() != want, (field, mode)
            b.ticks(3)
            b.flash(1, 1)
            assert b.released
        b.c.call(0xE0C9CEB6, sequence, 4)
        b.ticks(5)
        assert (b.bits & 0x40 * want, b.ignored) == (0, 0)
        b.flash(1, 0)  # nothing is left over for the next photo
        assert b.c.call(0xE0CA20C0, 0x30) == 1
    assert nine and freed and len(spread) == len(speeds) and slowed
    print("  light:", fields)
    return f"high-speed sync light at {len(spread)} speeds, {freed} settings freed, 1/50 at most in P, Tv, Av, M and Fv ({held} cases where Canon's own limits lie above that), Flash firing open in the menu ({rows} cases), {slowed} rates kept at 8 fps, stacks and high-resolution shots wait for the flash; the rest as stock"


def divisions(c):
    """Canon's ARM code for a division, signed and unsigned, with the remainder in r1."""
    def divide(c):
        a, b = signed(c.r[0]), signed(c.r[1])
        q = abs(a) // abs(b) * (1 if (a < 0) == (b < 0) else -1)
        c.r[1] = (a - q * b) & M32
        return q & M32

    def unsigned(c):
        q, c.r[1] = divmod(c.r[0], c.r[1])
        return q
    c.stub(0xE0726BC4, divide)
    c.stub(0xE0726BCC, unsigned)


def check_fast(rom, build):
    """1/16000: where it is offered, that every other shutter falls back, and Canon's timing, dark current and screen text for it."""
    stock, mod = Camera(rom), Camera(rom, build)
    extras, short = mod.sym["focus_bracket_state"] + EXTRAS, lambda v: (v & 0xFFFF ^ 0x8000) - 0x8000
    base, table, groups = 0x04000000, 0x04010000, 0x126E08
    state = {"movie": 0, "flash": 0, "limit": 0x8800}
    for cam in (stock, mod):
        divisions(cam)
        cam.stub(0xE0746686, lambda c: state["movie"])
        cam.stub(0xE074673A, lambda c: 0)
        cam.stub(0xE0746BCA, lambda c: state["flash"])
        cam.stub(0xE032BE9A, lambda c: short(state["limit"]) & M32)
        cam.w(0x1266C, base)
        cam.w(base + 0x3534, table)
        cam.w(base + 0x35B8, 0x04020000)
        mod.w(extras - EXTRAS + OPTIONS, NO_LONG)  # check_long looks at the other end
        for i in range(6):
            cam.w(groups + 48 * i + 36, 0x05000000)
    offered = 0
    for on in (0, 1, 0x7E, 0x7F):
        for shutter in range(4):
            for top in (0x2700, 0x2600, 0x2400, 0x1E00):
                for slow30, movie, flash, empty in itertools.product((0, 1), (0, 1), (0, 1), (None, 0, 5)):
                    for mode in (0, 1, 2, 3, 4, 7, 0x37):
                        state.update(movie=movie, flash=flash, limit=0x1100 if flash else 0x8800)
                        got = []
                        for cam in (stock, mod):
                            for a, v in {table + 0x110: 0xF1000000 | top, table + 0xB98: shutter, table + 0x92C: slow30, table + 8: mode, base + 0x9EC: 3}.items():
                                cam.w(a, v)
                            for i in range(6):
                                cam.w(groups + 48 * i + 36, 0 if i == empty else 0x05000000)
                            got.append((signed(cam.call(0xE038AC40)), signed(cam.call(0xE038AC78))))
                        free = on & 1 and shutter == 3 and top == 0x2700 and not slow30 and not movie and empty is None and not (flash and mode in (1, 2, 3, 0x37))
                        mod.w(extras, on)
                        got[1] = signed(mod.call(0xE038AC40)), signed(mod.call(0xE038AC78))
                        assert got[1] == ((0x2A00, got[0][1]) if free else got[0]), (on, shutter, hex(top), slow30, movie, flash, empty, mode, got)
                        offered += bool(free)
    # Canon's code that keeps the time inside the limits (E03AEDEA), after a change of the shutter mode and at start-up.
    state.update(movie=0)
    for cam in (stock, mod):
        cam.stub(0xE07473DA, lambda c: 0)
        cam.stub(0xE036538C, lambda c: 0)
        cam.stub(0xE0747FD2, lambda c: 0)
        for a in (0xE073AC06, 0xE03AED6C, 0xE073ABB4, 0xE073C0A8, 0xE03AF272):
            cam.stub(a, lambda c: 0)
        cam.w(base + 0x860, 1)
    pulled = 0
    for mode, other, skip, flash in itertools.product((1, 3, 0x37), (0, 1), (0, 1), (0, 1)):
        for limit in (0x2700, 0x2A00, 0x2400):
            for tv in (-0xF00, 0, 0x1100, 0x2400, 0x2600, 0x2700, 0x2800, 0x2900, 0x2A00):
                state["flash"] = flash
                got = []
                for cam in (stock, mod):
                    for a, v in {table + 8: mode, table + 0x5B8: other, base + 0x724: skip, table + 0x114: 0xF1000000 | limit}.items():
                        cam.w(a, v)
                    cam.w(table + 0x61C, (tv & 0xFFFF) << 16)
                    cam.w(0x06000000, tv, 2)
                    cam.w(STACK, 0)
                    cam.call(0xE03AEDEA, base, 0x06000000, 0, 0)
                    got.append(short(cam.rd(table + 0x61E, 2)))
                assert got[1] == (min(tv, limit) if tv > 0x2700 else got[0]), (mode, other, skip, flash, hex(limit), hex(tv), got)
                pulled += got[0] != got[1]
    assert pulled
    # Sensor timing: no complaint up to 1/16000, still one above it, the same as stock up to 1/8000 and never a longer frame for a shorter time.
    errors = []
    for cam in (stock, mod):
        cam.stub(0xE093AAA4, lambda c: errors.append(c.r[2]) or 0)
        cam.stub(0xE0595682, lambda c: 0)
    frame, times = 0x05000000, 0
    for function, kind, sensors in ((0xE084F192, 1, (1, 2, 3, 4)), (0xE084EFE6, 3, (0,)), (0xE084EE90, 4, (3, 4))):
        for sensor in sensors:
            for curtain in (0, 1):
                last = None
                for tv in (*range(-0xF00, 0x2A01, 0x20), 0x2A20, 0x2D00):
                    got = []
                    for cam in (stock, mod):
                        errors.clear()
                        for i in range(0x40):
                            cam.w(frame + 4 * i, 0)
                        for a, v in {4: kind, 8: sensor, 0xC: frame + 0x100, 0x1C: curtain}.items():
                            cam.w(frame + a, v)
                        cam.w(frame + 0x100, tv, 2)
                        cam.call(function, frame, frame + 0x200)
                        got.append((len(errors), [cam.rd(frame + 0x200 + 4 * i) for i in range(9)]))
                    if tv <= 0x2700:
                        assert got[0] == got[1], (hex(function), sensor, hex(tv), got)
                    assert (got[1][0] == 0) == (tv <= 0x2A00) or tv < 0x2700 and got[0] == got[1], (hex(function), sensor, hex(tv), got)
                    assert got[0][0] or tv <= 0x2700
                    times += 1
                    if tv in (0x2700, 0x2A00):
                        assert last is None or sum(got[1][1][:2]) <= sum(last[:2]) or got[1][1][:4] == last[:4], (hex(function), last, got[1][1])
                        last = got[1][1]
    for cam in (stock, mod):
        cam.stub(0xE093AAA4, cam.canon_assert)
        cam.stub(0xE0D4CB1C, lambda c: (v := (c.r[0] | c.r[1] << 32) * (c.r[2] | c.r[3] << 32) & (1 << 64) - 1, c.r.__setitem__(1, v >> 32))[0] & M32)
        for i in range(0x60):
            cam.w(0x262F0 + 0x1C + 4 * i, 1000 + 7 * i)
        cam.w(0x262F0 + 0x14, 123456)
    # Dark current: as stock up to 1/8000, above it the value of 1/8000.
    for sv in (0xC00, 0xF00, 0x1500, 0x2100):
        for tv in (0, 0x1100, 0x2700, 0x2800, 0x2A00):
            for call in (lambda c, t: c.call(0xE080C308, sv, t), lambda c, t: (c.w(STACK, t), c.call(0xE080C096, 40, 5000, 2, sv))[1]):
                assert call(mod, tv) == call(stock, min(tv, 0x2700)), (hex(sv), hex(tv))
    # The dial, in thirds, halves and whole stops, both ways; each time it stops at has a text in Canon's table.
    said = {}
    for cam in (stock, mod):
        cam.stub(0xE06D837A, lambda c: 0)
        cam.w(table + 0xBC, 0)
        for a in (0x294, 0xAA0, 0xC48):
            cam.w(base + a, 0)
    at = 0x06000100
    for step in (0, 1, 2):
        tv, seen = 0x2400, []
        for click in (*[1] * 8, *[-1] * 8):
            for a, v in {0: click & M32, 0xC: step, 0x10: 3, 0x14: 0, 0x18: 0}.items():
                mod.w(at + a, v)
            for a, v in {4: tv, 6: 0x2A00, 8: -0xF00}.items():
                mod.w(at + a, v, 2)
            mod.call(0xE038A12A, at)
            tv = short(mod.rd(at + 0x18, 2))
            seen.append(tv)
            mod.stub(0xE0777248, lambda c: 1)
            mod.stub(0xE0777282, lambda c: tv)
            assert mod.call(0xE0B3DD98, 0x06000200, 0x06000210, 1) == 1 and mod.rd(0x06000210) == 1, hex(tv)
            said[tv] = round(struct.unpack("<d", struct.pack("<II", mod.rd(0x06000200), mod.rd(0x06000204)))[0])
        assert max(seen) == 0x2A00 and seen[-1] <= 0x2400 and seen[:8] == sorted(seen[:8]), (step, seen)
    assert said[0x2A00] == 16000 and said[0x2700] == 8000, said
    return f"offered in {offered} cases, only with the electronic shutter; {pulled} times pulled back that stock would keep; {times} timings; dial: " + ", ".join(f"1/{said[t]}" for t in sorted(said) if t > 0x2700)


def check_sensor(rom, build):
    """The eye sensor's limits against Canon's own start and its own setters and reader."""
    FAR_SET, NEAR_SET, READ, START_TABLE = 0xE050BD86, 0xE050C008, 0xE050B0E8, 0x101416
    stock, mod = Camera(rom), Camera(rom, build)
    extras, state = (mod.sym["focus_bracket_state"] + a for a in (EXTRAS, 0))
    regs, log, broken = {}, [], []

    def prepare(cam):
        def transfer(c, write):
            words, device, reg, count, back, data, zero = [c.rd(c.r[0] + 4 * i) for i in range(3)], c.byte(c.r[0] + 12), c.byte(c.r[0] + 13), c.rd(c.r[0] + 14, 2), c.rd(c.r[0] + 16, 2), c.rd(c.r[0] + 20), c.rd(c.r[0] + 24)
            assert log[-1] in ("open", "write", "read") and c.r[1] == 0x740100 and device == 0x38
            log.append("write" if write else "read")
            c.how = (words, device, count, back, zero)
            if broken:
                return 1
            if write:
                regs[reg] = c.byte(data)
            else:
                c.w(data, regs[reg], 1)
            return 0
        cam.stub(0xE04F9620, lambda c: log.append("lock") or 0)
        cam.stub(0xE04F96B2, lambda c: log.append("unlock") or 0)
        cam.stub(0xE05723B2, lambda c: log.append("open") or (1 if "busy" in broken else 0x740100))
        cam.stub(0xE0572282, lambda c: log.append("close") or 0)
        cam.stub(0xE057230C, lambda c: transfer(c, True))
        cam.stub(0xE05724E4, lambda c: transfer(c, False))
        cam.stub(0xE080A2D4, lambda c: 0)
    prepare(stock)
    prepare(mod)
    at_register = lambda reg: regs[reg] | regs[reg + 1] << 8
    # Canon's own calls: which registers the limits are, the form of a transfer.
    stock.call(NEAR_SET, 0x34, 0x12)
    form = stock.how
    stock.call(FAR_SET, 0x78, 0x56)
    assert (at_register(0x4B), at_register(0x4D)) == (0x1234, 0x5678) and stock.how == form
    regs.update({0x44: 0x21, 0x45: 0x43})
    assert stock.call(READ) == 0x4321
    read_form = stock.how

    def start(near, far):  # what Canon's E050B528 leaves: the table and the registers
        for i, v in enumerate((near & 255, near >> 8, far & 255, far >> 8)):
            mod.w(0x4A54 + 2 * i, 0x4B + i, 1)
            mod.w(0x4A55 + 2 * i, v, 1)
            regs[0x4B + i] = v
        mod.w(0x4A34, 1)
    mod.w(0x1809C, 0)
    for i in range(16):
        mod.w(START_TABLE + i, 0xA0 + i, 1)
    ticks = lambda n=30: [(mod.w(state + 4 * (8 + 9 + 5), (mod.rd(state + 4 * (8 + 9 + 5)) + 1) & M32), mod.call(mod.sym["focus_sensor_step"])) for _ in range(n)] and None
    level = lambda v: mod.w(extras, v << 7 | 0x5B)
    limits = lambda: (at_register(0x4B), at_register(0x4D))
    scale = (4, 5, 6, 8, 12, 16, 24, 32)
    mod.w(0x4A34, 0)
    mod.w(state + SENSOR, 9)
    level(7)
    log.clear()
    ticks()
    assert log == [] and mod.rd(state + SENSOR) == 0, "the sensor does not run"
    for near, far in ((300, 200), (0x0123, 0x00FF), (2, 1), (30000, 9000)):
        start(near, far)
        level(0)
        log.clear()
        ticks()
        assert log == [] and limits() == (near, far), "Canon's own: nothing is written"
        for v in (1, 2, 3, 4, 5, 6, 7, 3, 1, 0, 7, 0):
            log.clear()
            level(v)
            want = tuple(min(x * scale[v] // 4, 0xFFFF) for x in (near, far))
            ticks(1)
            if want[1] < want[0]:
                assert limits() == want and mod.how == form, (near, far, v, limits())
                assert log in ([], ["lock", "open", "write", "write", "close", "unlock"] * 2)
            log.clear()
            ticks()
            assert log == [], "written once"
        level(4)
        ticks(1)
        kept = limits()
        start(near, far)  # Canon starts the sensor again: its own limits, ours half a second later
        ticks(20)
        assert limits() == (near, far)
        ticks(10)
        assert limits() == kept
        mod.w(0x4A34, 0)
        level(0)
        ticks()
        assert limits() == kept
        start(near, far)
        ticks()
        assert limits() == (near, far)
    for near, far in ((0, 0), (5, 0), (5, 5), (4, 9), (0xFFFF, 0xFFFF)):  # not what it was made for: hands off
        start(near, far)
        level(7)
        log.clear()
        ticks(60)
        assert log == [] and limits() == (near, far)
    # A bus that is busy or fails: closed properly, tried again, no wrong idea of what the sensor has.
    start(300, 200)
    level(7)
    broken.append("busy")
    log.clear()
    ticks(80)
    assert log and log == ["lock", "open", "unlock"] * (len(log) // 3) and limits() == (300, 200)
    broken[:] = ["fails"]
    ticks(80)
    assert limits() == (300, 200) and log.count("lock") == log.count("unlock")
    broken.clear()
    ticks(60)
    assert limits() == (2400, 1600)
    # The reading: only while the settings page is open.
    regs.update({0x44: 0x21, 0x45: 0x03})
    log.clear()
    ticks(64)
    assert log == [] and mod.rd(state + SENSOR) == 0
    mod.stub(mod.sym["focus_menu_open"] & ~1, lambda c: 1)
    ticks(64)
    assert mod.rd(state + SENSOR) == 0x321 | 2400 << 16 and log.count("read") == 8 and mod.how == read_form
    assert [mod.byte(START_TABLE + i) for i in range(16)] == [0xA0 + i for i in range(16)], "the copy of the factory adjustment was changed"
    return "limits as Canon writes them, back after each start; nothing written to the factory adjustment"


def check_zone(rom, build):
    """Zone AF in every size and for all of Canon's 28 tables: the mask, the frame, and the numbers Canon's own code takes from them. Other areas as stock."""
    stock, mod = Camera(rom), Camera(rom, build)
    extras, ctx, sizes = mod.sym["focus_bracket_state"] + EXTRAS, 0x05000000, (9, 3, 5, 7, 11, 13, 15)
    record = [0]
    for cam in (stock, mod):
        divisions(cam)
        cam.stub(0xE05F6C40, lambda c: record[0])
        cam.stub(0xE05FC956, lambda c: [c.w(c.r[0] + 4 * i, c.rd(ctx + 4 * i)) for i in range(3)] and 0)
        cam.stub(0xE05F8092, lambda c: 0x111)
        cam.stub(0xE05F80DE, lambda c: 0x222)

    def look(cam, area):
        at = cam.call(0xE05F7852, ctx, area)
        mask = cam.rd(at)
        return cam.rd(at + 4, 2), cam.rd(at + 6, 2), bytes(cam.byte(mask + i) for i in range(0x96))

    def told(cam, area):  # columns and rows for the focus side, two ways
        out = []
        for function in (0xE05FB9A0, 0xE05FBB9E):
            cam.w(STACK, area)
            cam.call(function, 0x05000100, 0, 0, 0)
            out.append([cam.rd(0x05000100 + 2 * i, 2) for i in range(4)])
        return out
    frames, canon = 0, {}
    for record[0] in range(28):
        for area in range(9):
            try:
                canon[record[0], area] = look(stock, area)
            except AssertionError:
                canon[record[0], area] = None
        assert canon[record[0], 4][2][:2] == bytes((9, 9))
    for w, h in itertools.product(range(7), range(6)):
        mod.w(extras, w << 1 | h << 4 | (w ^ h) & 1)
        columns, rows = sizes[w], sizes[h]
        bits = sum(1 << 39 * y + x for y in range(rows) for x in range(columns)).to_bytes(0x8C, "little")
        want = bytes((columns, rows)) + bits + struct.pack("<4H", 0, 0, columns, rows)
        for record[0] in range(28):
            for area in range(9):
                if area != 4 and canon[record[0], area] and (w, h) in ((0, 0), (1, 1), (6, 5)):
                    assert look(mod, area) == canon[record[0], area], (record[0], area)
            width, height, mask = look(mod, 4)
            assert mask == want, (columns, rows)
            if not w and not h:
                assert (width, height, mask) == canon[record[0], 4]
                assert told(mod, 4) == told(stock, 4)
                continue
            wide, high = (struct.unpack_from("<IHH", rom, 0xF2E624 + 0x2C + record[0] * 88 + 8 * i) for i in (7, 2))
            small, tall = canon[record[0], 4], rom[high[0] - BASE + 1]
            assert abs(width - (small[0] + (columns - 9) * (wide[1] - small[0]) / 4)) <= 9 and abs(height - (small[1] + (rows - 9) * (high[2] - small[1]) / (tall - 9))) <= 9
            assert 400 <= width <= 3400 and 400 <= height <= high[2] and width % 8 == height % 8 == 0
            assert told(mod, 4) == [[rows, columns, 0x111, 0x222]] * 2, told(mod, 4)
            frames += 1
    for w, h in itertools.product(range(7), range(6)):  # with "Zone AF on eye": the same grid and frame, only the middle point
        plain = {}
        for eye in (0, 0x400):
            mod.w(extras, w << 1 | h << 4 | eye)
            for record[0] in (0, 27):
                width, height, mask = look(mod, 4)
                columns, rows = mask[:2]
                if not eye:
                    plain[record[0]] = width, height, columns, rows
                    continue
                assert (columns, rows) == plain[record[0]][2:] and all(0 <= a - b < 8 for a, b in zip(plain[record[0]], (width, height)))  # to 8 pixels
                assert (columns, rows) == (sizes[w], sizes[h]) and mask[2:] == (1 << 39 * (rows // 2) + columns // 2).to_bytes(0x8C, "little") + struct.pack("<4H", columns // 2, rows // 2, 1, 1)
                assert told(mod, 4) == [[rows, columns, 0x111, 0x222]] * 2
    return f"{frames} frames for 41 sizes; Large Zones, points and Canon's own size as stock"


def check_eye(rom, build):
    """The hook in Canon's own message builder: only with the switch, only in Zone AF, only the middle of the zone, next to the eye, inside the frame."""
    stock, mod = Camera(rom), Camera(rom, build)
    base, view, message, info = mod.sym["focus_bracket_state"], 0x06000000, 0x142B94, 0x06100000
    filled, moved, cases, rnd = {}, 0, 0, random.Random(7)
    ends = {}
    for cam in (stock, mod):
        cam.w(0x1809C, view)
        cam.stub(0xE06D17F8, lambda c: info)
        cam.stub(0xE06D1F2E, lambda c: [c.w(message + a, v, n) for (a, n), v in filled.items()] and 0)  # Canon's makers of the parts
        for part in (0xE06D3C50, 0xE06D1C22, 0xE06D1D86, 0xE06D3C6C):
            cam.stub(part, lambda c: 0)
        cam.stub(0xE06D17FE, lambda c: 0x777)
        cam.stub(0xE0199EA0, lambda c: ends[c].append(("log", c.r[0], c.r[1], c.r[2], c.r[4], c.r[9])) or 0)
        cam.stub(0xE019906E, lambda c: ends[c].append(("info", c.r[0], c.r[1])) or 0)
        cam.stub(0xE026BCDC, lambda c: ends[c].append(("send", c.r[0], bytes(c.byte(message + i) for i in range(0x2D4)))) or 0)
        cam.stub(0xE06D1B4A, lambda c: 0)
        cam.stub(0xE06D3BC8, lambda c: 0)
        for i in range(0, 0x100, 4):
            cam.w(info + i, 0x06200000 + i)
        cam.w(0x06200000 + 0xC + 0x20, 0, 2)
    counted = [0, 0, 0]

    def send(x, y, w, h, eyes, pitch=(204, 200), method=4, switch=1, tick=0):
        nonlocal cases
        filled.clear()
        filled.update({(4, 2): x, (6, 2): y, (12, 2): w, (14, 2): h, (16, 2): pitch[0], (18, 2): pitch[1], (0, 4): 8})
        for a, eye in zip((0x158, 0x164), (*eyes, None, None)):
            filled[a, 4], filled[a + 8, 2], filled[a + 10, 2] = (1, *(v & 0xFFFF for v in eye)) if eye else (0, 0x123, 0x456)
        for cam in (stock, mod):
            ends[cam] = []
            cam.w(view + 0x5F0, method)
            cam.w(view + 0x30, 1)
            cam.w(view + 0x34, 1)
        mod.w(base + EXTRAS, switch << 10 | 0x5B)
        mod.w(base + 4 * (8 + 9 + 5), tick)
        for cam in (stock, mod):
            cam.call(0xE06D2104, 0)
        a, b = ends[stock], ends[mod]
        assert a[:2] == b[:2] and len(a) == len(b) == 3 and a[2][:2] == b[2][:2], (a[:2], b[:2])
        old, new = a[2][2], b[2][2]
        assert old[:4] + old[8:] == new[:4] + new[8:], "more than the middle of the zone was changed"
        cases += 1
        return struct.unpack_from("<2H", new, 4)
    inside = lambda x, y, w, h, eye: eye and abs(eye[0] - x) * 2 <= w and abs(eye[1] - y) * 2 <= h
    tick = 1000
    for n in range(2500):
        w, h = rnd.choice(((1040, 984), (2144, 2016), (3248, 2784), (1040, 2784), (400, 400), (300, 250)))
        x, y = rnd.randrange(w // 2, 8192 - w // 2), rnd.randrange(h // 2, 5464 - h // 2)
        near = lambda: (x + rnd.randrange(-w * 3 // 4, w * 3 // 4), y + rnd.randrange(-h * 3 // 4, h * 3 // 4)) if rnd.random() < .7 else None
        eyes, method, switch = [e if e and min(e) >= 0 else None for e in (near(), near())], rnd.choice((4, 4, 4, 1, 2, 5, 7)), rnd.random() < .8
        tick += 100  # no eye is kept from the case before
        at = send(x, y, w, h, eyes, method=method, switch=switch, tick=tick)
        if method == 4:
            counted = [min(999, c + bool(v)) if counted[0] < 999 else c for c, v in zip(counted, (1, any(eyes), any(inside(x, y, w, h, e) for e in eyes)))]
            assert mod.rd(base + EYES) == counted[0] | counted[1] << 10 | counted[2] << 20
        eye = next((e for e in eyes if inside(x, y, w, h, e)), None)
        if method != 4 or not switch or not eye:
            assert at == (x, y), (n, at)
            continue
        for new, old, target, size, pitch in zip(at, (x, y), eye, (w, h), (204, 200)):
            away, steps = abs(target - old), abs(new - old) // pitch
            assert abs(new - old) % pitch == 0 and (new - old) * (target - old) >= 0 and abs(new - old) + (pitch if steps else 0) <= size // 2
            most = max(0, size // 2 // pitch - 1)
            assert steps == min((away * 2 + pitch - 1) // (2 * pitch), most), (old, target, new, size)
        moved += at != (x, y)
    # An eye that is lost for a moment stays for 0.3 s, not longer, not when it is outside, not into another method.
    box = (4096, 2732, 1040, 984)
    eye = (4300, 2932)
    assert send(*box, [eye], tick=9000) == eye == send(*box, [], tick=9001) == send(*box, [], tick=9014) and send(*box, [], tick=9015) == box[:2]
    assert send(*box, [eye], tick=9100) == eye and send(6000, 2732, 1040, 984, [], tick=9101) == (6000, 2732)
    assert send(*box, [eye], tick=9200) == eye and send(*box, [], method=1, tick=9201) == box[:2] == send(*box, [], tick=9202)
    assert send(*box, [(4096, 2732)], tick=9300) == box[:2] and send(*box, [eye], pitch=(0, 200), tick=9400) == box[:2]
    # Every kind of subject (2 to 5 and 6 to 9 have a head, two eyes and a body; 10 and 11, vehicles, one spot), as Canon's own E06D1C22 fills them in.
    part, found = Camera(rom), 0x06300000
    copy = lambda c: [c.w(c.r[0] + 2 * i, c.rd(c.r[1] + 2 * i, 2), 2) for i in range(4)] and 0
    for a in (0xE05FC130, 0xE05FC12C):
        part.stub(a, copy)
    part.stub(0xE06D17FE, lambda c: 0)
    for a in (0xE06D1B62, 0xE06D1BE2):
        part.stub(a, lambda c: 0)
    for kind in range(12):
        for i in range(0xB):  # every place in that list: found, middle, size
            part.w(found + 12 * i, 1)
            for j, v in enumerate((*eye, 90, 90)):
                part.w(found + 12 * i + 4 + 2 * j, v, 2)
        for i in range(0x158, 0x1A0, 4):
            part.w(message + i, 0)
        part.call(0xE06D1C22, message, kind, found, 0)
        filled.clear()
        for i, v in enumerate((*box, 204, 200)):
            mod.w(message + (4, 6, 12, 14, 16, 18)[i], v, 2)
        for i in range(0x150, 0x1A0, 4):
            mod.w(message + i, part.rd(message + i))
        mod.w(view + 0x5F0, 4)
        mod.w(base + EXTRAS, 0x45B | 0x400)
        mod.w(base + 4 * (8 + 9 + 5), 20000 + 100 * kind)
        mod.call(mod.sym["focus_zone_eye"], message)
        assert (mod.rd(message + 4, 2), mod.rd(message + 6, 2)) == (eye if kind > 1 else box[:2]), kind
    mod.w(0x1809C, 0)
    # The autofocus, Canon's E0716AC4: its mask starts where the message puts the middle, so moving that by a point moves the mask by a point.
    focus, out, starts = Camera(rom), 0x06300000, []
    for a in (0xE073E502, 0xE071659A, 0xE073D6B8, 0xE073D98E, 0xE0718A6C, 0xE0A9EBCC, 0xE0738512, 0xE0738504, 0xE07169AE):
        focus.stub(a, lambda c: 0)
    focus.stub(0xE073D9A6, lambda c: 8)  # the zone's mode
    focus.w(0x11FF0, 3, 1)
    focus.w(0x11FF1, 3, 1)
    for i, v in ((4, 4096), (6, 2732), (0x10, 204), (0x12, 200)):
        focus.w(0x13136C + i, v, 2)
    for x, y in ((4096, 2732), (4300, 2932)):
        focus.w(0x13136C + 4, x, 2)
        focus.w(0x13136C + 6, y, 2)
        focus.call(0xE0716AC4, out)
        starts.append((focus.rd(out + 0x98, 2), focus.rd(out + 0x9A, 2)))
    assert starts == [(4096 - 408, 2732 - 400), (4300 - 408, 2932 - 400)], starts
    return f"{cases} messages of Canon's own builder, {moved} moved to an eye; all 10 kinds of subject"


def check_shown(rom, build):
    """One eye all the way through Canon's code: the mask as the autofocus measures it, its grid, its result, live view's copy of that, and the square as
    Canon draws it. The middle of the square has to be the point that is focused. Without our mask everything is as stock."""
    mod, stock, focus = Camera(rom, build), Camera(rom), Camera(rom)
    state, view, message, out, result, box, ctx = mod.sym["focus_bracket_state"], 0x06000000, 0x142B94, 0x06300000, 0x06400000, 0x06500000, 0x05000000
    for cam in (mod, stock, focus):
        divisions(cam)
    for cam in (mod, stock):
        cam.stub(0xE05F6C40, lambda c: 0)
        cam.stub(0xE05F8092, lambda c: 204)
        cam.stub(0xE05F80DE, lambda c: 200)
        for a in (0xE05FCB1C, 0xE05FCA22, 0xE06D37AC, 0xE019DD7C, 0xE05F6FEC):
            cam.stub(a, lambda c: 0)
        cam.stub(0xE05F778E, lambda c: 288)
        cam.stub(0xE05F7644, lambda c: 288)
    for a in (0xE073E502, 0xE071659A, 0xE073D6B8, 0xE073D98E, 0xE0718A6C, 0xE0A9EBCC, 0xE0738512, 0xE0738504, 0xE07169AE):
        focus.stub(a, lambda c: 0)
    focus.stub(0xE073D9A6, lambda c: 8)
    rnd, cases, moved = random.Random(9), 0, 0

    def drawn(cam, method):
        for i, v in enumerate((method, box, cam.rd(view + 0x658, 2), cam.rd(view + 0x65A, 2))):
            cam.w(STACK + 4 * i, v - 0x10000 if i > 1 and v & 0x8000 else v)
        cam.call(0xE05FB938, 0x06600000, 0, 0, 0)
        return tuple(cam.rd(0x06600004 + 2 * i, 2) + cam.rd(0x06600008 + 2 * i, 2) // 2 for i in range(2))
    for w, h in itertools.product(range(7), range(6)):
        mod.w(state + EXTRAS, 0x400 | w << 1 | h << 4)
        at = mod.call(0xE05F7852, ctx, 4)
        mask, size = mod.rd(at), (mod.rd(at + 4, 2), mod.rd(at + 6, 2))
        for i in range(0x8C):
            focus.w(0x1312AC + i, mod.byte(mask + 2 + i), 1)
        focus.call(0xE0718074, stop=(0xE071803E,), r4=0x11FF0, r5=1)
        assert (focus.rd(0x11FF0, 1), focus.rd(0x11FF1, 1)) == (1, 1), "the autofocus takes the mask as another grid"
        for n in range(12):
            middle = [rnd.randrange(size[0] // 2, 8192 - size[0] // 2), rnd.randrange(size[1] // 2, 5464 - size[1] // 2)]
            eye = [m + rnd.randrange(-s // 2 + 1, s // 2) for m, s in zip(middle, size)] if n else None
            for i, v in enumerate((*middle, 0, 0, *size, 204, 200)):
                mod.w(message + 4 + 2 * i, v, 2)
            mod.w(message + 0x158, int(bool(eye)))
            for i, v in enumerate(eye or (0, 0)):
                mod.w(message + 0x160 + 2 * i, v, 2)
            for i, v in enumerate((*[m - s // 2 for m, s in zip(middle, size)], *size)):
                for cam in (mod, stock):
                    cam.w(box + 4 + 2 * i, v, 2)
            mod.w(0x1809C, view)
            mod.w(state + 4 * (8 + 9 + 5), 1000 * cases + 1000)
            for method in (4, 1):
                mod.w(view + 0x5F0, method)
                stock.w(view + 0x5F0, method)
                if method == 4:
                    mod.call(mod.sym["focus_zone_eye"], message)
                    target = [mod.rd(message + 4 + 2 * i, 2) for i in range(2)]
                    for i, v in ((4, target[0]), (6, target[1]), (0x10, 204), (0x12, 200)):
                        focus.w(0x13136C + i, v, 2)
                    focus.call(0xE0716AC4, out)
                for cam in (mod, stock):
                    for i in range(0xB0):
                        cam.w(result + i, focus.byte(out + i), 1)
                    cam.call(0xE019CC6E, view, result, 1)
                a = drawn(mod, 4)
                if method == 4:
                    assert all(abs(x - y) <= 1 for x, y in zip(a, target)), (w, h, middle, eye, target, a)
                    moved += target != middle
                else:
                    assert [mod.rd(view + 0x658 + i, 2) for i in (0, 2)] == [stock.rd(view + 0x658 + i, 2) for i in (0, 2)]
            cases += 1
    # Switched off, no result, and a result from before the zone was moved.
    mod.w(view + 0x5F0, 4)
    mod.w(state + EXTRAS, 0x12)
    mod.call(0xE019CC6E, view, result, 1)
    assert mod.rd(view + 0x658) == stock.rd(view + 0x658), "changed with the switch off"
    mod.w(state + EXTRAS, 0x412)
    mod.call(0xE05F7852, ctx, 4)
    mod.call(0xE019CC6E, view, 0, 0)
    assert mod.rd(view + 0x658) == 0
    for i, v in enumerate((4096, 2732, 0, 0, 1040, 984, 204, 200)):
        mod.w(message + 4 + 2 * i, v, 2)
    mod.w(message + 0x158, 0)
    mod.call(mod.sym["focus_zone_eye"], message)
    for i, v in ((0x98, 300), (0x9A, 5000)):
        mod.w(result + i, v, 2)
    mod.call(0xE019CC6E, view, result, 1)
    assert (mod.rd(view + 0x658, 2), mod.rd(view + 0x65A, 2)) == (204, 200), "a stale result has to show the middle"
    return f"{cases} times from the eye to the square, {moved} away from the middle: always on the point that is focused"


def check_keep(rom, build):
    """Focus bracketing over power-off: Canon's own setter with the hook, as stock but for the note; after a start switched on once, only if wanted and allowed."""
    def on(extras=0, value=0, view=1, grey=0):
        c = Camera(rom, build)
        c.told, c.view, c.grey, c.asked = [], view, grey, 0
        c.stub(0xE07F2098, lambda c: c.told.append((c.r[0], c.r[2], *(c.rd(c.r[1] + 4 * i) for i in range(4)))) or 0)
        c.stub(0xE07545F4, lambda c: c.view)
        c.w(0x171DC, GUI)
        for i, v in enumerate((value, 40, 4, 1)):
            c.w(GUI + 0x20C4 + 4 * i, v)
        def grey_line(c):
            c.asked += 1
            assert c.r[0] == 0x10F
            c.w(c.r[3], c.grey)
            return 0
        c.stub(0xE0B19B0E, grey_line)
        for a in (0xE07D7760,):
            c.stub(a, lambda c: [c.w(c.r[0] + 4 * i, 0) for i in range(3)] and 0)
        c.stub(0xE0778DAE, lambda c: 1)  # Canon's lens icon: the refresh ends early
        c.w(c.sym["focus_bracket_state"] + EXTRAS, extras)
        return c
    ticks = lambda c, n: c.w(c.sym["focus_bracket_state"] + 4 * (8 + 9 + 5), n)
    extras = lambda c: c.rd(c.sym["focus_bracket_state"] + EXTRAS)
    refresh = lambda c: c.call(c.sym["focus_subject_icon"], 0x1234, 0)
    # The setter: Canon gets the same as without the mod; the note follows; no other bit changes.
    for before in (0, 0x7DD, 0xFFF, 0x1800, 0x1FFF):
        for value in (0, 1):
            c, stock = on(before), on()
            stock.code.clear()
            for cam in (c, stock):
                cam.call(0xE07DB862, value)
            assert c.told == stock.told == [(0x8002006D, 16, value, 40, 4, 1)]
            assert extras(c) == before & ~0x1000 | value << 12, (hex(before), value)
    # After a start.
    for wish in (0, 0x800, 0x1000, 0x1800, 0x1FFF):
        c = on()
        ticks(c, 10)
        refresh(c)
        assert not c.told
        c.w(c.sym["focus_bracket_state"] + EXTRAS, wish)  # the file is read
        for n in range(50, 400, 3):
            ticks(c, n)
            refresh(c)
        want = wish & 0x1800 == 0x1800
        assert c.told == [(0x8002006D, 16, 1, 40, 4, 1)] * want and extras(c) == wish and c.asked == want
        # Canon or the user switches it off later: it stays off.
        c.told.clear()
        c.w(GUI + 0x20C4, 0)
        for n in range(400, 800, 3):
            ticks(c, n)
            refresh(c)
        assert not c.told or not want
    # Movies, a grey line: nothing, asked twice a second at most, and done as soon as it may.
    for view, grey in ((2, 0), (1, 1)):
        c = on(0x1800, view=view, grey=grey)
        for n in range(50, 550):
            ticks(c, n)
            refresh(c)
        assert not c.told and c.asked <= 20
        c.view, c.grey = 1, 0
        for n in range(550, 600):
            ticks(c, n)
            refresh(c)
        assert len(c.told) == 1
    # Already on: not set again. Switched off by the user before it could be done: forgotten.
    c = on(0x1800, value=1)
    for n in range(50, 200):
        ticks(c, n)
        refresh(c)
    assert not c.told
    c = on(0x1800, grey=1)
    ticks(c, 50)
    refresh(c)
    c.call(0xE07DB862, 0)
    c.told.clear()
    c.grey = 0
    for n in range(80, 200):
        ticks(c, n)
        refresh(c)
    assert not c.told and extras(c) == 0x800
    return "kept by Canon's own setter, switched on once after a start; not in movies, not where the menu line is grey, not after the user's off"


def check_grid(rom, page, line, row, name, jobs, saved):
    """The pictures of one press: every job by its picture, by keys and by touch; the way out without a choice; nothing of the rows left behind."""
    count, opened = len(jobs), page.values
    start = next(job for job in range(count) if saved(job) == opened)
    rows = page.look()

    def is_open(job):
        assert page.title == f"{name}: {jobs[job]}" and page.box == job and page.alive, (page.title, jobs[job])

    def is_closed(job):
        assert page.alive and page.title == "R5 mod settings, v60" and page.marked == row and page.values == saved(job) and page.value[row] == jobs[job], (page.title, job, page.values)

    def choose(way):
        if way:
            page.tap(page.ROWS[row])
        else:
            page.key(page.SET[0])
    # The way round, as Canon's page goes: one step with left, right and the dials, a line of seven with up and down; the lists wrap.
    choose(0)
    is_open(start)
    drawn, pictures = page.look(), page.c.pictures
    check_paint(rom, drawn)
    assert not {d[0] for d in drawn} & {*page.ROWS, *page.TABS} and {d[7] for d in drawn if d[7]} == {page.title}
    ids = [pictures[item] for item in page.BOXES]
    table, entries = 0x3896C10, set()
    for picture in ids:  # real pictures of Canon's, each once, none of its placeholders (which all have the same drawing)
        at = table + 4 + struct.unpack_from("<I", rom, table + 4 * (picture & 0xFFFF))[0]
        size = struct.unpack_from("<I", rom, at + 4)[0]
        assert picture >> 16 == 0x4000 and 0 < picture & 0xFFFF <= struct.unpack_from("<I", rom, table)[0] and 0 < size < 60000
        entries.add(rom[at + 8:at + size])
    assert len(entries) == count and rom_placeholder(rom, table) not in entries
    # Drawn in their own proportions and inside the box. Canon (E07B15AC): way 0 is width x height as given, 1 the height, 2 the width.
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src/experimental/xpan/tools"))
    import menu_vector
    for item, picture in zip(page.BOXES, ids):
        at = table + 4 + struct.unpack_from("<I", rom, table + 4 * (picture & 0xFFFF))[0]
        _, wide, _, high = menu_vector.decode(rom[at:at + struct.unpack_from("<I", rom, at + 4)[0]])["bounds_units"]
        way, _, height = page.c.sizes[item]
        assert way == 1 and height == (36 if picture == 0x400003AD else 40) and 20 <= height * wide / high <= 90, f"picture {picture:#x} is drawn {page.c.sizes[item]}, its own size is {wide} x {high}"
    frames = [d for d in drawn if d[0] in page.BOXES and d[1] == BORDERS[0]]
    assert len(frames) == count and all(a[2] + a[4] <= b[2] or b[2] + b[4] <= a[2] or a[3] + a[5] <= b[3] or b[3] + b[5] <= a[3] for i, a in enumerate(frames) for b in frames[:i]), "pictures overlap"
    assert len({d[6] for d in frames}) == 2 and [d[0] for d in frames if [e[6] for e in frames].count(d[6]) == 1] == [page.BOXES[start]], "one picture is marked"
    at = start
    dials = {0x81C: 1, 0x81E: 1, 0x820: 1, 0x81D: -1, 0x81F: -1, 0x821: -1}
    for keys, step in ((page.RIGHT, 1), (page.LEFT, -1), ([k for k in page.DOWN if k not in dials], 7), ([k for k in page.UP if k not in dials], -7), ([0x81C, 0x81E, 0x820], 1), ([0x81D, 0x81F, 0x821], -1)):
        for n in range(count + 1 if abs(step) == 1 and keys in (page.RIGHT, page.LEFT) else 11):
            assert page.key(keys[n % len(keys)]) == 0 and page.log == ["redraw"]
            at = (at + step) % 35
            while at >= count:
                at = (at + step) % 35
            is_open(at)
            assert page.values == opened, "changed before it is chosen"
    # Out without a choice: MENU, INFO, a tap on MENU. A finger that slides off a picture, or taps beside them, changes nothing.
    for n, out in enumerate((0x83E, 0x1000000E, page.BUTTON)):
        if n:
            choose(n & 1)
            is_open(start)
            page.key(page.RIGHT[0])
        page.tap(out) if out == page.BUTTON else page.raw(out)
        is_closed(start)
        assert page.look() == rows, "the rows look as before"
    choose(0)
    x, y = page.centre(page.BOXES[5] + 1)
    for x2, y2 in (page.centre(page.BOXES[6] + 1), (20, 450)):
        page.touch(0x841, x, y)
        is_open(5)
        page.touch(0x843, x2, y2)
        page.touch(0x842, x2, y2)
        is_open(5)
        assert page.values == opened
    page.touch(0x841, 5, 100)
    page.touch(0x842, 5, 100)
    is_open(5)
    shown = page.look()  # the tabs stay away while the pictures are shown
    page.key(0x1000002B)
    is_open(5)
    assert page.look() == shown
    page.raw(0x83E)
    # Every job, by touch and by keys in turn.
    now = start
    for job in range(count):
        choose(job & 1)
        is_open(now)
        if job & 1:
            page.tap(page.BOXES[job] + 1)
        else:
            while page.box != job:
                page.key(page.RIGHT[0] if job > page.box else page.LEFT[0])
            page.key(page.SET[job >> 1 & 1])
        is_closed(job)
        now = job
    choose(0)
    page.tap(page.BOXES[start] + 1)
    is_closed(start)
    assert page.look() == rows
    # Canon closes all pages while the pictures are shown; opened again, it is the page with the rows.
    choose(0)
    assert page.raw(0x805, page.window) == 0 and page.log == ["delete"] and page.palettes == 0
    assert page.menu(0x1000000E) == 0 and page.title == "R5 mod settings, v60" and page.marked == 0
    choose(0)
    page.raw(0x83E)
    for _ in range(line):
        page.key(page.DOWN[0])
    is_closed(start)


def rom_placeholder(rom, table):
    at = table + 4 + struct.unpack_from("<I", rom, table + 4 * 0x4AB)[0]
    return rom[at + 8:at + struct.unpack_from("<I", rom, at + 4)[0]]


def check_page(rom, build, part):
    """Part 0 to 3: the jobs of one press, by dial and by picture. Part 4: the settings page, from INFO on the menu line to the last key and touch; events that are not its own go where Canon's page lets them go."""
    page = Page(rom, build)
    opened, jobs, limits = ["guide", "create", "show"], JOBS, len(LIMITS) + 1
    names = ["RATE, short press", "RATE, long press", "Trash, short press", "Trash, long press", "Subject icon", "ISO dial to Auto", "Elec. shutter 30 s", "Format keeps mod", "Flash with ES", "ES flash delay", "Low-speed rate", "Zebras", "ES up to 1/16000", "Keep bracketing on", "Star on 1st photo", "High-res: save 9", "High-res: no merge", "IBIS (camera)", "Time per photo", "Shutter past 30 s", "Zone AF width", "Zone AF height", "Zone AF on eye", "Viewfinder sensor", "Sensor / limit", "Zone eyes seen", "Focus stack", "Start before focus"]
    tab_names = ["Buttons", "Shutter", "Focus", "Stacks", "Other"]
    layout = [[0, 1, 2, 3, 5], [8, 9, 6, 12, 10, 19], [20, 21, 22, 25, 4], [26, 27, 18, 13, 14, 15, 16], [17, 11, 23, 24, 7]]
    assert sorted(sum(layout, [])) == list(range(len(names))), "every line is on one tab"
    on_tab = lambda t: [names[line] for line in layout[t]]
    assert page.menu(0x1000000E) == 0 and page.log == opened and page.palettes == 1
    first = page.look()
    check_paint(rom, first)
    assert {d[7] for d in first if d[7]} == {"R5 mod settings, v60", *page.names, *page.value, *tab_names}, "every text is drawn, no other text is"
    assert page.marked == 0 and page.menu(0x1000000E) == 0 and page.log == [], "opened twice"
    assert [page.string(i, 0x50) for i in page.TABS] == tab_names

    def is_on(t, row=0):
        drawn = page.look()
        check_paint(rom, drawn)
        assert page.tab == t and page.names == on_tab(t) and page.marked == row and page.values == (0, 0, 0, 0, 0), (page.tab, page.names, page.marked)
        assert {d[0] for d in drawn if d[1] == BORDERS[0] and d[0] in page.ROWS} == {page.ROWS[row]}, "one row has the frame"
        assert {d[0] for d in drawn} & {*page.ROWS} == {*page.ROWS[:len(layout[t])]}, "empty rows are not drawn"
    # The tabs: by the dial round both ends, by touch from every one to every other; a finger that slides off changes nothing.
    at = 0
    for keys, step in ((page.NEXT, 1), (page.BEFORE, -1)):
        for n in range(7):
            page.key(page.DOWN[0])
            assert page.key(keys[n % len(keys)]) == 0 and page.log == ["redraw"]
            at = (at + step) % 5
            is_on(at)
    for start in range(5):
        for to in range(5):
            for t in (start, to):
                x, y = page.centre(page.AREAS[t])
                assert (x, y) == page.centre(page.TABS[t]) and page.c.rd(page.object(page.AREAS[t]) + 0x14) == 144
                page.touch(0x841, x, y)
                page.touch(0x842, x, y)
                is_on(t)
            page.touch(0x841, *page.centre(page.AREAS[start]))
            page.touch(0x843, 20, 450)
            page.touch(0x842, 20, 450)
            is_on(to)
    # Every way up and down each tab, round both ends: only the frame of the selected row moves. An empty row cannot be touched.
    for t, lines in enumerate(layout):
        page.tap(page.AREAS[t])
        at = 0
        for keys, step in ((page.DOWN, 1), (page.UP, -1)):
            for n in range(2 * len(lines) + 2):
                assert page.key(keys[n % len(keys)]) == 0 and page.log
                at = (at + step) % len(lines)
                is_on(t, at)
        for item in page.ROWS[len(lines):]:
            page.tap(item)
            is_on(t, at)
    page.tap(page.AREAS[0])
    is_on(0)
    # Every line: SET, right and a tap go forward through all its values, left goes back; only its own value changes and shows.
    counts = jobs, jobs, jobs, jobs, 2, 2, 2, 2, 3, 61, limits, ZEBRAS + 1, 2, 2, 2, 3, 2, 3, 8, 2, 7, 6, 2, 8, 1, 1, 2, 11
    full = lambda line, v: (0, 0, 0, 0, stored((v + DEFAULTS[line]) % jobs, line) << 8 * line) if line < 4 else (*want(line - 4, v), 0, 0)[:5]
    want = lambda line, v: ((v, 0, 0), (v << 1, 0, 0), (v << 2, 0, 0), (v << 3, 0, 0), (v << FLASH, 0, 0), (0, 0, 0, v << 13), (0, v, 0), (0, 0, v), (0, 0, 0, v), (0, 0, 0, v << 11), (0, 0, 0, v << 19), (0, 0, 0, v << 20), (0, 0, 0, v << 22), (0, 0, 0, v << 23), (0, 0, 0, v << 25), (0, 0, 0, v << 28), (0, 0, 0, v << 1), (0, 0, 0, v << 4), (0, 0, 0, v << 10), (0, 0, 0, v << 7), (0, 0, 0), (0, 0, 0), (0, 0, 0, v << 29), (0, 0, 0))[line]
    texts = [None] * len(names)
    for t, row in ((t, row) for t, lines in enumerate(layout) for row in range(len(lines))):
        line = layout[t][row]
        count = counts[line]
        if not row and t:
            assert page.marked == 0 and page.key(page.NEXT[0]) == 0
        assert page.marked == row and page.names == on_tab(t)
        if min(line, 4) != part:
            texts[line] = {0: page.value[row]}
            page.key(page.DOWN[0])
            continue
        seen, start = {}, page.value
        for keys, step in ((page.SET, 1), (page.RIGHT, 1), (page.LEFT, -1), ("tap", 1))[line < 4:3 if line < 4 else 4]:  # SET or a tap opens the pictures there
            value = 0
            for n in range(count if line < 4 else 18 if line == 9 and keys in (page.SET, "tap") else 2 * count):  # once round the long lists, every step and the way round included
                if keys == "tap":
                    x, y = page.centre(page.ROWS[row])
                    page.touch(0x841, x, y)
                    assert page.values == full(line, value), "changed before the finger is lifted"
                    page.touch(0x842, x, y)
                else:
                    assert page.key(keys[n % len(keys)]) == 0 and page.log
                presets = [0, 5, 10, 15, 20, 30, 40, 50, 56]
                if line == 9 and keys in (page.SET, "tap"):
                    value = min((v for v in presets if v > value), default=0)
                else:
                    value = (value + step) % count
                assert page.values == full(line, value) and page.marked == row, (line, value, page.values)
                assert page.c.rd(page.c.sym["focus_bracket_state"] + FRONT) == (value if line == 27 else 0)
                assert seen.setdefault(value, page.value[row]) == page.value[row]
                assert [v for i, v in enumerate(page.value) if i != row] == [v for i, v in enumerate(start) if i != row]
                if n < count and keys == (page.RIGHT if line < 4 or line == 9 else page.SET):
                    check_paint(rom, page.look())
        assert len(set(seen.values())) == count
        if line < 4:
            check_grid(rom, page, line, row, names[line], [seen[(job - DEFAULTS[line]) % jobs] for job in range(jobs)], lambda job, line=line: full(line, (job - DEFAULTS[line]) % jobs))
        texts[line] = seen
        page.key(page.DOWN[0])
    page.key(page.NEXT[0])
    assert page.value == [texts[line][0] for line in layout[0]] and page.names == on_tab(0) and page.marked == 0
    if part < 4:
        a = [texts[part][(i - DEFAULTS[part]) % jobs] for i in range(jobs)]
        assert max(map(len, a)) <= 18 and [a[i] for i in (0, 2, 4, 7, 8, 33, 34)] == ["Subject to detect", "Off", "Shutter mode", "Next AF method", "Eye detection", "Playback", "R5 mod settings"]
        if not part:
            print("    | jobs |", ", ".join(a))
        return f"{jobs} jobs, by their picture (keys and touch) and by dial, each saved in its own place"
    assert [texts[8][i] for i in range(3)] == ["Disable", "Enable", "Enable for X2T"]
    assert [texts[9][i] for i in range(61)] == [f"{(i if i <= 50 else i - 61) / 10:+.1f} ms" if i else "0.0 ms" for i in range(61)]
    assert [[t[i] for i in sorted(t)] for t in texts[12:]] == [["Disable", "Enable"], ["Disable", "Enable"], ["Disable", "Enable"], ["Disable", "JPEG", "RAW + JPEG"], ["Disable", "Enable"], ["With lens switch", "Off", "On"], ["Canon", "1 s", "2 s", "3 s", "5 s", "8 s", "10 s", "15 s"], ["Disable", "Up to 900 s"], ["9 (Canon)", "3", "5", "7", "11", "13", "15"], ["9 (Canon)", "3", "5", "7", "11", "13"], ["Disable", "Enable"],
                                                              ["Canon", "1.25 x", "1.5 x", "2 x", "3 x", "4 x", "6 x", "8 x"], ["-"], ["0 / 0 / 0"], ["Number of shots", "A to B with RATE"], ["Disable", "1 step", *(f"{i} steps" for i in range(2, 11))]]
    assert [t[0] for t in texts[:4]] == ["Shutter mode", "Off", "Subject to detect", "R5 mod settings"]
    # The two lines that only show: numbers as Python writes them, new at any key; SET on the last starts the count again.
    state = lambda at, *v: page.c.w(page.state + at, *v) if v else page.c.rd(page.state + at)
    for now, limit in ((0, 1), (7, 10), (99, 100), (1005, 2040), (65535, 65535), (60000, 9999)):
        for inside, seen, every in ((0, 0, 1), (12, 340, 999), (999, 999, 999), (0, 100, 101)):
            state(SENSOR, now | limit << 16)
            state(EYES, inside << 20 | seen << 10 | every)
            for t, row, text in ((4, 3, f"{now} / {limit}"), (2, 3, f"{inside} / {seen} / {every}")):
                page.tap(page.AREAS[t])
                assert page.value[row] == text, page.value
                check_paint(rom, page.look())
    page.tap(page.AREAS[2])
    for _ in range(3):
        page.key(page.DOWN[0])
    for key in (page.SET[0], page.LEFT[0], page.RIGHT[0]):
        state(EYES, 5)
        page.key(key)
        assert state(EYES) == 0 and page.value[3] == "0 / 0 / 0" and page.values == (0, 0, 0, 0, 0)
    state(SENSOR, 0)
    # Closed and opened again it shows the tab it was left on, as Canon's menu does.
    page.raw(0x83E)
    assert not page.alive and page.menu(0x1000000E) == 0
    is_on(2)
    page.tap(page.AREAS[0])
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
    ours = {*page.UP, *page.DOWN, *page.LEFT, *page.RIGHT, *page.LEAVE, *page.BEFORE, *page.NEXT, *page.ROWS, *page.AREAS, page.BUTTON, 0x804, 0x805}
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
    off.tap(off.AREAS[3])
    assert off.tab == 0
    off.key(off.NEXT[0])
    assert off.tab == 1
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
    for name, seen in list(zip(names, texts))[4:]:
        print("    |", name, "|", ", ".join(seen[i] for i in sorted(seen)))
    return f"opens on Firmware only; {sum(counts[4:])} values on {len(names) - 4} lines on 5 tabs by SET, dial and touch, each saved in its own place; {passed} foreign events passed on, the rest swallowed, as Canon's page does"


def check_open(rom, build):
    """The page opened by a button: with Canon's menu, on top of it, once, and only when a button asked for it."""
    PARTS = (0xE0B16D7A, 0xE0AB00BE, 0xE09D1436, 0xE0AC642A, 0xE0A36EA0)  # what Canon's function calls to open its menu
    ERASE, opened = 0x10000014, ["guide", "create", "show"]

    def fresh(cam, log):
        for at in PARTS:
            cam.stub(at, lambda c, at=at: log.append((at, c.r[0]) if at == PARTS[-1] else at) or 0x55)
    stock, canon = Camera(rom), []
    fresh(stock, canon)
    assert stock.call(0xE0B16DA2) == 0 and canon == [*PARTS[:-1], (PARTS[-1], 0)]

    def on():
        page = Page(rom, build)
        page.started = []
        for at in PARTS:
            page.c.stub(at, lambda c, at=at: page.log.append((at, c.r[0]) if at == PARTS[-1] else at) or 0x55)
        page.c.stub(0xE0B16410, lambda c: page.started.append(tuple(c.r[:3])) or 0)
        page.c.stub(0xE07C6FB8, lambda c: 0)
        return page

    def press(page, at, held=25):
        for event, t in ((ERASE, at), (ERASE + 1, at + held)):
            page.c.w(page.state + TICKS, t & M32)
            page.c.call(page.c.sym["focus_subject_key"], event, 0)

    def menu(page, at):
        page.c.w(page.state + TICKS, at & M32)
        for a in (0x199F4 + 8, 0x199F4 + 0x10):  # Canon's caller holds the drawing
            page.c.w(a, 1)
        assert page.send(0xE0B16DA2, 0, 0, 0) == 0
        return page.log
    by_info = on()
    assert by_info.menu(0x1000000E) == 0
    want, runs = by_info.look(), 0
    for start in (0, 1000, M32 - 40):
        for wait in (0, 1, 50, 499):
            page = on()
            press(page, start)
            assert page.started == [(0x1E, ERASE, 0)] and not page.alive
            assert menu(page, start + 25 + wait) == canon + opened and page.palettes == 1 and page.look() == want, (start, wait)
            page.raw(ERASE + 1)  # the real "let go" comes to the page
            assert page.alive and page.look() == want and page.started == [(0x1E, ERASE, 0)]
            page.raw(0x83E)
            assert not page.alive and page.palettes == 0
            # The next time Canon's menu opens it is only that; so it is while the page is there already.
            page.log = []
            page.c.w(0x199F4 + 8, 0)
            page.c.w(0x199F4 + 0x10, 0)
            page.c.call(0xE0B16DA2)
            assert page.log == canon and not page.alive
            assert page.menu(0x1000000E) == 0 and page.alive
            press(page, start + 1000)
            page.log = []
            page.c.call(0xE0B16DA2)
            assert page.log == canon and page.alive
            runs += 1
    # Canon refused, and its menu is opened by hand later; a short press; another job.
    for late, held, jobs in ((500, 25, DEFAULTS), (5000, 25, DEFAULTS), (0, 24, DEFAULTS), (0, 25, (4, 2, 0, 33)), (0, 25, (4, 2, 0, 2))):
        page = on()
        page.c.w(page.state + BUTTONS, word(jobs))
        page.c.stub(0xE07D7760, lambda c: [c.w(c.r[0] + 4 * i, 0) for i in range(3)] and 0)
        page.c.stub(0xE07D773C, lambda c: 0)
        press(page, 0, held)
        page.c.w(page.state + TICKS, held + late)
        page.log = []
        page.c.call(0xE0B16DA2)
        assert page.log == canon and not page.alive, (late, held, jobs)
    # A window Canon cannot make: its menu is there all the same.
    page = Page(rom, build, refuse=5)
    log = []
    fresh(page.c, log)
    page.c.call(page.c.sym["focus_menu_ask"])
    assert menu(page, 0) == ["guide", "create"] and log == canon and not page.alive and page.palettes == 0
    return f"{runs} times on top of Canon's menu, the same page as with INFO; not without the button, not twice, not ten seconds later"


def check_star(rom, build):
    """Canon's own code writes the text with the rating of a RAW, a JPEG and a HEIF; only the first photo of a stack gets a 1, and nothing else changes."""
    SHOT, ROOM, HANDLE, JOB, FCS, BIT = 0x740000, 0x760000, 0x700000, 0x710000, 0x720000, 1 << 19

    def on(build=None):
        c = Camera(rom, build)
        c.room = 0
        c.lowest = 0x1000

        def ask(c):  # memory for the text
            c.room = c.r[0]
            c.w(c.r[2], HANDLE)
            return 0

        def copy(c):
            for i in range(c.r[2]):
                c.w(c.r[0] + i, c.byte(c.r[1] + i), 1)
            return 0

        def fill(c):  # (to, value, bytes)
            for i in range(c.r[2]):
                c.w(c.r[0] + i, c.r[1] & 255, 1)
            return 0
        c.stub(0xE07F1C14, ask)
        c.stub(0xE0809F34, lambda c: 0)
        c.stub(0xE07EA5C8, lambda c: c.r[0])
        c.stub(0xE07EA36A, lambda c: ROOM)
        c.stub(0xE07EA744, lambda c: c.room)
        c.stub(0xE07CBEDA, copy)
        c.stub(0xE07CC4FE, fill)
        return c

    def text(c, first, size):
        got = bytes(c.byte(ROOM + i) for i in range(size))
        for i in range(size + 64):
            c.ram.pop(ROOM + i, None)
        return got

    def run(c, kind, stack, number, rating=0):
        c.w(SHOT + 0x1C9C, stack)
        c.w(SHOT - 0x830, number)
        c.w(FCS + 0x10, 0x55)
        if kind == "raw":
            for a in (HANDLE + 0x100, STACK - 0x100):
                c.w(a, 0)
            assert c.call(0xE093DD14, FCS, HANDLE + 0x100, SHOT) == 0
        elif kind == "edit":  # editing in the camera: its own rating
            c.w(STACK, 1)
            c.w(STACK + 4, 0)
            c.call(0xE0A00DCA, FCS, STACK + 4, rating, SHOT, stop=(0xE0A00DCE,))
        else:
            c.w(STACK + 4, 1 if kind == "jpeg 2" else 0)
            start, stop, regs = {"jpeg": (0xE091C1E8, 0xE091C1F8, {"r4": FCS}), "heif": (0xE091F548, 0xE091F556, {"r6": FCS, "r7": 0}),
                                 "jpeg 2": (0xE091F548, 0xE091F556, {"r6": FCS, "r7": 1})}[kind]
            c.w(STACK + 4, 0)
            c.call(start, SHOT, stop=(stop,), **regs)
        assert c.r[13] == STACK and c.r[0] == 0, kind
        return c.room, text(c, 0, c.room)
    # The two words are where Canon's own functions find them.
    c = Camera(rom)
    c.stub(0xE0803ED2, lambda c: 0)
    c.w(HANDLE + 4, JOB)
    shot = c.call(0xE07FD87C, HANDLE)
    assert c.call(0xE07FD4F6, HANDLE) + 0xE0 == shot - 0x830
    stock, mod = on(), on(build)
    extras, n = mod.sym["focus_bracket_state"] + EXTRAS, 0
    for kind in ("raw", "jpeg", "heif", "jpeg 2", "edit"):
        for rating in (0, 1, 5, M32) if kind == "edit" else (0,):
            plain = run(stock, kind, 0, 0, rating)
            assert plain[1].count(b"<xmp:Rating>%d</xmp:Rating>" % signed(rating)) == 1 and 300 < plain[0] < 20000, (kind, plain[0])
            starred = plain[0], plain[1].replace(b"Rating>0<", b"Rating>1<")
            for bits in (0, BIT, BIT ^ 0xFFFFF, 0xFFFFF):
                mod.w(extras, bits)
                for stack in (0, 1, 2, M32):
                    for number in (0, 1, 2, 3, 999, M32):
                        star = bits & BIT and stack == number == 1 and kind != "edit"
                        assert run(mod, kind, stack, number, rating) == (starred if star else plain), (kind, hex(bits), stack, number)
                        n += bool(star)
            assert run(stock, kind, 1, 1, rating) == plain
    # The search never leaves the text, and changes nothing where it finds anything else.
    mod.w(extras, BIT)
    mod.w(SHOT + 0x1C9C, 1)
    mod.w(SHOT - 0x830, 1)
    for data, want in ((b"", b""), (b"<xmp:Rating>0", None), (b"<xmp:Rating>5</xmp", None), (b"<xmp:Rating>-1<", None), (b"<<xmp:<xmp:Rating>0<xmp:Rating>0<", b"<<xmp:<xmp:Rating>1<xmp:Rating>0<")):
        for i, b in enumerate(data + b"<"):
            mod.w(ROOM + i, b, 1)
        mod.call(mod.sym["focus_star_raw"], ROOM, len(data), SHOT)
        assert text(mod, 0, len(data)) == (data if want is None else want), data
    assert mod.call(mod.sym["focus_star"], 0) == 0
    return f"{n} times one star, in RAW, JPEG and HEIF, one character changed; other photos, other settings and editing in the camera byte for byte as stock"


def check_frames(rom, build):
    """Canon's own code picks the steps of a shot. With the choice a High-resolution frame gets the steps and the marks of "save all"; no other shot changes."""
    JOB, INFO, HANDLE, JPEG, RAW = 0x700000, 0x710000, 0x720000, 1 << 20, 2 << 20
    table = lambda at, n: struct.unpack_from(f"<{n}I", rom, at - BASE)
    only, every = (0xE0D4D60C, 14), (0xE0D4D5C4, 18)
    assert table(*every) == table(0xE0D4D3C0, 18) and table(*only) == table(0xE0D4D388, 14), "the same lists as HDR, which saves its frames from Canon's menu"

    def on(build=None):
        c = Camera(rom, build)
        c.lowest = 0x1000
        c.stub(0xE0B1F001, lambda c: 0)  # what Canon calls for each kind of shot
        c.stub(0xE0B1F000, lambda c: 0)
        for a in (0xA104 + 0x5C, 0xA184 + 4, 0xA204 + 0x64):
            c.w(a, 0xE0B1F001)
        # Canon registers the lists itself
        c.w(STACK, 0xE0B1F001)
        c.w(STACK + 4, 0xE0B1F001)
        c.call(0xE0802F22, only[0], 14, every[0], 18)
        return c

    def run(c, high, save, hdr=0, kind=0, flags=1, last=0):
        base = JOB + 0x3B0
        for i in range(0, 0x3000, 4):
            c.w(base + i, 0)
        for at, v in ((0x10E4, high), (0x10E8, save), (0x940, kind), (0x1D4C, flags)):
            c.w(base + at, v)
        c.w(base + 0x10CC, hdr, 1)
        c.w(STACK, last)
        c.call(0xE07F8EFC, base, JOB, INFO, 0)
        assert c.r[13] == STACK
        steps = c.rd(base + 4), c.rd(base + 0xC)
        record = {i: c.rd(base + i) for i in range(0, 0x3000, 4)}
        return steps, c.call(0xE07F8E72, base), record

    def marked(c, save):  # MULTISHOTS' own test further on: 1 = the frame goes to the card
        c.w(HANDLE + 4, JOB)
        c.stub(0xE0803ED2, lambda c: 0)
        shot = c.call(0xE07FD87C, HANDLE)
        assert shot == JOB + 0x3B0 + 0x940
        c.w(shot + 0x7A8, save)
        c.call(0xE011E37C, r4=shot, r5=shot + 0x1000, r6=0, stop=(0xE011E388,))
        return c.rd(shot + 0x13A8)
    stock, mod = on(), on(build)
    assert marked(stock, 1) == 0 and marked(stock, 0) == 1
    extras, n = mod.sym["focus_bracket_state"] + EXTRAS, 0
    alone, full = run(stock, 1, 1), run(stock, 1, 0)
    assert alone[0] != full[0] and alone[1:2] == (0,) and full[1] == 1, (alone[:2], full[:2])
    assert {alone[0][0], full[0][0]} == {only[0], every[0]} and full[0][0] == every[0] and full[0][1] == 18, (alone[:2], full[:2])
    for bits in (0, JPEG, RAW, 0xFFFFF, JPEG | 0xFFFFF, RAW | 0xFFFFF):
        mod.w(extras, bits)
        for high in (0, 1, 2):
            for save in (0, 1, 2):
                for hdr in (0, 1):
                    for kind in (0, 3, 0x14):
                        for flags in (0, 1):
                            change, last = bits >> 20 and high == save == 1, n & 1
                            assert run(mod, high, save, hdr, kind, flags, last) == run(stock, high, 0 if change else save, hdr, kind, flags, last), (hex(bits), high, save, hdr, kind)
                            n += 1
    OBJ, SETTINGS, KEPT, STORE, GLOBAL = 0x700000, 0x710000, 0x718000, 0x720000, 0x730000

    def rule(c, card, user, kept):
        """The branch of Canon's image quality rule for High-resolution on. Returns the six bytes, everything else it wrote, and the registers that live on."""
        begin, end, at, word = ((0xE03E5C84, 0xE03E5CAE, 0xC8, 0x26), (0xE03E5FE4, 0xE03E600E, 0xCE, 0x27))[card]
        for i in range(0, 0x200, 4):
            c.w(SETTINGS + i, 0xA5A5A5A5)
        for i, v in enumerate(user):
            c.w(SETTINGS + at + i, v, 1)
            c.w(KEPT + i, 0, 1)
        c.w(OBJ + 0x3534, SETTINGS)
        c.w(0x1267C + 8, 1)
        c.w(0x1267C + 4, STORE)
        c.w(STORE + 0x304, 0)
        c.w(STORE + 0x28C0 + 4 * word, kept)
        c.call(begin, SETTINGS, r4=OBJ + 0x3000, r5=OBJ, r6=KEPT, r7=0, r8=3, stop=(end,))
        assert c.r[13] == STACK
        rest = {i: c.byte(SETTINGS + i) for i in range(0x200) if not at <= i < at + 6}
        return bytes(c.byte(SETTINGS + at + i) for i in range(6)), (rest, bytes(c.byte(KEPT + i) for i in range(6)), c.rd(STORE + 0x28C0 + 4 * word), c.r[4:12])
    copy = lambda c: c.stub(0xE080A04C, lambda c: [c.w(c.r[0] + i, c.byte(c.r[1] + i), 1) for i in range(c.r[2])] and c.r[0])  # ARM code
    copy(stock), copy(mod)
    m = 0
    for bits in (0, JPEG, RAW, 0xFFFFF, JPEG | 0xFFFFF, RAW | 0xFFFFF):
        mod.w(extras, bits)
        for card in (0, 1):
            for kept in (0, 1):
                for user in ((0, 6, 3, 3, 0, 3), (0, 7, 3, 4, 0, 3), (2, 1, 4, 4, 0, 3), (0, 9, 3, 3, 1, 4)):
                    (was, a), (now, b) = rule(stock, card, user, kept), rule(mod, card, user, kept)
                    assert was == bytes((0, 1, 3)) + bytes(user[3:]) and a == b, (card, was, a, b)
                    assert now == (bytes((0, 7)) + was[2:] if bits >> 20 == 2 else was), (hex(bits), card, now)
                    m += 1

    def types(form, raw, cards, merged):
        """Canon's words for the files of a shot; merged: after Canon's own routine for the merged photo has changed the formats."""
        c = Camera(rom)
        copy(c)
        c.w(0x54E8 + 0x40, GLOBAL)
        c.w(GLOBAL + 0xB4, cards[0])
        c.w(GLOBAL + 0xBC, cards[1])
        for i in range(2):
            c.w(OBJ + 0x30 + 4 * i, form)
            c.w(OBJ + 0x3C + 4 * i, 3)
            c.w(OBJ + 0x48 + 4 * i, raw)
            c.w(OBJ + 0x60 + 4 * i, 1)
        if merged:
            c.call(0xE011ED86, r4=OBJ, stop=(0xE011EE24,))
        c.call(0xE058B782, OBJ)
        return [c.rd(OBJ + i) for i in range(0xD00, 0xD30, 4)]
    for cards in ((1, 0), (2, 0), (1, 1), (2, 1), (1, 2), (2, 2)):
        for raw in (3, 4):
            jpeg, both = types(1, raw, cards, 0), types(7, raw, cards, 0)
            assert jpeg[0] and not jpeg[0] & 0xF00000 and both[0] & 0xF00000 and both[0] & ~0xF00000 == jpeg[0] and both[1] == jpeg[1] == 0, (cards, raw, jpeg, both)
            assert types(7, raw, cards, 1) == types(1, raw, cards, 1) == jpeg, (cards, raw)
    return f"{n} kinds of shot: a frame gets Canon's {every[1]} steps instead of {only[1]} and goes to the card; {m} settings: RAW and JPEG only if chosen; the merged photo stays the same JPEG; everything else as stock"


def check_no_merge(rom, build):
    """Canon's own code makes the job that merges the frames, runs its steps and throws it away. Without merging nothing of it may stay behind and the camera must be unlocked once."""
    BOX, WAIT, DATA_, STAGE = 0x700000, 0x720000, 0x730000, 0x740000
    MAIN, STEPS = 0xA084, struct.unpack_from("<56I", rom, 0xE0D4D644 - BASE)
    keep = [*range(MAIN + 0x1C, MAIN + 0x44, 4), MAIN + 0x50, MAIN + 0x54]

    def run(build, bits, cards, high, others):
        c, log = Camera(rom, build), []
        c.lowest = 0x1000
        if build:
            c.w(c.sym["focus_bracket_state"] + EXTRAS, bits)
        copy = lambda c: [c.w(c.r[0] + i, v, 1) for i, v in enumerate([c.byte(c.r[1] + i) for i in range(c.r[2])])] and c.r[0]
        note = lambda name, value=0, n=3: lambda c: log.append((name, *c.r[:n])) or value
        def trace(c):
            assert c.r[1] != 6, f"Canon logs an error at {c.r[14]:#x}"
            return 0
        def give(c):  # a container; its address goes to the caller
            c.w(c.r[2], WAIT)
            return 0
        def divide(c):  # ARM code: the rest in r1
            whole, c.r[1] = divmod(c.r[0], c.r[1])
            return whole
        for at, fn in ((0xE080A04C, copy), (0xE0726BCC, divide), (0xE080A2D4, trace), (0xE07E796A, give), (0xE0809F34, lambda c: 0), (0xE07E7A5C, lambda c: BOX), (0xE07F0078, lambda c: DATA_),
                       (0xE07F9530, lambda c: c.w(c.r[0] + 0x28CC, WAIT + 4) or 0), (0xE0803F04, lambda c: 0), (0xE0803EFC, lambda c: 0), (0xE07F2098, lambda c: 0), (0xE07F24C0, lambda c: 0),
                       (0xE04F9620, note("awake", n=1)), (0xE04F96B2, note("sleep", n=1)), (0xE058B910, lambda c: 0), (0xE058BB16, lambda c: 0), (0xE058BAF8, lambda c: 0),
                       (0xE0970C78, lambda c: log.append(("no file",)) or c.w(c.r[2] + 0x26F8, WAIT + 8) or 0), (0xE0970B5E, lambda c: log.append(("file",)) or c.w(BOX + 0x3C4, 1 << 30) or 0), (0xE0970CF6, note("give room back", n=1)),
                       (0xE07F86B2, note("number", n=0)), (0xE07F7E60, lambda c: 0), (0xE07F0148, lambda c: 0), (0xE07F01AE, lambda c: 0x19), (0xE07F00C0, note("list", n=1)), (0xE07E79C8, note("free", n=1)),
                       (0xE07E4268, lambda c: 0), (0xE0A28DC0, lambda c: 0), (0xE0A28E00, lambda c: 0), (0xE07F1C10, lambda c: log.append(("buffer",)) or 0), (0xE07F1C0C, lambda c: 0),
                       (0xE0802B52, lambda c: 0), (0xE0802B8A, lambda c: 0), (0xE07F1DC4, lambda c: 0), (0xE07ECC7E, note("wait", n=4)), (0xE010E080, note("request")), (0xE081822C, lambda c: 0)):
            c.stub(at, fn)
        # Canon registers the list and what to call itself; the last frame's record and settings are the merge's
        c.call(0xE0802F48, 0xE0D4D644, 56, 0xE011EEAB, 0xE011F1D9)
        for at, v in ((MAIN + 0x40, WAIT + 12), (MAIN + 0x4C, WAIT + 16), (0x131D4, STAGE), (0x131D8, DATA_ + 0x1000), (0x131DC, DATA_ + 0x2000), (0x131E0, DATA_ + 0x3000),
                      (0x131F4, DATA_ + 0x6000), (0x131F8, DATA_ + 0x7000), (STAGE + 0xC, 1), (MAIN + 0x8C, 0x3010), (MAIN + 0x14, DATA_ + 0x8000)):
            c.w(at, v)
        shot = DATA_ + 0x3000
        for at, v in ((0, 3), (0x30, 7), (0x34, 7), (0x38, 1), (0x60, cards[0]), (0x64, cards[1]), (0x74, cards[0] | cards[1]), (0x7A4, high), (0xD00, 1), (0xD20, 1)):
            c.w(shot + at, v)
        for i, v in enumerate(others):  # jobs, developing, on their way to card 1 and to the PC, not written yet
            c.w(MAIN + 0x24 + 4 * i, v)
        c.w(MAIN + 0x50, 0x14 if any(others) else 0)
        before = [c.rd(a) for a in keep]
        assert c.call(0xE08030FA, 5) == BOX, "no job"
        job = BOX + 0x3B0
        made = c.rd(job + 4), c.rd(job + 0xC), c.rd(job + 0x12C)
        return c, log, before, job, made

    def names(log):
        return [e[0] for e in log]
    done = 0
    for bits in (0, 1 << 20, 2 << 20, 1 << 22, 5 << 20, 6 << 20, 5 << 20 | 0xFFFFF):
        for cards in ((1, 0), (0, 1), (1, 1)):
            for high in (1, 2):
                for others in ((0, 0, 0, 0, 0, 0), (2, 0, 1, 2, 0, 2)):
                    stock = run(None, 0, cards, high, others)
                    assert stock[4] == (0xE0D4D644, 56, 0) and "file" in names(stock[1]) and "number" in names(stock[1]), (stock[4], stock[1])
                    c, log, before, job, made = run(build, bits, cards, high, others)
                    if not (bits >> 22 and bits >> 20 & 3 and high == 1):
                        assert made == stock[4] and log == stock[1] and [c.rd(a) for a in keep] == [stock[0].rd(a) for a in keep], (hex(bits), cards, high)
                        assert all(c.rd(job + i) == stock[0].rd(job + i) for i in range(0, 0x2C60, 4))
                        done += 1
                        continue
                    steps = [c.rd(made[0] + 4 * i) for i in range(made[1])]
                    assert made[1:] == (3, 1) and steps[:2] == [STEPS[0], STEPS[49]] and STEPS[0] == 0xE011ECC9 and STEPS[49] == 0xE07FAAC1, [hex(s) for s in steps]
                    assert "file" not in names(log) and "number" not in names(log) and names(log).count("no file") == 1, log
                    assert c.rd(MAIN + 0x24) == before[2] + 1 and c.rd(MAIN + 0x2C) == before[4] + 1
                    del log[:]
                    c.call(0xE07FA46C, BOX, 0x35)
                    assert log == [("wait", 1, STAGE, 2, BOX)], log  # Canon's own wait for the nine frames, and nothing else yet
                    del log[:]
                    c.call(0xE07FA46C, BOX, 0x35)  # what it does when the last frame is on the card
                    after = [c.rd(a) for a in keep]
                    assert after[0] == after[1] == before[0] + 1 and after[2:] == before[2:], ([hex(v) for v in before], [hex(v) for v in after])
                    assert [e for e in log if e[0] == "request"] == [("request", 0, 0, 4)] and names(log).count("give room back") == 1, log
                    assert ("free", WAIT) in log and ("free", WAIT + 4) in log and "buffer" not in names(log) and log[-1][0] == "request", log
                    done += 1
    return f"{done} merges: left out only if chosen and the frames are saved; Canon's wait stays, no file and no number, every count back, one unlock"


def check_body(rom, build):
    """The camera's stabiliser on Canon's own event handler: the lens's switch, live view, mode dial, IS mode, High-resolution and what the lens is, in random order."""
    WAY, EVENT, VALUE = 0x108288, 0x700000, 0x701000
    SWITCH, VIEW, MODE_DIAL, STILL, HIGH = 0x80040049, 0x80050022, 0x80000001, 0x80020089, 0x800000E1

    def camera(build, choice, lens):
        c = Camera(rom, build)
        c.told = []
        for at in (0xE048854C, 0xE04F1654, 0xE0482EC6, 0xE04FB5CC, 0xE04FB306, 0xE07F2574, 0xE080966C, 0xE0231C46, 0xE07F74C8, 0xE06FF5CA, 0xE04FC6C2):
            c.stub(at, lambda c: 0)
        c.stub(0xE04F1654, lambda c: c.told.append(tuple(c.r[:3])) or 0)  # to the lens
        if build:
            c.w(c.sym["focus_bracket_state"] + EXTRAS, choice << 23 | 0x5B)
        own, never, there, works_with = lens
        for at, v, n in ((0x576C, own, 4), (0x56EC, never, 1), (0x5798, there, 4), (0x57A8, works_with, 4), (0x1082C0, own, 1), (0x1082C1, 3 if own else 0, 1), (0x1082A0, own, 4), (0x1082A4, 1, 4),
                         (0x56EE, 1, 1), (0x56E7, 1, 1), (0x6670, 1, 1), (0x5730, 0x702000, 4)):
            c.w(at, v, n)
        return c

    def send(c, event, value):
        for i in range(0, 0x60, 4):
            c.w(VALUE + i, value if i in (0, 0x4C) else 0)
        c.w(EVENT, event)
        c.w(EVENT + 4, VALUE)
        c.told.clear()
        c.call(0xE06FB664, 0, 0, EVENT)
    random_, seen, off, steps = random.Random(23), {}, set(), 0
    for lens in ((1, 0, 1, 1), (1, 0, 1, 0), (0, 0, 1, 0), (0, 1, 1, 0), (1, 1, 1, 0), (0, 0, 0, 0)):
        for round_ in range(3):
            stock, switch_on = camera(None, 0, lens), camera(None, 0, lens)
            switch_on.w(0x56EE, 0, 1)
            mods = [camera(build, choice, lens) for choice in range(3)]
            events = [(STILL, 1), (VIEW, 0), (SWITCH, 0), (SWITCH, 1), (VIEW, 1), (VIEW, 0)]
            events += [random_.choice(((SWITCH, 0), (SWITCH, 1), (SWITCH, 1), (VIEW, 0), (VIEW, 0), (VIEW, 1), (MODE_DIAL, 4), (MODE_DIAL, 3), (STILL, 0), (STILL, 1), (HIGH, 0), (HIGH, 1))) for _ in range(30)]
            view = dial = high = 0
            for event, value in events:
                dial, high = value if event == MODE_DIAL else dial, value if event == HIGH else high
                view = value if event == VIEW else view
                for c in (stock, *mods):
                    send(c, event, value)
                send(switch_on, event, 0 if event == SWITCH else value)
                mode = [c.byte(0x56E7) for c in (stock, *mods)]
                assert all(c.byte(0x6670) == m for c, m in zip((stock, *mods), mode)), "the driver has the same mode"
                assert mode[1] == mode[0] and mods[0].told == stock.told, "as stock"
                assert mode[2] == 1
                if event == SWITCH and view != 1 and (dial == 4 or high or not lens[2]):  # Canon's own reasons for off, in every choice
                    assert mode == [1, 1, 1, 1], (lens, dial, high, mode)
                    off.add("bulb" if dial == 4 else "High-resolution" if high else "no lens")
                # On: what Canon does with the lens's switch on, unless live view is closed or the lens never has IS
                follow = stock if lens[1] else switch_on
                assert mode[3] == follow.byte(0x56E7) or view == 1 and mode[3] == 1, (lens, hex(event), value, mode)
                # The way the camera and the lens share the work is Canon's own for the real switch, whatever is chosen
                assert all([c.rd(a) for a in (WAY, WAY + 0x20, WAY + 0x44, 0x5768)] == [stock.rd(a) for a in (WAY, WAY + 0x20, WAY + 0x44, 0x5768)] for c in mods)
                seen.setdefault((lens[0], stock.rd(0x5768)), set()).add(tuple(mode))
                steps += 1
    assert seen[1, 1] >= {(2, 2, 1, 2)} and seen[1, 0] >= {(1, 1, 1, 2)}, seen  # lens only, camera only
    assert len(off) == 3, off
    return f"{steps} events: with the lens as stock, off and on; bulb, High-resolution, no lens and a closed live view stay off; the lens is told what Canon tells it"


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
                         ("focus_fast_limit", [("1/16000", check_fast, ())]),
                         ("focus_zone", [("AF zone", check_zone, ())]),
                         ("focus_zone_eye", [("eye in the zone", check_eye, ())]),
                         ("focus_stack_chosen", [("bracketing over power-off", check_keep, ())]),
                         ("focus_zone_shown", [("point on the screen", check_shown, ())]),
                         ("focus_sensor_step", [("eye sensor", check_sensor, ())]),
                         ("focus_flash_on", [("flash with the electronic shutter", check_flash, ())]),
                         ("focus_star", [("star on the first photo", check_star, ())]),
                         ("focus_frames", [("frames of a High-resolution shot", check_frames, ()), ("shot without a merge", check_no_merge, ())]),
                         ("focus_far_reached", [("A to B", check_far, ()), *((f"A to B, number of photos, {name}", check_far, (i,)) for i, name in enumerate(("mechanical", "1st curtain", "electronic"), 1)), ("start before the focus", check_front, ()), ("time per photo", check_time, ())]),
                         ("focus_bulb_dial", [("past 30 s", check_bulb, ())]),
                         ("focus_body", [("stabiliser in the camera", check_body, ())]),
                         ("focus_menu_shown", [("settings page by a button", check_open, ())]),
                         ("focus_format", [("format card", check_format, ())]),
                         ("focus_subject_key", [("subject button", check_subject, ()), ("short and long presses", check_presses, ()), ("A by the RATE button", check_mark, ()), ("subject icon", check_icon, ()),
                                                ("icon place", check_icon_place, ()), ("ISO dial", check_iso, ())]),
                         ("focus_shutter_icon", [("shutter icons", check_shutter_icon, ())]),
                         ("focus_menu_info", [("settings page", check_page, (4,)), *((f"settings page: {name} press", check_page, (i,)) for i, name in enumerate(("RATE, short", "RATE, long", "trash, short", "trash, long"))), ("switched off: ISO", check_iso, (1,)),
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
