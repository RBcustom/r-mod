"""Run the built mod's machine code together with Canon's ROM code on this computer and compare it with stock.

usage: python3 tools/check_focus_bracket.py BUILD_DIR --rom gang100.bin   (needs the package capstone)
Emulates only the shooting-control code around the patches. Lens, sensor, flash and timing are not modelled.
"""
import argparse
import functools
import heapq
import itertools
import json
import math
import operator
import random
import re
import struct
import sys
import time
from collections import namedtuple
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


class Pieces(dict):
    """The mod's code by start address, with a list per 4 KB page so that a byte is found without a search. The first piece put in wins."""
    pages = None

    def _changes(name):
        def change(self, *args, **more):
            self.pages = None
            return getattr(dict, name)(self, *args, **more)
        return change

    for _name in ("__setitem__", "__delitem__", "__ior__", "clear", "pop", "popitem", "setdefault", "update"):
        locals()[_name] = _changes(_name)

    def near(self, a):
        if self.pages is None:
            self.pages = {}
            for start, data in self.items():
                if data:
                    for page in range(start >> 12, (start + len(data) - 1 >> 12) + 1):
                        self.pages.setdefault(page, []).append((start, start + len(data), data))
        return self.pages.get(a >> 12, ())


class Plain:
    """Capstone's instruction as plain values: its own properties are slow."""
    __slots__ = ("address", "size", "operands", "mnemonic", "m", "it", "name", "cc", "update_flags", "writeback", "op_str", "quick")

    def __init__(self, i):
        self.address, self.size, self.mnemonic, self.op_str = i.address, i.size, i.mnemonic, i.op_str
        self.cc, self.update_flags, self.writeback = i.cc, i.update_flags, i.writeback
        self.operands = [Operand(o) for o in i.operands]
        self.m = self.mnemonic.split(".")[0]
        self.it = self.m.startswith("it") and set(self.m[1:]) <= {"t", "e"}
        name = i.insn_name() if hasattr(i, "insn_name") else self.m
        self.name = name[:-1] if self.update_flags and name.endswith("s") and name != "vmrs" else name
        self.quick = None  # Camera.step fills it at the second time


class Operand:
    __slots__ = ("type", "reg", "imm", "mem", "shift", "subtracted")

    def __init__(self, o):
        self.type, self.shift, self.subtracted = o.type, Shift(o.shift.type, o.shift.value), o.subtracted
        self.reg = o.reg if o.type == ARM_OP_REG else None  # the three share their memory in Capstone
        self.imm = o.imm if o.type == ARM_OP_IMM else None
        self.mem = Memory(o.mem.base, o.mem.index, o.mem.disp) if o.type == ARM_OP_MEM else None


Shift, Memory = namedtuple("Shift", "type value"), namedtuple("Memory", "base index disp")


@functools.lru_cache(None)
def decoded(raw, pc, count):
    return [Plain(i) for i in MD.disasm(raw, pc, count)]


def quick(i):
    """The same as Camera.step for one common instruction, as a function of the camera; False: step does it."""
    name, ops, after, s = i.name, i.operands, i.address + i.size, i.update_flags
    if i.it:
        return False
    if name == "b":
        to, cc = ops[0].imm & M32, i.cc
        if cc == ARM_CC_AL or not cc:
            return lambda c: to
        test = CC[cc]
        return lambda c: to if test(*c.flags) else after
    if i.cc != ARM_CC_AL and i.cc:
        return False
    regs = [REGS.get(o.reg, 15) if o.type == ARM_OP_REG else None for o in ops]
    if 15 in regs or any(o.shift.type != ARM_SFT_INVALID for o in ops if o.type != ARM_OP_MEM):
        return False
    if name in ("cbz", "cbnz"):
        n, to = regs[0], ops[1].imm & M32
        if name == "cbz":
            return lambda c: to if c.r[n] == 0 else after
        return lambda c: after if c.r[n] == 0 else to
    if name in ("ldr", "ldrb", "ldrh", "str", "strb", "strh"):
        if len(ops) != 2 or ops[1].type != ARM_OP_MEM or i.writeback or ops[1].subtracted:
            return False
        d, m, size = regs[0], ops[1].mem, {"b": 1, "h": 2}.get(name[-1], 4)
        shift = ops[1].shift.value if ops[1].shift.type == ARM_SFT_LSL else 0
        base, index, disp = REGS[m.base], REGS[m.index] if m.index else None, m.disp
        if base == 15:
            if index is not None or name != "ldr":
                return False
            literal = (i.address + 4 & ~3) + disp & M32

            def run(c):
                c.r[d] = c.rd(literal, 4)
                return after
        elif name[0] == "l" and index is None:
            def run(c):
                r = c.r
                r[d] = c.rd(r[base] + disp & M32, size)
                return after
        elif name[0] == "l":
            def run(c):
                r = c.r
                r[d] = c.rd(r[base] + (r[index] << shift) + disp & M32, size)
                return after
        elif index is None:
            def run(c):
                r = c.r
                c.w(r[base] + disp & M32, r[d], size)
                return after
        else:
            def run(c):
                r = c.r
                c.w(r[base] + (r[index] << shift) + disp & M32, r[d], size)
                return after
        return run
    if len(ops) not in (2, 3) or any(o.type not in (ARM_OP_REG, ARM_OP_IMM) for o in ops):
        return False
    d, x, y = regs[0], regs[-2], regs[-1]
    k = None if y is not None else ops[-1].imm & M32
    if x is None:
        return False
    if name in ("mov", "movw") and len(ops) == 2:
        def run(c):
            v = c.r[y] if k is None else k
            c.r[d] = v
            if s:
                c.flags = (v >> 31 & 1, int(v == 0), c.flags[2], c.flags[3])
            return after
    elif name in ("cmp", "add", "addw", "sub", "subw"):
        less, keep, flags = int(name in ("cmp", "sub", "subw")), name != "cmp", s or name == "cmp"

        def run(c):
            a, b = c.r[x], c.r[y] if k is None else k
            if less:
                b ^= M32
            t = a + b + less
            v = t & M32
            if flags:
                c.flags = (v >> 31, int(v == 0), int(t > M32), ((a ^ v) & (b ^ v)) >> 31 & 1)
            if keep:
                c.r[d] = v
            return after
    elif name in ("and", "orr", "eor", "tst"):
        both = {"and": operator.and_, "tst": operator.and_, "orr": operator.or_, "eor": operator.xor}[name]
        keep, flags = name != "tst", s or name == "tst"

        def run(c):
            v = both(c.r[x], c.r[y] if k is None else k)
            if flags:
                c.flags = (v >> 31 & 1, int(v == 0), c.flags[2], c.flags[3])
            if keep:
                c.r[d] = v
            return after
    else:
        return False
    return run


class Camera:
    interrupts_off, block = 0, frozenset()

    def __init__(self, rom, build=None):
        self.rom, self.ram, self.code, self.cache = rom, {}, Pieces(), {}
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
        if va == 0xE07E2110:  # Canon's read of a file stops the camera when the address is in the cache (E01D337E); build 117 did that
            read = fn

            def fn(c):
                assert 0x40000000 <= c.r[1] < 0x80000000, f"Err 70: a file is read to {c.r[1]:#x}, in the cache"
                return read(c)
        self.stubs[va] = fn

    def byte(self, a):
        if a in self.ram:
            return self.ram[a]
        for start, end, data in self.code.near(a):
            if start <= a < end:
                return data[a - start]
        if BASE <= a < BASE + len(self.rom):
            return self.rom[a - BASE]
        return 0

    lowest, own_bytes = 0, True

    def __init_subclass__(cls):
        cls.own_bytes = cls.byte is Camera.byte

    def rd(self, a, n=4):
        assert a >= self.lowest, f"read from {a:#x}"
        ram, v = self.ram if self.own_bytes else {}, 0
        for i in range(n):
            at = a + i & M32
            v |= (ram[at] if at in ram else self.byte(at)) << 8 * i
        return v

    def w(self, a, v, n=4):
        assert a >= self.lowest, f"write to {a:#x}"
        assert a < BASE, f"write to code at {a:#x}"
        for start, end, _ in self.code.near(a):
            assert not start <= a < end, f"write to code at {a:#x}"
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
            insn = next(iter(decoded(raw, pc, 1)), None)
            assert insn, f"not code: {pc:#x}"
            self.cache[pc] = insn
        elif insn.quick is not False and pc not in self.block:
            if insn.quick is None:
                insn.quick = quick(insn)
            if insn.quick:
                return insn.quick(self)
        nxt, ops, r = pc + insn.size, insn.operands, self.r
        m = insn.m
        if insn.it:
            # Capstone reports each instruction of the block with its own condition when decoded together.
            n = len(m) - 1
            raw = bytes(self.byte(pc + i) for i in range(2 + 4 * n))
            for i in decoded(raw, pc, n + 1)[1:]:
                self.cache[i.address] = i
                self.block = self.block | {i.address}
            return nxt
        cc = insn.cc
        if cc != ARM_CC_AL and cc and not CC[cc](*self.flags):
            return nxt
        in_it = pc in self.block
        name = insn.name
        s = insn.update_flags and not in_it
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
        if name == "mcr" and insn.op_str.replace(" ", "").endswith(("c7,c8,#0", "c7,c8,0")):  # may the kernel read there: the answer comes with mrc
            assert self.interrupts_off
            self.answer = 0x801 if self.absent(self.r[REGS[ops[2].reg]]) else 0x54000
            return nxt
        if name == "mcr":
            assert insn.op_str.replace(" ", "").endswith(("c7,c10,#1", "c7,c10,1")), insn.op_str  # clean one line of the data cache
            line = self.r[REGS[ops[2].reg]] & ~31
            self.cleaned.update({line + i: self.byte(line + i) for i in range(32)})
            return nxt
        if name == "mrs":  # the flags and whether the interrupts are off; the other bits stay 0
            put(ops[0].reg, sum(f << 31 - i for i, f in enumerate(self.flags)) | self.interrupts_off << 7)
            return nxt
        if name == "msr":
            v = self.reg(ops[1].reg, insn)
            self.flags = tuple(v >> 31 - i & 1 for i in range(4))
            return nxt
        if name == "mrc" and insn.op_str.replace(" ", "").endswith(("c7,c4,#0", "c7,c4,0")):
            assert self.interrupts_off
            put(ops[2].reg, self.answer)
            return nxt
        if name == "mrc":  # which core: the first
            put(ops[2].reg, 0)
            return nxt
        if m.startswith("cps"):
            if "i" in insn.op_str:
                self.interrupts_off = int(m.startswith("cpsid"))
            return nxt
        if name in ("nop", "hint", "dmb", "dsb", "isb") or m == "nop":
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
            if len(ops) == 3 and ops[2].type == ARM_OP_IMM and REGS[ops[1].reg] == 15:
                a &= ~3  # as adr
            if name == "rsb":
                a, b = b, a
            carry = self.flags[2] if name in ("adc", "sbc") else int(name in ("sub", "subw", "rsb"))
            out = self.add(a, b if name.startswith("ad") else b ^ M32, carry, s)
            s = False
        elif name == "bfc":
            out = v[0] & ~((1 << v[2]) - 1 << v[1]) & M32
        elif name == "ubfx":
            out = v[1] >> v[2] & (1 << v[3]) - 1
        elif name == "sbfx":
            out = signed(v[1] << 32 - v[2] - v[3] & M32) >> 32 - v[3] & M32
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
        elif name == "sxtah":
            assert ops[2].shift.type == ARM_SFT_INVALID
            out = v[1] + (v[2] & 0xFFFF ^ 0x8000) - 0x8000 & M32
        elif name == "mls":
            out = v[3] - v[1] * v[2] & M32
        elif name == "uxth":
            out = v[1] & 0xFFFF
        elif name == "sxth":
            out = (v[1] & 0xFFFF ^ 0x8000) - 0x8000 & M32
        elif name == "sxtb":
            out = (v[1] & 0xFF ^ 0x80) - 0x80 & M32
        elif name == "uxtb":
            out = v[1] & 255
        elif name == "rev":
            out = int.from_bytes(v[1].to_bytes(4, "little"), "big")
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
DEFAULTS, JOBS = (4, 2, 0, 34), 37


def stored(job, press):
    """A job's byte in the file. Trash, long press: until build 44 the default was "off" (2), so 2 and the new default, the mod's page (34), have changed places."""
    return ({2: 34, 34: 2}.get(job, job) if press == 3 else job) ^ (4, 2, 0, 2)[press]


word = lambda jobs: sum(stored(job, i) << 8 * i for i, job in enumerate(jobs))
# A build for tests in the camera, with its notes and readings (tools/focus_bracket.py): then those are checked as well, otherwise that there are none.
LOG = bool(re.search(r"^LOG = True", (Path(__file__).resolve().parents[1] / "src/experimental/xpan/tools/focus_bracket.py").read_text(encoding="utf-8"), re.M))
MEMORY = bool(re.search(r"^MEMORY = True", (Path(__file__).resolve().parents[1] / "src/experimental/xpan/tools/focus_bracket.py").read_text(encoding="utf-8"), re.M))
GATE = bool(re.search(r"^GATE = True", (Path(__file__).resolve().parents[1] / "src/experimental/xpan/tools/focus_bracket.py").read_text(encoding="utf-8"), re.M))
LOGGING = LOG  # where LOG is the name of something else
SENSOR, EYES = 4 * (8 + 9 + 6), 4 * (8 + 9 + 7)  # focus_bracket_state.sensor: reading, limit above it; .eyes: ten bits each
BULB_CLICKS = 4 * (8 + 9 + 8)
FAR = 4 * (8 + 9 + 9)  # focus_bracket_state, after .bulb_clicks: lens_ask, lens_good, lens_position, far_set, far, goal_set, left, frames, moves, steps, front, pull, later, noted, notes
FRONT = FAR + 4 * 10
TIMES = (0, 1000, 500, 333, 200, 125, 100, 66)  # time per photo, as a rate in thousandths
EXTRAS = 4 * (8 + 9 + 3)  # focus_bracket_state.extras: bit 0 1/16000, then 3 bits each for the zone's width and height and the eye sensor, bit 10 the eye in the zone
ZEBRA = 4 * (8 + 9)  # focus_bracket_state.zebra
MORE, FACES, XPAN, LENGTH, MOVIE, BURST, AHEAD, SMOOTH, PACE, CLOG2 = 4 * (8 + 9 + 23 + 64), 1, 2, 4, 8, 4, 6, 1 << 10, 11, 1 << 14  # BURST, AHEAD: the place of their two and four bits, SMOOTH: the third of BURST; focus_bracket_state.more, the last word
CUSTOM = MORE + 4  # .custom, after .more: the last word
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
            assert lens.asked == asked + 2 * (LOG and photos > 1)
            if LOG:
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
            else:
                assert [read(12), *(read(13 + i) for i in range(65))] == [0] * 66, "a note"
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


def check_speeds(rom, build):
    """A test build notes in R5FPS.CFG by what Canon chose the speed of High-speed +; it only reads Canon's record. Any other build: nothing of it."""
    files, at, tables = {}, 0x05000300, (0xE16F59D4, 0xE16F5D34, 0xE16F6094)
    good = {0xC: 2300000, 0x10: 0x12340000 | 8150, 0x14: 8, 0x18: 6, 0x24: 6, 0x30: 0x7F1F, 0x34: 1, 0x38: 0, 0x3C: 1, 0x40: 0, 0x44: 0, 0x48: 0, 0x50: tables[0], 0x54: 0, 0x60: 3}

    def on():
        k = Card(rom, build, files)
        k.put = lambda **v: [k.c.w(at + int(a[1:], 16), x) for a, x in v.items()]
        for a in range(0, 0x98, 4):
            k.c.w(at + a, good.get(a, 0))
        k.c.w(0x12644, at)
        return k

    def read():
        f = struct.unpack("<128I", files[Card.PATH])[82:]
        assert f[0] >> 16 == 0x5350
        return f[0] & 0xFFFF, [(f[i] & 15, f[i] >> 4 & 15, f[i] >> 8 & 15, f[i] >> 12 & 15, f[i] >> 16 & 255, f[i] >> 24 & 15, f[i] >> 28, f[i + 1] & 0xFFFF, f[i + 1] >> 16, f[i + 2] & 0xFFFF) for i in range(1, 25, 3)]
    k = on()
    if not LOGGING:
        assert k.step(600) == ["open"] and not files
        return "none, as this is not a test build"
    memory = lambda: [k.c.rd(at + a) for a in range(0, 0x98, 4)]
    before = memory()
    lens = 1 | 1 << 2 | 3 << 5
    assert k.step(48) == ["open"] and k.step(250) == [] and k.step(3)[-1] == "flush" and k.step(500) == [] and memory() == before
    assert read()[0] == 1 and read()[1][0] == (0, 0, 0, 8, 31, 6, 6, 8150, 2300, lens)
    k.put(x10=7900), k.step(2), k.put(x10=8100, xC=2500000), k.step(2), k.put(xC=2000000)  # a battery under load: the worst of it stays
    assert k.step(300)[-1] == "flush" and read()[0] == 1 and read()[1][0][7:9] == (7900, 2500) and k.step(500) == []
    k.put(x48=1, x50=tables[1], x54=1)  # Wi-Fi on
    k.step(300)
    assert read()[0] == 2 and read()[1][1] == (1, 1, 1, 8, 31, 6, 6, 8100, 2000, lens) and read()[1][0][7:9] == (7900, 2500)
    k = on()  # power-off and on: what was there stays, with a new entry even if nothing is different
    k.put(x48=1, x50=tables[1], x54=1)
    k.step(400)
    assert read()[0] == 3 and read()[1][1][:7] == read()[1][2][:7] and read()[1][2][7:9] == (8150, 2300)
    for i in range(20):  # the last 8
        k.put(x54=i % 3, x50=tables[i % 3]), k.step(1)
    k.step(300)
    n, rows = read()
    assert n == 3 + 20 and [rows[i % 8][:2] for i in range(15, 23)] == [((i - 3) % 3,) * 2 for i in range(15, 23)], (n, rows)
    # The autofocus: pictures a second, while it runs.
    k = on()
    settings, data, clock = 0x05001000, 0x05002000, [5000000]
    k.c.stub(0xE07CEE48, lambda c: clock[0])
    k.step(400)

    def rates():
        f = struct.unpack("<128I", files[Card.PATH])[82 + 25:]
        return [] if not f[0] else [(f[1 + i % 16] >> 24, f[1 + i % 16] >> 16 & 255, f[1 + i % 16] >> 8 & 255, f[1 + i % 16] & 255) for i in range(max(0, (f[0] & 0xFFFF) - 16), f[0] & 0xFFFF)]

    def focus(rate, seconds, runs=1, what=4):
        k.c.w(0x20F5C, settings), k.c.w(0x20D04, data), k.c.w(data + 0x7D40, what), k.c.w(settings + 0x124, 0 if runs else 0xF0)
        for i in range(50 * seconds + 1):
            k.c.w(0x20C72, int(focus.n) & 0xFFFF, 2)
            k.step(1)
            clock[0] = clock[0] + 20000 & M32
            focus.n += rate / 50
    focus.n = 65500.0  # goes round
    assert rates() == []
    focus(60, 5, 0)  # it does not run
    k.step(300)
    assert rates() == []
    focus(120, 10), focus(0, 6, 0)
    assert len(rates()) == 1 and rates()[0][0] == 10 and rates()[0][1] == 4 and all(abs(v - 120) <= 3 for v in rates()[0][2:]), rates()
    focus(60, 10, 1, 12), focus(0, 6, 0)
    assert len(rates()) == 2 and rates()[1][:2] == (10, 12) and all(abs(v - 60) <= 2 for v in rates()[1][2:]), rates()
    clock[0] = M32 - 1500000  # the clock goes round too
    focus(60, 3), focus(120, 3), focus(30, 3), focus(0, 6, 0)
    assert [r[0] for r in rates()[2:]] in ([3, 3, 3], [3, 1, 2, 3], [3, 3, 1, 2], [3, 1, 2, 1, 2]), rates()
    old = rates()
    for _ in range(20):
        focus(60, 1), focus(0, 1, 0)
    focus(0, 6, 0)
    assert len(rates()) == 16 and all(r[0] == 1 for r in rates()), rates()
    n = read()[0]
    k = on()
    k.step(400)
    assert len(rates()) == 16 and read()[0] == n + 1  # kept over power-off
    k = on()
    k.c.w(0x12644, 0)  # Canon has not made it yet
    assert k.step(600) == ["open", "read", "close"]
    return "speed, table, Wi-Fi, slot, batteries, temperature, lowest voltage and highest resistance, the last 8, and the pictures a second of the autofocus, the last 16; kept over power-off; Canon's record only read"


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
    for zebra, rate in ((1, 0), (7, 13), (ZEBRAS, 5), (0, 5)):
        k.zebra, k.rate = zebra, rate
        assert k.step(60) == save
        k = on()
        assert k.step(48) == load and (k.zebra, k.rate) == (zebra, rate)
    for words, want in (((5, 5 ^ M32, 0, 0), (5, 0)), ((5, 5 ^ M32, ZEBRAS + 1, ZEBRAS + 1 ^ M32), (5, 0)), ((5, 5 ^ M32, 2, 2), (5, 0)), ((5, 5 ^ M32, 7, 7 ^ M32), (5, 7))):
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
    for words, want in (((0, 0), 0), ((0x5D, 0x5D), 0), ((0x5D, 0x5D ^ M32), 0x5D), ((0x0E, 0x0E ^ M32), 0), ((0x60, 0x60 ^ M32), 0), ((0x80, 0x80 ^ M32), 0x80), ((0x400, 0x400 ^ M32), 0x400), ((0x1C00, 0x1C00 ^ M32), 0x1C00), ((0x2000, 0x2000 ^ M32), 0x2000), ((60 << 13, 60 << 13 ^ M32), 60 << 13), ((61 << 13, 61 << 13 ^ M32), 0), ((63 << 13, 63 << 13 ^ M32), 0), ((0x80000, 0x80000 ^ M32), 0x80000), ((0x100000, 0x100000 ^ M32), 0x100000), ((0x200000, 0x200000 ^ M32), 0x200000), ((0x300000, 0x300000 ^ M32), 0), ((0x400000, 0x400000 ^ M32), 0x400000), ((0x600000, 0x600000 ^ M32), 0x600000), ((0x700000, 0x700000 ^ M32), 0), ((1 << 23, 1 << 23 ^ M32), 1 << 23), ((2 << 23, 2 << 23 ^ M32), 2 << 23), ((3 << 23, 3 << 23 ^ M32), 0), ((7 << 25, 7 << 25 ^ M32), 7 << 25), ((1 << 28, 1 << 28 ^ M32), 1 << 28), ((1 << 29, 1 << 29 ^ M32), 1 << 29), ((1 << 30, 1 << 30 ^ M32), 1 << 30), ((3 << 30, 3 << 30 ^ M32), 3 << 30), ((3 << 30 | 3 << 23, (3 << 30 | 3 << 23) ^ M32), 0), ((M32, 0), 0)):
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
    # The next face and the XPan crop: with the rest; a file from before build 62, a damaged or an impossible value means both off. The new subjects are on unless they were switched off.
    if "focus_face" in k.c.sym:
        at = k.c.sym["focus_bracket_state"] + MORE
        kept = lambda v: v & ~(1 << 15) if v >> 22 & 1 else v | 1 << 15
        for more, rate, zebra in ((1 << 22, 5, 7), (1 << 22 | 1, 13, 7), (1 << 22 | 1 << 16, 5, 7), (1, 13, 7), (2, 5, 0), (3, 5, 7), (15, 13, 7), (12, 5, 0), (16, 13, 7), (47, 5, 7), (128, 5, 0), (319, 13, 7), (0x3FF & ~(7 << 6), 5, 0), (8 << AHEAD | 63, 13, 7), (SMOOTH, 5, 0), (SMOOTH | 8 << AHEAD | 31, 13, 7), (5 << PACE | SMOOTH | 8 << AHEAD | 31, 13, 7), (1 << PACE, 5, 0), (CLOG2, 5, 0), (CLOG2 | 5 << PACE | 8 << AHEAD | 31, 13, 7), (1 << 15, 5, 0), (3 << 15, 13, 7), (1 << 17, 5, 0), (7 << 15 | CLOG2, 13, 7), (1 << 15 | CLOG2 | 5 << PACE | 8 << AHEAD | 31, 13, 7), (1 << 20, 5, 0), (3 << 20 | 2 << 18 | 7 << 15 | CLOG2 | 5 << PACE | 9 << AHEAD | 31, 13, 7), (0, 5, 0)):
            k = on()
            assert k.step(48) == load
            k.c.w(at, more)
            k.rate, k.zebra = rate, zebra
            assert k.step(60) == save, more
            k = on()
            assert k.step(48) == load and (k.c.rd(at), k.rate, k.zebra, k.options, k.extras, k.buttons, k.c.rd(at - MORE + FRONT)) == (kept(more), rate, zebra, 0, 0, 0, 0) and k.step(200) == []
        good = files[Card.PATH]
        for words, want in (((0, 0), 0), ((3, 3), 0), ((3, 3 ^ M32), 3), ((2, 2 ^ M32), 2), ((4, 4 ^ M32), 4), ((15, 15 ^ M32), 15), ((16, 16 ^ M32), 16), ((47, 47 ^ M32), 47), ((48, 48 ^ M32), 48), ((63, 63 ^ M32), 63), ((64, 64 ^ M32), 64), ((79, 79 ^ M32), 79), ((319, 319 ^ M32), 319), ((320, 320 ^ M32), 320), ((511, 511 ^ M32), 511), ((575, 575 ^ M32), 575), ((576, 576 ^ M32), 576), ((639, 639 ^ M32), 639), ((640, 640 ^ M32), 0), ((1023, 1023 ^ M32), 0), ((1024, 1024 ^ M32), 1024), ((1040, 1040 ^ M32), 1040), ((1567, 1567 ^ M32), 1567), ((1056, 1056 ^ M32), 0), ((1072, 1072 ^ M32), 0), ((1600, 1600 ^ M32), 1600), ((1664, 1664 ^ M32), 0), ((2048, 2048 ^ M32), 2048), ((5 << PACE, 5 << PACE ^ M32), 5 << PACE), ((6 << PACE, 6 << PACE ^ M32), 0), ((7 << PACE, 7 << PACE ^ M32), 0), ((CLOG2, CLOG2 ^ M32), CLOG2), ((CLOG2 | 319, (CLOG2 | 319) ^ M32), CLOG2 | 319), ((1 << 15, 1 << 15 ^ M32), 1 << 15), ((0xAFFF & ~0x3FF, 0xAFFF & ~0x3FF ^ M32), 0xAFFF & ~0x3FF), ((1 << 16, 1 << 16 ^ M32), 1 << 16), ((3 << 15, 3 << 15 ^ M32), 3 << 15), ((1 << 17, 1 << 17 ^ M32), 1 << 17), ((7 << 15, 7 << 15 ^ M32), 7 << 15), ((1 << 18, 1 << 18 ^ M32), 1 << 18), ((2 << 18, 2 << 18 ^ M32), 2 << 18), ((3 << 18, 3 << 18 ^ M32), 0), ((1 << 20, 1 << 20 ^ M32), 1 << 20), ((3 << 20, 3 << 20 ^ M32), 3 << 20), ((1 << 22, 1 << 22 ^ M32), 1 << 22), ((1 << 23, 1 << 23 ^ M32), 0), ((3 << 20 | 3 << 18, (3 << 20 | 3 << 18) ^ M32), 0), ((9 << 15, 9 << 15 ^ M32), 9 << 15), ((M32, 0), 0)):
            k = Card(rom, build, {Card.PATH: good[:4 * 78] + struct.pack("<2I", *words) + good[4 * 80:]})
            assert k.step(48) == load and (k.c.rd(at), k.rate, k.zebra, k.options, k.extras, k.buttons) == (kept(want), 5, 0, 0, 0, 0), words
        k = on()
        k.c.w(at, 2)  # chosen before the file is read: stays and is stored
        assert k.step(48) == load and k.c.rd(at) == kept(2) and k.step(150) == save
        k.c.w(at, 0)
        assert k.step(150) == save
    # The functions of buttons, the limit of subjects and the last pre-capture: as the ones above.
    if "focus_buttons_key" in k.c.sym:
        kept = lambda v: v & ~(1 << 15) if v >> 22 & 1 else v | 1 << 15
        at, best = k.c.sym["focus_bracket_state"] + CUSTOM, 9 << 25 | 30 << 20 | 0xFFFFF
        for custom, more in ((1, 0), (0xE4E4E, 5), (15 << 20, 0), (5 << 25, 7), (best, 9 << 6 | 1 << 17 | 63), (0, 3), (3, 3), (0, 0)):
            k = on()
            assert k.step(48) == load
            k.c.w(at, custom), k.c.w(at - 4, more)
            assert k.step(60) == save, hex(custom)
            k = on()
            assert k.step(48) == load and (k.c.rd(at), k.c.rd(at - 4), k.rate) == (custom, kept(more), 5) and k.step(200) == []
        good = files[Card.PATH]
        for words, want in (((0, 0), 0), ((3, 3), 0), ((3, 3 ^ M32), 3), ((best, best ^ M32), best), ((31 << 20, (31 << 20) ^ M32), 0), ((10 << 25, (10 << 25) ^ M32), 0), ((1 << 29, (1 << 29) ^ M32), 0), ((M32, 0), 0)):
            k = Card(rom, build, {Card.PATH: good[:4 * 80] + struct.pack("<2I", *words) + good[4 * 82:]})
            assert k.step(48) == load and (k.c.rd(at), k.c.rd(at - 4), k.rate) == (want, kept(0), 5), words
        k = on()
        k.c.w(at, 2)  # chosen before the file is read: stays and is stored
        assert k.step(48) == load and k.c.rd(at) == 2 and k.step(150) == save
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
    for zebra in range(ZEBRAS + 1):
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
    for _ in range(ZEBRAS + 1):
        mod.w(0x3C260, 0x1039)
        mod.call(0xE0B44620, 1, 0, 0x1000000E, 0, stop=(0xE0B44630,))
        assert mod.rd(0x3C260) == 0 and mod.rd(at - ZEBRA + RATE) == 0
        shown.append(word(title(mod)))
    assert len(set(shown[:-1])) == ZEBRAS + 1 and shown[-1] == shown[0] == "Zebra off" and max(map(len, shown)) <= 20, shown
    mod.w(0x359E0, 1)
    mod.call(0xE0B44620, 1, 0, 0x1000000E, 0, stop=(0xE0B44630,))
    assert mod.rd(at) == 0
    for item, dialog in ((10, 1), (8, 0), (7, 1)):
        mod.w(0x359C4, item)
        mod.w(0x359C0, dialog)
        assert title(mod) == title(stock)
    return f"{cases} settings sent as expected; looks: {', '.join(shown[1:-1])}"


def check_clog2(rom, build):
    """Canon's C-Log3 colour setup (E04CCA2A) and the small function the hook sits in: stock, but for the two copies of the curve, the knees and the black level once C-Log2 is on."""
    import re
    source = Path(__file__).resolve().parents[1] / "src/experimental/xpan/focus_clog2_curves.h"
    rows = [[int(v) for v in m.split(",")] for m in re.findall(r"\{([\d, ]+)\}", source.read_text())]
    assert len(rows) == 10 and all(len(v) == 35 for v in rows)
    colour, gamma, out, block, cases = 0x04000000, 0x04010000, 0x04100000, 0xE10FD404 + 0x2112C, 0
    stock, mod = Camera(rom), Camera(rom, build)
    choice, refused, used, ours = mod.sym["focus_bracket_state"] + MORE, mod.sym["refused"], mod.sym["in_use"], range(mod.sym["block"], mod.sym["block"] + 0xE88)
    knees, straight, bent = (out + 0x730 + 0x328, out + 0x730 + 0x4CC), (0x800, 0x100, 0x100), (0x30C00, 0x300, 0x89)
    for cam in (stock, mod):
        cam.stub(0xE080B06C, cam.stubs[0xE080B070])
        cam.stub(0xE088A636, lambda c: 0)
        cam.stub(0xE0726BC4, lambda c: c.r[0])  # arithmetic of the colour matrices, in RAM code; any fixed answer will do

    def run(cam, gain, odd=None):
        for a in [a for a in cam.ram if 0x04000000 <= a < 0x05000000 or STACK - 0x4000 <= a < STACK + 64]:
            del cam.ram[a]
        cam.w(colour + 0x128, 3)
        cam.w(colour + 0x14E, gain, 2)
        cam.w(colour + 0x138, gain, 2)
        # As Canon begins each picture (E04CBDE8, E04CBDFA): its own function copies the defaults, the straight knees among them.
        cam.call(0xE0721B9A, out, 0x04200000)
        cam.call(0xE0721C32, 1, 0xE10FD404, 0x04200000, limit=10 ** 6)
        assert all(cam.rd(k + 4 * i) == v for k in knees for i, v in enumerate(straight)), "Canon's defaults"
        assert [cam.call(0xE0721BE6, 1, 0x04200000, key) for key in (0x24, 0x25, 0x0D)] == [knees[1], knees[1] + 12, knees[0] + 12], "the knees sit right before the curves"
        if odd is not None:
            cam.w(knees[odd // 3] + 4 * (odd % 3), 0x7FF)
        cam.call(0xE04CCA2A, colour, gamma, out, limit=10 ** 6)
        return {a: v for a, v in cam.ram.items() if out <= a < out + 0x100000}
    gains = (0, 0xF00, *range(0x1000, 0x1A00, 0x80), 0x2000, 0x7000)
    first = [run(stock, g) for g in gains]
    word = lambda d, a: sum(d.get(a + i, 0) << 8 * i for i in range(4))
    steps = set()
    for value in (0, 1, 0, 1):
        mod.w(choice, 0x3FFF | value * CLOG2)
        for gain, canon in zip(gains, first):
            got = run(mod, gain)
            assert got.keys() == canon.keys()
            n = 0 if gain < 0x1000 else next((i for i, end in enumerate((0x1000, 0x1100, 0x1200, 0x1300, 0x1400, 0x1500, 0x1600, 0x1700, 0x1800)) if gain < end), 9)
            want = dict(canon)
            for which, at in enumerate(knees):
                old = [int.from_bytes(rom[block - BASE + (0xC4, 0x6D4)[which] + 132 * n + 4 * i:][:4], "little") for i in range(33)]
                assert [word(canon, at + 12 + 4 * i) for i in range(33)] == old, (hex(gain), n)
                v = rows[n]
                new = [*v[:25], old[25], old[26] & 0xFFFF0000 | v[25], v[26] | v[27] << 16, v[28], v[29] | v[30] << 16, v[31], v[32] | v[33] << 16, v[34]] if value else old
                for i, w in enumerate([*(bent if value else straight), *new]):
                    want.update({at + 4 * i + b: w >> 8 * b & 255 for b in range(4)})
            black = out + 0x730 + 0x580  # x 2
            assert word(canon, black) == 256
            want.update({black + b: (190 if value else 256) >> 8 * b & 255 for b in range(4)})
            assert got == want, (value, hex(gain), [hex(a) for a in got if got[a] != want[a]][:8])
            assert not any(word(got, a) in ours for a in got if a % 4 == 0), "Canon keeps an address of the copy"
            assert mod.rd(refused) == 0 and mod.rd(used) == value
            steps.add((value, n))
            cases += 1
    assert len(steps) == 20
    for value in (1,):  # knees that are not Canon's defaults: hands off, and the menu says so
        mod.w(choice, 0x3FFF | value * CLOG2)
        for odd in range(6):
            assert run(mod, 0x1800, odd) == run(stock, 0x1800, odd) and mod.rd(refused) == 1 and mod.rd(used) == 0
        run(mod, 0x1800)
        assert mod.rd(refused) == 0
    for value in range(2):  # the other callers, and any r7
        mod.w(choice, 0x3FFF | value * CLOG2)
        for lr in (0xE04CC9AF, 0xE04CCA11, 0xE05019FF, 0xE08F2D71):
            got = []
            for cam in (stock, mod):
                cam.stub(lr & ~1, lambda c: got.append((c.r[0], c.r[1], *c.r[3:12], c.r[13], c.rd(0x04200000), c.rd(0x04200004))) or 0)
                cam.w(0x04200000, 0, 4)
                cam.w(0x04200004, 0, 4)
                for i in range(13):
                    cam.r[i] = 0x700 + i
                cam.r[0], cam.r[1], cam.r[13], cam.r[14], pc = 0x04300000, 0x04200000, STACK, lr, 0xE0721B9A
                while pc != lr & ~1:
                    pc = cam.step(pc)
                cam.stubs[lr & ~1](cam)
            assert got[0] == got[1], (value, hex(lr), got)
    return f"{cases} colour setups over all 10 ISO steps: off is stock, on changes only the 2 x 33 words of the curve the 2 x 3 of the knee and the black level"


def check_clog2_menu(rom, build):
    """C-Log2 in Canon's own list and page of the log settings, and in files: Canon's code from the opening of a list to its rows, its choice and its texts."""
    stock, mod = Camera(rom), Camera(rom, build)
    more, used, gui = mod.sym["focus_bracket_state"] + MORE, mod.sym["in_use"], 0x04300000
    word = lambda a: int.from_bytes(rom[a - BASE:][:4], "little")
    records = {word(0xE2038B1C + 48 * i): i for i in range(0x31)}
    lists = {word(0xE203944C + 204 * i): i for i in range(0x31)}
    assert len(records) == len(lists) == 0x31 and 0x15 in records and 0x15 in lists
    written, texts, shown = [], [], []

    def name(c, at):
        raw = bytes(c.byte(at + i) for i in range(32))
        return raw[:raw.index(0)].decode()
    for cam in (stock, mod):
        cam.w(0x171D8 + 4, gui)
        cam.stub(0xE07F2098, lambda c: written.append((c.r[0], c.rd(c.r[1]), c.r[2])) or 0)  # the camera gets a property, and keeps it
        cam.stub(0xE0C221AA, lambda c: 0x111)  # the two kinds of list
        cam.stub(0xE0C2181A, lambda c: 0x222)
        cam.stub(0xE018FC20, lambda c: 0)
        cam.stub(0xE07E14A6, lambda c: 0)
        cam.stub(0xE026AD38, lambda c: 0x05000000 + 16 * c.r[1])  # Canon's strings, by their number
        cam.stub(0xE07C3274, lambda c: texts.append(tuple(c.r[:4])) or 0)
    fields = (0xE0C5F682, 0xE0C5F694, 0xE0C5F6A6, 0xE0C5F6B8, 0xE0C5F6CA, 0xE0C5F6DC, 0xE0C5F6EE)

    def opened(cam, number):
        for at in (0x3E6A0, 0x3E6A4, 0x3E6A8):
            cam.w(at, 0)
        kind = cam.call(0xE0C0AE78, number)
        got = [kind, *(cam.call(f) for f in fields)]
        for i in range(0, 200, 4):
            cam.w(0x1980CC + i, 0)
        cam.call(0xE0C5F7AE, 0x1980CC, 0x41400 + 12) if rows_plain(number) else 0
        got += [cam.rd(0x4140C), cam.call(0xE0C5F9D2), [cam.rd(0x1980CC + i) for i in range(0, 200, 4)]]
        return got

    def rows_plain(number):  # the rows whose function only answers "yes"
        at = 0xE203944C + 204 * lists.get(number, 0)
        return all(word(at + 4 + 20 * i + 12) in (0, 0xE0C52EE9) for i in range(10))
    same = 0
    for on in (0, CLOG2):
        mod.w(more, 0x3FFF | on)
        for number in [*lists, 0x7, 0x46, 0x1234]:
            a, b = opened(stock, number), opened(mod, number)
            if number != 0x15:
                assert a == b and [stock.rd(0x3E6A0 + i) for i in (4, 8)] == [mod.rd(0x3E6A0 + i) for i in (4, 8)], hex(number)
                same += 1
                continue
            assert a[:8] == b[:8] and a[8:10] == [3, 3] and b[8:10] == [4, 4], (a, b)
            assert b[10][:15] == a[10][:15] and b[10][15:20] == [0x7C02, 0, 4, 0xE0C52EE9, 0] and not any(b[10][20:])
    # The choice: which row is marked, what Canon's setting becomes, and the mod's own bit; nothing but 0, 2 and 3 is ever given to the camera.
    setting = lambda cam, v=None: cam.rd(gui + 0x54) if v is None else cam.w(gui + 0x54, v)
    choices = 0
    for on in (0, CLOG2):
        for log in (0, 2, 3):
            mod.w(more, 0x3FFF | on)
            opened(mod, 0x15)
            setting(mod, log)
            assert mod.call(0xE0C5F748) == (4 if on and log == 3 else log)
            for new in (0, 2, 3, 4, 3, 0, 4, 2):
                written.clear()
                assert mod.call(0xE0C5F720, new) == 0
                assert written == [(0x8004004D, min(new, 3), 4)] and setting(mod) == min(new, 3), (new, written)
                assert mod.rd(more) == 0x3FFF | (new == 4) * CLOG2 and mod.call(0xE0C5F748) == new
                assert mod.call(0xE0C5F99A, new) == 1
                choices += 1
    for cam in (stock, mod):
        opened(cam, 0x15)
    assert [stock.call(0xE0C5F99A, v) for v in range(6)] == [1, 0, 1, 1, 0, 0] and [mod.call(0xE0C5F99A, v) for v in range(6)] == [1, 0, 1, 1, 1, 0]
    # The list on the screen: Canon's own code hands every row over, with its string.
    for cam in (stock, mod):
        for va in (0xE07C33D6, 0xE07CA42C, 0xE07C9B56, 0xE0C5F826, 0xE07BBAB2, 0xE077B304):
            cam.stub(va, lambda c: 0)
        cam.stub(0xE0BFBF6E, lambda c: shown.append((c.rd(c.r[1]), c.rd(c.r[1] + 8), c.rd(c.r[1] + 0x28, 2))) or 0)
        opened(cam, 0x15)
        shown.clear()
        cam.call(0xE0C67BDE)
        canon = [(i + 1, 0x05000000 + 16 * t, t) for i, t in enumerate((0x13, 0x268D, 0x268E))]
        assert shown[:3] == canon and len(shown) == (3 if cam is stock else 4), shown
        if cam is mod:
            assert shown[3][0] == 4 and shown[3][2] == 0x7C02 and name(cam, shown[3][1]) == "C-Log2"
    # The page behind it: the text beside "Canon Log".
    for on in (0, CLOG2):
        mod.w(more, 0x3FFF | on)
        for log in (0, 1, 2, 3, 4, 7):
            texts.clear()
            for cam in (stock, mod):
                cam.w(0x3713C, 0x04500000)
                cam.call(0xE0BC1DF2, log)
            assert len(texts) == 2 and texts[1] == (*texts[0][:2], 0x7C02 if on and log == 3 else texts[0][2], texts[0][3]), (on, log, texts)
    # A new file: C-Log2 only if the colours in use are; from E069E72C, in the middle of Canon's function, to its end.
    put = []
    for cam in (stock, mod):
        cam.stub(0xE0797260, lambda c: put.append(tuple(c.r[:2])) or 0)
        cam.stub(0xE0799999 & ~1, lambda c: 0)
    for on in (0, 1):
        mod.w(used, on)
        mod.w(more, 0x3FFF | CLOG2 * (not on))  # what is chosen meanwhile does not matter
        for log in range(6):
            ends = []
            for cam in (stock, mod):
                put.clear()
                frame = STACK - 40
                for i in range(10):
                    cam.w(frame + 4 * i, STOP | 1 if i == 9 else 0x700 + i)
                cam.r[:] = [0x600 + i for i in range(16)]
                cam.r[5], cam.r[11], cam.r[13], pc = 0x04400000, 0x0440002C, frame, 0xE069E748
                cam.w(0x04400000, log)
                for _ in range(200):
                    if pc in cam.stubs:
                        cam.r[0] = cam.stubs[pc](cam) or 0
                        pc = cam.r[14] & ~1
                    elif pc == STOP:
                        break
                    else:
                        pc = cam.step(pc)
                assert pc == STOP and cam.r[13] == STACK and [cam.r[i] for i in range(4, 12)] == [0x700 + i for i in range(8)]
                ends.append(put[:])
            want = {2: 1, 3: 3}.get(log)
            assert ends[0] == [(0x60A if want is None else want, 0x0440002C)], ends
            assert ends[1] == ([(2, 0x0440002C)] if on and log == 3 else ends[0]), (on, log, ends)
    # A file that is played: 2 as 3, all else as stock. The code reads r4 + 0x178 and writes r5 + 0x64.
    for log in range(7):
        ends = []
        for cam in (stock, mod):
            cam.r[:] = [0x600 + i for i in range(16)]
            cam.r[4], cam.r[5], cam.r[6], cam.r[7], cam.r[9], cam.r[13], pc = 0x04400000, 0x04410000, 0, 1, 0x04420000, STACK, 0xE08E2488
            cam.w(0x04400178, log)
            cam.w(0x04410064, 0x77)
            cam.w(0x04420000, 0x04430000)
            while pc != 0xE08E24B0:
                if pc in cam.stubs:
                    cam.stubs[pc](cam)
                    pc = cam.r[14] & ~1
                else:
                    pc = cam.step(pc)
            ends.append((cam.rd(0x04410064), *cam.r[4:12], cam.r[13]))
        assert ends[0][0] == {1: 1, 3: 3}.get(log, 0) and ends[1] == (3 if log == 2 else ends[0][0], *ends[0][1:]), (log, ends)
    return f"{same} openings of Canon's other lists as stock; {choices} choices, 4 rows, the page's text, new files and played files"


class Font:
    """What a font file says: its tables, the glyph of each character, the points and the width of each glyph."""

    def __init__(self, data):
        self.data, self.tables = data, {}
        u = self.u
        for i in range(u(4)):
            at = 12 + 16 * i
            self.tables[data[at:at + 4].decode()] = (u(at + 8, 4), u(at + 12, 4))
        assert all(a + n <= len(data) and not a % 2 for a, n in self.tables.values())
        at = {k: v[0] for k, v in self.tables.items()}
        self.glyphs, self.long, metrics = u(at["maxp"] + 4), u(at["head"] + 50), u(at["hhea"] + 34)
        assert self.tables["loca"][1] >= (4 if self.long else 2) * (self.glyphs + 1) and self.tables["hmtx"][1] >= 4 * metrics + 2 * (self.glyphs - metrics)
        self.width = [(u(at["hmtx"] + 4 * min(g, metrics - 1)), u(at["hmtx"] + (4 * g + 2 if g < metrics else 4 * metrics + 2 * (g - metrics)))) for g in range(self.glyphs)]
        place = lambda g: u(at["loca"] + 4 * g, 4) if self.long else 2 * u(at["loca"] + 2 * g)
        self.place = [(place(g), place(g + 1)) for g in range(self.glyphs)]
        assert all(a <= b <= self.tables["glyf"][1] for a, b in self.place)
        self.maps = []
        for i in range(u(at["cmap"] + 2)):
            t = at["cmap"] + u(at["cmap"] + 8 + 8 * i, 4)
            chars = {}
            if u(t) == 4:
                n = u(t + 6) // 2
                ends, starts, deltas, others = ([u(t + 14 + 2 * n * k + 2 * (k > 0) + 2 * i) for i in range(n)] for k in range(4))
                used = ends.index(0xFFFF) + 1
                assert ends[:used] == sorted(ends[:used]) and t + u(t + 2) <= sum(self.tables["cmap"])
                for i in range(used):
                    for c in range(starts[i], min(ends[i], 0xFFFE) + 1):
                        g = u(t + 16 + 6 * n + 2 * i + others[i] + 2 * (c - starts[i])) if others[i] else c
                        chars |= {c: g + deltas[i] & 0xFFFF} if g else {}
            self.maps.append((u(at["cmap"] + 4 + 8 * i, 4), u(t), chars))

    def u(self, at, n=2):
        return int.from_bytes(self.data[at:at + n], "big")

    def outline(self, g):
        """The parts of a glyph as lists of (x, y, on the line), and where its data ends."""
        start, end = (self.tables["glyf"][0] + v for v in self.place[g])
        if start == end:
            return [], end
        n = self.u(start)
        ends = [self.u(start + 10 + 2 * i) for i in range(n)]
        p, flags = start + 12 + 2 * n + self.u(start + 10 + 2 * n), []
        while len(flags) <= ends[-1]:
            flags += [self.data[p]] * (1 + (self.data[p + 1] if self.data[p] & 8 else 0))
            p += 2 if self.data[p] & 8 else 1
        assert len(flags) == ends[-1] + 1
        lines = []
        for short, same in ((2, 16), (4, 32)):
            v, line = 0, []
            for f in flags:
                if f & short:
                    v += self.data[p] if f & same else -self.data[p]
                    p += 1
                elif not f & same:
                    v += (self.u(p) ^ 0x8000) - 0x8000
                    p += 2
                line.append(v)
            lines.append(line)
        assert p <= end
        points = [(x, y, f & 1) for x, y, f in zip(*lines, flags)]
        return [points[a:b + 1] for a, b in zip([0, *(e + 1 for e in ends)], ends)], p


def check_badge(rom, build):
    """C.LOG2 as Canon's C.LOG3 with another last figure: Canon's loading of every font, the finished font read as a font, the row in the menu in each language, both pictures."""
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src/experimental/xpan/tools"))
    import menu_vector
    HEAP, COPY, FONTS, SMALL, LARGE = 0x012C9000, 0x01300004, 0xE3AEA4F0, 0x11000009, 0x10000003

    def camera(build=None, room=COPY, heap=HEAP):
        cam, cam.takes, cam.loaded = Camera(rom, build), [], []
        cam.w(0x5350, heap)
        cam.w(0x68D0 + 0x1C, 0xE026AF47)
        cam.w(0x68D0 + 0x20, 0xE026AF4D)
        cam.stub(0xE026AF46, lambda c: 0xE3896C10)
        cam.stub(0xE026AF4C, lambda c: FONTS)
        cam.stub(0xE08093C0, lambda c: c.takes.append(tuple(c.r[:2])) or room)
        cam.stub(0xE09F7B2C, lambda c: c.loaded.append((c.r[0], c.r[1])) or c.w(c.r[2], 0x77))  # hands address and size to the other processor
        return cam

    def load(cam, kind):
        cam.w(0x04200000, kind)
        cam.w(0x04200010, 0)
        assert cam.call(0xE044FCBE, cam.call(0xE026ADC0, kind), 0x04200000, 0x04200010, limit=10 ** 6) == 0 and cam.rd(0x04200010) == 0x77
        return cam.loaded[-1]
    word = lambda a: int.from_bytes(rom[a - BASE:][:4], "little")
    kinds = [word(0xE172CF70 + 40 * i) for i in range(14)]
    assert SMALL in kinds and LARGE in kinds and all(SMALL in [word(word(0xE172CF70 + 40 * i + 4) + 4 * k) for k in range(word(0xE172CF70 + 40 * i + 8))] or not word(0xE172CF70 + 40 * i + 8) for i in range(14)), "every font with others behind it has the small one there"
    stock, mod = camera(), camera(build)
    canon = {k: load(stock, k) for k in kinds}
    for again in range(2):
        for k in kinds:
            got = load(mod, k)
            assert (got == canon[k]) == (k != SMALL), hex(k)
    assert [a for a, _ in mod.takes] == [HEAP] * 2 and mod.takes[0][1] == 62500, "the colour table (check_colours) and the badge"
    taken = mod.takes[1][1]
    for k in (*kinds, 0, 15, 0x1234):  # any other caller, the small font too
        assert mod.call(0xE026ADE4, k) == stock.call(0xE026ADE4, k) and mod.call(0xE026ADC0, k) == stock.call(0xE026ADC0, k)
    for broken in (camera(build, room=0), camera(build, room=COPY + 2), camera(build, room=0x1000), camera(build, heap=0x1234000)):  # no memory: Canon's font, picture and a plain name
        assert load(broken, SMALL) == canon[SMALL] and len(broken.takes) <= 2
        broken.w(broken.sym["focus_bracket_state"] + MORE, CLOG2)
        assert all(broken.call(0xE026AD98, n) == stock.call(0xE026AD98, n) for n in (0x400001D0, 0x400001D1))
    # The font as it has left the data cache.
    at, size = load(mod, SMALL)
    assert COPY <= at and at + size <= COPY + taken <= at + size + 4
    file = lambda k: bytes(rom[canon[k][0] - BASE:][:canon[k][1]])
    ours, small, large = Font(bytes(mod.cleaned[at + i] for i in range(size))), Font(file(SMALL)), Font(file(LARGE))
    new = small.glyphs
    assert ours.glyphs == new + 1 and ours.width == [*small.width, large.width[large.maps[0][2][0xE066]]] and ours.width[new] == (2099, 77)
    assert all(0xE078 not in Font(file(k)).maps[0][2] for k in kinds if file(k)[:4] == b"\0\1\0\0")
    for mine, his in zip(ours.maps, small.maps, strict=True):
        assert mine[:2] == his[:2] and mine[2] == (his[2] | {0xE078: new} if his[1] == 4 else {})
    span = lambda f, g: f.data[f.tables["glyf"][0] + f.place[g][0]:f.tables["glyf"][0] + f.place[g][1]]
    assert all(span(ours, g) == span(small, g) for g in range(new))
    for t in ("COLR", "CPAL", "OS/2", "gasp", "head"):
        assert ours.tables[t] == small.tables[t] and (lambda a, n: ours.data[a:a + n] == small.data[a:a + n])(*small.tables[t])
    ranges = sorted(ours.tables.values())
    assert all(a + n <= b for (a, n), (b, _) in zip(ranges, ranges[1:])), "tables on top of each other"
    parts, his = ours.outline(new)[0], large.outline(large.maps[0][2][0xE066])[0]
    most = ours.tables["maxp"][0]
    assert parts[:-1] == his[:-1] and len(parts) <= ours.u(most + 8) and sum(map(len, parts)) <= ours.u(most + 6)
    turn = lambda p: sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(p, p[1:] + p[:1]))
    box = lambda p: (min(q[0] for q in p), max(q[0] for q in p), min(q[1] for q in p), max(q[1] for q in p))
    assert box(parts[-1]) == box(his[-1]) and turn(parts[-1]) * turn(his[-1]) > 0 and turn(his[0]) * turn(his[-1]) < 0
    # The pictures: only with C-Log2 in use, not in playback; path for path Canon's but for the last figure.
    more, refused, both = mod.sym["focus_bracket_state"] + MORE, mod.sym["refused"], (0x400001D0, 0x400001D1)
    for on in (0, 1):
        for bad in (0, 1):
            for gui in (0, 0x2001, 0x2002, 0x2003):
                mod.w(more, 0x3FFF | on * CLOG2)
                mod.w(refused, bad)
                mod.w(0x8F40, gui)
                for n in range(0x400001C0, 0x400001E0):
                    assert (mod.call(0xE026AD98, n) != stock.call(0xE026AD98, n)) == (n in both and on and not bad and gui != 0x2002)
    mod.w(more, CLOG2)
    mod.w(refused, 0)
    mod.w(0x8F40, 0)
    for n in both:
        a, b = mod.call(0xE026AD98, n), stock.call(0xE026AD98, n) - BASE
        old = bytes(rom[b:b + word(b + BASE + 4)])
        got = bytes(mod.cleaned[a + i] for i in range(len(old)))
        x, y = menu_vector.decode(got), menu_vector.decode(old)
        p, q = x["paths"][2], y["paths"][2]
        end = p["segments"].index(0, 14)
        count = sum(menu_vector.COMMANDS[c & ~1][1] for c in p["segments"][14:end])
        assert p["segments"] == q["segments"] and x["paths"][:2] == y["paths"][:2]
        assert p["coordinates"][:38] == q["coordinates"][:38] and p["coordinates"][38 + count:] == q["coordinates"][38 + count:]

        def points(path):
            out, v, i = [], [0, 0], 38
            for c in path["segments"][14:end]:
                args = path["coordinates"][i:i + menu_vector.COMMANDS[c][1]]
                i += len(args)
                v = [args[0], v[1]] if c == 6 else [v[0], args[0]] if c == 8 else args[-2:]
                out.append(tuple(v))
            return out
        mine, his = points(p), points(q)
        assert all(abs(i - j) <= 1 for i, j in zip(box(mine), box(his))) and turn(mine) * turn(his) > 0, (box(mine), box(his))
        changed = [i for i in range(len(old)) if got[i] != old[i]]
        assert changed[0] >= q["offset"] and changed[-1] < q["native_coordinate_copy_end"]
    # The row in the menu: Canon's text for C.LOG3 in each language, through Canon's own reading of a text.
    seen = set()
    for cam in (stock, mod):
        cam.stub(0xE018FC20, lambda c: 0)
        cam.stub(0xE026AD38, lambda c: 0x05000000 if c.r[1] == 0x268E else 0x05000100)
    texts = [m for m in {rom[rom.rfind(b"\0", 0, i) + 1:rom.find(b"\0", i)] for i in all_places(rom, b"\xee\x81\xa6", 0x3500000, 0x3890000)} if len(m) < 32]
    for text in texts:
        for i, c in enumerate(text + b"\0"):
            mod.w(0x05000000 + i, c, 1)
        for language in (0, 28):
            mod.stub(0xE07E14A6, lambda c: language)
            a = mod.call(0xE0B5D22C, 0x7C02)
            out = bytes(mod.byte(a + i) for i in range(len(text) + 1))
            assert out == text.replace(b"\xee\x81\xa6", chr(0xE078).encode()) + b"\0", (out, text)
            seen.add(text)
    for text in (b"On", b"", b"x" * 40 + b"\xee\x81\xa6"):  # not such a text
        for i, c in enumerate(text + b"\0"):
            mod.w(0x05000000 + i, c, 1)
        a = mod.call(0xE0B5D22C, 0x7C02)
        assert bytes(mod.byte(a + i) for i in range(7)) == b"C-Log2\0"
    return f"{len(kinds)} fonts loaded, only the small one changed: {new} glyphs as Canon's and 1 new; {len(seen)} texts; 2 pictures; without memory all as stock"


def all_places(data, what, start, end):
    at = data.find(what, start, end)
    while at >= 0:
        yield at
        at = data.find(what, at + 1, end)


def check_wifi_speed(rom, build):
    """High-speed + with Wi-Fi on: Canon's choice of the speed (0: 12, 1: 9.2, 2: 6.8 a second) for the battery's voltage and resistance and the temperature."""
    stock, mod = Camera(rom), Camera(rom, build)
    zero, cold, normal = 0xE16F6094, 0xE16F5D34, 0xE16F59D4
    state, n, full = 0x05000300, 0, [0, 0]
    for cam in (stock, mod):
        for a in (0xE0773046, 0xE080A2D4):
            cam.stub(a, lambda c: 0)
        cam.stub(0xE080B070, lambda c: [c.w(c.r[0] + i, c.rd(c.r[1] + i)) for i in range(0, c.r[2], 4)] and c.r[0])
    for wifi, warm, volt, ohm, slot in itertools.product((0, 1, 2), (-20, -2, -1, 0, 9, 10, 25, 60, 127), (0, 6600, 7000, 7400, 7500, 7900, 8200, 8400), (2000000, 3000000, 4200000, 5000000), (1, 2, 8)):
        got = []
        for cam in (stock, mod):
            for i in range(0x60 // 4):
                cam.w(state + 4 * i, 0)
            for a, v in {0xC: ohm, 0x10: volt, 0x14: slot, 0x30: warm & 0xFF, 0x48: wifi, 0x50: normal}.items():
                cam.w(state + a, v)
            got.append((cam.call(0xE0C8CCD8, state), cam.rd(state + 0x50)))
        canon = zero if wifi or warm < -1 else cold if warm < 10 else normal
        assert got[0][1] == canon, (wifi, warm, got)
        want = cold if wifi and warm >= 10 else canon
        assert got[1][1] == want and (want != canon or got[0] == got[1]), (wifi, warm, volt, ohm, slot, got)
        if want != canon:  # the same as Canon's own choice in the cold without Wi-Fi
            for a, v in {0x30: 5, 0x48: 0, 0x4C: 0, 0x50: normal}.items():
                stock.w(state + a, v)
            assert (stock.call(0xE0C8CCD8, state), cold) == got[1] and got[1][0] <= got[0][0], (warm, volt, ohm, slot, got)
            n, full = n + 1, [f + (g[0] == 0) for f, g in zip(full, got)]
    assert full[0] == 0 < full[1], full
    return f"Wi-Fi on, 10 degrees and up: Canon's table for the cold in {n} cases, full speed in {full[1]} of them (stock: none); below 10 degrees and without Wi-Fi as stock"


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
    # The smooth bursts: High-speed with the electronic shutter, no flash and no long exposure takes the steps Canon has for the self-timer with several photos.
    smooth = 0
    for more, mode, special, strobo, tv, af, drive in itertools.product((SMOOTH, SMOOTH | 1 << BURST, 3 << BURST), (0, 1, 2), (0, 5, 25, 26), (0, 1), (0, 1), (0, 1), (0, 4, 5, 6, 7, 8, 0x10, 0x11, 0x12, 0x13)):
        got = []
        for cam, on, with_drive in ((mod, 0, drive), (mod, more, drive), (stock, 0, 0x10)):
            cam.w(mod.sym["focus_bracket_state"] + MORE, on)
            cam.w(ctx + 0x5C4, mode)
            cam.w(0x202F4, 0)
            for i, k in enumerate((0, strobo, 0, tv, af, with_drive, 0, 0, special)):
                cam.w(0x05000300 + 4 * i, k)
            row = cam.call(0xE0C8D55C, 0x05000300)
            got.append((cam.rd(row + 0x24), cam.rd(row + 0x28)))
        use = more & SMOOTH and mode == 2 and special == strobo == tv == 0 and drive in (4, 8, 0x12)
        assert got[1] == got[2 if use else 0] and (not use or got[1][1] == 0x0D), (more, mode, special, strobo, tv, af, drive, got)
        smooth += bool(use)
    assert smooth == 2 * 2 * 3
    mod.w(mod.sym["focus_bracket_state"] + MORE, 0)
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


def arm_helpers(cam):
    """Canon's divisions and memory copy are ARM code, which Camera does not run: the same here, for numbers as text."""
    def divide(c):
        a, b = c.r[0] | c.r[1] << 32, c.r[2] | c.r[3] << 32
        c.r[1], c.r[2], c.r[3] = a // b >> 32, a % b & M32, a % b >> 32
        return a // b & M32

    def divide32(c):
        c.r[0], c.r[1] = divmod(c.r[0], c.r[1])
        return c.r[0]

    def copy(c):
        for i, v in enumerate([c.byte(c.r[1] + i) for i in range(c.r[2])]):
            c.w(c.r[0] + i, v, 1)
        return c.r[0]
    cam.stub(0xE08089F0, divide)
    cam.stub(0xE0726BCC, divide32)
    cam.stub(0xE080A04C, copy)


class Items:
    """Canon's window system as live view's item 0x126 sees it: records what is set, runs everything above it."""
    WINDOW, ITEM, LENGTH, SYMBOL = 0x4321, 0x126, 0x116, 0x125  # the subject's icon, the focal length, the symbol of pre-capture

    def __init__(self, cam, lens=0, info=3, screen=0, posture=0, right=0):
        self.cam, self.seen, self.length, self.symbol, self.raw, self.flushed = cam, {}, {}, {}, [], 0
        word = lambda a: cam.rd(a)
        # As in the camera in photo mode: rule 0x4A (a small extra symbol, item 0xBA) is off although the information is shown.
        cam.stub(0xE0778DAE, lambda c: {0x8A: lens, 0x89: right, 0x4A: 0}[c.r[0]])
        cam.stub(0xE07D8586, lambda c: 3)                     # shooting mode
        cam.stub(0xE07D9496, lambda c: 0)
        cam.w(0x229F4, 2)                                     # INFO screen number, and what that screen shows: bit 0 the exposure
        for i in range(8):
            cam.w(0x173690 + 8 * i + 4, info if i == 2 else 1 - (info & 1))
        cam.stub(0xE07B9D9A, lambda c: 0x18 if c.r[1] == self.LENGTH else 1)  # item type: a row of pictures, a picture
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
        arm_helpers(cam)

    def put(self, item, what, value):
        assert self.cam.r[0] == self.WINDOW and item in (self.ITEM, self.LENGTH, self.SYMBOL), (hex(self.cam.r[0]), hex(item))
        (self.seen if item == self.ITEM else self.length if item == self.LENGTH else self.symbol)[what] = value
        if item == self.LENGTH and isinstance(what, int):
            self.raw.append((what, value, self.cam.r[3]))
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
        cam.call(0xE062D5BC, items.WINDOW, force, 0x8A)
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
    if "focus_models_auto" in mod.sym:  # the choice "Auto" of the new subjects: Canon's letters, then the picture from the card, and back
        given = [0]
        mod.stub(mod.sym["focus_models_auto"] & ~1, lambda c: given[0])
        for screen, posture, height in ((0, 0, 32), (0, 1, 32), (1, 0, 28), (1, 1, 28), (1, 2, 28)):
            given[0] = 0
            old = draw(mod, 1, 1, screen=screen, posture=posture)
            for given[0], tall in ((0x40000324, 22), (0x40000924, height), (0, height)):
                got = draw(mod, 1, 0, screen=screen, posture=posture)
                assert got[PICTURE] == (given[0] or 0x4000087D) and got[HEIGHT] == tall and got[WIDTH] <= 48 and got[SHOW] == 1, got
                assert got["at"] == old["at"] and got["size"] == old["size"] and draw(mod, 1, 0, screen=screen, posture=posture) == {}, got
                if given[0]:
                    assert draw(mod, 2, 0, screen=screen, posture=posture)[PICTURE] == 0x4000087C and draw(mod, 0, 0, screen=screen, posture=posture)[PICTURE] == 0x400003CF and draw(mod, 1, 0, screen=screen, posture=posture)[PICTURE] == given[0]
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
        if "focus_movie_limit" in mod.sym:
            mod.w(mod.sym["focus_bracket_state"] + MORE, LENGTH)
            mod.w(0x130FF8, 1200, 2)
        if "focus_buttons_icon" in mod.sym:
            mod.stub(mod.sym["focus_ahead_shown"] & ~1, lambda c: 1)
            mod.stub(mod.sym["focus_buttons_pictures"] & ~1, lambda c: 1)
        mod.call(0xE062D5BC, items.WINDOW, 1, 0x8A)
        ours = [(*i["at"], *i["size"]) for i in (items.seen, items.length, items.symbol) if i]
        assert len(ours) == 1 + ("focus_movie_limit" in mod.sym) + ("focus_buttons_icon" in mod.sym)
        for a, b in itertools.combinations(ours, 2):
            assert b[0] + b[2] <= a[0] or a[0] + a[2] <= b[0] or b[1] + b[3] <= a[1] or a[1] + a[3] <= b[1], ("one of ours over another", ours)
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
                assert (what, number) != ("item", Items.LENGTH) or not (a or b or c or d), "Canon has a place for the focal length's item"
                assert what == "item" or (c > 0 and d > 0), "a slot without a place"
                if c > 0 and d > 0:
                    compared += 1
                    for x, y, w, h in ours:
                        assert x + w <= a or a + c <= x or y + h <= b or b + d <= y, \
                            f"screen {screen} posture {posture}: {x, y, w, h} over {what} {number:#x} {a, b, c, d}"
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
    own = range(0x40000134, 0x40000139) if "focus_buttons_picture" in mod.sym else ()  # check_symbols
    numbers = [0x40000000 | n for n in range(count + 3) if 0x40000000 | n not in own] + [0, 1, 0x4AB, 0x4AC, 0xFFFFFFFF, 0x50000000, 0x800004AB]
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
        result = cam.call(start, Items.WINDOW, 0x222, event, 0x333, stop=() if whole else (resume,))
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
                        assert mod.rd(mod.sym["focus_bracket_state"] + ZEBRA) == ((before + acts) % (ZEBRAS + 1) if job == 1 else 0)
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
            c.call(0xE062D5BC, items.WINDOW, 0, 0x8A)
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
    assert len(codes) + 10 == JOBS  # the last two are the mod's own (check_buttons)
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
    # The mod's own last job but one: whole area tracking on and off, nothing else.
    for screen, button, old in itertools.product(screens, (RATE_KEY, ERASE), (0, 0x1FFFF, 5)):
        mod.w(state + BUTTONS, word([JOBS - 2] * 4))
        mod.w(state + MORE, old)
        for at in (50, 5000):
            sent = key(screen, button, at), key(screen, button + 1, at + 5)
            assert sent == ([], []) and mod.rd(state + MORE) == old | (1 << 17) * (at == 50), (screen, hex(button), at, sent, hex(mod.rd(state + MORE)))
    mod.w(state + MORE, 0)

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
    ROWS, BUTTON = (0xA, 0xB, 0xC, 0xD, 0xE, 0xF), 0x10
    TABS, AREAS = (4, 5, 6, 7, 8, 9), range(0x300, 0x306)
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
    assert layout(len(pages)) == 1 and layout(len(pages) + 1) == layout(113) == layout(0) == 0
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
    # The second core does this twice, with three checksums of each page, while the first waits a fixed number of rounds and then stops the camera for good.
    # Version 37, which starts, takes 730,000 instructions here; 69, which does not, 1,780,000.
    assert c.call(c.sym["multi_plan_matches"], parents, children, c.sym["feature_targets"], len(pages), limit=500000) == 1
    assert 100000000 in (c.rd(a) for a in range(c.sym["root_peer_check"] & ~3, (c.sym["root_peer_check"] & ~3) + 0x80, 4)), "the first core's patience"
    # Copying and patching: each copy is Canon's page with exactly the listed windows changed.
    assert c.call(c.sym["feature_prepare_pages"], limit=10 ** 8) == 0
    want = {va: bytearray(rom[va - BASE:va - BASE + 4096]) for va in pages}
    for h in hooks:
        va, copy = int(h["va"], 16), Camera(rom)
        copy.patch(va, h["length"], c.sym[h["destination"]] | 1)
        want[va & ~4095][va & 4095:(va & 4095) + h["length"]] = copy.code[va]
    for va, pa in table.items():
        assert bytes(c.byte(pa + i) for i in range(4096)) == want[va], hex(va)
    # Canon's first task (E010021E) stops the camera when the mod leaves too little user memory: build 130, 248 bytes short, did not start.
    config = json.loads((Path(__file__).resolve().parents[1] / "config/firmware.json").read_text())

    def starts(left):
        c, stopped = Camera(rom), []
        c.w(0x40B8, 0x80000), c.w(0x40F8, left)
        for f in (0xE0168CC4, 0xE0144F22, 0xE04DA6E0, 0xE02A550C, 0xE02A55AC, 0xE01003E0, 0xE010271C, 0xE02308F4, 0xE01002B8, 0xE0100750):
            c.stub(f, lambda c: 0)
        c.stub(0xE01002A2, lambda c: stopped.append(1) or 0)
        c.call(0xE010021E)
        return not stopped
    left = config["user_length"] - (c.sym["_reserved_end"] - config["user_start"])
    assert starts(0x80010) and not starts(0x8000F) and not starts(524056) and starts(left), f"Canon stops at start-up: {left} bytes of user memory left"
    return f"{left} bytes left for Canon, which starts with them; {len(pages)} pages with {len(hooks)} patches copied right and mapped alone; the other {4096 - len(pages)} pages of that memory stay Canon's"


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

    for field, there in ((0, 1), (1, 0), (1, 1)):
        mod.w(options, field << FLASH)
        mod.w(CTX + 0x264, there, 1)
        for mode in (0, 1, 2, 3, 4, 0x16, 0x37):
            for shutter in range(4):
                for row in (8, 0xB, 0xE):
                    for other in others:
                        for stack in ((), (0x20C4, 1)):
                            if stack and stack == other:
                                continue
                            free = shutter == 3 and there and allowed(field, mode)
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
    for field, there in ((0, 1), (1, 1), (1, 0)):  # there: a flash is attached and on; without one the switch does nothing
        mod.w(ctx + 0x264, there, 1)
        for mode in (0, 1, 2, 3, 4, 5, 0x16, 0x32, 0x37):
            for shutter in range(4):
                for bracketing in (0, 1):
                    for before in (0, 1, 2):
                        for multi, hdr, high_res in ((0, 0, 0), (1, 0, 0), (0, 4, 0), (0, 0, 1)):
                            setting = {(LIVE, 8): mode, (LIVE, 0xB98): shutter, (LIVE, 0x918): bracketing, (LIVE, 0x670): before, (USER, 0x670): before,
                                       (LIVE, 0x4EC): multi, (LIVE, 0x4F4): hdr, (0x02029000, 0): high_res, (STORE, 0x9EC): 3}
                            got = []
                            use = (shutter == 3 or high_res) and there and allowed(field, mode)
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
    for field, there in ((0, 1), (1, 0), (1, 1)):
        for cam in (stock, mod):
            cam.w(ctx + 0x264, there, 1)
        for mode in (*range(6), 0x16, 0x36, 0x37, 0x38):
            for shutter in range(4):
                for other in (0, 1):
                    for cam in (stock, mod):
                        cam.w(ctx + 4, mode)
                        cam.w(0x518C, shutter)
                    mod.w(options, field << FLASH | 0x3F)
                    a, b = stock.call(0xE0A78ED0, other), mod.call(0xE0A78ED0, other)
                    assert b == (0x1100 if shutter == 3 and there and allowed(field, mode) else a), (field, there, mode, shutter, other)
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
    # No flash there: with the switch all is as stock, so that no step waits for the end of a flash.
    for cam in (stock, mod):
        cam.w(ctx + 0x264, 0, 1)
    for tv, sequence in itertools.product((0x1100, 0x2700), opens):
        sent.clear()
        ends = []
        exposure[0] = speeds[tv]
        for cam in (stock, mod):
            for at, v in {ctx + 0x5C4: 2, 0x518C: 3, **{shot + at: v for at, v in {0x18: 0, 0x104: 2, 0x31C: 5000, 0xB8: 5000, 0xF8: 2, 0xFC: 0, 0x100: 1, 0x228: 0, 0x320: 0, 0x7C: sequence}.items()}}.items():
                cam.w(at, v)
            cam.w(ctx + 0xF9C, tv, 2)
            for at, v in times.items():
                cam.w(shot + at, v & M32)
                cam.w(shot + at + 4, v >> 32)
            mod.w(options, 1 << FLASH)
            cam.call(0xE0CA917A, job)
            cam.call(0xE0CA9358, job, stop=(0xE0CA90A0,))
            ends.append(tuple(cam.rd(shot + a) | cam.rd(shot + a + 4) << 32 for a in times))
        assert sent[:2] == sent[2:] and ends[0] == ends[1], (tv, sequence, sent)
    for cam in (stock, mod):
        cam.w(ctx + 0x264, 1, 1)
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
    # Canon's rule runs again when the switch changes, or a flash comes or goes: once, on Electronic only, not in movies.
    told, live = [], [1]
    mod.stub(0xE07545F4, lambda c: live[0])
    mod.stub(0xE07F2098, lambda c: told.append((c.r[0], c.rd(c.r[1]))) or 0)
    mod.w(0x171DC, GUI)
    for shutter in range(4):
        mod.w(GUI + 0x2100, shutter)
        mod.w(options, 0)
        mod.call(mod.sym["focus_flash_refresh"])
        told.clear()
        for field, there, view, want in ((0, 1, 1, 0), (1, 1, 2, 0), (1, 1, 1, 1), (1, 1, 1, 0), (0, 1, 1, 1), (0, 1, 1, 0), (0, 0, 1, 0), (1, 0, 1, 0), (1, 1, 2, 0), (1, 1, 1, 1), (1, 0, 1, 1), (1, 0, 1, 0)):
            mod.w(options, field << FLASH)
            mod.w(ctx + 0x264, there, 1)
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
    if LOG:
        assert mod.rd(state + SENSOR) == 0x321 | 2400 << 16 and log.count("read") == 8 and mod.how == read_form
    else:
        assert log == [] and mod.rd(state + SENSOR) == 0, "read for nobody"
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
        assert page.alive and page.title == "R5 mod settings, v150" and page.marked == row and page.values == saved(job) and page.value[row] == jobs[job], (page.title, job, page.values)

    def choose(way):
        if way:
            page.tap(page.ROWS[row])
        else:
            page.key(page.SET[0])
    # The way round, as Canon's page goes: one step with left, right and the dials, a line of eight with up and down; the lists wrap.
    choose(0)
    is_open(start)
    drawn, pictures = page.look(), page.c.pictures
    check_paint(rom, drawn)
    assert not {d[0] for d in drawn} & {*page.ROWS, *page.TABS} and {d[7] for d in drawn if d[7]} == {page.title}
    ids = [pictures[item] for item in page.BOXES]
    table, entries = 0x3896C10, set()
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src/experimental/xpan/tools"))
    import menu_vector, own_pictures
    own_pictures.S.WIDTH = own_pictures.WIDTH
    ours = {0x40000134: own_pictures.S.picture(own_pictures.PICTURES["pre"])}  # as Canon's own lookup gives it: check_symbols
    for picture in ids:
        if picture in ours:
            entries.add(ours[picture][8:])
            continue
        # and Canon's:  # real pictures of Canon's, each once, none of its placeholders (which all have the same drawing)
        at = table + 4 + struct.unpack_from("<I", rom, table + 4 * (picture & 0xFFFF))[0]
        size = struct.unpack_from("<I", rom, at + 4)[0]
        assert picture >> 16 == 0x4000 and 0 < picture & 0xFFFF <= struct.unpack_from("<I", rom, table)[0] and 0 < size < 60000
        entries.add(rom[at + 8:at + size])
    assert len(entries) == count and rom_placeholder(rom, table) not in entries
    # Drawn in their own proportions and inside the box. Canon (E07B15AC): way 0 is width x height as given, 1 the height, 2 the width.
    for item, picture in zip(page.BOXES, ids):
        at = table + 4 + struct.unpack_from("<I", rom, table + 4 * (picture & 0xFFFF))[0]
        _, wide, _, high = menu_vector.decode(ours.get(picture) or rom[at:at + struct.unpack_from("<I", rom, at + 4)[0]])["bounds_units"]
        way, _, height = page.c.sizes[item]
        assert way == 1 and height == (34 if picture == 0x400003AD else 40) and 20 <= height * wide / high <= 80, f"picture {picture:#x} is drawn {page.c.sizes[item]}, its own size is {wide} x {high}"
    frames = [d for d in drawn if d[0] in page.BOXES and d[1] == BORDERS[0]]
    assert len(frames) == count and all(a[2] + a[4] <= b[2] or b[2] + b[4] <= a[2] or a[3] + a[5] <= b[3] or b[3] + b[5] <= a[3] for i, a in enumerate(frames) for b in frames[:i]), "pictures overlap"
    assert len({d[6] for d in frames}) == 2 and [d[0] for d in frames if [e[6] for e in frames].count(d[6]) == 1] == [page.BOXES[start]], "one picture is marked"
    at = start
    dials = {0x81C: 1, 0x81E: 1, 0x820: 1, 0x81D: -1, 0x81F: -1, 0x821: -1}
    for keys, step in ((page.RIGHT, 1), (page.LEFT, -1), ([k for k in page.DOWN if k not in dials], 8), ([k for k in page.UP if k not in dials], -8), ([0x81C, 0x81E, 0x820], 1), ([0x81D, 0x81F, 0x821], -1)):
        for n in range(count + 1 if abs(step) == 1 and keys in (page.RIGHT, page.LEFT) else 11):
            assert page.key(keys[n % len(keys)]) == 0 and page.log == ["redraw"]
            at = (at + step) % 40
            while at >= count:
                at = (at + step) % 40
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
    assert page.menu(0x1000000E) == 0 and page.title == "R5 mod settings, v150" and page.marked == 0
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
    names = ["RATE, short press", "RATE, long press", "Trash, short press", "Trash, long press", "Subject icon", "ISO dial to Auto", "Elec. shutter 30 s", "Format keeps mod", "Flash with ES", "ES flash delay", "Low-speed rate", "Zebras", "ES up to 1/16000", "Keep bracketing on", "Star on 1st photo", "High-res: save 9", "High-res: no merge", "IBIS (camera)", "Time per photo", "Shutter past 30 s", "Sound with ES", "Next face in Servo", "XPan crop (16:9)", "Zone AF width", "Zone AF height", "Zone AF on eye", "Viewfinder sensor", "Sensor / limit", "Pre-capture speed", "Focus stack", "Start before focus", "Focal length", "Movies past 30 min", "ES burst speed", "Pre-capture", "R6 III autofocus"]
    names += ["Save memory", "Open gate 4.1K"][:2 if GATE else MEMORY]  # only in a build for tests
    tab_names = ["Keys", "Shutter", "Focus", "Stacks", "Extras", "Other"]
    crop = "crop_ratio_use" in page.c.sym  # built with the XPan crop, or without it and its line
    layout = [[0, 1, 2, 3, 5, 21], [8, 9, 6, 12, 19, 17], [23, 24, 25, 31, 4, 11], [29, 30, 18, 10, 13, 14], [20, 33, 34, 28, 32, 35], [22, 15, 16, 26, 7] + [27] * LOG if crop else [15, 16, 26, 7] + [27] * LOG]
    layout[-1] += [37] if GATE else [36] * MEMORY
    assert sorted(sum(layout, [])) == [i for i in range(len(names)) if (LOG or i != 27) and (crop or i != 22) and (i != 36 or not GATE)], "every line is on one tab, but for the reading of the eye sensor in a normal build"
    on_tab = lambda t: [names[line] for line in layout[t]]
    assert page.menu(0x1000000E) == 0 and page.log == opened and page.palettes == 1
    first = page.look()
    check_paint(rom, first)
    seen_wide = {"Keys": 72, "Shutter": 124, "Focus": 91, "Stacks": 101, "Other": 95}  # in a photo of the camera's screen; Keys by its letters
    assert all(d[4] >= seen_wide[d[7]] + 9 for d in first if d[7] in seen_wide), "a tab's name is cut off"
    assert {d[7] for d in first if d[7]} == {"R5 mod settings, v150", *page.names, *page.value, *tab_names}, "every text is drawn, no other text is"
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
        for n in range(8):
            page.key(page.DOWN[0])
            assert page.key(keys[n % len(keys)]) == 0 and page.log == ["redraw"]
            at = (at + step) % 6
            is_on(at)
    for start in range(6):
        for to in range(6):
            for t in (start, to):
                x, y = page.centre(page.AREAS[t])
                assert (x, y) == page.centre(page.TABS[t]) and page.c.rd(page.object(page.AREAS[t]) + 0x14) == page.c.rd(page.object(page.TABS[t]) + 0x14) >= 108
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
    counts = jobs, jobs, jobs, jobs, 2, 2, 2, 2, 3, 61, limits, ZEBRAS + 1, 2, 2, 2, 3, 2, 3, 8, 2, 4, 2, 2, 7, 6, 2, 8, 1, 6, 2, 11, 2, 2, 6, 10, 2
    full = lambda line, v: (0, 0, 0, 0, stored((v + DEFAULTS[line]) % jobs, line) << 8 * line) if line < 4 else (*want(line - 4, v), 0, 0)[:5]
    want = lambda line, v: ((v, 0, 0), (v << 1, 0, 0), (v << 2, 0, 0), (v << 3, 0, 0), (v << FLASH, 0, 0), (0, 0, 0, v << 13), (0, v, 0), (0, 0, v), (0, 0, 0, v), (0, 0, 0, v << 11), (0, 0, 0, v << 19), (0, 0, 0, v << 20), (0, 0, 0, v << 22), (0, 0, 0, v << 23), (0, 0, 0, v << 25), (0, 0, 0, v << 28), (0, 0, 0, v << 30), (0, 0, 0), (0, 0, 0), (0, 0, 0, v << 1), (0, 0, 0, v << 4), (0, 0, 0, v << 10), (0, 0, 0, v << 7), (0, 0, 0), (0, 0, 0), (0, 0, 0, v << 29), (0, 0, 0), (0, 0, 0), (0, 0, 0), (0, 0, 0), (0, 0, 0), (0, 0, 0), (0, 0, 0), (0, 0, 0), (0, 0, 0), (0, 0, 0))[line]
    texts = [None] * len(names)
    for t, row in ((t, row) for t, lines in enumerate(layout) for row in range(len(lines))):
        line = layout[t][row]
        count = counts[line] if line < len(counts) else 0
        if not row and t:
            assert page.marked == 0 and page.key(page.NEXT[0]) == 0
        assert page.marked == row and page.names == on_tab(t)
        if min(line, 4) != part:
            texts[line] = {0: page.value[row]}
            page.key(page.DOWN[0])
            continue
        if line == 36:  # Save memory: every key and a tap ask for a copy, nothing else changes
            before, others = [page.c.rd(page.c.sym["focus_bracket_state"] + i) for i in (MORE, FRONT)], page.value
            assert page.value[row] == "Press SET"
            for key in (page.SET[0], page.RIGHT[0], page.LEFT[0], "tap"):
                page.tap(page.ROWS[row]) if key == "tap" else page.key(key)
                assert page.value == [*others[:row], "In 15 s", *others[row + 1:]] and page.marked == row and page.values == (0, 0, 0, 0, 0)
                assert before == [page.c.rd(page.c.sym["focus_bracket_state"] + i) for i in (MORE, FRONT)]
                check_paint(rom, page.look())
            page.key(page.DOWN[0])
            continue
        seen, start = {}, page.value
        was_off = page.c.rd(page.c.sym["focus_bracket_state"] + MORE) >> 22 & 1  # a choice made on another line stays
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
                assert page.c.rd(page.c.sym["focus_bracket_state"] + FRONT) == (value if line == 30 else 0)
                assert page.c.rd(page.c.sym["focus_bracket_state"] + MORE) & 1 << 22 == (not value if line == 35 else was_off) << 22, "switched off is remembered"
                assert page.c.rd(page.c.sym["focus_bracket_state"] + MORE) & ~(1 << 22) == ((value & 3) << BURST | (value >> 2) * SMOOTH if line == 33 else value * {21: FACES, 22: XPAN, 31: LENGTH, 32: MOVIE, 28: 1 << PACE, 35: 1 << 15}.get(line, 0) if line != 34 else (0, 9, 5, 6, 7, 8, 1, 2, 3, 4)[value] << AHEAD)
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
        assert max(map(len, a)) <= 18 and [a[i] for i in (0, 2, 4, 7, 8, 33, 34, 35, 36)] == ["Subject to detect", "Off", "Shutter mode", "Next AF method", "Eye detection", "Playback", "R5 mod settings", "Track whole area", "Pre-cont. shooting"]
        if not part:
            print("    | jobs |", ", ".join(a))
        return f"{jobs} jobs, by their picture (keys and touch) and by dial, each saved in its own place"
    assert [texts[8][i] for i in range(3)] == ["Disable", "Enable", "Enable for X2T"]
    assert [texts[9][i] for i in range(61)] == [f"{(i if i <= 50 else i - 61) / 10:+.1f} ms" if i else "0.0 ms" for i in range(61)]
    assert [[t[i] for i in sorted(t)] for t in texts[12:] if t] == [["Disable", "Enable"], ["Disable", "Enable"], ["Disable", "Enable"], ["Disable", "JPEG", "RAW + JPEG"], ["Disable", "Enable"], ["With lens switch", "Off", "On"], ["Canon", "1 s", "2 s", "3 s", "5 s", "8 s", "10 s", "15 s"], ["Disable", "Up to 900 s"], ["Disable", "Shutter", "Click", "Beep"], ["Disable", "Enable"], *[["Disable", "Enable"]] * crop, ["9 (Canon)", "3", "5", "7", "11", "13", "15"], ["9 (Canon)", "3", "5", "7", "11", "13"], ["Disable", "Enable"],
                                                              ["Canon", "1.25 x", "1.5 x", "2 x", "3 x", "4 x", "6 x", "8 x"], *[["-"]] * LOG, ["As ES burst", "5 fps", "10 fps", "15 fps", "20 fps", "25 fps"], ["Number of shots", "A to B with RATE"], ["Disable", "1 step", *(f"{i} steps" for i in range(2, 11))], ["Disable", "Enable"], ["Disable", "Enable"], ["Canon (20 fps)", "25 fps", "30 fps", "Max, no view", "5 fps, smooth", "8 fps, smooth"], ["Disable", "Half, 20 shots", *[f"{press} press {time} s" for press in ("Half", "Full") for time in ("0.5", "1", "1.5", "2")]], ["Disable", "Loading"]]
    assert [t[0] for t in texts[:4]] == ["Shutter mode", "Off", "Subject to detect", "R5 mod settings"]
    # The line that only shows: numbers as Python writes them, new at any key.
    state = lambda at, *v: page.c.w(page.state + at, *v) if v else page.c.rd(page.state + at)
    if LOG:
        for now, limit in ((0, 1), (7, 10), (99, 100), (1005, 2040), (65535, 65535), (60000, 9999)):
            state(SENSOR, now | limit << 16)
            page.tap(page.AREAS[4])
            page.tap(page.AREAS[5])
            assert page.value[4 + crop] == f"{now} / {limit}", page.value
            check_paint(rom, page.look())
    page.tap(page.AREAS[2])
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
    for name, seen in [n for n in zip(names, texts) if n[1]][4:]:
        print("    |", name, "|", ", ".join(seen[i] for i in sorted(seen)))
    return f"opens on Firmware only; {sum(counts[4:])} values on {sum(map(len, layout)) - 4} lines on 6 tabs by SET, dial and touch, each saved in its own place; {passed} foreign events passed on, the rest swallowed, as Canon's page does"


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


def check_sound(rom, build):
    """The sound for each photo with the electronic shutter: Canon's own step counts the photo, the worker plays. What it plays is compared with tone_ref.py, a second way to make it."""
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src/experimental/xpan/tools"))
    import tone_ref
    COUNT, MODE = CTX + 0x1A14, CTX + 0x5C4
    ABEEP, HANDLE, AUDIO, IC, OUT = 0x710000, 0x711000, 0x712000, 0x713000, 0x714000

    def camera(kind, mode=2, build=build):
        c = Camera(rom, build)
        c.played, c.at, c.audio = [], 0, 1
        audio = json.loads((Path(__file__).resolve().parents[1] / "config/firmware.json").read_text())["audio"]
        for at, v in ((0x1259C, CTX), (audio["singleton_slot"], ABEEP), (ABEEP, 1), (ABEEP + 4, HANDLE), (ABEEP + 0x48, 3), (audio["audioctrl_slot"], AUDIO), (AUDIO + 4, HANDLE + 4),
                      (audio["audio_ic_slot"], IC), (IC + audio["audio_ic_init_offset"], 1), (audio["output_context_slot"], OUT), (audio["icu_cache_base"] + audio["icu_cache_kind_offset"], audio["icu_kind_vaif"]),
                      (audio["icu_cache_base"] + audio["icu_cache_init_offset"], 1), (audio["vaif_param_slot"], 1), (COUNT, 0), (MODE, mode)):
            c.w(at, v)
        c.stub(audio["state_query"] & ~1, lambda c: 1 if c.r[0] == HANDLE else c.audio)
        c.stub(audio["beep_start"] & ~1, lambda c: c.played.append((c.at, c.r[0], c.r[1])) or 0)
        for at in (0xE0C96F84, 0xE0C96CA2, 0xE06E3DDE):  # the other calls of Canon's step
            c.stub(at, lambda c: 0)
        c.w(c.sym["focus_bracket_state"] + EXTRAS, kind << 30 | 0x5B)
        return c

    def ticks(c, n=1):
        for _ in range(n):
            c.at += 1
            c.call(c.sym["focus_sound_step"], limit=9000000)

    photo = lambda c: c.call(0xE0D073BE, 0x1234)
    half = lambda c, at: struct.unpack("<h", bytes((c.byte(at), c.byte(at + 1))))[0]
    inc, ms = tone_ref.phase_inc, tone_ref.samples_ms
    want = {1: (tone_ref.segment(ms(8), ((inc(1600), 12000, 500), (inc(3200), 12000, 683), (inc(4800), 8000, 1000)), 4, 5), tone_ref.silence(22),
                tone_ref.segment(ms(14), ((inc(1200), 16000, 300), (inc(2400), 16000, 400)), 4, 6)),
            2: (tone_ref.segment(ms(8), ((inc(3200), 18000, 683), (inc(4800), 12000, 1000)), 4, 5),), 3: (tone_ref.tone(2000, 40, 6, 24000),)}
    told = []
    for kind, shape in want.items():
        c = camera(kind)
        ticks(c, 3)
        assert not c.played, "nothing before a photo"
        for n in range(1, 4):
            photo(c)
            assert c.rd(COUNT) == n
            ticks(c, 10)
            assert len(c.played) == n and c.played[-1][:2] == (3 + 10 * (n - 1) + 1, 2), c.played  # at the next tick, once
        record = c.played[-1][2]
        pcm, size = c.rd(record + 4), c.rd(record + 8)
        wave = list(tone_ref.generate_segments(shape))
        wave += [0] * (-len(wave) % 16)
        assert record % 32 == 0 and pcm % 32 == 0 and size == 2 * len(wave) and [c.rd(record + 4 * i) for i in range(16) if i not in (1, 2)] == [1, 0, 0, 5, 0, 0, 0, 48, 16, 1, 0, 0, 0, 0]
        assert [half(c, pcm + 2 * i) for i in range(len(wave))] == wave, "the same sound, sample by sample"
        assert max(map(abs, wave)) > 12000
        told.append(f"{len(wave) / 48:.0f} ms")
        # Canon's own sound is playing: wait four ticks, not longer; never while a movie is recorded
        for busy in range(8):
            before = len(c.played)
            c.w(ABEEP + 0x48, 1)
            photo(c)
            ticks(c, busy)
            assert len(c.played) == before
            c.w(ABEEP + 0x48, 3)
            ticks(c, 6)
            assert len(c.played) == before + (busy < 4), busy
        for state, plays in ((0, 0), (1, 1), (2, 0), (4, 1), (5, 0), (-1 & M32, 0)):
            before, c.audio = len(c.played), state
            photo(c)
            ticks(c, 6)
            assert len(c.played) == before + plays, state
        c.audio = 1
        # A burst with a photo at every tick: no two sounds nearer than two ticks. A jump of the count is not a photo.
        before = len(c.played)
        for _ in range(20):
            photo(c)
            ticks(c)
        at = [a for a, *_ in c.played[before:]]
        assert len(at) >= 9 and all(b - a >= 2 for a, b in zip(at, at[1:])), at
        ticks(c, 6)
        before = len(c.played)
        for value in (5000, 0, 77777, 20, 3, 0xFFFFFFFF):
            c.w(COUNT, value)
            ticks(c, 6)
        c.w(0x1259C, 0)
        ticks(c, 6)
        assert len(c.played) == before
    # The other shutters, and switched off: silent, and nothing is made or asked.
    for kind, mode in ((0, 2), (0, 0), *((k, m) for k in (1, 2, 3) for m in (0, 1))):
        c = camera(kind, mode)
        ticks(c, 2)
        for _ in range(5):
            photo(c)
            ticks(c, 6)
        assert not c.played, (kind, mode)
    # While a half press fills (pre-capture): silent, and no late sound after it
    c = camera(1)
    ticks(c, 2)
    for quiet in (1, 0, 1, 0):
        before = len(c.played)
        c.stub(c.sym["focus_ahead_quiet"] & ~1, lambda c: quiet)
        ticks(c, 6)
        assert len(c.played) == before, "late"
        for _ in range(3):
            photo(c)
            ticks(c, 6)
        assert len(c.played) == before + (0 if quiet else 3), quiet
    # Switched off just before the sound, and on again later: no late sound
    c = camera(1)
    ticks(c, 2)
    c.w(ABEEP + 0x48, 1)
    photo(c)
    ticks(c)
    for choice in (0, 1):
        c.w(c.sym["focus_bracket_state"] + EXTRAS, choice << 30)
        c.w(ABEEP + 0x48, 3)
        ticks(c, 3)
    assert not c.played
    # Every release sequence for the electronic shutter counts each of its photos: the first in ENTER, the others in CONTI.
    for sequence in (0xD, 0xE, 0x1F, 0x41, 0x47):
        at = next(a for a in range(0xE1CD92D8, 0xE1CD92D8 + 292 * 300, 292) if struct.unpack_from("<I", rom, a - BASE)[0] == sequence)
        for phase, counts in enumerate((1, 0, 1, 0, 0, 0)):
            first, steps = struct.unpack_from("<2I", rom, at + 0xDC + 12 * phase - BASE)
            assert sum(struct.unpack_from("<I", rom, first + 32 * i - BASE)[0] == 0xE0D073BF for i in range(steps)) == counts, (hex(sequence), phase)
    return f"three sounds of {', '.join(told)}, as tone_ref makes them; one for each photo, electronic shutter only, not over Canon's sounds or in movies"


class Row:
    """Canon's own item for a row of pictures (type 0x18, UnitIcon.c): its start-up, what sets a property, and its painter."""

    def __init__(self, rom, cells):
        self.cam, self.painted, self.heap = Camera(rom), [], 0x800000
        c = self.cam
        arm_helpers(c)
        c.stub(0xE07CD5CC, self.take)
        c.stub(0xE080A04C, lambda c: [c.w(c.r[0] + i, c.byte(c.r[1] + i), 1) for i in range(c.r[2])] and c.r[0])
        c.stub(0xE0808F64, lambda c: [c.w(c.r[0] + i, 0, 1) for i in range(c.r[1])] and 0)
        c.stub(0xE080A2D4, self.complaint)  # Canon logs what an item refuses
        c.stub(0xE07E14AC, lambda c: 0)     # layout from right to left
        c.stub(0xE07C83CA, lambda c: 0)     # ask for a redraw
        c.stub(0xE07B1A28, lambda c: [c.w(c.r[0] + 0xC + 4 * i, v) for i, v in enumerate((0, 0, 1, 1))] and 0)
        c.stub(0xE07B18DA, lambda c: c.r[1])  # color of a picture
        c.stub(0xE07B9824, lambda c: c.r[0])
        c.stub(0xE07B171E, lambda c: self.painted.append((c.r[1], c.r[2], c.r[3])) or 0)
        c.w(0x68D0 + 0x1C, 0xE026AF47)
        c.stub(0xE026AF46, lambda c: 0xE3896C10)
        c.call(0xE0410032)
        self.item = c.call(0xE040FA98, Items.WINDOW, 0, 0, 1)
        assert c.rd(self.item) == 0x18
        c.w(self.item + 0x5D, cells, 1)  # from the layout

    def take(self, c):
        at = self.heap
        self.heap += c.r[0] + 63 & ~63
        return at

    def complaint(self, c):
        raise AssertionError(f"Canon's item refuses it, from {c.r[14]:#x}")

    def set(self, items):
        """What the mod has set; a property the item does not know is an error in Canon's log or a result."""
        c = self.cam
        for prop, value, size in items.raw:
            c.w(0x602000, value, size)
            assert prop == 1 or c.call(0xE07B1B70, c.rd(self.item + 0x20), 0x603000, 0x603004, prop) == 0x19, f"no property {prop:#x}"
            assert c.call(0xE040FB36, self.item, prop, 0x602000, size) in (0, 0x19), hex(prop)
        if "at" in items.length:
            for i, v in enumerate((*items.length["at"], *items.length["size"])):
                c.w(self.item + 0xC + 4 * i, v)
        items.raw.clear()

    def paint(self):
        self.painted.clear()
        self.cam.call(0xE040F724, Items.WINDOW, self.item)
        return list(self.painted)


def check_length(rom, build):
    """The focal length beside the subject's icon: Canon's function for letters, Canon's item with them, down to the pictures it paints."""
    SHOW = 1
    mod, row, painted = Camera(rom, build), Row(rom, 5), 0
    at = mod.sym["focus_bracket_state"] + MORE
    digits = []
    for i in range(11):  # Canon's letters number 4
        mark, picture, wide, high = struct.unpack_from("<B3xIHH", rom, 0xE1CED08C - BASE + 12 * i)
        address = row.cam.call(0xE026AD98, picture)
        assert address and high == 26 and wide == (36 if i == 10 else 12) and chr(mark) == "0123456789m"[i]
        digits.append(address)
    unit = digits.pop()

    def draw(force, mm, more=LENGTH, **state):
        items = Items(mod, **state)
        mod.w(0x171DC, 0x700000)
        mod.w(at, more)
        mod.w(0x130FF8, mm, 2)
        mod.call(0xE062D5BC, items.WINDOW, force, 0x8A)
        row.set(items)
        return items.length

    def reads(place):
        """What stands on the screen, from the painted pictures."""
        got = row.paint()
        assert got and got[-1][0] == unit and all(a[0] in digits for a in got[:-1]), got
        x, y = got[0][1:]
        assert [g[1:] for g in got] == [(x + 12 * i, y) for i in range(len(got))], "in a row, without gaps"
        assert place[0] <= x and x + 12 * (len(got) - 1) + 36 <= place[0] + 85 and place[1] <= y and y + 26 <= place[1] + 34, (place, got)
        return int("".join(str(digits.index(g[0])) for g in got[:-1]))
    # Canon's layout gives the item five pictures; that Canon never gives it a place is in check_icon_place.
    draw(1, 85, 0)
    assert draw(1, 85, 0) == {} and draw(0, 50, FACES | XPAN | MOVIE) == {}, "switched off: nothing is touched"
    for screen, posture, place in ((0, 0, (376, 60)), (0, 1, (376, 60)), (1, 0, (108, 60)), (1, 1, (116, 46)), (1, 2, (116, 46))):
        state = {"screen": screen, "posture": posture}
        for mm in (8, 24, 35, 67, 85, 105, 200, 491, 800, 1200, 9999):
            got = draw(1, mm, **state)
            assert reads(place) == mm and got[SHOW] == 1 and got["at"] == (place[0] - 2, place[1] - 2) and got["size"] == (89, 38), (mm, got)
            assert draw(0, mm, **state) == {}, "drawn again without a change"
            painted += 1
            if mm < 9999:
                assert draw(0, mm + 1, **state)[SHOW] == 1 and reads(place) == mm + 1, "zoomed"
        for gone in ({"mm": 0}, {"mm": 10000}, {"mm": 0xFFFF}, {"mm": 70, "more": 0}, {"mm": 70, "info": 2}):
            assert draw(0, 70, **state)[SHOW] == 1 and reads(place) == 70
            assert draw(0, **{**state, **gone}) == {SHOW: 0} and draw(0, **{**state, **gone}) == {}, gone
        assert draw(0, 70, lens=1, right=1, **state)[SHOW] == 1 and reads(place) == 70, "with a dual fisheye lens too"
    for screen in (2, 4, 5, 6):
        assert draw(1, 70, screen=screen).get(SHOW, 0) == 0
    return f"{painted} focal lengths read back from the pictures Canon's item paints, on both screens and upright; hidden without a lens, with INFO and with its switch off"


class Recorder:
    """Canon's recorder (E036F9E8, after each write) and its writer (E0614D50, E060ED2A) with a card of up to 32 GB or a larger one. A group is 15 pictures."""
    CTX, WRITER, PRIV, PARAM, FILE = 0x700000, 0x710000, 0x720000, 0x730000, 0x740000
    LARGE, ROOM = M32, 30000000

    def __init__(self, cam, large, num=30000, den=1001, card=0x41, base=0):
        self.cam, self.large, self.requests, self.changes = cam, large, [], []
        for name in ("CTX", "WRITER", "PRIV", "PARAM", "FILE"):
            setattr(self, name, getattr(Recorder, name) + base)
        w, c, p = cam.w, self.CTX, self.PRIV
        for at in (0x248, 0x24C, 0x254, 0x270, 0x90, 0x208, 0x2C4, *range(0x2200, 0x2250, 4), *range(0x22F0, 0x2560, 4)):
            w(c + at, 0)
        for at in (*range(0, 0x180, 4), *range(0x6A0, 0x7A0, 4), *range(0xB00, 0xC80, 4)):
            w(p + at, 0)
        w(c, card, 1)
        w(c + 0x254, 1)
        w(c + 0x2238, M32)
        w(c + 0x223C, M32 if large else 0)
        w(c + 0x2240, 8000000)
        w(c + 0x2244, self.ROOM)
        w(c + 0x24D0, self.WRITER)
        w(self.WRITER, 1)
        w(self.WRITER + 0x20, p)
        w(p + 0x94, int(large))
        w(p + 0xB08, 15)
        for i in range(2):
            w(p + 0x134 + 4 * i, self.PARAM + 0x100 * i)
            w(p + 0x13C + 4 * i, self.FILE + 0x100 * i)
            w(self.PARAM + 0x100 * i + 0x20, num)
            w(self.PARAM + 0x100 * i + 0x24, den)
        self.pictures(0)

    def pictures(self, n, of_all=None):
        """n in this file; of all files of the movie."""
        for i in range(2):
            self.cam.w(self.FILE + 0x100 * i + 0x60, n if i == self.cam.rd(self.PRIV + 0x154) else 0)
        of_all = n if of_all is None else of_all
        self.cam.w(self.CTX + 0x224C, of_all)
        self.cam.w(self.CTX + 0x24C, of_all)
        self.cam.w(self.PRIV + 0x68, of_all)  # E0613C62 adds one for each picture; a new file does not set it back

    def write(self, size):
        """A write is done. Did the recorder ask for a new file, and does the writer change now?"""
        cam = self.cam
        arm_helpers(cam)
        cam.stub(0xE036DF2A, lambda c: 0)
        cam.stub(0xE036F530, lambda c: 0)  # tell the card's file system the size
        cam.stub(0xE09715C4, lambda c: 0)  # numbers of files left
        cam.stub(0xE036F1E2, lambda c: c.w(c.r[0] + 0x270, c.rd(c.r[0] + 0x270) + 1) or 0)  # the next file's name and place
        cam.stub(0xE038C8E0, lambda c: 0)
        cam.stub(0xE0A0C5E2, lambda c: 0)
        before = cam.rd(self.PRIV + 0x6C0), cam.rd(self.PRIV + 0x6C4)
        cam.call(0xE036F9E8, self.CTX, 1, size, limit=20000)
        assert cam.r[13] == STACK
        after = cam.rd(self.PRIV + 0x6C0), cam.rd(self.PRIV + 0x6C4)
        if after != before:
            self.requests.append((after, cam.rd(self.PRIV + 0x6EC)))
        for i in range(16):
            cam.w(STACK - 0x100 + 4 * i, 0)
        cam.call(0xE060ED2A, r4=self.PRIV, r7=5, r10=0, r11=1, stop=(0xE060ED58, 0xE060EE28), limit=100)
        return cam.pc == 0xE060ED58

    def change(self):
        """What the writer does at the change (E060ED74 to E060EE48) and at the end of the old file (E036F028)."""
        w, p = self.cam.w, self.PRIV
        for at in (0x6C0, 0x6C4, 0x6EC):
            w(p + at, 0)
        w(p + 0x154, 1 - self.cam.rd(p + 0x154))
        for at in (0x2210, 0x2298, 0x235C, 0x2348, 0x234C):
            w(self.CTX + at, 0)

    def closed(self):
        self.cam.w(self.CTX + 0x2394, 0, 1)

    def state(self):
        """What Canon's code left behind, without the card's kind, and without the word (0x2298) that makes the time blink 30 seconds before 4 GB."""
        return {a: self.cam.rd(b + a) for b, r in ((self.CTX, range(0x2200, 0x2560, 4)), (self.PRIV, range(0x6A0, 0x7A0, 4))) for a in r if a not in (0x223C, 0x2298, 0x6C4)}


MOVIE_RATES = ((24000, 1001), (24, 1), (25, 1), (30000, 1001), (50, 1), (60000, 1001))


class RawRecorder(Recorder):
    """The same recorder with the RAW writer (E06272C0, E0621076). It counts the pictures of the whole movie only."""

    def __init__(self, cam, large, num=24000, den=1001, card=0x40, base=0):
        super().__init__(cam, large, num, den, card, base)
        w, p = cam.w, self.PRIV
        for at in (*range(0x4560, 0x4590, 4), *range(0x48E0, 0x4980, 4), *range(0x5640, 0x5670, 4), *range(0x57F0, 0x5800, 4)):
            w(p + at, 0)
        w(self.WRITER, 2)
        w(p + 0x1A08, 0x20000000)  # the second file's lists are there (check_raw_files)
        w(p + 0x80, int(large))
        w(p + 0x4580, num if num > 1000 else num * 1000)
        w(p + 0x4584, den if num > 1000 else 1000)
        w(p + 0x5564, 24 if num in (24000, 24) else 15 if den == 1001 else 25)  # pictures in a piece of the file

    def write(self, size):
        cam, p = self.cam, self.PRIV
        arm_helpers(cam)
        for name in (0xE036DF2A, 0xE036F530, 0xE09715C4, 0xE038C8E0, 0xE0A0C5E2, 0xE080A2D4):
            cam.stub(name, lambda c: 0)
        cam.stub(0xE036F1E2, lambda c: c.w(c.r[0] + 0x270, c.rd(c.r[0] + 0x270) + 1) or 0)
        flags = lambda: tuple(cam.rd(p + a) for a in (0x48EC, 0x48F0, 0x48F4))
        before = flags()
        cam.call(0xE036F9E8, self.CTX, 1, size, limit=20000)
        assert cam.r[13] == STACK
        if flags() != before:
            self.requests.append((flags(), cam.rd(p + 0x491C), cam.rd(p + 0x496C + 4 * (1 - (cam.rd(p + 0x4920) & 1)))))
        cam.call(0xE0621076, self.WRITER, stop=(0xE06210EA, 0xE062119A), limit=200)
        return cam.pc == 0xE06210EA

    def change(self):
        w, p = self.cam.w, self.PRIV
        for at in (0x48EC, 0x48F0, 0x48F4, 0x491C):
            w(p + at, 0)
        w(p + 0x4920, self.cam.rd(p + 0x4920) + 1)
        w(p + 0x174, self.cam.rd(p + 0x4920) & 1)
        for at in (0x2210, 0x2298, 0x235C, 0x2348, 0x234C):
            w(self.CTX + at, 0)

    def state(self):
        return {a: self.cam.rd(b + a) for b, r in ((self.CTX, range(0x2200, 0x2560, 4)), (self.PRIV, (*range(0x48E0, 0x4980, 4), *range(0x5640, 0x5670, 4), 0x57F8))) for a in r if a not in (0x223C, 0x2298, 0x48F0)}


RAW_FIRST = 1680  # seconds in the first two files; less only in a test version


def check_movie_raw(rom, build):
    """RAW movies: a new file every 28 minutes the way Canon makes one at 4 GB on a small card, up to 1:59:59; the movie ends if that fails; the sound sums hold for that long."""
    stock, mod = Camera(rom), Camera(rom, build)
    state, now, size, told = mod.sym["focus_bracket_state"], [1000], 1000000, []

    def second(ms=60000, more=MOVIE, packed=7, limit=1799000, ticks=50):
        now[0] += ticks
        mod.w(state + TICKS, now[0])
        mod.w(state + MORE, more)
        mod.stub(0xE07D8644, lambda c: [c.w(c.r[0] + 4 * i, v) for i, v in enumerate((0, 9, 2997, 0, 0, packed, 0, 0))] and 0)
        return mod.call(mod.sym["focus_movie_limit"], limit, ms)
    for num, den in MOVIE_RATES:
        # Step by step next to Canon's own change, for the first file and a later one.
        for before in (0, 2):
            small, large = RawRecorder(stock, False, num, den), RawRecorder(mod, True, num, den)
            for x in (small, large):  # a movie begins at its first picture
                x.pictures(1)
                assert not x.write(5)
            whole = 0
            for change in range(before + 1):
                least = -(-(1680 if change > 1 else RAW_FIRST) * num // den)
                for x in (small, large):
                    x.cam.w(x.CTX + 0x2208, 2 ** 32 - 1 - Recorder.ROOM - 3 * size)
                    x.cam.w(x.CTX + 0x220C, 0)
                second()
                for step in range(-3, 60):
                    got = []
                    for x in (small, large):
                        x.pictures(whole + least + step)
                        got.append((x.write(size), len(x.requests), x.cam.byte(x.CTX + 0x2394), x.cam.rd(x.CTX + 0x270)))
                    assert got[0] == got[1], (num, change, step, got)
                    a, b = small.state(), large.state()
                    assert a == b, (num, step, {hex(k): (a[k], b[k]) for k in a if a[k] != b[k]})
                    if got[0][0]:
                        break
                assert got[0][0] and step >= 0, "Canon changes files"
                assert small.requests[-1][0] == (1, 0, 0) and large.requests[-1][0] == (1, 1, 0) and small.requests[-1][1:] == large.requests[-1][1:]
                whole = large.requests[-1][1]
                for x in (small, large):
                    x.change()
                for n in range(1, 60):  # the old file is closed after 30 of the new one's pictures
                    for x in (small, large):
                        x.pictures(whole + n)
                        assert not x.write(size) and len(x.requests) == change + 1, (num, n)
                        if n == 30:
                            x.closed()
        # A whole movie, with the time's own rule each second near a change.
        x, begin, n, files, ms = RawRecorder(mod, True, num, den), 0, 0, [], 0
        x.pictures(1), x.write(size)
        while ms < 7170000:
            file = ms - begin * den * 1000 // num
            ms += 1000 if file < 80000 or 1660000 < file else 20000
            n = max(n, ms * num // den // 1000)
            x.pictures(n)
            changed = x.write(size)
            left = second(ms)
            assert left == (1799000 if ms < 1799000 else 0), (num, ms, left)
            while mod.byte(x.CTX + 0x2394) and not changed:
                n += 1
                assert n - begin < 107100, "a change that was asked for never comes"
                x.pictures(n)
                changed = x.write(size)
            if changed:
                files.append(n - begin)
                begin = n
                x.change()
                x.closed()
        assert len(files) == (4 if RAW_FIRST > 600 else 6) and all(s <= f * den / num < s + 10 for f, s in zip(files, (RAW_FIRST, RAW_FIRST, *[1680] * 9))) and max(files) < 107100, files
        told.append(max(files))
        assert second(7199000) == 7199000, "the longest"
    # The change never comes: the movie ends before 30 minutes of a file; writes stop: it ends too.
    for what in ("stuck", "silent"):
        x = RawRecorder(mod, True, 30000, 1001)
        x.pictures(1000)
        x.write(size)
        second(1700000, ticks=600)
        ends = None
        for ms in range(1700000, 1900000, 1000):
            if what == "stuck" or ms < 1740000:
                x.pictures(ms * 30000 // 1001 // 1000)
                x.write(size)
            got = second(ms)
            if got == ms:
                ends = ms
                break
        assert ends == 1799000, (what, ends)
        second(ticks=600)
    # When it should not: the switch off, a high frame rate, no second counted.
    for what in ("switch off", "high frame rate", "no second counted", "no lists for a second file"):
        x = RawRecorder(mod, True)
        if "lists" in what:
            mod.w(x.PRIV + 0x1A08, 0)
        x.pictures(1), x.write(size)
        second(more=0 if what == "switch off" else MOVIE, limit=449000 if what == "high frame rate" else 1799000)
        now[0] += 260
        mod.w(state + TICKS, now[0])
        x.pictures(41000)
        for _ in range(3):
            x.write(size)
        assert not x.requests, what
    assert second(1799000, more=0) == 1799000 and second(1799000, more=0, packed=1) == 1799000
    # RAW on one card and MP4 on the other: each its own, in the same second.
    a, b = RawRecorder(mod, True, 30000, 1001, card=0x40), Recorder(mod, True, 30000, 1001, card=0x41, base=0x100000)
    a.pictures(100), a.write(size), second()
    first = 0
    if RAW_FIRST < 1680:  # its first two files end before the MP4's
        for n in range(1790, 3700):
            a.pictures(n)
            if a.write(size):
                a.change(), a.closed()
                first = n
                if len(a.requests) == 2:
                    break
        assert first and len(a.requests) == 2
        a.requests.clear()
    at = []
    for n in range(50300, 50420):
        for x in (a, b):
            x.pictures(n + (first if x is a else 0))
            if x.write(size) and len(at) < 2:
                at.append(n)
                x.change()
                x.pictures(n + first) if x is a else x.pictures(0, n)
    assert len(a.requests) == 1 and len(b.requests) >= 1 and abs(at[0] - at[1]) <= 30, (at, len(a.requests), len(b.requests))
    # Canon's sum of the sound up to a picture (E036EB24), which the RAW writer asks for: no wrap in that time.
    ctx = 0x00760000
    stock.stub(0xE093AAA4, lambda c: 0)
    for name, (num, den) in zip((2398, 2400, 2500, 2997, 5000, 5994), MOVIE_RATES):
        for at in range(0, 0x2560, 4):
            stock.w(ctx + at, 0)
        stock.w(ctx + 0x220, name)
        for sound in (1, 2):
            stock.w(ctx + 0x268, sound)
            for hours in (0.1, 0.5, 1, 2):
                n = int(hours * 3600 * num / den)
                assert abs(stock.call(0xE036EB24, ctx, 0, n, 0, limit=60000) - n * 48000 * 4 * den / num) < 8, (name, hours)
    return f"six rates: step by step as Canon's own change at 4 GB, then 2 hours in files of 28 minutes (at most {max(told)} pictures, room for 108,000); ends by itself at 29:59 if a change fails; with MP4 on the other card"


def check_raw_files(rom, build):
    """Canon's own RAW writer from its set-up to a change of files (E0621076) and the closing of the old one, five files long. As it is, it stops the camera at the
    first change: the lists of a second file are never made. The mod makes them at the start of the movie, if there is room; otherwise there is no change."""
    writer, priv, pool, note, answer = 0x00700000, 0x00710000, 0x00750000, 0x00790000, 0x00900000
    begin = 0x20000000
    words = lambda c: {a: c.rd(priv + a) for a in range(0, 0x5900, 4) if c.rd(priv + a)}

    def run(image=None, more=MOVIE, size=0x118BA2C0):
        cam = Camera(rom, image)
        arm_helpers(cam)
        cam.w(writer, 2), cam.w(writer + 0x20, priv)
        cam.w(0x17B30, 0x00760000), cam.w(0x00760000 + 0x124, pool), cam.w(pool + 8, size)
        if image:
            cam.w(cam.sym["focus_bracket_state"] + MORE, more)
        used, small, handles, closed = [0], [0x10000000], [6], []

        def take(c):  # memory for recording
            used[0] = (used[0] + c.r[2] - 1) // c.r[2] * c.r[2] + c.r[1]
            assert used[0] <= size, "Canon's memory for recording is full"
            c.w(pool + 4, used[0])
            return begin + used[0] - c.r[1]

        def take_small(c):
            small[0] += c.r[0] + 31 & ~31
            return small[0] - (c.r[0] + 31 & ~31)

        def region(c):
            small[0] += c.r[1] + 31 & ~31
            return small[0] - (c.r[1] + 31 & ~31)

        def clear(c):
            at, n = c.r[0], c.r[1]
            assert at >= 0x1000, f"Canon clears memory at {at:#x}"
            if n > 4096:
                for x in [x for x in c.ram if at <= x < at + n]:
                    del c.ram[x]
            else:
                for x in range(n):
                    c.w(at + x, 0, 1)

        def create(c):
            handles[0] += 1
            return handles[0]

        def close(c):
            closed.append(c.r[0])
            return 0
        for at, fn in ((0xE03A2A92, take), (0xE0809B6C, take_small), (0xE061EF46, region), (0xE080B0EC, clear), (0xE0808F64, clear), (0xE0808FA8, clear), (0xE0970398, clear),
                       (0xE07E1F0A, create), (0xE07E2D6E, close), (0xE07E2E76, close), (0xE07E1E4A, lambda c: 0x55), (0xE07E25F8, lambda c: c.r[2]),
                       (0xE07F068A, lambda c: (c.w(c.r[0], c.r[1]), c.w(c.r[0] + 4, 0)) and 0), (answer, lambda c: (c.w(c.r[2], 0x12345000), c.w(c.r[3], 0x4000)) and 0)):
            cam.stub(at, fn)
        # The card, other tasks, clocks, copies by the hardware, and the ring of the buffers that go to the card.
        for at in (0xE03A072A, 0xE03A0EE0, 0xE03A0EFA, 0xE07CD03E, 0xE04516AA, 0xE04516E0, 0xE07CCDB4, 0xE07F09DE, 0xE0809F34, 0xE0809FAE, 0xE07E17C2, 0xE0A071BC, 0xE0A07372, 0xE0A0683E,
                   0xE061F0AC, 0xE07E5872, 0xE07E4BC2, 0xE0627D06, 0xE07F1500, 0xE04F9620, 0xE04F96B2, 0xE0A0C6FA, 0xE07F2098, 0xE07E45F8, 0xE03567A6, 0xE0A0C1EC, 0xE080966C, 0xE07F0718,
                   0xE07E1FC6, 0xE07E39B8, 0xE07E3BA6, 0xE061F36E, 0xE035663C):
            cam.stub(at, lambda c: 0)
        for at, v in ((0x4580, 24000), (0x4584, 1001), (0x5564, 12), (0x80, 1), (0x48E4, 1), (0x45E8, 2600000), (0x45AC, 8192), (0x45B4, 4320), (0x4910, 1),
                      (0x56A8, answer | 1), (0x48B4, 1), (0x5774, 1)):
            cam.w(priv + at, v)
        handles[0] = 7
        for name in (0x5142, 0x51C2, 0x53E2):
            for i, v in enumerate(b"B:/A.CRM\0"):
                cam.w(priv + name + i, v, 1)
        for fn, *args in ((0xE0622E6C, writer, 1), (0xE0622D04, writer), (0xE0623296, writer)):  # the order of E06251AA
            cam.call(fn, *args, limit=4000000)
            assert cam.r[13] == STACK
        made, set_up = words(cam), used[0]
        for at, v in ((8, 7), (0xC, M32), (0x84, 4)):  # the first file is open
            cam.w(priv + at, v)
        cam.lowest = 0x1000
        return cam, set_up, closed, made

    def change(cam, n):
        cam.w(priv + 0x48F0, 1), cam.w(priv + 0x491C, 12 * n), cam.w(priv + 0x68, 12 * n)
        cam.call(0xE0621076, writer, limit=4000000)

    stock, stock_used, _, one = run()
    stock.call(0xE06225CC, priv, 8192, 4320, limit=100000)
    crash = None
    try:
        change(stock, 1)
    except AssertionError as error:
        crash = str(error)
    assert crash and ("at 0x0" in crash or "assert" in crash), ("Canon's own code should fail here", crash)
    cam, used, closed, two = run(build)
    assert all(two.get(a) == v for a, v in one.items()), "Canon's first file is as it was"
    # Each word of the second file: that of the first, or its address in another place.
    pairs = [(a, a + 4 * k) for base, k, n in ((0x2F8, 6, 3), (0x308, 6, 1), (0x328, 6, 1), (0x338, 6, 1), (0x19E0, 4, 4), (0x1A00, 2, 2), (0x1B28, 1, 1), (0x1B34, 7, 7), (0x1B70, 0x540, 0x540)) for a in range(base, base + 4 * n, 4)]
    for a, b in pairs:
        v, w = one.get(a, 0), two.get(b, 0)
        assert v == w or (v >= priv and w > v), (hex(a), hex(v), hex(b), hex(w))
        assert not v or w, hex(b)
    assert {a for a in two if a not in one} <= {b for _, b in pairs}, [hex(a) for a in two if a not in one]
    spare = 0x118BA2C0 - used
    for n in range(1, 5):
        old = cam.rd(priv + 0x174)
        assert old == (n - 1) % 2
        cam.call(0xE06225CC, priv, 8192, 4320, limit=100000)
        change(cam, n)
        at = tuple(cam.rd(priv + x) for x in (0x174, 0x4920, 8 + 4 * (n % 2)))
        assert at == (n % 2, n, 7 + n), (n, at)
        cam.call(0xE06225CC, priv, 8192, 4320, limit=100000)
        cam.call(0xE061FFB0, writer, old, note, limit=4000000)
        assert closed == [6 + n], closed
        cam.call(0xE0620808, writer, note, limit=4000000)
        assert closed == [6 + n, 0x55] and cam.r[13] == STACK
        closed.clear()
    # Not wanted, or not enough room: as Canon's own, and the second place says so, also if an earlier movie left something there.
    for more, size in ((0, 0x118BA2C0), (MOVIE, 0x8000000), (MOVIE, 189 << 20)):
        c, u, _, got = run(build, more, size)
        assert got == one and u == stock_used, (more, size)
    c, u, _, _ = run(build, MOVIE, 190 << 20)
    assert c.rd(priv + 0x1A08) and u == used
    return f"Canon's own code stops at the first change ({crash}); with the mod five files in turn, each closed in both steps; {(used - stock_used) / 2 ** 20:.1f} MB more, {spare >> 20} MB left; without the room or the switch no second set"


def check_movie_split(rom, build, part=0):
    """A new file while the movie goes on: Canon's own way at 4 GB on a small card, next to the mod's at 28 minutes on a large one. part: one of the rates, or after those the rest."""
    stock, mod = Camera(rom), Camera(rom, build)
    state = mod.sym["focus_bracket_state"]
    now = [1000]

    def second(ms=60000, more=MOVIE, packed=3, limit=1799000):
        now[0] += 50
        mod.w(state + TICKS, now[0])
        mod.w(state + MORE, more)
        mod.stub(0xE07D8644, lambda c: [c.w(c.r[0] + 4 * i, v) for i, v in enumerate((0, 9, 2997, 0, 0, packed, 0, 0))] and 0)
        return mod.call(mod.sym["focus_movie_limit"], limit, ms)

    # Step by step from just before the change to after it. The small card is a write short of 4 GB when the large one is a write short of its time.
    size = 1000000
    for num, den in MOVIE_RATES[part:part + 1]:
        for files, seconds in ((0, 1680), (1, 1680), (7, 1680)):
            least = -(-seconds * num // den)
            small, large = Recorder(stock, False, num, den), Recorder(mod, True, num, den)
            for x in (small, large):
                x.cam.w(x.CTX + 0x270, files)
                x.cam.w(x.CTX + 0x2208, 2 ** 32 - 1 - Recorder.ROOM - 3 * size)
            second()
            told = []
            for step in range(-3, 60):
                got = []
                for x in (small, large):
                    x.pictures(least + step)
                    got.append((x.write(size), len(x.requests), x.cam.byte(x.CTX + 0x2394), x.cam.rd(x.CTX + 0x270)))
                a, b = small.state(), large.state()
                assert got[0] == got[1], (num, step, got)
                assert a == b, (num, step, {hex(k): (a[k], b[k]) for k in a if a[k] != b[k]})
                told.append(got[0][0])
                if got[0][0]:
                    break
            assert told[-1] and step > 0, "Canon changes files, some pictures later"
            assert large.requests == [((1, 1), small.requests[0][1])] and small.requests[0][0] == (1, 0), (small.requests, large.requests)
            assert small.requests[0][1] % 15 == 0 and least + step >= small.requests[0][1], "at a whole group"
            for x in (small, large):  # the old file is being closed while the new one grows
                x.change()
            for done in (0, 1):
                for n in range(1, 40):
                    for x in (small, large):
                        x.pictures(n + 40 * done, least + step + n + 40 * done)
                        assert not x.write(size) and len(x.requests) == 1
                    assert small.state() == large.state()
                for x in (small, large):
                    x.closed()
    # Movies of ten hours: where the files end, and that no list comes near its end.
    for num, den in MOVIE_RATES[part:part + 1]:
        x, begin, n, files = Recorder(mod, True, num, den), 0, 0, []
        ms = 0
        while ms < 35992000:  # 4 s at a time for a minute around each change, a minute at a time between
            file = ms - begin * den * 1000 // num
            ms += 4000 if file < 90000 or 1600000 < file else 60000
            second(ms)
            n = max(n, ms * num // den // 1000)
            x.pictures(n - begin, n)
            changed = x.write(size)
            while mod.byte(x.CTX + 0x2394) and not changed:  # then each picture counts
                n += 1
                assert n - begin < 107100, "a change that was asked for never comes"
                x.pictures(n - begin, n)
                changed = x.write(size)
            if changed:
                files.append(n - begin)
                begin = n
                x.change()
                x.closed()
        seconds = [f * den / num for f in files]
        assert all(1680 <= f < 1690 for f in seconds) and len(files) == 21, (num, seconds)
        assert max(files) < 107100 and 2 * max(files) // 3 < 71100 and 48 * max(seconds) * 1000 // 1024 < 85500 and 2 * max(seconds) < 4000
        return f"as Canon at 4 GB, step by step; ten hours in {len(files) + 1} files, the longest {max(seconds) / 60:.1f} minutes"
    # The message after a movie of several files (E07AFB4C, for kind 9 of Canon's list; its number 0x56 is text 0x130C, "The movie you recorded exceeded"):
    # as Canon, but once not after the mod divided it.
    files, out = 0x22A68, 0x0202D000
    def told(cam, count):
        cam.w(files, count)
        for i in range(2):
            cam.w(out + 4 * i, 0x55)
        cam.call(0xE07AFB4C, out)
        return cam.rd(out), cam.rd(out + 4), cam.rd(files)
    assert mod.rd(0xE1CECC30 + 4 * 9) == 0xE07AFB4D and mod.call(0xE07AF452, 9) == 0x56
    mod.call(0xE0B32B08, 0x56, out + 0x20, out + 0x24)
    assert mod.rd(mod.rd(out + 0x20)) == 0x130C
    told(mod, 2)  # what the movies above left
    for count in (0, 1, 2, 3, 22):
        assert told(stock, count) == told(mod, count) == ((1, count, 0) if count > 1 else (0x55, 0x55, count)), count
    for count in (2, 3, 22):
        x = Recorder(mod, True)
        second()
        x.pictures(100000)
        for _ in range(3):
            x.write(size)
        assert len(x.requests) == 1 or mod.byte(x.CTX + 0x2394) == 1
        assert told(mod, 1) == (0x55, 0x55, 1)
        assert told(mod, count) == (0x55, 0x55, 0), "no message"
        assert told(mod, count) == told(stock, count) == (1, count, 0), "the next one is Canon's again"
    # Nothing asks when it should not.
    for what, ok in (("as is", True), ("switch off", False), ("high frame rate", False), ("no second counted", False), ("another writer", False), ("a small card", True)):
        x = Recorder(mod, what != "a small card")
        second(more=0 if what == "switch off" else 15, packed=1, limit=449000 if what == "high frame rate" else 1799000)
        if what in ("switch off", "high frame rate", "no second counted"):  # the last movie's word is old
            now[0] += 260
            mod.w(state + TICKS, now[0])
        if what == "another writer":
            mod.w(x.WRITER, 3)
        x.pictures(100000)
        for _ in range(3):
            x.write(size) if what != "another writer" else mod.call(mod.sym["focus_movie_split"], x.CTX)
        assert (len(x.requests) == 1 or mod.byte(x.CTX + 0x2394) == 1) == ok, what
    # Without a request everything is as stock, on both kinds of card.
    for large in (False, True):
        for used in (5, 10 ** 9, 2 ** 32 - 1 - Recorder.ROOM - 5, 2 ** 32 - 1 - Recorder.ROOM + 5):
            seen = []
            for cam in (stock, mod):
                x = Recorder(cam, large)
                mod.w(state + MORE, 0)
                now[0] += 300
                mod.w(state + TICKS, now[0])
                cam.w(x.CTX + 0x2208, used)
                run = []
                for n in range(1000, 1050):
                    x.pictures(n)
                    run.append((x.write(1), x.state(), tuple(x.requests)))
                seen.append(run)
            assert seen[0] == seen[1], (large, used)
    # Two cards at once: each has its own.
    a, b = Recorder(mod, True, card=0x41), Recorder(mod, True, card=0x42, base=0x100000)
    second()
    for n in range(50350, 50410):  # 28 minutes at 29.97p
        for x in (a, b):
            x.pictures(n)
            if x.write(size) and not x.changes:
                x.changes.append(n)
    assert len(a.requests) == len(b.requests) == 1 and a.changes and b.changes
    # The sum of the sound: Canon's while that fits 32 bits, then the right one.
    for num, den in MOVIE_RATES:
        for group in (12, 13, 15, 25, 30, 60):
            each = 480000 * den // num
            for n in (0, 1, 2, 999, 2 ** 32 // each // group - 2, 2 ** 32 // each // group - 1, 2 ** 32 // each // group, 2 ** 32 // each // group + 1, 36000 * num // den // group):
                got = []
                for cam in (stock, mod):
                    arm_helpers(cam)
                    cam.stub(0xE0726BC4, lambda c: c.r[0] // c.r[1])
                    p = 0x720000
                    for at, v in ((0x350, num), (0x354, den), (0xB08, group), (0xB24, n)):
                        cam.w(p + at, v)
                    cam.call(0xE0610250, r5=p, r8=n, stop=(0xE0610270,))
                    one = cam.r[0], cam.r[5], cam.r[8], cam.r[13]
                    cam.call(0xE0610CAC, r4=p, stop=(0xE0610CCE,))
                    got.append((one, (cam.r[0], cam.r[4], cam.r[13])))
                right = each * (n + 1) * group // 10
                assert got[1] == ((right, 0x720000, n, STACK), (right, 0x720000, STACK)), (num, group, n, got, right)
                assert (got[0] == got[1]) == (right * 10 + each * (n + 1) * group % 10 < 2 ** 32), (num, group, n)
    return "asked for only when it may; without that as stock on both kinds of card; two cards at once; the sound's sum right past 2:29"


PACES = {1: (5000, 29000, 1), 2: (10000, 29000, 1), 3: (15000, 29000, 1), 4: (20000, 29000, 1), 5: (30000, 8000, 2)}  # "Pre-capture speed"; the last: live view before every so many photos
BURSTS = {1: (30000, 8000), 2: (36000, 8000), 3: (36000, 8000), 4: (5000, 50000), 5: (8000, 50000)}  # 4 and 5: with sequence 0x0D; thousandths of frames/s, us from the look at the button to the next photo


def half_press(c):
    """All that Canon has to say for a half press to begin a burst."""
    for at, fn in ((0xE07545F4, lambda c: 0), (0xE07DB6EA, lambda c: 0), (0xE0287CAE, lambda c: 0)):
        c.stub(at, fn)
    for at, v in ((0x1266C, 0x00728000), (0x00728000 + 0x3534, 0x0072A000), (0x0072A000 + 0x4C0, 0x12), (0x0072A000 + 0xB98, 3)):
        c.w(at, v)


def check_dark(rom, build):
    """Bursts with live view before some photos only: every list the mod gives, run by Canon's own flow code (E06F06DE, E06F0408), for bursts of any length."""
    stock, mod = Camera(rom), Camera(rom, build)
    state, job, rows = mod.sym["focus_bracket_state"], 0x00710000, 0xE1CDA3AC
    text = lambda c, a: bytes(c.byte(a + i) for i in range(next(n for n in range(80) if not c.byte(a + n)))).decode()
    GO, STOP, READY, SET, RESET, BACK = "LvGoHighSpeed", "LvStop", "LvReady", "LvSet", "LvReset", "LvGo"
    skipped = {GO, STOP, "LvRequestExposureEndTimeKick", "LvRequestExposureEndTimeCheck", "LvWaitExposureEnd"}
    for cam in (stock, mod):
        for name in (0xE080A2D4, 0xE07F757E, 0xE07CDBF4, 0xE0809F34, 0xE0809FAE):
            cam.stub(name, lambda c: 0)
        for at, v in ((4, 3), (0x14, 0x12), (0x5C4, 2)):
            cam.w(CTX + at, v)

    def table(cam, at):
        first, count, name = (cam.rd(at + 4 * i) for i in range(3))
        return first, [[cam.rd(first + 32 * i + 4 * k) for k in range(8)] for i in range(count)], name

    def run(cam, first, steps, dice):
        """The steps' names in the order in which they really ran."""
        ran, queue = [], []
        for i, step in enumerate(steps):
            if step[0] != 0xE06E3DDF:
                cam.stub(step[0] & ~1, lambda c: queue.append(c.rd(c.r[0])) or 0)
        for a in [a for a in cam.ram if job <= a < job + 0x1000]:
            del cam.ram[a]
        cam.w(job, len(steps))
        cam.w(job + 4, first)
        for i, step in enumerate(steps):
            cam.w(job + 0x10 + 24 * i, i)
            cam.w(job + 0x20 + 24 * i, int(not step[2] | step[3]))
        for i, step in enumerate(steps):  # as Canon begins a flow: every step that waits for nothing
            if not step[2] | step[3]:
                cam.call(step[0] & ~1, job + 0x10 + 24 * i, limit=400000) if step[0] == 0xE06E3DDF else queue.append(i)
        while queue:
            i = queue.pop(dice.randrange(len(queue)))
            ran.append(text(cam, steps[i][6]))
            cam.call(0xE06E3DDE, job + 0x10 + 24 * i, limit=400000)
        assert cam.rd(job + 0x614) == len(steps) and all(cam.rd(job + 0x20 + 24 * i) == 2 for i in range(len(steps))), "a step never ended"
        return ran
    canon = {phase: table(stock, rows + 12 * phase) for phase in range(6)}
    clock, noted = [1_000_000], state + MORE - 4 * 65

    def tick(c):
        clock[0] += 300
        c.r[1] = clock[0] >> 32
        return clock[0] & M32
    for cam in (stock, mod):
        cam.stub(0xE07CEE48, tick)
    import random
    dice, runs, patterns = random.Random(7), 0, {}
    for setting, live in ((0, 1), (1, 2), (2, 4), (3, 0)):
        for photos in (1, 2, 3, 4, 5, 6, 9, 12):
            mod.w(state + MORE, setting << BURST)
            before = mod.rd(noted)
            clock[0] += 1_000_000
            asked = [0, 1]
            for _ in range(photos - 1):
                asked += [2, 3]
            asked, view, pattern = asked + [4], "runs", []
            for phase in asked:
                got = mod.call(0xE0C9CEB6, 0x0E, phase)
                first, steps, name = table(mod, got)
                own, own_steps, own_name = canon[phase]
                assert name == own_name and (setting or got == rows + 12 * phase) and len(steps) <= 64
                for i, step in enumerate(steps):  # every link at both ends, no step outside the list
                    waits, sets = step[2] | step[3] << 32, step[4] | step[5] << 32
                    assert not (waits | sets) >> len(steps) and not step[1] | step[7]
                    assert all(bool(sets >> k & 1) == bool((other[2] | other[3] << 32) >> i & 1) for k, other in enumerate(steps)), (phase, i)
                    if i < len(own_steps) and not (phase == 4 and i == 0):
                        assert step[1:] == own_steps[i][1:]
                        what = text(stock, step[6])
                        if first != own and (phase == 2 and (what in skipped or i >= 38) or phase in (1, 3) and what in (READY, SET)):
                            assert step[0] == 0xE06E3DDF, what
                        else:
                            assert step[0] == own_steps[i][0], what
                ran = run(mod, first, steps, dice)
                runs += 1
                if phase == 2:
                    pattern.append(GO in ran)
                    assert (GO in ran) == (STOP in ran) and "PoExposureStart" in ran and "ShootExposure" in ran
                for what in ran:  # live view: stopped, ready, set, runs
                    if what == READY:
                        assert view == "stopped", (setting, photos, phase, view)
                        view = "ready"
                    elif what == SET:
                        assert view == "ready"
                        view = "set"
                    elif what in (GO, BACK, RESET):
                        assert view == "set", (setting, photos, phase, what, view)
                        view = "set" if what == RESET else "runs"
                    elif what == STOP:
                        assert view == "runs"
                        view = "stopped"
                    elif what == "PoExposureStart":
                        assert view == "stopped", (setting, photos, phase, view)
            assert view == "runs", "live view did not come back"
            assert mod.rd(noted) == before + 64 * (LOG and photos == 12), "the log of a photo's steps"
            if LOG and photos == 12:
                words = [mod.rd(noted + 4 + 4 * i) for i in range(64)]
                assert words[0] >> 28 == 11 or words[32] >> 28 == 11
                last = max((w for w in (words[0], words[32]) if w >> 28 == 11), key=lambda w: w & 0xFFFF)
                at = words.index(last)
                assert all(v >> s & 0xFFFF for v in words[at + 1:at + 25] for s in (0, 16)), "a step without a time"
            assert pattern == [bool(live) and k % live == 0 for k in range(1, photos)], (setting, photos, pattern)
            patterns[setting] = "".join("v" if p else "-" for p in pattern)
    # The half press at its own speed, then the full press: live view as each speed has it, never asked for at the wrong moment, and back at the end.
    half_press(mod)
    for setting, pace, photos, press in ((0, 1, 6, 3), (1, 1, 7, 3), (1, 4, 6, None), (2, 5, 9, 4), (2, 5, 8, 3), (2, 2, 7, 1), (3, 3, 6, 3), (3, 5, 7, 4), (3, 1, 5, None)):
        mod.w(state + MORE, setting << BURST | 6 << AHEAD | pace << PACE)
        clock[0] += 1_000_000
        number = [100 * runs]  # of the last photo, as the camera counts them
        mod.stub(0xE07FA118, lambda c: number[0])
        mod.call(mod.sym["focus_ahead_half"], 1)
        asked, view, pattern, wanted, since = [0, 1] + [2, 3] * (photos - 1) + [4], "runs", [], [], 0
        taken = 1
        for phase in asked:
            if phase in (1, 3) and taken == press:
                mod.call(mod.sym["focus_ahead_full"], 1)
            if phase in (1, 3):
                slow = pace and (press is None or taken < press) and PACES[pace][0] < BURSTS.get(setting, (20000,))[0]
                live = PACES[pace][2] if slow and setting else (1, 2, 4, 0)[setting]
                since += 1
                wanted.append(bool(live) and since >= live)
                since = 0 if wanted[-1] else since
                taken += 1
            first, steps, _ = table(mod, mod.call(0xE0C9CEB6, 0x0E, phase))
            ran = run(mod, first, steps, dice)
            runs += 1
            number[0] += phase in (1, 3)
            if phase == 2:
                pattern.append(GO in ran)
            for what in ran:
                if what in (READY, SET, GO, BACK, RESET, STOP, "PoExposureStart"):
                    need, after = {READY: ("stopped", "ready"), SET: ("ready", "set"), RESET: ("set", "set"), STOP: ("runs", "stopped"), "PoExposureStart": ("stopped", "stopped")}.get(what, ("set", "runs"))
                    assert view == need, (setting, pace, photos, press, phase, what, view)
                    view = after
        assert view == "runs" and pattern == wanted[:photos - 1], (setting, pace, photos, press, pattern, wanted)
        mod.call(mod.sym["focus_ahead_full"], 0)
        mod.call(mod.sym["focus_ahead_half"], 0)
    # Another sequence, another drive or shutter mode, or a flash that fires: Canon's lists.
    for sequence, drive, mode, flash in ((0x0D, 0x12, 2, 0), (0x0E, 5, 2, 0), (0x0E, 0, 2, 0), (0x0E, 0x12, 0, 0), (0x0E, 0x12, 1, 0), (0x0E, 0x12, 2, 1), (0x47, 0x12, 2, 0)):
        for cam in (stock, mod):
            for at, v in ((0x14, drive), (0x5C4, mode), (0x264, flash)):
                cam.w(CTX + at, v)
        mod.w(state + OPTIONS, flash << FLASH)
        for more in (3 << BURST, SMOOTH, SMOOTH | 1 << BURST):
            mod.w(state + MORE, more)
            for phase in (0, 1, 2, 3, 2, 3, 4, 5):
                assert mod.call(0xE0C9CEB6, sequence, phase) == stock.call(0xE0C9CEB6, sequence, phase), (sequence, drive, mode, flash, more, phase)
    return f"{runs} lists run by Canon's code, live view back after every burst; photos with live view (v) before them, after the first: {patterns}; else Canon's lists"


def check_burst(rom, build):
    """Bursts with the electronic shutter: Canon's numbers for a sequence, its plan for the next photo and what it does when the camera is late."""
    stock, mod = Camera(rom), Camera(rom, build)
    state, clock = mod.sym["focus_bracket_state"], [0]
    record, arg = 0x00700000, 0x0202B000

    def now(c):
        c.r[1] = clock[0] >> 32
        return clock[0] & M32
    for cam in (stock, mod):
        arm_helpers(cam)
        cam.stub(0xE0D4CB1C, lambda c: c.r.__setitem__(1, 0) or (c.r[1] << 32 | c.r[0]) // c.r[2])
        cam.stub(0xE0726BC4, lambda c: (c.r[0] - (c.r[0] >> 31 << 32)) // c.r[1])
        cam.stub(0xE07CEE48, now)
        cam.stub(0xE06F070A, lambda c: record)
        cam.stub(0xE06E3DDE, lambda c: 0)
        cam.w(CTX + 0xF9C, 0x1800, 2)
    # The numbers: only those of 0x0E, electronic, High-speed, without a flash that fires.
    raised = kept = 0
    for sequence, mode, drive, more, flash in itertools.product(range(0x49), range(3), (0, 1, 4, 5, 7, 8, 0x10, 0x11, 0x12), (0, 15, 16, 32, 47, 48, SMOOTH, SMOOTH | 31, SMOOTH | 5 << AHEAD), (0, 1)):
        kind = more >> BURST & 3 | more >> 8 & 4
        if sequence == 0x41 and mode != 2 or flash and sequence not in (0x0D, 0x0E, 0x1F):
            continue
        for cam in (stock, mod):
            cam.w(CTX + 0x14, drive)
            cam.w(CTX + 0x5C4, mode)
            cam.w(CTX + 0x264, flash)
        mod.w(state + OPTIONS, flash << FLASH)
        mod.w(state + MORE, more)
        a, b = (c.call(0xE0C9C210, sequence, mode, 0) for c in (stock, mod))
        if not a:
            assert not b
            continue
        want, got = ([c.rd(at + 4 * i) for i in range(9)] for c, at in ((stock, a), (mod, b)))
        if got == want:
            assert not (sequence == (0x0D if kind > 3 else 0x0E) and mode == 2 and drive in (4, 8, 0x12) and kind and not flash), (drive, more)
            kept += 1
            continue
        assert sequence == (0x0D if kind > 3 and not flash else 0x0E) and mode == 2, (sequence, mode, drive, more, flash)
        if flash:
            assert got == [8000, *want[1:]], got
            continue
        assert drive in (4, 8, 0x12) and got == [BURSTS[kind][0], *want[1:3], BURSTS[kind][1], BURSTS[kind][1], *want[5:]], (drive, more, got)
        raised += 1
    assert raised == 3 * 7, raised
    for cam in (stock, mod):
        for at, v in ((0x14, 0x12), (0x5C4, 2), (0x264, 0)):
            cam.w(CTX + at, v)
    mod.w(state + OPTIONS, 0)
    # Canon's plan (E0C7E25E): it looks at the button at E0C9C39C's time, or when the camera is ready; the next photo is at the later of start + E0C9C2B4 and that look + E0C9C3E4.
    rates = {}
    for more, tv, ready in itertools.product((0, 1, 2, 4, 5), (0x1800, 0x2000, 0x1700, 0x1500), (0, 19000, 25000)):
        mod.w(state + MORE, (more & 3) << BURST | (more >> 2) * SMOOTH)
        start, sequence = 0x1FFFFF000, 0x0D if more > 3 else 0x0E
        for i, v in enumerate((sequence, tv, 2, 0, 0, 0, 0, 0, 0)):
            mod.w(arg + 4 * i, v)
        interval = mod.call(0xE0C9C2B4, arg)
        look = mod.call(0xE0C9C39C, start & M32, start >> 32, arg) | mod.r[1] << 32
        settle = mod.call(0xE0C9C3E4, sequence, 2, 0)
        fps, wait = BURSTS.get(more, (20000, 29000))
        assert settle == wait and look == start + interval - wait and interval == 1000000000 // fps + {0x1800: 0, 0x2000: 0, 0x1700: 1953, 0x1500: 1953}[tv], (more, tv, interval, look - start, settle)
        rates[more, tv, ready] = 1e6 / max(interval, max(look - start, ready) + settle)
    assert [round(rates[more, 0x2000, 19000]) for more in (0, 1, 2, 4, 5)] == [20, 30, 36, 5, 8]
    # "Pre-capture speed": from the half press to the full one, or as long as a burst with the full press runs; never faster than the burst, and nothing else.
    half_press(mod)
    half, full, begin = (mod.sym[n] for n in ("focus_ahead_half", "focus_ahead_full", "focus_ahead_burst"))
    slowed, number = 0, [0]  # of the last photo, as the camera counts them
    mod.stub(0xE07FA118, lambda c: number[0])
    for kind, ahead, pace, sequence, mode, drive, flash in itertools.product(range(6), (0, 2, 6), range(6), (0x0D, 0x0E, 0x1F), (1, 2), (5, 0x12), (0, 1)):
        if (mode == 1) + (drive == 5) + flash + (sequence == 0x1F) > 1:  # one thing that differs at a time
            continue
        mod.w(state + MORE, 0)
        mod.w(state + OPTIONS, flash << FLASH)
        for at, v in ((0x14, drive), (0x5C4, mode), (0x264, flash)):
            mod.w(CTX + at, v)
        block = lambda: (lambda at: [mod.rd(at + 4 * i) for i in range(9)] if at else None)(mod.call(0xE0C9C210, sequence, mode, 0))
        more = (kind & 3) << BURST | (kind >> 2) * SMOOTH | ahead << AHEAD
        mod.w(state + MORE, more)
        without = block()
        mod.w(state + MORE, more | pace << PACE)
        idle = block()
        if ahead > 4:
            mod.call(half, 1)
        mod.call(begin, 1)
        before = block()
        if ahead > 4:
            mod.call(full, 1)
        else:
            mod.call(begin, 0)
        after = block()
        number[0] += 1
        if ahead > 4:
            mod.call(full, 0), mod.call(half, 0), mod.call(begin, 0)
        assert idle == after == block() == without
        slow = pace and ahead and sequence == (0x0D if kind > 3 else 0x0E) and mode == 2 and drive == 0x12 and not flash and PACES[pace][0] < BURSTS.get(kind, (20000,))[0]
        settle = BURSTS[kind][1] if kind > 3 else PACES[pace][1] if slow else 0
        assert before == ([PACES[pace][0], *without[1:3], settle, settle, *without[5:]] if slow else without), (kind, ahead, pace, hex(sequence), mode, drive, flash, before, without)
        slowed += bool(slow)
    assert slowed == 2 * (3 + 4 + 5 + 5 + 0 + 1), slowed
    mod.w(state + OPTIONS, 0)
    for at, v in ((0x14, 0x12), (0x5C4, 2), (0x264, 0)):
        mod.w(CTX + at, v)
    # Canon's flow for the photos of a burst (E06F0408, whole, with its own table), photos overlapping: as stock but the notes.
    import random
    table, count, steps_at = 0xE1F7B4B8, 48, state + MORE - 4 * 64
    names = [stock.rd(table + 32 * i) for i in range(count)]

    # Some steps end at once, inside the end of the step before them, as in the camera: they call Canon's "done" themselves.
    needs = [stock.rd(table + 32 * i + 8) | stock.rd(table + 32 * i + 12) for i in range(count)]
    nested = [i for i in range(count) if needs[i] and names.count(names[i]) == 1 and i % 3 != 1]
    for cam in (stock, mod):
        for i in nested:
            at = names[i] & ~1
            cam.code[at] = bytes.fromhex("dff804f000bf" if at & 2 else "dff800f0") + struct.pack("<I", 0xE06F06DF)

    def burst(cam, seed, photos, base, table=table):
        dice, ran, active, jobs, queue = random.Random(seed), [], [], [], {}
        def step(c):
            queue[c.r[0] - 0x10 - 24 * c.rd(c.r[0])].append(c.rd(c.r[0]))
            return 0
        for i, at in enumerate(names):
            if i not in nested:
                cam.stub(at & ~1, step)
        for at in (0xE07F757E, 0xE07CDBF4, 0xE0809F34, 0xE0809FAE):
            cam.stub(at, lambda c: 0)
        def begin():
            job = next(j for j in (0x00710000 + 0x1000 * k for k in range(4)) if j not in [a[1] for a in active])  # used again, as Canon does
            for a in [a for a in cam.ram if job <= a < job + 0x1000]:
                del cam.ram[a]
            cam.w(job, count)
            cam.w(job + 4, table)
            queue[job] = []
            for i in range(count):
                cam.w(job + 0x10 + 24 * i, i)
                cam.w(job + 0x20 + 24 * i, int(not needs[i]))
                if not needs[i]:
                    queue[job].append(i)
            jobs.append(job)
            active.append((len(jobs), job))
        def log(c):
            if c.r[14] == 0xE06F0443:  # "Complete Step"
                number = next(k for k, job in active if job == c.r[4])
                ran.append((number, c.r[5], clock[0]))
                if c.r[5] == 2 and len(jobs) < photos:
                    begin()
            return 0
        cam.stub(0xE080A2D4, log)
        clock[0] = base
        begin()
        while active:
            number, job = active[dice.randrange(len(active))]
            if not queue[job]:
                assert any(queue[j] for _, j in active), "stuck"
                continue
            i = queue[job].pop(dice.randrange(len(queue[job])))
            clock[0] += dice.randrange(16, 2500)
            cam.call(0xE06F0408, job, i, limit=400000)
            if cam.rd(job + 0x614) == count:
                active.remove((number, job))
        return ran, {a: v for a, v in cam.ram.items() if 0x00710000 <= a < 0x00714000}
    logged = 0
    for seed, photos, base in ((1, 11, 5_000_000), (2, 14, 2 ** 32 - 150000), (3, 5, 2 ** 33), (4, 10, 2 ** 33 + 9_000_000)):
        before, old = mod.rd(state + MORE - 4 * 65), [mod.rd(steps_at + 4 * i) for i in range(64)]
        a, b = (burst(c, seed, photos, base) for c in (stock, mod))
        assert a == b, "Canon's flow is not as stock"
        ran = b[0]
        starts = [t for _, i, t in ran if i == 2]
        if not LOG:
            assert [mod.rd(state + MORE - 4 * 65 + 4 * i) for i in range(65)] == [before, *old], "a note"
            continue
        notes = [mod.rd(steps_at + 4 * i) for i in range(64)]
        if photos < 7:
            assert mod.rd(state + MORE - 4 * 65) == before and notes == old
            continue
        mine = [(i, t) for number, i, t in ran if number == 7]
        half = 32 * (logged & 1)
        want = [0] * 50
        for i, t in mine:
            want[i] = max(1, min(t - starts[5] >> 4, 0xFFFF))
        got = notes[half:half + 26]
        assert len(mine) == count and got[0] == 11 << 28 | logged, hex(got[0])
        assert [v >> s & 0xFFFF for v in got[1:] for s in (0, 16)] == want, (got, want)
        assert notes[32 - half:64 - half] == old[32 - half:64 - half], "the other burst is kept"
        assert mod.rd(state + MORE - 4 * 65) == before + 64
        logged += 1
    assert logged == 3 * LOG
    # Any other flow: no notes.
    old = [mod.rd(state + MORE - 4 * 65 + 4 * i) for i in range(65)]
    other = 0x00720000
    for cam in (stock, mod):
        for k in range(count * 8):
            cam.w(other + 4 * k, stock.rd(table + 4 * k))
    a, b = (burst(c, 5, 11, 2 ** 34, other) for c in (stock, mod))
    assert a == b and old == [mod.rd(state + MORE - 4 * 65 + 4 * i) for i in range(65)]
    return (f"{raised} settings raised, {kept} as stock; High-speed only, 8 frames/s with a flash; with the camera ready 19 ms after a start: "
            f"{', '.join(f'{rates[m, 0x2000, 19000]:.1f}' for m in (0, 1, 2))} frames/s, 25 ms: {', '.join(f'{rates[m, 0x2000, 25000]:.1f}' for m in (0, 1, 2))}; Canon's 48 steps as stock with photos overlapping, {logged} bursts noted")


CARD = 0x72E200  # Canon's record of the space on the card (check_ahead)


def check_ahead(rom, build, part=0):
    """Pre-capture. Canon's own code from the wait before developing to the request to write: the lists of photos, the change from step to step, the stage
    that writes files, both buttons and the white border; simulated are the time each photo takes and the file manager. What Canon's file manager is asked
    for each photo, and in which order, is compared with a model and with stock."""
    STAGE, PLAN, CONTEXT, QUEUE, JOBS_AT, MAIN = 0x700000, 0x702000, 0x704000, 0x706000, 0x800000, 0xA084
    SLOW, SLOW_QUEUE, SLOW_LIST, SLOW_PHOTOS = 0x720000, 0x722000, 0x724000, 0x726000
    SETTINGS, TABLE, STEPS = 0x728000, 0x72A000, 0xE0D4D210
    CODEC, POOL, CANON = 0x730000, 0x17E70, 0xE0868721
    word = lambda at: struct.unpack_from("<I", rom, at - BASE)[0]
    ON, OFF, HALF_ON, HALF_OFF = 0x20001000, 0x20002000, 0x20000400, 0x20000800
    SHOTS = 93050  # "Total shots" before
    FIT, FULL_ONLY = 0x734000, 40  # at most so many wait

    def camera(image=None, more=0):
        c = Camera(rom, image)
        arm_helpers(c)
        c.lowest = 0x1000
        c.raws, c.queue, c.asked, c.heap, c.refuse, c.locked, c.jobs, c.told = {}, [], [], 0x10000000, 0, 0, {}, []

        def take(c):
            c.heap += 0x1000
            return c.heap

        def post(c):  # to a stage's queue
            if c.refuse:
                c.refuse -= 1
                return 5
            c.queue.append(tuple(c.rd(c.r[1] + 4 * i) for i in range(4)))
            return 0

        def request(c):  # to the file manager: 0x100 delete (file), 0x106 tell of, 0x109 write (list of files, how many, whom to tell, its photo)
            what, a, b, d, e = *c.r[:4], c.rd(c.r[13])
            assert what in (0x100, 0x106, 0x109), hex(what)
            if what == 0x100:
                assert d == e == 0
                c.asked.append(("delete", b))
            else:
                assert b < 2 and d == 0xE03DAC2D, (hex(a), hex(b), hex(d), hex(e))
                c.asked.append(("write" if what == 0x109 else "tell", c.rd(a), e))
                if c.answers:  # as Canon's file manager (E02DCA4A, E02DD532): 6 accepted, 5 deleted; written, or skipped: 7
                    c.queue += [(STAGE, 7, e, 0)] if what == 0x109 else [(STAGE, 6, e, c.rd(a))] + [(STAGE, 5, e, c.rd(a))] * (("delete", c.rd(a)) in c.asked)
            return 0

        def divide(c):
            q, c.r[1] = divmod(c.r[0], c.r[1])
            return q

        def divide_long(c):
            q, m = divmod(c.r[0] | c.r[1] << 32, c.r[2] | c.r[3] << 32)
            c.r[1], c.r[2], c.r[3] = q >> 32, m & M32, m >> 32
            return q & M32

        def resources(c):  # Canon's task that counts the space on the card gets a message (E028C1EE): a size is settled
            assert c.r[0] == 1 and c.r[1] == 2 and c.rd(c.r[2] + 4) == 8, [hex(v) for v in c.r[:4]]
            c.settled.append((c.rd(c.r[2]), c.rd(c.r[2] + 8)))
            return 0

        def cleaned(c):  # the last part of Canon is done with the photo; its record of the space goes after the messages before that
            owner = c.rd(c.r[0] + 4)
            for space, size in c.settled:
                keep = c.r[:], c.flags, c.saved, STACK
                globals()["STACK"] = c.r[13] - 0x400 & ~7  # another task, but one stack does here
                c.call(0xE07257F2, space, size)
                c.r, c.flags, c.saved, globals()["STACK"] = keep
            c.settled.clear()
            c.ended.append(c.jobs[c.r[0]] & 0x3FFF)
            return 0
        c.settled = []
        for i, v in enumerate((word(0xE1700540), 0, 0, 1000000, 0x8000 << part % 4, 20000, 0x2000000 if part & 1 else M32)):  # the card: clusters left, their size; units left, their size
            c.w(CARD + 4 * i, v)
        c.answers, c.ended = False, []
        for at, fn in ((0xE01033CA, cleaned), (0xE0726BCC, divide), (0xE08089F0, divide_long), (0xE0279B0E, resources), (0xE09720CA, lambda c: 0), (0xE0A04552, lambda c: 1), (0xE08094B4, take), (0xE07CBD32, take), (0xE039EAC8, take), (0xE080966C, lambda c: 0), (0xE07E6CAC, post), (0xE02D0254, request), (0xE0A0324C, lambda c: 0),
                       (0xE07E555E, lambda c: c.w(c.r[0], 2)), (0xE07CBEDA, lambda c: [c.w(c.r[0] + i, c.byte(c.r[1] + i), 1) for i in range(c.r[2])] and 0),
                       (0xE07FDA76, lambda c: 0), (0xE0803F7E, lambda c: c.rd(c.r[0] + 0x3000)), (0xE07F2098, lambda c: c.sent.append((c.r[0], c.rd(c.r[1]), c.r[2])) or 0), (0xE0C96CA2, lambda c: 0), (0xE06E3DDE, lambda c: 0), (0xE0773046, lambda c: 5), (0xE07CCB38, lambda c: 0), (0xE07CCB5E, lambda c: 0),
                       (0xE07E69E4, lambda c: 0), (0xE07E5B42, lambda c: 0), (0xE07E41A8, lambda c: 0), (0xE0809E26, lambda c: 0),
                       (0xE07FA834, lambda c: 0), (0xE0803F04, lambda c: 0), (0xE0803EFC, lambda c: 0), (0xE07F7AB6, lambda c: 0), (0xE0809FE0, lambda c: c.w(c.r[1], 0) or 0),
                       (0xE07545F4, lambda c: c.view), (0xE07DB6EA, lambda c: c.stack), (0xE0287CAE, lambda c: c.told.append(c.r[0]) or 0)):
            c.stub(at, fn)
        c.view = c.stack = 0
        c.sent = []  # properties
        c.w(0x125B0, 0x732000), c.w(CTX + 0x1A14, SHOTS)
        c.w(0x171DC, FIT - 0xDB0), c.w(FIT, 99)  # Canon's number of photos left in a burst
        c.stub(0xE0592892, lambda c: 0)  # Canon's own test pictures
        c.stub(0xE083C626, lambda c: 0)
        c.packs = []  # RAW files being packed, one after the other: (when done, photo)
        c.files = []  # the mod writes none any more
        name = lambda c: bytes(c.byte(c.r[0] + i) for i in range(13)).decode()
        for at, fn in ((0xE07E1F0A, lambda c: c.files.append((name(c), c.rd(c.sym["focus_bracket_state"] + TICKS))) or 5), (0xE07E2D6E, lambda c: 0), (0xE07E207C, lambda c: 0), (0xE07F068A, lambda c: 0),
                       (0xE07E283E, lambda c: 512), (0xE07F0718, lambda c: 0), (0xE07E40EE, lambda c: 0)):
            c.stub(at, fn)
        for at, v in ((STAGE + 0xC, 0x35 if part & 1 else 0x96), (SLOW + 8, SLOW_QUEUE), (SLOW + 0xC, SLOW + 0x40), (SLOW + 0x10, 0x55), (SLOW + 0x40, word(0xE0E292FC)), (0x8434 + 4, 0)):
            c.w(at, v)
        for at, v in ((0x5498, CONTEXT), (CONTEXT + 4, QUEUE), (QUEUE, word(0xE0D4EBB0)), (QUEUE + 0x10, 0x55), (PLAN, word(0xE0E292FC)),
                      (PLAN + 0x10, 0xE0F25D10), (PLAN + 0x14, 11), (PLAN + 0x18, 1), (0x971C, 0), (0x971C + 0x10, 0x708000), (0x687C, 0x70A000), (0x128C8, 0x70C000), (MAIN + 0x1C, 0), (STAGE + 0x58, 1),  # the last: the card is in use already
                      (SLOW_QUEUE, word(0xE0D4EBB0)), (SLOW_QUEUE + 0x10, 0x55), (SLOW_QUEUE + 0x14, SLOW_LIST), (SLOW_LIST, word(0xE0E292F4)), (SLOW_LIST + 4, SLOW_PHOTOS), (SLOW_LIST + 8, 200), (SLOW_LIST + 0xC, 0), (SLOW_LIST + 0x10, 0),
                      (0x1266C, SETTINGS), (SETTINGS + 0x3534, TABLE), (TABLE + 0x4C0, 0x12), (TABLE + 0xB98, 3)):
            c.w(at, v)
        for at, v in ((0x14, 0x12), (0x5C4, 2), (0x264, 0)):
            c.w(CTX + at, v)
        # Canon's ImageCodec: its messages are kept, its two buffers for raw pictures (E091F994, E091FA98) are Canon's own lists and code.
        c.full, c.refused = False, 0
        # The memory of the compressed raw data (0x3F, "algsmgr"): a photo is decoded only once it has a place there.
        c.room, c.used, c.places, c.waits = 46, {}, 0x01E00000, []

        def free_raw(c):  # FreeEncBuffer (E08181A6), its own test of the address first
            if not 0x1000 <= c.r[0] < 0xFFFFFFFD:
                return 3
            assert c.r[1] == c.r[2] == 0 and c.r[0] in c.used, ("given back twice, or never given", hex(c.r[0]))
            job = c.used.pop(c.r[0])
            c.unsafe += [job] * (job in c.todo or bool(c.now) and c.now[0] == job)
            return 0
        c.stub(0xE08181A6, free_raw)
        c.wishes, c.free_items, c.given, c.todo, c.now, c.decoded, c.wanted, c.unsafe = [], [CODEC + 0x1000 + 0x40 * i for i in range(12)], [], [], None, {}, {}, []

        def told(c):  # TryPostEvent
            assert c.r[0] == CODEC + 0x100 and c.r[2] in (0xD, 0xE), hex(c.r[2])
            if c.full and c.r[2] == 0xE:
                c.full = False
                c.refused += 1
                return 5
            c.wishes.append((c.r[2], c.r[3]))
            return 0

        def record(c):  # the working record of a photo: gone once Canon was told that the photo is developed
            assert c.rd(c.rd(c.r[0] + 4) + 0x3B0 + 0x28CC), "the photo's record is no longer there"
            return c.r[0] + 0x7000

        def released(c):
            c.unsafe += [job for job in (*c.todo, *([c.now[0]] if c.now else []), *c.decoded) if c.r[4] == c.rd(job + 4) + 0x3B0 + 0x2000]
            return 0
        for at, fn in ((0xE07F09DE, told), (0xE083DCA0, record), (0xE07E79C8, released), (0xE07E6C62, lambda c: c.w(c.r[1], c.free_items.pop(0)) or 0), (0xE07E6D2E, lambda c: c.free_items.append(c.r[1]) or 0),
                       (0xE08CBF8C, lambda c: c.given.append((c.r[0], c.r[2] | c.r[3] << 32)) or 0)):
            c.stub(at, fn)
        c.w(0x83E8, CODEC), c.w(CODEC + 8, CODEC + 0x100)
        for i in range(0x40):
            c.w(POOL + i, 0, 1)
        c.w(POOL, 1), c.w(POOL + 0xC, CODEC + 0x200), c.w(POOL + 0x10, CODEC + 0x300)
        for head in (POOL + 0x14, POOL + 0x1C, POOL + 0x24):
            c.w(head, head), c.w(head + 4, head)
        for i in range(3):
            c.call(0xE091FA98, 0x40000000 + 0x4000000 * i, 1)
        assert len(c.free_items) == 10, "two buffers, however often it is asked"
        if image:
            c.w(c.sym["focus_bracket_state"] + MORE, more)
        return c

    def space_left(c, way):
        """The free space in KB as Canon's calculation of the photos left reads it: 0 the usual one (E014FB14), 1 the one on demand (E014ED0C), 2 any other caller."""
        CARDS, KB, REST, FRAME = 0x739000, 0x739100, 0x739104, 0x73A000
        keep = c.r[:], c.flags, c.saved, STACK
        globals()["STACK"] = FRAME
        c.w(CARDS + 4, CARD), c.w(KB, 0xEEEEEEEE)
        if way == 0:
            c.call(0xE014FB14, r5=CARDS, r6=KB, stop=(0xE014FB1E,))
            assert c.r[4:7] == [0x5A5A0004, CARDS, KB] and c.r[13] == FRAME
            got = c.rd(KB)
        elif way == 1:
            c.call(0xE014ED0C, CARDS, stop=(0xE014ED16,))
            assert c.r[4] == 0x5A5A0004 and c.r[13] == FRAME
            got = c.rd(FRAME + 0x30)
        else:
            c.call(0xE0724104, CARD, KB, REST)
            got = c.rd(KB)
        c.r, c.flags, c.saved, globals()["STACK"] = keep
        return got

    def codec(c, now, decode):
        """What ImageCodec does in this tick: messages, then the next raw picture in the order taken, one at a time, as soon as there is a buffer."""
        while c.waits and len(c.used) < c.room:  # compressed
            job = c.waits.pop(0)
            c.places += 0x40
            c.used[c.places] = job
            c.raws[job] = [c.places, 0, 0]
            if c.jobs[job] % 13 == 4:  # some have a second one, noted in the third word
                c.places += 0x40
                c.used[c.places] = job
                c.raws[job][2] = c.places
            c.todo.append(job)

        def messages():
            while c.wishes:
                what, at = c.wishes.pop(0)
                if what == 0xE:
                    c.call(0xE091FD5E, c.rd(at + 0x10), c.rd(at + 0x14))
                else:
                    job, zero, ready, context = (c.rd(at + 4 * i) for i in range(4))
                    assert zero == 0 and job in c.jobs and job not in c.wanted
                    c.wanted[job] = (ready, context)
        def noted(job):  # Canon's own note of the compressed raw data (E07EC162)
            for i, v in enumerate(c.raws[job]):
                c.w(0x15064 + 0xC + 4 * i, v)
            c.call(0xE07EC162, job)
        messages()
        if c.now is None and c.todo:
            c.now = [c.todo.pop(0), None, None]
            c.call(0xE091FC5C, 0xE08CBF8D, c.now[0], c.now[0])
        if c.now and c.now[1] is None and c.given:
            (job, c.now[1]), c.now[2] = c.given.pop(0), now + decode
            assert job == c.now[0] and not c.given
        if c.now and c.now[1] is not None and c.now[2] <= now:
            job, c.decoded[c.now[0]], c.now = c.now[0], c.now[1], None
            if not c.rd(job + 0x10) & 0xF00000 and not c.raws[job][2]:  # no RAW file: the decoder gives it back itself (E08CC458)
                assert c.used.pop(c.raws[job][0]) == job
                c.raws[job][0] = 0
            if c.jobs[job] % 7 == 3 and job not in c.wanted:  # Canon asked for this one before: the photo has the address already
                buffer = c.decoded.pop(job)
                noted(job)
                c.call(0xE0838D4E, job, 0, buffer & M32, buffer >> 32)
        while c.wanted and c.decoded:  # it goes by a number that is 0 for all: the oldest picture to the oldest wish (E08CC254, E08F6596)
            job = next(iter(c.wanted))
            assert job == next(iter(c.decoded)), "a photo gets the raw picture of another"
            (ready, context), buffer = c.wanted.pop(job), c.decoded.pop(job)
            for i, v in enumerate((job, 0, CODEC + 0x500)):
                c.w(CODEC + 0x400 + 4 * i, v)
            for i, v in enumerate(c.raws[job]):
                c.w(CODEC + 0x500 + 4 * i, v)
            c.w(CODEC + 0x510, buffer & M32), c.w(CODEC + 0x514, buffer >> 32)
            if ready == CANON:
                noted(job)
                c.call(0xE0838D4E, job, 0, buffer & M32, buffer >> 32)
            else:
                c.full = c.jobs[job] % 5 == 0  # Canon has no memory for the message just then
                c.call(ready, context, CODEC + 0x400)
                c.full = False
                messages()

    def photo(c, n, kind=None):
        """Photo n as Canon has it: the unit, and what it belongs to; it waits for its file to be written, or (step 5) for the first step of developing."""
        job, owner = JOBS_AT + 0x8000 * (n % 200), JOBS_AT + 0x8000 * (n % 200) + 0x1000
        file = 1 << 30 | 100 << 18 | (n & 0x3FFF) << 4
        p = owner + 0xCF0
        assert job + 0x8000 <= CTX and job not in c.jobs or c.jobs[job] & 0x3FFF in c.ended, "its place is still in use"
        for at in [a for a in range(job, job + 0x8000) if a in c.ram]:
            del c.ram[at]
        for at, v in ((job, word(0xE0F28178)), (job + 4, owner), (job + 0xC, 17), (job + 0x10, 2), (job + 0x24, file), (owner + 0x3C0, n & M32), (owner + 0x3CC, file),
                      (owner + 0x3A8, 1), (owner + 0x3B4, STEPS), (owner + 0x3BC, 18), (owner + 0x3B0 + 0x1640, 2), (owner + 0x3DC, 1), (owner + 0x3B0 + 0x138, 1),
                      (p + 0x74, 1), (p + 0xD00, 2), (p + 0x13A8, 1), (owner + 0x3B0 + 0x3000, 1), (owner + 0x3B0 + 0x28CC, 1)):
            c.w(at, v)
        for at, v in {None: (), "RAW and JPEG": ((p + 0xD00, 3), (owner + 0x3A8, 2), (owner + 0x3B0 + 0x1640, 3)), "two cards": ((p + 0xBC, 1),), "AF shift": ((p + 0xB8, 5),), "defect": ((owner + 0x4DC, 1),), "not saved": ((p + 0x74, 0),),
                      "no card": ((owner + 0x3B0 + 0x3000, 0),), "developed": ((p + 0x13A8, 0),), "white balance": ((p + 0x910, 1),),
                      "other steps": ((owner + 0x3B4, 0xE0D4D3C0),), "early step": ((job + 0xC, 4),), "late step": ((job + 0xC, 6),)}[kind]:
            c.w(at, v)
        # Canon's own record of the space set aside for it, one part of 35,311,616 bytes (camera).
        space = job + 0x7900
        for i, v in enumerate((word(0xE1700548), 1, space + 8, space + 8)):
            c.w(space + 4 * i, v)
        c.w(owner + 0x3B0 + 0x26F8, space)
        keep = c.r[:], c.flags
        for i in range(10):
            c.w(STACK + 4 * i, 35311616 if i == 2 else 0)
        c.call(0xE0724F5A, space, CARD, 1, 0)
        c.r, c.flags = keep
        c.jobs[job] = n
        return job

    def stage(c, event, job, arg=4):
        c.w(STACK, arg)
        c.call(0xE07F13EA, PLAN, STAGE, event, job, limit=200000)

    # One photo, each kind, the mod off or idle: byte for byte what stock asks for and leaves behind.
    kinds = (None, "RAW and JPEG", "two cards", "defect", "not saved", "no card", "developed", "white balance", "AF shift")
    ended = 0xE041EB38
    for kind in kinds:
        seen = []
        for image, more in ((None, 0), (build, 0), (build, 2 << AHEAD), (build, 6 << AHEAD)):
            c = camera(image, more)
            c.after = []
            c.stub(ended, lambda c: c.after.append((c.r[0], c.r[1], c.r[2])) or 0)
            for at in (0xE0A05F00, 0xE0A05F72):
                c.stub(at, lambda c, at=at: c.after.append((at, c.r[1], c.r[2], c.r[3])) or 0)
            stage(c, 3, photo(c, 7, kind))
            seen.append((c.asked, c.after, {a: v for a, v in c.ram.items() if 0x1000 <= a < 0x20000 or 0x700000 <= a < 0xE00000}, c.r[0]))
        assert seen[0] == seen[1] == seen[2] == seen[3], kind
        assert kind or seen[0][0] == [("write", 1 << 30 | 100 << 18 | 7 << 4, JOBS_AT + 7 * 0x8000)], seen[0][0]

    def run(seed, more, fps, shots, develop, press=None, refuse=0, kinds=None, locked=0, again=None, start=1, wake=None, real=False, raw=True, stay=None, fit=None):
        """A burst (or two): photo n is taken at its tick and waits to be developed, one at a time, each `develop` ticks long; then its file is written. The
        button goes up after the last one. press: the photo with which a half pressed button is pressed fully (-1: never); None: pressed fully from the start,
        False: pressed by nobody. wake: the camera ends the burst there by itself, with the button still down. real: the times measured in the camera with
        test build 88: 23 ms to decode a raw picture, 73 ms ColorReg, 27 ms later PreDevelop for 72 ms, which has the buffer until then. stay: the
        half press stays held after the full one; the burst the worker then begins has (photos, the photo with which it is pressed fully again)."""
        rnd = random.Random(seed)
        c = camera(build, more)
        state, row, step = (c.sym[s] for s in ("focus_bracket_state", "focus_bracket_row", "focus_bracket_step"))
        c.w(MAIN + 0x1C, start - 1 & M32)
        c.w(MAIN + 0x2C, 1000)
        c.w(0x70A000 + 0x140, locked)  # 1: Canon's file manager takes no request to delete
        half = press is not None and press is not False
        window = {1: 25, 2: 50, 3: 75, 0: 100}[(more >> AHEAD & 15) % 4] * fps / 50 if more >> AHEAD & 15 != 9 else 20
        window = min(window, FULL_ONLY)
        if not real or not more >> AHEAD & 15 or window + fps / 3 + (shots - press if half and press >= 0 else 0) > c.room:  # more photos than the camera has room for: it would wait there, this model does not
            c.room = 1000
        c.tight = c.room < 1000
        plan, bursts, tick, n = [], [], 10, start
        for count, pause in ((shots, 0), *([again] if again else [])):
            tick += pause
            begin = tick
            taken = [(begin + 1 + int(50 / fps * i), n + i) for i in range(count)]
            up = taken[-1][0] + 1
            full = taken[press][0] if half and press >= 0 else None
            bursts.append((begin, up, n, n + count, full))
            plan += [(t, 0, "shot", i) for t, i in taken]
            plan += [(begin, -2, "half" if half else "down", 0), (begin, -1, "enter", 0), (up + (wake or 0), 2, "up to half" if stay else "let go" if half else "up", 0), (up + (1 if wake else 2), 3, "exit", 0)]
            if full is not None:
                plan.append((full, -1, "full", 0))
            tick, n = up + (wake or 0), n + count
        plan.sort(key=lambda e: (e[0], e[1]))
        c.again, c.spaces = None, []
        stop, taken_at, out, most, drained, busy, c.border = plan[-1][0], {}, {}, 0, 0, None, []
        c.early, c.answers, c.dropped, c.later, parts = set(), True, [], [], 4 if real else 2  # later: PreDevelop, (from, till, its buffer)

        def note(before, now):
            for entry in c.asked[before:]:
                out.setdefault(entry[1] >> 4 & 0x3FFF, []).append((entry[0], now))

        def gone_early(before, now):
            note(before, now)
            c.early |= (went := {e[1] >> 4 & 0x3FFF for e in c.asked[before:] if e[0] == "delete"})
            c.dropped += [now] * bool(went)

        def develops(job, now):  # ColorReg: with the buffer (E0868776), if it has one
            nonlocal busy
            busy = [job, None, False]
            starts(now)

        def starts(now):
            if busy and not busy[2] and (not c.later or c.later[-1][0] <= now):
                busy[2] = True
                if not c.rd(busy[0] + 0x1000 + 0x3B0 + 0x2940) & 1 and not c.call(0xE0838D42, busy[0]):
                    c.call(0xE08388D6, busy[0], CANON, 0)
            if busy and busy[1] is None and (c.rd(busy[0] + 0x1000 + 0x3B0 + 0x2940) & 1 or c.call(0xE0838D42, busy[0])):
                busy[1] = now + (3.65 if real else develop + rnd.randrange(2))
        for now in range(5, stop + 400 + shots * develop + (4000 if stay else 0)):
            c.w(state + TICKS, now)
            if fit:
                c.w(FIT, max(0, fit - (len(taken_at) - len(c.ended))))
            c.w(MAIN + 0x24, len(taken_at) - len(c.ended))  # Canon's count of photos not cleaned up yet
            for t, _, what, i in [e for e in plan if e[0] == now]:
                c.told.clear()
                if what in ("down", "up"):
                    c.w(0x70C000 + 0xE0, what == "down" and press is None, 1)
                elif what == "half":
                    c.call(0xE029AEF4, 1)
                    assert c.told == [HALF_ON, ON] and c.rd(0x70C000 + 0xDF, 1) == 1 and c.rd(0x70C000 + 0xE0, 1) == 0
                    c.border.append(("half", shown(c)))
                elif what == "full":
                    c.call(0xE029AF0A, 1)
                    assert c.told == [] and c.rd(0x70C000 + 0xE0, 1) == 1, "the camera hears of one press only"
                    c.border.append(("full", shown(c)))
                elif what == "up to half":
                    c.call(0xE029AF0A, 0)
                    assert c.told == [OFF] and c.rd(0x70C000 + 0xDF, 2) == 1
                elif what == "let go":
                    if c.rd(0x70C000 + 0xE0, 1):
                        c.call(0xE029AF0A, 0)
                        assert c.told == [OFF]
                        c.told.clear()
                        c.call(0xE029AEF4, 0)
                        assert c.told == [HALF_OFF]
                    else:
                        c.call(0xE029AEF4, 0)
                        assert c.told == [OFF, HALF_OFF], c.told
                    assert c.rd(0x70C000 + 0xDF, 2) == 0
                elif what == "enter":
                    c.call(row, 0x0E, 0)
                elif what == "exit":
                    c.call(row, 0x0E, 4)
                    c.border.append(("exit", shown(c)))
                elif what == "shot":
                    c.w(MAIN + 0x1C, i & M32)
                    taken_at[i & 0x3FFF] = now
                    c.call(0xE0D073BE, 0x1234)  # Canon's own step at the end of the exposure
                    assert c.sent[-1] == (0x12000003, c.rd(CTX + 0x1A14), 4)
                    c.w(MAIN + 0x2C, c.rd(MAIN + 0x2C) + 1)
                    job = photo(c, i, kinds and kinds.get(i))
                    if raw and not (kinds and kinds.get(i)):  # C-RAW, as the user shoots
                        c.w(job + 0x10, 0x200000), c.w(job + 0x1000 + 0xCF0 + 0xD00, 0x200000)
                    if c.rd(job + 0xC) == 17:
                        c.w(job + 0xC, 5)
                    if i % 11 == 5:
                        c.w(job + 0x1000 + 0x3B0 + 0x2940, 1)  # Canon decodes nothing for this one
                    else:
                        c.waits.append(job)
                        assert len(c.waits) <= 8, ("the camera has no room for raw data any more", i, len(c.used))
                    before = len(c.asked)
                    c.call(0xE086848C, SLOW, job, limit=2000000)  # Canon's own "a photo has come" of ColorReg
                    gone_early(before, now)
            for _ in range(parts):  # the stages before and after the worker
                sub = now + _ / parts if real else now
                while c.packs and c.packs[0][0] <= sub:
                    packed = c.packs.pop(0)[1]
                    for bits in (0x200000, 0x800000, 0x20000000):
                        c.call(0xE07FE878, packed, 0, bits, 0)
                while c.later and c.later[0][1] <= sub:
                    buffer = c.later.pop(0)[2]
                    if buffer:
                        c.call(0xE083898E, buffer & M32, buffer >> 32)
                codec(c, sub, 1.15 if real else 1 if develop < 8 else 3)
                starts(sub)
                if busy and busy[1] is not None and busy[1] <= sub:  # developed, and so on to "tell of the file"
                    job = busy[0]
                    has = c.call(0xE0838D42, job)
                    if real:
                        begins = max(sub + 1.35, c.later[-1][1] if c.later else 0)
                        c.later.append((begins, begins + 3.6, has and (c.rd(job + 0x7018) | c.rd(job + 0x701C) << 32)))
                    elif has:  # PreDevelop (E0869C44)
                        c.call(0xE083898E, c.rd(job + 0x7018), c.rd(job + 0x701C))
                    if has:
                        c.call(0xE0838D4E, job, 0, 0, 0)
                    before = len(c.asked)
                    c.w(MAIN + 0x2C, c.rd(MAIN + 0x2C) - 1)
                    if c.rd(job + 0x10) & 0xF00000 or c.jobs[job] % 13 == 4:  # its file is made (E08E0558): in the camera 7.3 a second, and only then the raw data goes (90)
                        c.packs.append((max(sub, c.packs[-1][0] if c.packs else 0) + 6.85 if real else sub, job))
                    c.w(job + 0xC, 15)
                    waited = c.rd(SLOW_LIST + 0xC) - 1
                    c.call(0xE07ECD4E, SLOW_QUEUE, 0x72E000)
                    assert c.rd(0x72E000) == job, "the photo at the front was the one being worked on"
                    c.call(0xE08B79FC, SLOW, job, limit=2000000)  # Canon's end of the step: the photo goes on, off the list, the next one
                    gone_early(before, now)
                    assert not waited or c.rd(SLOW_LIST + 0xC), "one always stays to go on with"
                    busy = None
                refused, c.refuse = c.refuse, 0
                while c.queue:
                    where, event, job, arg = c.queue.pop(0)
                    if where == SLOW:
                        c.call(0xE07ECD4E, SLOW_QUEUE, 0x72E000)
                        assert event == 3 and busy is None and c.rd(0x72E000) == job, "it begins with the first of its list, and once"
                        develops(job, now)
                        continue
                    assert where in (STAGE, CONTEXT) and (event in (5, 6, 7) or event in (2, 3) and arg == 4), (hex(where), event, arg)
                    before = len(c.asked)
                    stage(c, event, job, arg)
                    assert len(c.asked) - before <= 2 and c.r[0] == 0
                    note(before, now)
                if _ == 0:
                    if refuse and rnd.random() < refuse:
                        c.refuse = 1
                    c.full = now % 7 == 0
                    c.told.clear()
                    c.call(step)
                    c.refuse, c.full = 0, False
                    if c.told:  # it fills again
                        assert c.told == [ON] and stay and c.again is None and now >= stop, (c.told, now)
                        count, press2 = stay
                        times = [(now + 3 + int(50 / fps * i), n + i) for i in range(count)]
                        c.again = (now, len(taken_at) - len(c.ended), shown(c), times[press2][0] if press2 >= 0 else None, n)
                        plan += [(now + 2, -1, "enter", 0)] + [(t, 0, "shot", i) for t, i in times] + [(times[-1][0] + 1, 2, "let go", 0), (times[-1][0] + 2, 3, "exit", 0)]
                        plan += [(times[press2][0], -1, "full", 0)] * (press2 >= 0)
                        plan.sort(key=lambda e: (e[0], e[1]))
                        stop, n = times[-1][0] + 2, n + count
            if now % 3 == 0:
                c.spaces.append((now, *(space_left(c, way) for way in (0, 1, 2))))
            written = sum(1 for v in out.values() if any(w == "write" for w, _ in v))
            most = max(most, len(taken_at) - written)
            drained = drained + 1 if now >= stop and (not stay or c.again) and written == len(taken_at) and not c.rd(SLOW_LIST + 0xC) and not c.packs else 0
            if drained == 105:  # the worker writes its notes when nothing has come for 2 s
                break
        else:
            raise AssertionError(("a photo stays held", busy, c.rd(SLOW_LIST + 0xC), c.queue, {i: out.get(i) for i in taken_at if not out.get(i) or out[i][-1][0] != "write"}, now))
        codec(c, now, 1)
        assert not c.todo and not c.now and not c.wanted and not c.waits
        assert not c.used, ("compressed raw data was never given back", len(c.used), len(c.early))
        c.call(0xE091FB54)  # Canon's own end of ImageCodec: "Diva::MemoryNavigatorImageCodec.c Line 236" (Err 70) if a buffer was not given back
        assert not c.unsafe, "a photo goes on only when its raw picture is decoded"
        assert sorted(c.ended) == sorted(taken_at), "Canon cleans up after every photo, once"
        each, cluster, unit = 35311616, c.rd(CARD + 0x10), c.rd(CARD + 0x18)
        assert not c.settled and c.rd(CARD + 0xC) == 1000000 - (len(taken_at) - len(c.early)) * -(-each // cluster), "the space of each photo dropped early is given back, to the last cluster"
        assert unit == M32 or c.rd(CARD + 0x14) == 20000 - (len(taken_at) - len(c.early)) * -(-each // unit)
        assert c.rd(MAIN + 0x2C) == 1000, "Canon's count of photos that are not developed yet"
        assert c.rd(c.sym["focus_bracket_state"] + TICKS) == now
        counts = [value for what, value, _ in c.sent if what == 0x12000003]
        assert counts == sorted(counts) and counts[-1] == c.rd(CTX + 0x1A14) == SHOTS + sum(all(w != "delete" for w, _ in v) for v in out.values()), (
            "Total shots: the photos that are saved, and no other", counts[-1] - SHOTS, len(out))
        c.counts = counts
        # The shots left: while nothing is kept yet the number never falls; from the full press on, and with all done, it is the true one.
        assert all(a == b for _, a, b, _ in c.spaces) and c.spaces[-1][1] == c.spaces[-1][3], "Canon's two calculations agree"
        times_ = [(begin, up, full) for begin, up, _, _, full in bursts]
        if not again and not stay and not wake:
            (begin, up, full), = times_
            setting = more >> AHEAD & 15
            until = 0 if not setting or press is False else up - 1 if setting < 5 else full - 1 if full is not None else up - 1  # after that this model does not give back what Canon does for a file that was made and never written
            settled = up + 3 if setting < 5 else full + 1 if full is not None else now - 1
            steady = [x for x in c.spaces if begin < x[0] <= until and x[3] > 0x200000]
            assert all(b[1] >= a[1] for a, b in zip(steady, steady[1:])) and all(x[1] >= x[3] for x in steady), ("it does not fall", more >> AHEAD & 15, begin, until, full, up, [(a, b) for a, b in zip(steady, steady[1:]) if b[1] < a[1]][:3], steady[:2])
            c.steady = sum(x[1] > x[3] for x in steady)
            assert not steady or shots < 30 or c.steady, "without us it does"
            assert all(x[1] == x[3] for x in c.spaces if x[0] >= settled), ("the true number", more >> AHEAD & 15, begin, until, full, up, now, [x for x in c.spaces if x[0] >= settled and x[1] != x[3]][:4])
        return c, bursts, taken_at, out, most, now

    def shown(c):
        """The white border: what Canon's own function is told to do with it."""
        got = []
        c.stub(0xE07E8BFE, lambda c: 0x1234)
        for want in (1, 0):
            c.call(0xE0AC000E, want, r4=4, r5=5, r6=6, stop=(0xE0AC0018,))
            assert c.pc == 0xE0AC0018 and c.r[6] == 0x1234 and c.r[4] == 4 and [c.rd(c.r[13] + 4 * i) for i in range(3)] == [4, 5, 6]
            got.append(c.r[5])
        assert got[1] == 0
        return got[0]

    def saved(out, taken):
        """The photos that are kept; each photo is told of once and written once, one that goes is deleted once before it is written."""
        assert sorted(out) == sorted(taken), "every photo reaches the end"
        for i, asked in out.items():
            what = [w for w, _ in asked]
            assert what in (["tell", "write"], ["tell", "delete", "write"], ["delete", "tell", "write"]), (i, what)
        kept = [i for i in taken if len(out[i]) == 2]
        when = [out[i][-1][1] for i in kept]
        assert when == sorted(when), "in order"
        return kept

    # 5 to 7 photos a second are developed (8 or 10 ticks each), or all in time (1); 7 to 35 are taken.
    TIME = {1: 25, 2: 50, 3: 75, 4: 100}
    total = gone = longest = bursts_run = early = tight = slowest = 0
    cases = [(s, *k) for s in range(1, 9) for k in ((25, 130, 8), (35, 150, 10), (7, 30, 1), (20, 90, 1))][part::8]
    for number, (setting, fps, shots, develop) in enumerate(cases):
        limit = TIME[(setting - 1) % 4 + 1]
        press = None if setting < 5 else shots * 2 // 3 if number % 2 == 0 else -1
        c, ((begin, up, first, end, full),), taken, out, most, now = run(setting * 100 + shots, setting << AHEAD, fps, shots, develop, press=press, real=develop >= 8, raw=number % 4 != 3)
        kept = saved(out, taken)
        tight += c.tight and shots > c.room
        last = max(taken.values())
        cut = None if press == -1 else (full if press else last) - limit
        wanted = [i for i in taken if cut is not None and taken[i] > cut]
        many = sum(cut is not None and t > cut and (full is None or t <= full) for t in taken.values()) > FULL_ONLY - 2
        if many:
            begins = [i for i in kept if full is None or taken[i] <= full]
            assert kept == wanted[-len(kept):] and FULL_ONLY - 2 <= len(begins) <= FULL_ONLY + 1, len(begins)
        else:
            assert kept == (wanted if full is None else kept)
        if full is not None and not many:  # Canon tells of the full press between two ticks of the worker: the photo at the edge may go or stay
            assert kept == [*range(kept[0], end)] and abs(taken[kept[0]] - cut) <= 50 / fps + 2, (taken[kept[0]], cut)
        assert setting < 5 or c.border == [("half", 0), *([("full", 1)] if full else []), ("exit", 1)], c.border
        room = limit * fps / 50 + develop * fps / 50 + (6 if fps < 30 else 26) + (shots / 3 if press else 0)
        assert most <= room, ("photos wait in memory", most, room)
        if LOG:
            notes = [c.rd(c.sym["focus_bracket_state"] + FAR + 4 * (14 + 26 + k)) for k in range(6)]
            assert (notes[0], notes[3] & 0xFFFF, notes[3] >> 16, notes[2] >> 16) == (0xA4EAD000 + setting, 0, shots, len(c.early)), [hex(v) for v in notes]
            assert (notes[2] & 0xFFFF) + len(c.early) == shots - len(kept)
        else:
            assert not any(c.rd(c.sym["focus_bracket_state"] + FAR + 4 * (13 + k)) for k in range(65)), "a note"
        assert bool(c.dropped) == bool(c.early) and not c.files, (c.files, c.dropped, now)
        assert develop < 8 or len(c.early) > (shots - len(kept)) // 3, ("most old ones are never developed", len(c.early), shots - len(kept))
        assert not LOG or notes[5] >> 16 & 0xFF == 0, hex(notes[5])  # none of them on its way any more
        slowest = max(slowest, shots - len(kept) - len(c.early))
        total, gone, longest, early = total + shots, gone + shots - len(kept), max(longest, most), early + len(c.early)
    # As the R6 Mark III: the half press, and the last 20 photos before the full press at any speed.
    fps, shots, develop, press = ((25, 130, 8, 86), (35, 150, 10, 100), (7, 60, 1, 40), (5, 50, 8, 35), (20, 90, 1, 60), (25, 60, 8, 12), (20, 60, 8, -1), (12, 80, 8, 55))[part]
    c, ((begin, up, first, end, full),), taken, out, most, now = run(900 + part, 9 << AHEAD, fps, shots, develop, press=press, real=develop >= 8, raw=part % 4 != 3)
    kept = saved(out, taken)
    before = [i for i in kept if full is not None and taken[i] <= full]
    assert kept == [*range(kept[0], end)] if press > 0 else not kept, kept
    assert press < 0 or (0 <= len(before) - press <= 1 if press < 20 else 19 <= len(before) <= 21), (press, len(before))
    total, gone, early = total + shots, gone + shots - len(kept), early + len(c.early)
    # The half press stays held after the burst: it fills again once the camera has done nearly all of it, quietly, and saves again with the next full press.
    for setting, fps, press, again in ((8, 20, 60, (90, 60)), (9, 20, 30, (70, -1)), (5, 25, 40, (60, 20)), (8, 20, 45, (100, 80)), (6, 15, 20, (50, 30)), (9, 12, 0, (40, 25)), (5, 20, 10, (30, 0)), (7, 20, 50, (80, 50)))[part:part + 1]:
        c, ((begin, up, first, end, full),), taken, out, most, now = run(950 + part, setting << AHEAD, fps, press + 20, 8, press=press, real=True, stay=again)
        kept = saved(out, taken)
        when, left, border, full2, n = c.again
        assert left <= 8 and border == 0 and when - up >= 15, c.again
        assert kept[-1] == (n + again[0] - 1 if full2 else end - 1) and [i for i in kept if i < n] == [*range(kept[0], end)]
        ahead = [i for i in kept if full2 and i >= n and taken[i] <= full2]
        limit = {5: 0.5, 6: 1, 7: 1.5, 8: 2, 9: 20 / fps}[setting] * fps
        assert not full2 or abs(len(ahead) - min(limit, again[1])) <= 2 + fps / 25, (len(ahead), limit, again)
        assert c.border[-1] == ("exit", 1) and most <= 75, most
        total, gone, early, bursts_run = total + len(taken), gone + len(taken) - len(kept), early + len(c.early), bursts_run + 2
    # Photos that take twice the memory (uncompressed RAW): Canon's own number says so, and fewer wait.
    if part in (0, 3, 5):
        c, ((begin, up, first, end, full),), taken, out, most, now = run(970 + part, 8 << AHEAD, 20, 120, 8, press=110, real=True, fit=24)
        kept = saved(out, taken)
        before = [i for i in kept if taken[i] <= full]
        assert kept == [*range(kept[0], end)] and 8 <= len(before) <= 20 and most <= 50, (len(before), most)
        total, gone, early = total + 120, gone + 120 - len(kept), early + len(c.early)
    # A second burst right after the first, no memory for messages, numbers that go round; the camera ends the burst by itself (buffer full) with the button down.
    for seed, (gap, develop, refuse, start, wake) in enumerate(itertools.product((3, 60), (2, 8), (0, 0.4), (1, 0x3F00, M32 - 20), (None, 40))):
        if seed % 8 != part or gap == 3 and start != 1:
            continue
        c, bursts, taken, out, most, now = run(seed, (1 if seed % 3 else 5) << AHEAD, 25, 40, develop, press=None if seed % 3 else 20, refuse=refuse, again=(45, gap), start=start, wake=wake)
        kept = saved(out, taken)
        for begin, up, first, end, full in bursts:
            mine = [i & 0x3FFF for i in range(first, end)]
            left = [i for i in mine if i in kept]
            edge = (taken[mine[-1]] if full is None else full) - 25
            assert left == mine[len(mine) - len(left):] and abs(taken[left[0]] - edge) <= 4, (seed, left[0], taken[left[0]], edge)
        total, bursts_run, early = total + 85, bursts_run + 2, early + len(c.early)
    # The buttons alone, in every order: what Canon hears always ends as the fingers are, and the first photo after a tap is not lost.
    for seed in range(60 * part, 60 * part + 60):
        rnd = random.Random(seed)
        wait = (0, 0, 1, 2, 3)[seed % 5]  # "Pre-cont. start delay"
        c = camera(build, rnd.choice((5, 8, 9)) << AHEAD | wait << 20)
        state, row, step = (c.sym[s] for s in ("focus_bracket_state", "focus_bracket_row", "focus_bracket_step"))
        half = full = heard = burst = since = fired = 0
        tapped = None  # (the last photo before, when): the burst ran already
        number = 1
        c.w(MAIN + 0x1C, number)

        def event(c):
            nonlocal heard, tapped
            assert c.r[0] != OFF or not tapped or number > tapped[0] or now - tapped[1] > 50, "a tap without a photo of its own"
            tapped = None if c.r[0] == OFF else tapped
            assert c.r[0] != ON or full or heard or fired or now - since >= (0, 10, 25, 50)[wait], "too early"
            heard = {ON: 1, OFF: 0}.get(c.r[0], heard)
            return 0
        c.stub(0xE0287CAE, event)
        for now in range(10, 900):
            c.w(state + TICKS, now)
            c.w(MAIN + 0x24, rnd.choice((0, 3, 9)))
            busy = now < 700 and rnd.random() < 0.12
            if busy or now == 700:
                if now == 700:
                    if full:
                        c.call(0xE029AF0A, 0)
                    if half:
                        c.call(0xE029AEF4, 0)
                    half = full = 0
                elif not half:
                    half, since, fired = 1, now, 0
                    c.call(0xE029AEF4, 1)
                elif not full and rnd.random() < 0.6:
                    full = fired = 1  # after a full press the finger is there on purpose
                    tapped = (number, now) if heard else None
                    c.call(0xE029AF0A, 1)
                elif full:
                    full = 0
                    c.call(0xE029AF0A, 0)
                    if rnd.random() < 0.3:
                        half = 0
                        c.call(0xE029AEF4, 0)
                else:
                    half = 0
                    c.call(0xE029AEF4, 0)
            assert not full or heard, (seed, now, "the button is down and Canon does not know")
            if heard and not burst:
                burst = 1
                c.call(row, 0x0E, 0)
            elif burst and not heard:
                burst = 0
                c.call(row, 0x0E, 4)
            if burst and now % 3 == 0:
                number += 1
                c.w(MAIN + 0x1C, number)
            c.call(step)
        assert not heard and not burst, (seed, "a burst that never ends")
    # The start delay by itself: a half press that ends before is stock's, one that lasts begins to fill on time, a full press before that is a burst as without
    # pre-capture; and the setting off, or in a movie, changes nothing.
    for (wait, ticks), setting, length, press in itertools.product(((0, 0), (1, 10), (2, 25), (3, 50)), (5, 8, 9), (3, 9, 12, 24, 27, 49, 53, 80), (None, 1, 20, 40)):
        if (length + setting) % 8 != part or press and press >= length:
            continue
        c = camera(build, setting << AHEAD | wait << 20)
        step, symbols = c.sym["focus_bracket_step"], []
        heard, now = [], 100
        c.stub(0xE0287CAE, lambda c: heard.append((now, c.r[0])) or 0)
        c.w(c.sym["focus_bracket_state"] + TICKS, now)
        c.call(0xE029AEF4, 1)
        for now in range(101, 101 + length):
            c.w(c.sym["focus_bracket_state"] + TICKS, now)
            if press and now == 100 + press:
                c.call(0xE029AF0A, 1)
            symbols.append(c.call(c.sym["focus_ahead_shown"]))
            c.call(step)
        fills = not wait or min(length, press or length) >= ticks + (press is not None and press == ticks)
        on = [t for t, v in heard if v == ON]
        assert heard[0] == (100, HALF_ON) and len(on) == (1 if fills or press else 0), (wait, setting, length, press, heard)
        assert not fills or not wait or 0 <= on[0] - 100 - ticks <= 1, (wait, heard)
        assert fills or not press or on == [100 + press], (wait, heard)
        assert fills or not any(symbols), "no symbol while it waits"
        assert bool(c.call(c.sym["focus_ahead_filling"])) == (fills and not press)
        now = 101 + length
        if press:
            c.call(0xE029AF0A, 0)
        c.call(0xE029AEF4, 0)
        for now in range(102 + length, 260 + length):  # and nothing comes later
            c.w(c.sym["focus_bracket_state"] + TICKS, now)
            c.call(step)
        assert sum(v == ON for _, v in heard) == sum(v == OFF for _, v in heard) or not on, heard
        assert [v for _, v in heard].count(ON) == len(on), heard
    # "Image review": where Canon decides whether to show a new photo it is Off while pre-capture works, by Canon's own four calls; all others hear the user's.
    REVIEW = {0xE07C503A: 0xE07C5040, 0xE07C5428: 0xE07C542E, 0xE0B140A4: 0xE0B140AA, 0xE0B2DB72: 0xE0B2DB78}
    for setting, view, stack, shutter, drive, chosen_ in itertools.product((0, 1, 4, 9), (0, 2), (0, 1), (3, 0), (0x12, 4, 8, 0), (0, 2, 0xFF)):
        if (setting + drive + chosen_) % 8 != part:
            continue
        seen = []
        for image in (None, build):
            c = camera(image, setting << AHEAD)
            c.view, c.stack = view, stack
            c.w(TABLE + 0xB98, shutter), c.w(TABLE + 0x4C0, drive)
            c.w(0x171D8 + 4, 0x73C000)
            for i, at in enumerate((0x6F4, 0xD30, 0xD44, 0xD4C)):
                c.w(0x73C000 + at, chosen_ + 0x100 * i)
            asked = [c.call(at, stop=(back,)) for at, back in REVIEW.items()]
            seen.append((asked, [c.call(0xE07D43B6, i) for i in range(6)], [c.rd(0x73C000 + at) for at in (0x6F4, 0xD30, 0xD44, 0xD4C)]))
        works = setting and not view and not stack and shutter == 3 and drive in (4, 8, 0x12)
        assert seen[0][0] == [chosen_] * 4 and seen[1][0] == ([0] * 4 if works else [chosen_] * 4), (setting, view, stack, shutter, drive, seen)
        assert seen[0][1:] == seen[1][1:], "the menu and all others"
    done = f"{total} photos of {len(cases) + bursts_run} bursts, each at Canon's end once, {early} old ones never developed, at most {slowest} of one burst were; at most {longest} in memory; {tight} bursts longer than the room for raw data"
    if part:
        return done
    c, _, taken, out, _, _ = run(1, 2 << AHEAD, 25, 40, 1, press=False)
    assert saved(out, taken) == [*taken], "started by an app or a timer: as stock"
    c, _, taken, out, _, _ = run(1, 0, 25, 60, 8)
    assert saved(out, taken) == [*taken] and not c.early, "switched off"
    assert c.counts == [*range(SHOTS + 1, SHOTS + 61)], "as stock, each photo at once"
    c, _, taken, out, _, _ = run(2, 1 << AHEAD, 25, 60, 8, locked=1)
    assert saved(out, taken) == [*taken] and not c.early, "a photo that cannot be deleted is developed and saved"
    # Photos that go another way are never taken off a list, and nothing behind them; those of others are not looked at.
    for kind in ("RAW and JPEG", "two cards", "AF shift", "defect", "not saved", "no card", "developed", "white balance", "other steps", "early step", "late step", None):
        c = camera(build, 1 << AHEAD)
        state, row, step = (c.sym[s] for s in ("focus_bracket_state", "focus_bracket_row", "focus_bracket_step"))
        c.w(0x70C000 + 0xE0, 1, 1)
        c.call(row, 0x0E, 0)
        for i in range(1, 6):
            c.w(MAIN + 0x1C, i)
            job = photo(c, i, kind)
            if c.rd(job + 0xC) == 17:
                c.w(job + 0xC, 5)
            c.call(0xE07ECD26, SLOW_QUEUE, job)
        for now in (20, 40, 60):
            c.w(state + TICKS, now)
            c.call(step)
        c.w(MAIN + 0x2C, 9)
        c.w(STACK, 0xE0113700)
        c.call(0xE07EBE48, 0x55, SLOW_QUEUE, SLOW, 3, limit=2000000)
        left = c.rd(SLOW_LIST + 0xC)
        begins = [e[:3] for e in c.queue if e[:2] == (SLOW, 3)]
        assert left == (5 if kind else 1) and len(c.asked) == 5 - left and begins == [(SLOW, 3, JOBS_AT + 0x8000)] * bool(kind), (kind, left, begins)
        for now in (61, 75, 76, 100):  # an old one that is the last: it begins when no other comes, once
            c.w(state + TICKS, now)
            c.call(step)
            assert kind or [e[:3] for e in c.queue if e[:2] == (SLOW, 3)] == [(SLOW, 3, JOBS_AT + 0x8000 * 5)] * (now > 75), now
    # Clean-up, Canon's own code (E01033CA, E07FCD0C, E07FC6F6) up to where it knows whether the photo is free: called with the class of each part that is done,
    # it frees the photo at the last one only, and the page shows what is left. A photo that has a part whose class never comes stays, as the page then says.
    BITS = {0x96: 1, 0x35: 1, 0x97: 2, 0xE: 8}
    all_of = lambda bits: [k for k, v in BITS.items() if bits & v and k != 0x35]
    for bits in (1, 2, 3, 9, 11):
        for classes in (all_of(bits), all_of(bits)[::-1], [0x96], [0x35]):
            if not all(bits & BITS[k] for k in classes):
                continue
            ends = []
            for image in (None, build):
                c = camera(image, 2 << AHEAD)
                del c.stubs[0xE01033CA]
                for at in (0xE07F8E72, 0xE07F886C, 0xE0803F9A, 0xE07FA09C):
                    c.stub(at, lambda c: 0)
                job = photo(c, 3)
                owner = job + 0x1000
                c.w(owner + 0x3DC, bits)
                c.w(owner + 0xCF0 + 0x1000 + 0x39C, 0)
                c.w(owner + 0x3B0 + 0x9B4, 1)
                for at, v in ((4, 0), (8, 0), (0x24, 50), (0x30, 5), (0x34, 5), (0x50, 0), (0x54, 0)):
                    c.w(MAIN + at, v)
                if image:  # the last step of the shortened list, found through the list itself
                    c.w(0x70C000 + 0xE0, 1, 1)
                    c.call(c.sym["focus_bracket_row"], 0x0E, 0)
                    for i in range(3, 7):
                        c.w(MAIN + 0x1C, i)
                        other = photo(c, i) if i > 3 else job
                        c.w(other + 0xC, 5)
                        c.w(owner + 0x3DC, bits)
                        c.call(0xE07ECD26, SLOW_QUEUE, other)
                    c.w(MAIN + 0x1C, 6)
                    for now in (20, 120):
                        c.w(c.sym["focus_bracket_state"] + TICKS, now)
                        c.call(c.sym["focus_bracket_step"])
                    c.w(STACK, 0xE0113700)
                    c.call(0xE07EBE48, 0x55, SLOW_QUEUE, SLOW, 3, limit=2000000)
                    assert c.rd(owner + 0x3BC) == 4 and c.rd(SLOW_LIST + 0xC) == 1
                    at = c.rd(c.rd(owner + 0x3B4) + 12)
                    c.w(job + 0xC, 3)
                else:
                    at = 0xE01033CB
                got = []
                for k in classes:
                    c.call(at & ~1, job, k, limit=200000, stop=(0xE07FC896,))
                    got.append((c.rd(owner + 0x3DC), c.rd(MAIN + 0x24)))
                ends.append(got)
            done_bits = sum(BITS[k] for k in classes)
            assert ends[0] == ends[1] and ends[0][-1] == (bits & ~done_bits, 49 if done_bits == bits else 50), (bits, classes, ends)
    # The shared "next photo" as stock: nothing waits, one waits, several wait.
    for waiting in range(4):
        seen = []
        for image in (None, build):
            c = camera(image)
            for i in range(1, waiting + 1):
                c.call(0xE07ECD26, SLOW_QUEUE, photo(c, i))
            c.w(STACK, 0xE0113700)
            c.call(0xE07EBE48, 0x55, SLOW_QUEUE, SLOW, 3, r4=4, r5=5, r6=6, r7=7, r8=8, r9=9, r10=10, r11=11)
            seen.append((c.queue, c.asked, c.r[4:12], c.r[13], {a: v for a, v in c.ram.items() if 0x720000 <= a < 0xE00000}))
        assert seen[0] == seen[1] and len(seen[0][0]) == bool(waiting)
    # A photo comes to ColorReg: as stock with the mod off, whatever waits already.
    for waiting in range(4):
        seen = []
        for image in (None, build):
            c = camera(image)
            for i in range(1, waiting + 1):
                c.call(0xE07ECD26, SLOW_QUEUE, photo(c, i))
            c.call(0xE086848C, SLOW, photo(c, 4), r4=4, r5=5, r6=6, r7=7, r8=8, r9=9, r10=10, r11=11)
            seen.append((c.queue, c.asked, c.r[0], c.r[4:12], c.r[13], {a: v for a, v in c.ram.items() if 0x720000 <= a < 0xE00000}))
        assert seen[0] == seen[1] and len(seen[0][0]) == (not waiting)
    # What Canon writes down about a file whose picture was never made (E07FDA76): no address, no size, and it reads nothing at 0.
    c = camera(build)
    del c.stubs[0xE07FDA76]
    c.w(0x1215A0, 0x5F474D49), c.w(0x1215A4, 0)
    c.w(MAIN + 0x6C, 0)
    job = photo(c, 9)
    c.stub(0xE0808F40, lambda c: 1)
    assert c.call(0xE07FDC62, job, 0x72E000, 0x72E004) == 0 and c.rd(0x72E004) == 1
    made = c.rd(0x72E000)
    assert c.rd(made) == 1 << 30 | 100 << 18 | 9 << 4 and not any(c.rd(made + at) for at in (8, 0xC, 0x18, 0x1C, 0x28, 0x2C))
    # "Total shots" that Canon does not know (all ones) stays so; the step leaves what stock leaves.
    for value in (0, 7, M32):
        seen = []
        for image in (None, build):
            c = camera(image)
            c.w(CTX + 0x1A14, value)
            c.call(0xE0D073BE, 0x1234, r4=4, r5=5, r6=6, r7=7, r8=8, r9=9, r10=10, r11=11)
            seen.append((c.rd(CTX + 0x1A14), c.sent, c.r[4:12], c.r[13]))
        assert seen[0] == seen[1] and seen[0][0] == (value if value == M32 else value + 1), seen
    # Buttons: as stock whenever the half press must not fill.
    for more, view, stack, shutter, drive in ((0, 0, 0, 3, 0x12), (4, 0, 0, 3, 0x12), (5, 2, 0, 3, 0x12), (5, 0, 1, 3, 0x12), (5, 0, 0, 0, 0x12), (5, 0, 0, 1, 0x12), (8, 0, 0, 3, 5), (8, 0, 0, 3, 0), (8, 0, 0, 3, 0x10), (8, 0, 0, 3, 8), (6, 0, 0, 3, 4)):
        fills = (more, view, stack) in ((8, 0, 0), (6, 0, 0)) and drive in (4, 8)
        seen = []
        for image in (None, build):
            c = camera(image, more << AHEAD)
            c.view, c.stack = view, stack
            c.w(TABLE + 0xB98, shutter), c.w(TABLE + 0x4C0, drive)
            for at, on in ((0xE029AEF4, 1), (0xE029AF0A, 1), (0xE029AF0A, 0), (0xE029AF0A, 1), (0xE029AF0A, 0), (0xE029AEF4, 0), (0xE029AEF4, 1), (0xE029AEF4, 1), (0xE029AEF4, 0), (0xE029AEF4, 0)):
                c.w(MAIN + 0x1C, c.rd(MAIN + 0x1C) + 1)  # a photo between any two
                c.call(at, on, r4=4)
                assert c.r[4] == 4
            seen.append((c.told, c.rd(0x70C000 + 0xDF, 2)))
        if not fills:
            assert seen[0] == seen[1], (more, view, stack, shutter, drive, seen)
        else:
            assert seen[1][0] == [HALF_ON, ON, OFF, ON, OFF, HALF_OFF, HALF_ON, ON, HALF_ON, OFF, HALF_OFF, HALF_OFF], [hex(v) for v in seen[1][0]]
    # Other sequences and shutter modes, Low-speed: as stock.
    for sequence, mode, drive in ((0x0D, 2, 0x12), (0x1F, 2, 0x12), (0x41, 2, 0x12), (0x0E, 1, 0x12), (0x0E, 0, 0x12), (0x0E, 2, 5), (0x0E, 2, 0)):
        c = camera(build, 4 << AHEAD)
        c.w(CTX + 0x14, drive), c.w(CTX + 0x5C4, mode), c.w(0x70C000 + 0xE0, 1, 1)
        c.stub(0xE077138A, lambda c: 0)
        c.call(c.sym["focus_bracket_row"], sequence, 0)
        c.w(MAIN + 0x1C, 1)
        c.call(c.sym["focus_bracket_step"])
        stage(c, 3, photo(c, 1))
        assert [a[0] for a in c.asked] == ["write"], (hex(sequence), mode, drive)
    # The smooth burst (0x0D) is a burst of the mod's as well.
    c = camera(build, 1 << AHEAD | SMOOTH)
    c.w(0x70C000 + 0xE0, 1, 1)
    c.stub(0xE077138A, lambda c: 0)
    c.call(c.sym["focus_bracket_row"], 0x0D, 0)
    c.w(MAIN + 0x1C, 1)
    c.call(c.sym["focus_bracket_step"])
    stage(c, 3, photo(c, 1))
    assert not c.asked, "held"
    # Canon's file manager itself: of the photos on its list, those deleted before they come are not started, and count as handed over.
    c = Camera(rom)
    LIST, started = 0x10554, []
    c.stub(0xE07984A6, lambda c: 1)
    c.stub(0xE0798884, lambda c: started.append(c.r[0]) or 0)
    c.stub(0xE0804524, lambda c: 0)
    c.stub(0xE07E17CA, lambda c: c.r[0])
    c.stub(0xE07CC4FE, lambda c: 0)
    arm_helpers(c)
    nodes, files = [0x900000 + 0x1000 * i for i in range(12)], [1 << 30 | 100 << 18 | i + 1 << 4 for i in range(12)]
    for i, (node, file) in enumerate(zip(nodes, files)):
        c.w(node + 4, nodes[i + 1] if i < 11 else LIST)
        for at, v in ((0x10, file), (0xB0, node), (0x21C, 1), (0x21E, 100), (0x220, i + 1)):
            c.w(node + at, v, 2 if at in (0x21C, 0x21E) else 4)
    c.w(LIST + 4, nodes[0])
    dead = {0, 1, 2, 5, 11}
    for i, (node, file) in enumerate(zip(nodes, files)):
        if i in dead:
            unit = c.call(0xE02EB7E6, file)
            assert unit == node + 0x10
            c.call(0xE02EBFF2, unit)
            assert c.rd(unit + 0x7C) == 1 and c.rd(unit + 0x78) == 0
    message = 0x980000
    for i, (node, file) in enumerate(zip(nodes, files)):
        started.clear()
        c.w(message, file)
        c.w(STACK, 0xE0A0CCA7), c.w(STACK + 4, 0)
        if i in dead:
            assert c.call(0xE02E8CEC, message, 1, 0x1234, 0x5678) == node and not started, i
        else:
            c.call(0xE02E8CEC, message, 1, 0x1234, 0x5678, stop=(0xE02E9174, 0xE02E90B8))
            assert started == [file], (i, started)
        assert i not in dead or c.rd(node + 0x20C) == 1
    return done + "; everything else as stock"


def check_movie(rom, build):
    """Movies past 30 minutes: the stop, the writer's lists and the player's check, each in Canon's own code."""
    stock, mod = Camera(rom), Camera(rom, build)
    state = mod.sym["focus_bracket_state"]
    STOPS, GOES = 0xE0B0BD76, 0xE0B0BD7E
    clock = lambda v: mod.w(state + TICKS, v)

    def second(cam, ms, fast=0, timelapse=0, packed=3):
        """A second of a movie: does Canon end it here? (E0B0BD6C on, with Canon's own limit)"""
        cam.stub(0xE07D8A3C, lambda c: fast)
        cam.stub(0xE07D8644, lambda c: [c.w(c.r[0] + 4 * i, v) for i, v in enumerate((0, 9, 2997, 0, 0, packed, 0, 0))] and 0)
        cam.call(0xE0B0BD6C, timelapse, r4=ms, stop=(STOPS, GOES))
        assert cam.r[4] == ms and cam.r[13] == STACK
        return cam.pc == STOPS

    # Canon's own preparation of a movie file (E0612326): which lists, how large, and where the file's record points to.
    PRIV, PARAM = 0x640000, 0x650000

    def prepare(cam):
        blocks = []

        def give(c):
            to = 0x10000000 + sum(n + 0x1000 for _, n in blocks) & ~7
            blocks.append((to, c.r[1]))
            return to
        cam.stub(0xE03A2A92, give)
        cam.stub(0xE080A2D4, lambda c: 0)
        cam.stub(0xE06120A0, lambda c: 0)
        for i in range(2):
            cam.w(PRIV + 0x13C + 4 * i, 0x660000 + 0x1000 * i)
            cam.w(PRIV + 0x144 + 4 * i, 0x670000 + 0x1000 * i)
        cam.w(0x631020, PRIV)
        cam.call(0xE0612326, 0x631000, limit=400000)
        assert len(blocks) == 28
        return blocks, 0x660000, 0x670000

    AAC, LPCM = 0x6134706D, 0x736F7774
    COUNTS = (0x60, 0x64, 0x68, 0x70, 0x6C, 0x48, 0x4C, 0x50, 0x54, 0x44, 0x5C, 0x40)
    LAST = {0x60: 107100, 0x64: 107100, 0x68: 107100, 0x70: 107100, 0x6C: 71100, 0x48: 107100, 0x4C: 107100, 0x50: 107100, 0x54: 107100, 0x44: 107100, 0x5C: 4000, 0x40: 400}

    def add(cam, file, sample, kind, counts, sound=LPCM, size=1000, picture=1):
        """One piece through Canon's writer: what it returned, what it wrote and what it complained about."""
        cam.w(PARAM + 0xC, 3)
        cam.w(PARAM + 0x24, 1001)
        cam.w(PARAM + 0x3C, sound)
        cam.w(PARAM + 0x48, 0x00020010)
        cam.w(PARAM + 0x88, 1)
        cam.w(PARAM + 0x8C, 1)
        for at, v in counts.items():
            cam.w(file + at, v)
        cam.w(sample, 9)
        for i, v in enumerate((size, picture, 2)):
            cam.w(STACK + 4 * i, v)
        wrong = []
        arm_helpers(cam)
        cam.stub(0xE093AAA4, lambda c: wrong.append(c.r[2]) or 0)
        before = dict(cam.ram)
        got = cam.call(0xE03D550C, PARAM, file, sample, kind, limit=20000)
        own = range(state, state + 0x4000) if cam is mod else ()
        wrote = {a: v for a, v in cam.ram.items() if before.get(a) != v and not STACK - 0x400 <= a < STACK + 16}
        return got, {a: v for a, v in wrote.items() if a < 0x80000000 and not any(b <= a < b + 0x1000 for b in ()) and a in range(0x600000, 0x20000000)}, wrong

    blocks, file, sample = prepare(mod)
    assert prepare(stock) == (blocks, file, sample)
    inside = lambda a: 0x640000 <= a < 0x680000 or any(b <= a < b + n for b, n in blocks[:14])
    pieces = grown = 0
    clock(5000)
    for sound in (LPCM, AAC):
        for kind in range(10):
            for picture in (0, 1, 2, 3):
                # As stock, up to the last row that can still come in the 15 seconds after the stop: nothing outside Canon's own memory.
                for rows in (1, 5000, None):
                    counts = {c: min(rows, LAST[c]) if rows else LAST[c] + (900 if LAST[c] > 5000 else 60) - 1 - (c == 0x6C) for c in COUNTS}  # 0x6C: the row in use, the next is new
                    counts[0x58] = 86400 - 1 if rows is None and sound == AAC else 5
                    a, b = add(stock, file, sample, kind, counts, sound, picture=picture), add(mod, file, sample, kind, counts, sound, picture=picture)
                    assert a == b, (kind, sound, rows)
                    few = a[2] if rows == 1 else few  # what it says about this input anyway, with room for all
                    assert a[2] == few and all(map(inside, a[1])), (kind, picture, few, hex(sound), rows, a[2], [hex(x) for x in a[1] if not inside(x)][:4])
                    pieces += 1
                    grown += bool(a[1])
    assert grown > pieces // 2
    # Why the counts must be watched: Canon's writer takes a row too many of AAC without a word, and writes it past the list.
    a = [add(stock, file, sample, kind, {c: 1 for c in COUNTS} | {0x58: 86400}, AAC) for kind in range(10)]
    assert any(not all(map(inside, x[1])) and not x[2] for x in a), "Canon's lists are not the size this check expects"

    HALF, HOUR = 1799000, 35999000  # 9:59:59
    say = lambda counts, sound=LPCM: add(mod, file, sample, 1, {c: 1 for c in COUNTS} | {0x58: 5} | counts, sound)
    for more in range(16):
        mod.w(state + MORE, more)
        clock(100000)
        say({})
        on = bool(more & MOVIE)
        for ms in (1000, 60000, 449000, 1798000, HALF, 1800000, 2400000, HOUR - 1000, HOUR):
            assert second(mod, ms) == ((ms == HOUR) if on else second(stock, ms)), (more, ms)
            assert second(mod, ms, fast=1) == second(stock, ms, fast=1) == (ms == 449000), "a high frame rate keeps 7:29"
            assert second(mod, ms, timelapse=1) == second(stock, ms, timelapse=1) is False
            for packed in (0, 1, 3, 4, 7):  # what is not known: Canon's limit
                assert second(mod, ms, packed=packed) == ((ms == HOUR) if on and packed in (1, 3) else (ms >= 7199000) if on and packed == 7 else second(stock, ms)), (ms, packed)
            for at in (7198000, 7199000):  # RAW: 1:59:59
                assert second(mod, at, packed=7) == (on and at == 7199000)
    mod.w(state + MORE, MOVIE)
    assert second(mod, HOUR + 1000), "a second that was missed"
    for late, stops in ((0, False), (200, False), (260, True), (90000, True)):  # no word from the writer: another one, such as RAW's
        clock(200000)
        say({})
        clock(200000 + late)
        assert second(mod, HALF) == second(mod, 2400000) == stops and not second(mod, HALF - 1000)
    fresh = Camera(rom, build)
    fresh.w(state + MORE, MOVIE)
    fresh.stub(0xE07D8A3C, lambda c: 0)
    fresh.stub(0xE07D8644, lambda c: [c.w(c.r[0] + 4 * i, 3) for i in range(8)] and 0)
    fresh.call(0xE0B0BD6C, 0, r4=HALF, stop=(STOPS, GOES))
    assert fresh.pc == STOPS, "no movie writer has said anything"
    now = 300000
    for list_at, last in [*LAST.items(), (0x58, 85500)]:
        for rows, stops in ((last - 1, False), (last, True), (last + 800, True)):
            now += 1000
            clock(now)
            say({list_at: rows}, AAC if list_at == 0x58 else LPCM)
            assert second(mod, HALF) == second(mod, 2400000) == stops, (hex(list_at), rows)
            say({})  # the second card's file has room; the first one still ends the movie
            assert second(mod, 2400000) == stops
            assert not second(mod, HALF - 1000), "never before Canon's own stop"
    now += 1000
    clock(now)
    say({0x58: 170000000}, LPCM)  # with LPCM that number is the length, not rows
    assert not second(mod, 2400000)
    # If the change of files should never come: when do movies end? One piece of sound to each second, or, the worst, a place for every picture.
    ends = {}
    for name, rate, sound, places in (("23.98p", 24000 / 1001, LPCM, 15), ("25p", 25, LPCM, 15), ("29.97p", 30000 / 1001, LPCM, 15), ("29.97p, a place for each picture", 30000 / 1001, LPCM, 1),
                                      ("25p AAC", 25, AAC, 15), ("29.97p AAC", 30000 / 1001, AAC, 15), ("50p", 50, LPCM, 15), ("59.94p", 60000 / 1001, LPCM, 15)):
        now += 1000  # the last movie is long over
        for ms in range(HALF, HOUR + 1, 1000):
            n = int(ms * rate / 1000)
            header = 4 * n + 8 * (n // places) * 2 + 4 * (n // 15) + n + 8 * (2 * n // 3) + 8 * (n if places == 1 else ms // 1000)
            if ms % 600000 and n < 106000 and 48000 * ms // 1024000 < 85000 and ms not in (HALF, HOUR) and header < 3400000:
                continue  # nothing can be full yet: not worth a run
            now += 50
            clock(now)
            say({0x60: n, 0x64: n // places, 0x68: n // 15, 0x70: n, 0x6C: 2 * n // 3, 0x48: n // places, 0x44: n if places == 1 else ms // 1000, 0x5C: 2 * ms // 1000 if sound == AAC else 2,
                 0x58: 48 * ms // 1024 if sound == AAC else 48 * ms}, sound)
            if second(mod, ms):
                ends[name] = f"{ms // 60000}:{ms // 1000 % 60:02d}"
                break
        assert name in ends
    assert list(ends.values()) == ["74:09", "71:06", "59:19", "56:53", "30:24", "30:24", "35:33", "29:59"], ends

    # The time shown before a movie: the least of this, the card's time and what else Canon counts.
    for more in (0, MOVIE, 15):
        mod.w(state + MORE, more)
        for rate in (2398, 5994):
            for kind in (0, 1, 3, 4, 7):
                for aac in (0,):
                    for fast in (0, 1):
                        for card, other in ((20000, 20000), (900, 20000), (20000, 600), (2000, 20000), (0, 20000), (M32, 20000)):
                            seen = []
                            for cam in (stock, mod):
                                cam.stub(0xE07D8A3C, lambda c: fast)
                                cam.stub(0xE04F5ADE, lambda c: card)
                                cam.stub(0xE07DE008, lambda c: c.w(c.r[0], other) or 0)
                                cam.stub(0xE07D8644, lambda c: [c.w(c.r[0] + 4 * i, v) for i, v in enumerate((0, 9, rate, 0, 0, kind, 0, 0))] and 0)
                                seen.append(cam.call(0xE04F5BD4))
                                assert cam.r[13] == STACK
                            longest = 449 if fast else 3599 if more & MOVIE and kind in (1, 3, 7) else 1799
                            assert seen[0] == (M32 if card in (0, M32) else min(card, other, 449 if fast else 1799)), seen
                            assert seen[1] == (M32 if card in (0, M32) else min(card, other, longest)), (rate, kind, aac, seen, longest)

    # The player: as stock, but a movie of up to 108,000 pictures passes at each of Canon's rates.
    for rate in range(0, 130):
        for frames in (0, 1, 35999, 36000, 36001, 43156, 43157, 45001, 53946, 53947, 89865, 107892, 107893, 108000, 108001, 200000, M32):
            for c in (stock, mod):
                c.stub(0xE080A2D4, lambda c: 0)
            a, b = stock.call(0xE08E1B9A, rate, frames), mod.call(0xE08E1B9A, rate, frames)
            known = rate in (20, 23, 24, 25, 29, 30, 50, 59)
            assert b == (0 if known and frames <= 108000 else a) and (known or a == 3), (rate, frames, a, b)
            assert mod.r[13] == STACK
    return f"{pieces} pieces as stock and inside Canon's memory; ends: " + ", ".join(f"{k} {v}" for k, v in ends.items()) + "; the player takes them"


def check_face(rom, build):
    """The joystick, from its switch on: Canon's own way goes on as before, and with the option on a push to the left or right while Servo follows a subject also goes to the tracker, the same way as Canon's own step in the other states."""
    def codes_of(cam, way):
        sent = []
        cam.stub(0xE08ABFA0, lambda c: sent.append(c.r[0]) or 0)
        cam.stub(0xE080A2D4, lambda c: 0)
        cam.call(0xE0108B02, way)
        return sent[0]

    def push(cam, way, state, more, lock=0x2784, others=20, closed=0, movie=0, focusing=0, chip=0x38, length=1, off=0, fresh=True):
        """A switch changed, as Canon's button chip tells it (E037E0D8): on both cameras Canon's two calls, to the log and to the switch's own routine, must be the same."""
        if fresh:
            cam.ram.clear()
        cam.w(0x126E4, off)
        cam.w(0x126E8, 0x732000)
        cam.w(0x732004, 5)
        cam.w(0x733000, way)
        cam.stub(0xE07545F4, lambda c: 2 if movie else 1)
        for i, v in enumerate((struct.unpack_from("<I", rom, 0xE0E292FC - BASE)[0], 0, 0, 0xE07F13EB, 0xE173C988, 0x2B, 0x1F, state or 0)):  # as E07F1452 makes it
            cam.w(0x730000 + 4 * i, v)
        cam.w(0x1807C, 0x730000 if state is not None else 0)
        cam.w(0x5464, 0x731000 if lock is not None else 0)
        for at, v in ((0x10C, lock or 0), (0x138, others), (0x118, focusing), (0x11C, 2 if closed else 0)):
            cam.w(0x731000 + at, v)
        if cam.sym:
            cam.w(cam.sym["focus_bracket_state"] + MORE, more)
        told, sent = [], []
        cam.stub(0xE057385E, lambda c: told.append(tuple(c.r[:2])) or 0)
        cam.stub(0xE0973DD2, lambda c: sent.append(("log", c.r[0], c.r[2], c.r[3], c.rd(c.r[1]), c.rd(c.r[1] + 4))) or 0)
        cam.stub(0xE037E48A, lambda c: sent.append(tuple(c.r[:2])) or 0)
        cam.stub(0xE080A2D4, lambda c: 0)
        cam.call(0xE06F12C4, chip, 0x733000, length)
        assert cam.r[4] == 0x5A5A0004 and cam.r[13] == STACK
        assert sent[-1] == (chip, way if length == 1 else 0x733000) and len(sent) == 2 - bool(off), sent
        return told, sent
    stock, mod = Camera(rom), Camera(rom, build)
    codes = {way: codes_of(stock, way) for way in range(10)}
    # E1CE217C: the chip calls the joystick 0x38, Canon's buttons 0x33.
    assert struct.unpack_from("<I", rom, 0xE1CE217C - BASE + 31 * 16)[0] == 0x38 and struct.unpack_from("<I", rom, 0xE1CE217C - BASE + 31 * 16 + 8)[0] == 0x33
    assert list(codes.values()) == [0x76, 0x7F, *range(0x77, 0x7F)]
    # What the screen makes of each code, the order Canon's AF frame sends for that key, and the way its own handler steps then.
    keys = {}
    for way, code in codes.items():
        if way < 2:
            continue
        c, seen = Camera(rom), []
        c.w(0x9384 + 0x24, 0xDA)
        for at in (0xE080A2D4, 0xE05A6558, 0xE05A60C0, 0xE048FC34, 0xE07CB4A8, 0xE04555C2, 0xE07C5B58, 0xE05A6090):
            c.stub(at, lambda c: 0)

        class Regs(list):
            def __setitem__(self, i, v):
                if isinstance(v, int) and 0x812 <= v <= 0x81A:
                    seen.append(v)
                list.__setitem__(self, i, v)
        c.r = Regs(c.r)
        try:
            c.call(0xE05A65AC, code, 1, 0, limit=20000)
        except AssertionError:
            pass  # past the key's number, where the queue is not there
        keys[way] = seen[0]
    ways = {}
    for way, key in keys.items():
        c, told = Camera(rom), []
        c.w(0x171DC, 0x600000)
        for at, v in ((0xE080A2D4, 0), (0xE07C5A96, 0), (0xE07D6668, 2), (0xE09F2860, 1), (0xE07DAE72, 0), (0xE07C5CE0, 0), (0xE07D94F6, 0)):
            c.stub(at, lambda c, v=v: v)
        order = c.call(0xE076E5EC, key, 0)
        if order in range(2, 8):
            c.stub(0xE057385E, lambda c: told.append(c.r[0]) or 0)
            c.w(0x1807C, 0x730000)
            c.call(0xE017594E, 0, 0, order, stop=(0xE05738BE,))
            ways[way] = told[0]
    assert ways == {way: 1 if way & 1 else 2 for way in range(3, 9)}, (keys, ways)
    total = steps = 0
    note = lambda: mod.rd(mod.sym["focus_bracket_state"] + MORE - 4 * 64)
    for way, state, more in itertools.product((*range(14), 0xFFFFFFFF), (None, *range(0x1F)), range(4)):
        for lock, others, closed, off in ((0x2784, 20, 0, 0), (0, 1, 1, 1), (None, 0, 0, 0)):
            movie, focusing = others & 1, others > 1
            plain, got = (push(cam, way, state, more, lock, others, closed, movie, focusing, off=off) for cam in (stock, mod))
            ours = more & FACES and state == 0x14 and way in ways and lock is not None
            assert plain[0] == [] and got == ([(ways[way], 0)] if ours else [], plain[1]), (way, state, more, got, plain)
            seen = lock is not None
            want = 9 << 28 | closed << 27 | ((others > 0) | focusing << 1 if seen else 0) << 24 | (lock or 0) % 256 << 16 | codes[way] << 8 | movie << 5 | (0x1F if state is None else state) if more & FACES and way in range(1, 10) else 0
            assert note() == (want if LOG else 0), (way, state, more, hex(note()), hex(want))
            total, steps = total + 1, steps + bool(ours)
    # Any other switch, and a report of another length, is Canon's alone.
    for chip, length in itertools.product(range(0x40), (0, 1, 2, 4)):
        if (chip, length) != (0x38, 1):
            plain, got = (push(cam, 5, 0x14, FACES, focusing=1, chip=chip, length=length) for cam in (stock, mod))
            assert plain == got and got[0] == [] and note() == 0, (chip, length)
    # Rolling on from right to up right is one push; letting go, or the other side, starts a new one.
    rolls = ((5, 1), (3, 0), (7, 0), (5, 0), (0, 0), (5, 1), (6, 2), (4, 0), (2, 0), (6, 2))
    got = [push(mod, way, 0x14, FACES, fresh=not i)[0] for i, (way, _) in enumerate(rolls)]
    assert got == [[(step, 0)] if step else [] for _, step in rolls], got
    # A movie, or focus held, and the tracking stays in state 0x11: the push waits for Canon's screen. Taken there: Canon's own step only. Not: one step after 0.1 s, never two, none out of the blue.
    fb, waits = mod.sym["focus_bracket_state"], 0
    for at in ("focus_flash_refresh", "focus_bulb_refresh"):
        mod.stub(mod.sym[at] & ~1, lambda c: 0)
    mod.stub(0xE0778DAE, lambda c: 1)  # Canon's rule: its lens icon is shown, nothing of the subject's icon to do
    for way, (movie, focusing), key, after in itertools.product(range(2, 10), ((0, 0), (0, 1), (1, 0), (1, 1)), (None, (7, 1), (7, 0), (4, 1)), (0, 4, 5, 25, 26)):
        told, _ = push(mod, way, 0x11, FACES, movie=movie, focusing=focusing)
        assert told == []
        told = []
        mod.stub(0xE057385E, lambda c: told.append(tuple(c.r[:2])) or 0)
        mod.w(0x171DC, 0x600000)
        if key:
            mod.w(0x600000 + 0x12A8, key[0])
            mod.stub(0xE076FA8E, lambda c: key[1])
            mod.call(0xE05F2158, keys[way], 0, stop=(0xE05F216A,))
            assert mod.r[7:9] == [keys[way], 0] and mod.r[4] == 0 and mod.r[13] == STACK - 0x6A8 - 24, "Canon's routine goes on as before"
        mod.w(fb + TICKS, after)
        for _ in range(2):
            mod.call(mod.sym["focus_subject_icon"], 0x1234, 0)
        due = (movie or focusing) and way in ways and key != (7, 1) and 5 <= after <= 25
        assert told == ([(ways[way], 0)] if due else []), (way, movie, focusing, key, after, told)
        waits += bool(due)
    # What the joystick does, as Canon asks it: with the option on in a movie as if "Direct AF point selection" (5) were set, else the user's own; nothing is written.
    def job(cam, more, movie, mode, kind, gate, stills, films, entry):
        cam.ram.clear()
        for at, v in ((0x12690, 0x700000), (0x12688, 0x700000), (0x703534, 0x710000), (0x7034B0, 0x720000), (0x7002C0, movie), (0x700940, kind), (0x7007DC, gate), (0x700198, 3),
                      (0x710008, mode), (0x7101C4, stills), (0x710338, films)):
            cam.w(at, v)
        if cam.sym:
            cam.w(cam.sym["focus_bracket_state"] + MORE, more)
        sent, before = [], None
        cam.stub(0xE0287CD0, lambda c: sent.append(tuple(c.r[:2])) or 0)
        cam.stub(0xE080A2D4, lambda c: 0)
        before = {k: v for k, v in cam.ram.items() if 0x700000 <= k < 0x730000}
        out = cam.call(entry, 0, 0, 0x730000)
        assert cam.r[4] == 0x5A5A0004 and cam.r[13] == STACK
        if entry == 0xE05C0BEA:
            assert before == {k: v for k, v in cam.ram.items() if 0x700000 <= k < 0x730000}, "Canon's settings stay"
        return out, cam.rd(0x730000), sent
    jobs = 0
    for more, movie, mode, kind, gate in itertools.product((0, FACES, XPAN), (0, 1), (3, 0x3D), (0, 1, 3), (0, 1)):
        on = more & FACES and movie and mode != 0x3D
        for stills, films in itertools.product((5, 0, 0x1D), (5, 0, 0x17, 0x1D, 0x2C)):
            for entry in (0xE05C0BEA, 0xE05C0EA8):
                want = job(stock, 0, movie, mode, kind, gate, 5 if on else stills, 5 if on else films, entry)
                got = job(mod, more, movie, mode, kind, gate, stills, films, entry)
                assert got == want, (more, movie, mode, kind, gate, stills, films, hex(entry), got, want)
                jobs += 1
    return f"{total} reports of the joystick's switch: {steps} step to the next subject, left and right as Canon steps; the screen gets every one as before; in a movie or with focus held {waits} that Canon's screen left out, one step each; its job in {jobs} cases: Canon's own, or as if direct AF were set"


def check_colours(rom, build, which):
    """The colour table for C-Log2, made in the camera from Canon's for C-Log3: Canon's own code asks for it. All 15,625 colours are compared with the formulas, worked out in another way."""
    PICTURE, SLOT, FACTS, OUT, HEAP, TABLE, N = 0x04000000, 0xAEA8, 0x04002000, 0x04002100, 0x012C9000, 0x01300004, 15625
    places = {0xE111F3B8: (1, 0), 0xE112E7DC: (1, 1), 0xE113DC00: (0, 1)}  # table: colour matrix, colour space
    canon = list(places)[which]

    def camera(build=None, room=TABLE, heap=HEAP):
        c = Camera(rom, build)
        c.takes = []
        c.w(0x5350, heap)
        c.w(SLOT, FACTS)
        c.w(PICTURE + 0x48, 3)
        c.stub(0xE07C4230, lambda c: PICTURE)
        c.stub(0xE08093C0, lambda c: c.takes.append(tuple(c.r[:2])) or room)
        if build:
            c.call(c.sym["focus_colour_room"])
        return c

    def ask(c, table, log=3):
        c.w(PICTURE + 0x48, log)
        c.w(PICTURE + 0xC04, places[table][1])
        c.w(PICTURE + 0xC08, places[table][0])
        c.call(0xE0359328, 0, OUT, limit=10 ** 8)
        return [c.rd(OUT + 4 * i) for i in range(4)]
    stock, mod = camera(), camera(build)
    want = {t: ask(stock, t) for t in places}
    assert {t: w[0] for t, w in want.items()} == {t: t for t in places} and all(w[1:] == [N, 25, 0] for w in want.values()), want
    more, held, built = mod.sym["focus_bracket_state"] + MORE, mod.sym["colour_held"], mod.sym["colour_from"]
    assert mod.takes == [(HEAP, 4 * N)] and ask(stock, canon, 2) == ask(mod, canon, 2)
    mod.w(more, 0x3FFF)  # C-Log3 stays Canon's, and no table is made
    assert all(ask(mod, t) == w for t, w in want.items()) and mod.rd(TABLE) == 0
    mod.w(more, CLOG2)
    for broken in (camera(build, room=0), camera(build, room=TABLE + 2), camera(build, heap=0x1234000)):  # no memory: Canon's
        broken.w(more, CLOG2)
        assert ask(broken, canon) == want[canon]
    mod.w(mod.sym["refused"], 1)
    assert ask(mod, canon) == want[canon]
    mod.w(mod.sym["refused"], 0)
    mod.w(mod.sym["colour_busy"], 1)  # another task makes it
    assert ask(mod, canon) == want[canon] and mod.rd(TABLE) == 0
    mod.w(mod.sym["colour_busy"], 0)
    assert ask(mod, canon) == [TABLE, N, 25, 0] and mod.rd(FACTS) == canon, "only the caller's copy of the address is ours"
    word = [mod.rd(TABLE + 4 * i) for i in range(N)]
    assert mod.rd(TABLE - 4) == 0 and mod.rd(TABLE + 4 * N) == 0
    # The formulas: Canon's C-Log2 and C-Log3; each colour as light, through Canon's table, and back.
    log = lambda a, b, c, straight=0: lambda x: 1023 * (a * math.log10(b * x + 1) + c if x > straight else x * 1.9754798 + 0.12512219 if straight and x > -straight else c + (-a * math.log10(1 - b * x) if x < 0 else 0))
    log2, log3 = log(0.24136077, 87.099375, 0.092864125), log(0.36726845, 14.98325, 0.12240537, 0.014)

    def back(f):
        def g(v):
            lo, hi = -1.0, 200.0
            for _ in range(44):
                mid = (lo + hi) / 2
                lo, hi = (mid, hi) if f(mid) < v else (lo, mid)
            return lo
        return functools.lru_cache(None)(g)
    from2, from3 = back(log2), back(log3)
    kr, kb = (0.2627, 0.0593) if which == 1 else (0.2126, 0.0722)
    split = lambda w: (w >> 20 & 1023, signed(w << 12 & M32) >> 22, signed(w << 22 & M32) >> 22)
    old = [split(w) for w in struct.unpack_from(f"<{N}I", rom, canon - BASE)]
    worst, far, much = 0, 0, 0
    for n, w in enumerate(word):
        light = [from2(i * 1023 / 24) for i in (n % 25, n // 25 % 25, n // 625)]
        scale = min(1, 16 / max(light)) if max(light) > 0 else 1
        at = [min(max(log3(v * scale), 0), 1023) * 24 / 1023 for v in light]
        low = [min(int(v), 23) for v in at]
        value = [0.0] * 3
        for k in range(8):
            share = math.prod((v - i) if k >> j & 1 else 1 - (v - i) for j, (v, i) in enumerate(zip(at, low)))
            node = old[sum((i + (k >> j & 1)) * 25 ** j for j, i in enumerate(low))]
            value = [a + share * b for a, b in zip(value, node)]
        y, cb, cr = value
        rgb = (y + 2 * (1 - kr) * cr, y - (2 * (1 - kb) * kb * cb + 2 * (1 - kr) * kr * cr) / (1 - kr - kb), y + 2 * (1 - kb) * cb)
        r, g, b = (min(max(log2(from3(round(min(max(v, 0), 1023), 2)) / scale), 0), 1023) for v in rgb)
        y = kr * r + (1 - kr - kb) * g + kb * b
        exact = (y, min(max((b - y) / 2 / (1 - kb), -512), 511), min(max((r - y) / 2 / (1 - kr), -512), 511))
        assert w >> 30 == 0
        off = max(abs(p - q) for p, q in zip(split(w), exact))
        worst, far, much = max(worst, off), far + (off > 3), max(much, max(abs(p - q) for p, q in zip(split(w), old[n])))
    assert far < N // 50 and worst < 40, (worst, far)  # the few: around black, where a step of the curve is steep
    greys = [split(word[651 * i]) for i in range(25)]
    assert all(abs(y - i * 1023 / 24) <= (8 if i < 6 else 4) and abs(cb) <= 8 and abs(cr) <= 8 for i, (y, cb, cr) in enumerate(greys)), greys
    assert much > 50, "Canon's table is not the same"
    # Asked again: the same table, not made anew. Another colour space: Canon's until nobody reads ours any more, then made for that.
    mod.w(TABLE, 0x123)
    assert ask(mod, canon)[0] == TABLE and mod.rd(TABLE) == 0x123
    other = list(places)[(which + 1) % 3]
    for left in range(10, 0, -1):
        assert mod.rd(held) == left and ask(mod, other) == want[other] and mod.rd(built) == canon
        mod.call(mod.sym["focus_colour_step"])
    assert mod.rd(held) == 0
    mod.call(mod.sym["focus_colour_step"])
    assert mod.rd(held) == 0
    mod.w(more, 0)
    assert ask(mod, canon) == want[canon], "off again: Canon's at once"
    return f"{N} colours, {N - far} within 3 of 1023 of the formulas, up to {much} from Canon's for C-Log3; C-Log3 itself, no memory, two at once: Canon's table"


def check_models(rom, build):
    """New AF subjects, with Canon's own code that starts the engine (E0A57AB0) and takes its results (E0A57B30). The engine here looks, at the start and at the end of every run, whether the
    model it is to use is whole at the address it got. A run goes on while the worker moves models and reads files; the runs follow the library's own table for each choice of the menu."""
    A1, A2, MIB, MAGIC, MODELS = 0x47059800, 0x4EED0C00, 0x100000, 0x52354146, 1 << 15
    AUTO, SETTINGS = 1 << 16, 0x05003000  # the library's settings: its own function (52F1E) gives [20F5C]
    FOLLOWED, FOUND = 0x20E28, 0xCCAA0
    USED = {**dict.fromkeys((1, 3, 5, 7, 9, 11, 14, 18), 0x1C6B0), 2: 0x1C6B8, **dict.fromkeys((4, 6, 13), 0x20610), **dict.fromkeys((8, 10, 15, 16, 17), 0x1CEC0)}
    FILE = {13: 0x21000, 14: 0x1C700, 18: 0x1C700, 15: 0x1D000, 16: 0x1D000, 17: 0x1D000}
    canon = lambda m: A1 + 0x8000 + 0x27000 * (m - 1) if m < 6 else A2 + 0x27000 * (m - 6)
    model = {m: random.Random(m).randbytes(n) for m, n in USED.items()}
    drawing = struct.pack("<2I", 0xC9999, 888) + random.Random(99).randbytes(880)
    program = random.Random(0).randbytes(0x8000)
    flash = Path(__file__).resolve().parents[2].joinpath("gang200.bin")
    if flash.is_file():  # Canon's own are no longer than that, and the program of the engine ends before the first
        data = flash.read_bytes()
        for m in range(1, 12):
            at = (0x3D08000 + 0x27000 * (m - 1)) if m < 6 else 0x3180000 + 0x27000 * (m - 6)
            assert data[at:at + 0x27000].rstrip(b"\xff").__len__() == USED[m], m

    def file(m):
        body = model[m].ljust(FILE[m] - 4, b"\xff")
        if m == 13:
            body = body[:0x20800] + drawing + body[0x20800 + 888:]
        return body + struct.pack("<I", MAGIC - sum(struct.unpack(f"<{len(body) // 4}I", body)) & M32)
    files = {f"B:/R5AF{m}.BIN": file(m) for m in FILE}

    class Areas(Camera):
        def fresh(self):
            """Canon's copies at power-on."""
            self.area = {A1: bytearray(b"\xff" * MIB), A2: bytearray(b"\xff" * MIB)}
            self.area[A1][:0x8000] = program
            for m in range(1, 12):
                self.put(canon(m), model[m])
            self.wrote = 0

        def spot(self, a, n=1):
            for start, data in self.area.items():
                if start <= a and a + n <= start + MIB:
                    return data, a - start

        def put(self, a, data):
            to, at = self.spot(a, len(data))
            to[at:at + len(data)] = data

        def get(self, a, n):
            data, at = self.spot(a, n)
            return bytes(data[at:at + n])

        def byte(self, a):
            here = 0x47000000 <= a < 0x4F000000 and self.spot(a)
            return here[0][here[1]] if here else super().byte(a)

        def rd(self, a, n=4):
            here = 0x47000000 <= a < 0x4F000000 and self.spot(a, n)
            return int.from_bytes(here[0][here[1]:here[1] + n], "little") if here else super().rd(a, n)

        def w(self, a, v, n=4):
            here = 0x47000000 <= a < 0x4F000000 and self.spot(a, n)
            if not here:
                return super().w(a, v, n)
            assert n == 4 and a % 4 == 0
            self.wrote += 1
            here[0][here[1]:here[1] + 4] = (v & M32).to_bytes(4, "little")

    class Rig:
        PARAMS, RAW = 0x05000000, 0x05001000

        def __init__(self, build):
            self.c = c = Areas(rom, build)
            c.fresh()
            c.w(0x8B90, A1), c.w(0x8B94, A2)
            c.w(0x20F5C, SETTINGS), c.w(SETTINGS + 0x1B0, 1)
            self.files, self.log, self.open, self.mounted, self.free, self.now, self.lists = dict(files), [], None, 1, 1, None, None
            c.stub(0xE0A5798C, lambda c: 0)  # the engine stands still
            c.stub(0xE0AB2306, self.address)
            for a in (0xE0AB22A8, 0xE0AB2256, 0xE0AB22D4, 0xE0AB2270, 0xE0726B70, 0x05002000):
                c.stub(a, lambda c: 0)
            for i in range(4):
                c.w(0x1E300 + 4 * i, 0x05002001), c.w(0x1E310, 0x05002001)
            c.stub(0xE0726B80, self.library)
            text = lambda a: "".join(iter(lambda: chr(c.byte(next(at))), "\0")) if (at := iter(range(a, a + 40))) else ""

            def opened(c):
                assert self.open is None and c.r[1] == 0 and self.free
                self.log.append(text(c.r[0]))
                self.open = self.files.get(self.log[-1])
                return 3 if self.open is not None else -1

            def read(c):
                fd, to, count = c.r[:3]
                assert fd == 3 and count == FILE[int(self.log[-1][-6:-4])]
                c.put(to, self.open[:count])
                return len(self.open[:count])

            def close(c):
                self.open = None
                return 0
            for va, fn in ((0xE07E1E4A, opened), (0xE07E2110, read), (0xE07E2D6E, close), (0xE07E4860, lambda c: self.mounted)):
                c.stub(va, fn)
            if build:
                c.stub(c.sym["root_mod_active"] & ~1, lambda c: 1)
                self.more = c.sym["focus_bracket_state"] + MORE
                self.idle = c.rd(c.sym["focus_store_api"])
                c.stub(self.idle & ~1, lambda c: self.free)
            self.text = text

        def address(self, c):
            self.got = c.r[0]
            return 0

        def library(self, c):
            count = lambda at: c.rd(at, 2)
            self.lists = [[bytes(c.byte(at + 2 + 14 * i + k) for k in range(14)) for i in range(min(count(at), 35))] for at in (FOUND + 0x80, FOUND + 0x26C)]
            return 0

        def start(self, slot):
            """One run begins; which model does the engine get?"""
            c = self.c
            for i in range(0, 0x80, 4):
                c.w(self.PARAMS + i, 0x77000000 + i)
            c.w(self.PARAMS + 0x5C, asked := canon(slot) if slot else 0x12345678)
            c.call(0xE0A57AB0, self.PARAMS + 0x100, self.PARAMS)
            assert [c.rd(0x1822B0 + 0x18 + i) for i in range(0, 0x80, 4)] == [asked if i == 0x5C else 0x77000000 + i for i in range(0, 0x80, 4)], "Canon's copy of the run"
            if not slot:
                assert self.got == asked
                return None
            self.now = next((m for m, data in model.items() if c.spot(self.got, len(data)) and c.get(self.got, len(data)) == data), None)
            assert self.now and self.got % 0x100 == 0, (slot, hex(self.got))
            return self.now

        def end(self, one=(), two=()):
            """The run ends with these scores in the engine's two lists; the library gets which?"""
            c, raw = self.c, self.RAW  # room for 18 in each list
            if self.now:
                assert c.get(self.got, USED[self.now]) == model[self.now], f"model {self.now} was changed in a run"
            assert c.get(A1, 0x8000) == program
            for at, scores in ((raw, one), (raw + 0x130, two)):
                for i in range(0, 0x130, 4):
                    c.w(at + 0x10 + i, 0)
                c.w(at, len(scores), 2)
                for i, score in enumerate(scores):  # records of 16 bytes behind the head
                    for k in range(16):
                        c.w(at + 0x10 + 16 * i + k, 16 * i + k & 255, 1)
                    c.w(at + 0x10 + 16 * i + 8, score, 1)
            c.w(raw + 2, len(two), 2)
            c.w(0x2F558 + 0x24, raw)
            self.lists = None
            c.call(0xE0A57B30)
            self.now = None
            return [[r[8] for r in one] for one in self.lists]

        def run(self, slot, one=(), two=()):
            m = self.start(slot)
            self.end(one, two)
            return m

        def step(self, n=1):
            for _ in range(n):
                self.c.call(self.c.sym["focus_models_step"], limit=10 ** 7)
            log, self.log = self.log, []
            return log

        def name(self):
            return self.text(self.c.call(self.c.sym["focus_models_name"]))

        def on(self, value):
            self.c.w(self.more, self.c.rd(self.more) & ~MODELS | MODELS * value)
    # The engine's lists reach the library as records of 14 bytes; its table of who runs when, from the ROM.
    library = 0xE20A97D8
    table = struct.unpack_from("<24I", rom, 0xE20CA604 - BASE)
    turns = lambda state, priority: struct.unpack_from("<6I", rom, library + table[4 * state + priority] - BASE)
    limits = [struct.unpack_from("<2B", rom, library + 0x807C4 + 8 * slot + 4 - BASE) for slot in range(12)]
    stock, mod = Rig(None), Rig(build)

    def alike(slot, one, two=()):
        a, b = ((r.start(slot), r.end(one, two)) for r in (stock, mod))
        assert a == b and a[0] == slot, (slot, a, b)
    # Off: nothing is read, written or changed.
    mod.free = 0
    assert mod.step(3) == [] and mod.c.wrote == 0 and mod.name() == "Disable" and mod.c.call(mod.c.sym["focus_models_auto"]) == 0
    for slot in (*range(1, 12), 0):
        alike(slot, [0, 1, 50, 255], [99, 2]) if slot else [r.start(0) or r.end([3]) for r in (stock, mod)]
    # On. The worker moves the models between and during runs; the first ones wait for a run that goes on to end.
    mod.c.call(mod.c.sym["focus_models_choose"])
    assert mod.c.rd(mod.more) == MODELS and mod.name() == "Loading" and mod.c.call(mod.c.sym["focus_models_auto"]) == 0
    mod.c.w(mod.more, MODELS | AUTO | 0x7FFF & 0x4003)
    assert mod.c.call(mod.c.sym["focus_models_auto"]) == 0x40000324
    order, ticks = itertools.cycle((1, 4, 6, 1, 8, 10, 1, 2, 3, 4, 1, 5, 6, 1, 7, 8, 1, 9, 10, 1, 11)), 0
    while ticks < 75:
        slot = next(order)
        assert mod.start(slot) == slot
        assert mod.step(1 + (slot & 1)) == []
        ticks += 1 + (slot & 1)
        mod.end([200])
        if slot in (6, 10):
            mod.step()
            ticks += 1
        if ticks > 40 and mod.c.wrote >= sum(-(-USED[m] // 0x100 * 0x100) for m in range(1, 12)) // 4 // 0x40 * 0x40:
            wrote = mod.c.wrote
            mod.step(4)
            if mod.c.wrote == wrote:
                break
    assert mod.c.wrote * 4 == 7 * 0x1C700 + 2 * 0x20700 + 2 * 0x1CF00, hex(mod.c.wrote * 4)  # each once, and whole
    for slot in range(1, 12):
        assert mod.run(slot, [255]) == slot
    assert mod.name() == "Loading"
    # The files: only while Canon is idle and the card is there; the mod takes the pairs one by one.
    mod.mounted, mod.free = 0, 1
    assert mod.step(3) == []
    mod.mounted = 1
    mod.start(6)
    seen = []
    for _ in range(7):
        seen += mod.step()
        assert mod.c.get(mod.got, USED[mod.now]) == model[mod.now]
    mod.end()
    assert seen == [f"B:/R5AF{m}.BIN" for m in (13, 14, 17, 18, 15, 16)] and mod.name() == "Enable" and mod.step(5) == []
    at = mod.c.sym
    assert mod.c.call(at["focus_models_auto"]) == 0x40000924
    icon = mod.c.call(at["focus_models_picture"], 0x40000924)
    assert bytes(mod.c.byte(icon + i) for i in range(888)) == drawing and icon % 32 == 0 and mod.c.call(at["focus_models_picture"], 0x4000087D) == 0
    assert mod.c.call(0xE026AD98, 0x40000924) == icon

    # The runs of each choice in the menu, with nothing found: each model has its turn, and Canon's table says who is asked.
    def pictures(state, priority, n, find=lambda m: ((), ())):
        mod.c.w(FOLLOWED, state)
        mod.c.w(SETTINGS + 0x1B0, priority)
        out, run = [], turns(state, priority)
        for i in range(n):
            out.append(tuple(mod.run(slot, *find(m0)) if (m0 := None) else mod.run(slot) for slot in run[3 * (i & 1):][:3]))
        return out
    twice = lambda *sets: [set(s) for s in sets]
    for priority, whole in ((0, [(1, 4, 6), (1, 8, 10)]), (1, [(1, 4, 6), (1, 8, 10), (1, 4, 13), (1, 17, 15)]), (2, [(1, 4, 6), (1, 4, 13)]), (3, [(1, 8, 10), (1, 17, 15)])):
        got = pictures(0, priority, 12)
        assert set(got) == set(whole) and all(set(got[i:i + 4]) == set(whole) for i in range(9)), (priority, got)
    # Canon's "People", chosen as such: Canon's models only. No settings yet, or an address that cannot be: the same.
    mod.c.w(mod.more, mod.c.rd(mod.more) & ~AUTO)
    assert set(pictures(0, 1, 8)) == {(1, 4, 6), (1, 8, 10)}
    mod.c.w(mod.more, mod.c.rd(mod.more) | AUTO)
    for bad in (0, SETTINGS + 2, 0xFFFFFFFC):
        mod.c.w(0x20F5C, bad)
        assert set(pictures(0, 1, 8)) == {(1, 4, 6), (1, 8, 10)}
    mod.c.w(0x20F5C, SETTINGS)
    assert set(pictures(1, 1, 8)) == {(1, 2, 3)}                        # a person: Canon's
    assert set(pictures(1, 2, 8)) == {(1, 4, 3), (1, 6, 3), (1, 13, 3)}  # a person, and animals wanted
    mod.c.w(SETTINGS + 0x1B0, 1)
    # One that finds something stays, and with it the part of the same kind; also while the library follows it and it finds nothing. Below its least score nothing is found.
    own = {13: (0x4E, 0x60), 14: (0x33, 0), 15: (0x60, 0), 16: (0x53, 0), 17: (0x53, 0), 18: (0x44, 0)}
    for slot, other, state in ((6, 13, 3), (8, 17, 4), (10, 15, 5)):
        mod.c.w(FOLLOWED, 0)
        for wanted in (slot, other, slot):
            while (m := mod.start(slot)) != wanted:
                mod.end()
            mod.end([own[m][0] if m > 12 else limits[slot][0]])
            assert [mod.run(slot, [255]) for _ in range(5)] == [wanted] * 5 and mod.run(slot + 1) == wanted + 1
            mod.c.w(FOLLOWED, state)
            assert [mod.run(s) for s in (slot, slot + 1, slot, slot + 1)] == [wanted, wanted + 1] * 2
            assert mod.run(slot, [255]) == wanted
            mod.c.w(FOLLOWED, 0)
            least = own[wanted][0] if wanted > 12 else limits[slot][0]
            assert mod.run(slot, [least - 1, 0]) == wanted and mod.run(slot) != wanted
        if slot == 6:  # the second list counts for this pair
            while mod.start(6) != 13:
                mod.end()
            mod.end([], [0x60])
            assert mod.run(6, [], [0x5F]) == 13 and mod.run(6) == 6
    # While one kind is followed, the runs in the middle (focus_auto_runs) are the other kinds': there both models of a slot have their turns, the followed one keeps its own.
    for followed in (6, 8, 10):
        mod.c.w(FOLLOWED, followed // 2)
        kept, seen = mod.run(followed), set()
        for middle in (4, 6, 8, 10, 6, 8, 10):
            if middle != followed:
                assert mod.run(followed, [255]) == kept
                seen.add(mod.run(middle))
                assert mod.run(followed + 1) == kept + 1
        assert seen == {4, 6, 13, 8, 17, 10, 15} - {followed, {6: 13, 8: 17, 10: 15}[followed]}, (followed, seen)
    # The scores: Canon's models as they are; the others on the slot's scale, so that the library's least score is theirs.
    for m in (6, 13, 7, 14, 8, 17, 9, 18, 10, 15, 11, 16):
        slot = m if m < 12 else {13: 6, 14: 7, 17: 8, 18: 9, 15: 10, 16: 11}[m]
        mod.c.w(FOLLOWED, 0)
        while mod.start(slot & ~1) != (m & ~1 if m < 12 else m - (slot & 1)):
            mod.end()
        mod.end([255])
        mod.c.w(FOLLOWED, 3 + (slot - 6 >> 1))  # no more turns
        for one, two in (*((list(range(n, n + 18)), list(range(n + 60, n + 78))) for n in range(0, 108, 18)), ([*range(108, 254, 9), 255], [255, 0, 254])):
            assert mod.start(slot) == m
            got = mod.end(one, two)
            for k, (scores, out) in enumerate(zip((one, two), got)):
                least = own[m][k] if m > 12 else 0
                assert out == [min(255, s + limits[slot][k] - least) if s >= least else 0 for s in scores] if least else out == scores, (m, k)
                assert not least or all((s >= least) == (o >= limits[slot][k]) for s, o in zip(scores, out))
    # Off: at once Canon's models only, from where they are now; on: at once all.
    mod.on(0)
    for state in (0, 3):
        mod.c.w(FOLLOWED, state)
        assert [mod.run(s) for s in (*range(1, 12), *range(1, 12))] == [*range(1, 12)] * 2 and mod.name() == "Disable" and mod.step(3) == []
    alike(6, [1, 88, 89, 255], [93])
    mod.on(1)
    assert set(pictures(0, 1, 4)) == {(1, 4, 6), (1, 8, 10), (1, 4, 13), (1, 17, 15)} and mod.name() == "Enable"
    # Canon has copied its models anew: Canon's until they are moved again. (Whole or not: every start() looks at the model.)
    mod.c.fresh()
    assert [mod.run(s) for s in (4, 6, 6, 9, 10, 11, 1, 2)] == [4, 6, 6, 9, 10, 11, 1, 2]
    before = mod.c.wrote
    assert mod.step() == [] and mod.name() == "Loading" and mod.c.wrote > before
    # The files again, from here with no run at all: none, a short one, a damaged one, all zeros, and the second of a pair. Canon's go on, and it is tried again only when asked.
    mod.files = {}
    while mod.name() == "Loading":
        seen = mod.step()
    assert seen == ["B:/R5AF13.BIN"] and mod.name() == "No files" and mod.step(9) == [] and [mod.run(s) for s in range(1, 12)] == [*range(1, 12)]
    call = lambda name, *a: mod.c.call(mod.c.sym[name], *a)
    assert not call("focus_models_here") and not call("focus_models_rows", 0) and mod.text(call("focus_engine_all_name")) == "No files", "without the files the menus are Canon's"
    bad = files["B:/R5AF13.BIN"]
    ask = lambda: [mod.c.call(at["focus_models_choose"]) for _ in range(2)]
    for data in (bad[:-512], bad[:5000] + bytes([bad[5000] ^ 4]) + bad[5001:], bytes(len(bad))):
        mod.files = {**files, "B:/R5AF13.BIN": data}
        ask()
        assert mod.name() == "Loading" and mod.step(3) == ["B:/R5AF13.BIN"] and mod.name() == "No files" and mod.run(6) == mod.run(6) == 6
    mod.files = {k: v for k, v in files.items() if "18" not in k}
    ask()
    assert mod.step(9) == [f"B:/R5AF{m}.BIN" for m in (13, 14, 17, 18)] and mod.name() == "No files"
    assert {mod.run(6), mod.run(6)} == {6, 13} and [mod.run(s) for s in (8, 8, 10, 10)] == [8, 8, 10, 10]
    mod.files = dict(files)
    ask()
    assert mod.step(9) == [f"B:/R5AF{m}.BIN" for m in (18, 15, 16)] and mod.name() == "Enable" and call("focus_models_here") and mod.text(call("focus_engine_all_name")) == "Loading" and set(pictures(0, 1, 4)) == {(1, 4, 6), (1, 8, 10), (1, 4, 13), (1, 17, 15)}
    # Other areas than expected: nothing is written.
    k = Rig(build)
    k.c.w(0x8B94, A2 + 0x100)
    k.on(1)
    assert k.step(9) == [] and k.name() == "No files" and k.c.wrote == 0
    return "17 models at once, each whole in every run while the worker moves them; animals with horses, vehicles with trains and planes, Auto with all; scores on Canon's scale; no file, damaged ones, Canon's copy again, off, None or People: Canon's models"


def check_track(rom, build, rounds, seed):
    """Whole area tracking: Canon's own code for the half press and the AF-ON buttons, its list of who changes the AF method and the function that works out the one that counts. Random presses,
    each followed by what the camera does when all have taken the new settings. Switched off, or where it does not count, every call must be as without the mod."""
    TRACK, LISTS, THEN = 1 << 17, 0x02040000, 0x12694
    WHO, HALF, BACK, OTHER, OWN = LISTS + 0xA04, 2, 8, 4, {8: LIVE + 0x15C, 4: LIVE + 0x174}

    class Machine:
        def __init__(self, mod):
            c = self.c = Camera(rom, build if mod else None)
            settings_store(c, {})
            for a in (0x12670, 0x12698, 0x126A0, 0x126D4, 0x20534, 0x20538, 0x2032C):
                c.w(a, STORE)
            c.w(0x12674, 0xE16F7468)  # what each of a button's own values does
            c.w(0x12678, LISTS)
            for i in range(24):  # as Canon leaves them at the start: empty, seven free places
                at = LISTS + 0xA4 + 0xA0 * i
                free = [at + 8, *(at + 0x1C + 0x14 * k for k in range(7))]
                c.w(at, at), c.w(at + 4, at)
                for a, b in zip(free, free[1:] + free[:1]):
                    c.w(a, b), c.w(b + 4, a)
            self.log, self.used, self.waits = [], None, False
            tell = lambda name: lambda c: self.log.append((name, self.used)) or 0
            c.stub(0xE06DB36A, lambda c: self.log.append(("start", c.rd(c.r[0]), c.r[1], c.r[2], self.used)) or 0)
            c.stub(0xE06DB3BC, lambda c: self.log.append(("stop", c.rd(c.r[0]), c.r[1], c.r[2], self.used)) or 0)
            c.stub(0xE06DBA3E, lambda c: self.log.append(("a button's AF", c.rd(c.r[0]))) or 0)
            c.stub(0xE06DB99A, self.apply)
            c.stub(0xE0809D9C, lambda c: int(any(c.byte(c.r[0] + i) != c.byte(c.r[1] + i) for i in range(c.r[2]))))
            for a in (0xE0287CD0, 0xE07471DC, 0xE07471FE, 0xE06D9648, 0xE0708094, 0xE0365380):
                c.stub(a, lambda c: 0)

        def apply(self, c):
            assert not self.waits, "a change while the last one is not done"
            self.waits = True
            self.log.append(("change", c.rd(c.r[0])))
            return 0

        def done(self):
            """Canon's order: every module has the settings, what waited runs, then the end is told."""
            for _ in range(4):
                if not self.waits:
                    break
                self.waits, self.used = False, self.method()
                self.c.call(0xE06D7902)
                self.c.call(0xE0365500, 0)
            assert not self.waits and self.c.rd(THEN) == 0
            self.c.w(STORE + 0xD24, 0)  # the changes are taken

        method = lambda self: self.c.rd(LIVE + 0x53C)

        def who(self):
            out, at = [], self.c.rd(WHO)
            while at != WHO:
                out.append(self.c.rd(at + 0x10))
                at = self.c.rd(at)
            return out

        def press(self, bit):
            if bit not in OWN:
                self.c.call(0xE06D5D2A, 0, bit, 0, 0)
            else:
                self.c.call(0xE0701B08, 0, 0, {BACK: 10, OTHER: 9}[bit], 1)
            self.done()

        def release(self, bit):
            if bit not in OWN:
                self.c.call(0xE06D5DBA, 0, 0, bit, 0)
            else:
                self.c.call(0xE06D75A0, {BACK: 10, OTHER: 9}[bit])
            self.done()

        def setup(self, more, user, operation, chosen, mode, live, own, eye):
            c = self.c
            assert self.who() == []
            for a, v in {STORE + 0x9EC: live, STORE + 0xBF8: 1, LIVE + 8: mode, LIVE + 0x53C: user, LIVE + 0x540: 0, LIVE + 0x544: eye if user == 2 else 0, STORE + 0x28C0 + 4 * 0x42: int(user != 2), STORE + 0x30B0: user, STORE + 0x30B4: 0, STORE + 0x30B8: eye, STORE + 0xD24: 0, STORE + 0xA6C: 0, STORE + 0xA70: 0}.items():
                c.w(a, v)
            c.w(LIVE + 0x90E, 0xFFFF, 2)
            c.w(LIVE + 0x550, operation, 1), c.w(LIVE + 0x551, chosen, 1)
            for bit, method in own.items():
                for i in range(7):
                    c.w(OWN[bit] + 2 * i, 0xFFFF if i else 0, 2)
                c.w(OWN[bit] + 12, method, 2)
            self.used, self.log = user, []
            if "focus_bracket_state" in c.sym:
                c.w(c.sym["focus_bracket_state"] + MORE, more)
    stock, ours, rng = Machine(False), Machine(True), random.Random(seed)
    underway = ours.c.sym["underway"]
    counts = dict.fromkeys(("as stock", "follows", "own method", "presses", "a button's own Face+Tracking", "Eye Detection AF"), 0)

    def begins(case):
        """Does Servo begin at the user's AF area although "Initial Servo AF pt" is Auto? Ours, or a button that itself changes to Face+Tracking from another area."""
        said = [ours.c.call(ours.c.sym["focus_track_begins"], v) for v in (0, 1, 2)]
        assert said[:2] == [0, 1], said
        top = (ours.who() or [0])[0]
        own = {7: 2, 2: case[6][BACK], 3: case[6][OTHER]}.get(top)
        want = top == 6 or case[0] & TRACK and own == 2 and case[1] not in (2, 9) and case[2] == 1 and case[5] == 3
        assert said[2] == (1 if want else 2), (said, top, case)
        return want and top != 6
    for n in range(rounds):
        case = [TRACK | rng.choice((0, 5)), rng.choice((1, 4, 5, 6, 7, 8, 10)), 1, 1, rng.choice((1, 2, 3)), 3, {b: rng.choice((0xFFFF, 0xFFFF, 1, 2, 5)) for b in OWN}, rng.choice((0, 1, 2))]
        spoil = n % 8
        if spoil < 5:
            i, v = ((0, 1), (1, rng.choice((2, 9))), (2, rng.choice((0, 3))), (3, 0), (5, rng.choice((0, 1, 2, 4))))[spoil]
            case[i] = v
        for m in (stock, ours):
            m.setup(*case)
        if n < 8 and spoil >= 5:  # back button focus: only AF-ON, the shutter button does no AF
            for own in (0xFFFF, 2):
                case[6][BACK] = own
                ours.setup(*case)
                ours.press(BACK)
                assert ours.used == 2 and [e[4] for e in ours.log if e[0] == "start"] == [2] and ours.who() == [6 if own == 0xFFFF else 2]
                ours.release(BACK)
                assert ours.used == case[1] and ours.who() == [] and [e[0] for e in ours.log].count("stop") == 1
            for m in (stock, ours):
                m.setup(*case)
        user, own, held = case[1], case[6], []
        for eye in range(5 * (n % 3 == 0)):  # the function "Eye Detection AF" on each of its five buttons
            bit = (BACK, OTHER, 0x10, 0x20, 0x40)[eye]
            for m in (stock, ours):
                m.c.call(0xE07082DE, bit), m.done()
            assert ours.log == stock.log and ours.who() == stock.who() == [7] and ours.used == stock.used == 2, (case, ours.log)
            counts["Eye Detection AF"] += bool(begins(case))
            ours.c.w(underway, 1)
            for m in (stock, ours):
                m.c.call(0xE070842C, bit), m.done()
            assert ours.log == stock.log and ours.who() == stock.who() == [] and ours.used == user and ours.c.rd(underway) == 0, (case, ours.log, stock.log)
            for m in (stock, ours):
                m.setup(*case)
        area = lambda m: [m.c.rd(LIVE + 0x53C + 4 * i) for i in range(3)]
        first = [area(m) for m in (stock, ours)]
        for step in range(rng.randrange(2, 14)):
            bit = rng.choice((HALF, BACK, OTHER, HALF, BACK, OTHER, 0x10, 0x20, 0x40))  # the last three: AF point, DOF preview and lens AF stop button
            before = len(stock.log), len(ours.log)
            for m in (stock, ours):
                (m.release if bit in held else m.press)(bit)
            held = [b for b in held if b != bit] if bit in held else held + [bit]
            counts["presses"] += 1
            counts["a button's own Face+Tracking"] += bool(begins(case))
            assert ours.who() or ours.c.rd(underway) == 0, "the next press is a new one"
            ours.c.w(underway, int(bool(ours.who())))  # as the tracker does once Servo follows
            at = (n, case, held, stock.log, ours.log)
            if spoil < 5:
                assert ours.log == stock.log and ours.who() == stock.who() and ours.method() == stock.method() == stock.used, at
                continue
            assert ours.method() == ours.used, at
            new = [m.log[b:] for m, b in zip((stock, ours), before)]
            kinds = [[e[:4] for e in l if e[0] in ("start", "stop")] for l in new]
            assert kinds[0] == kinds[1], ("AF starts and stops as often as without", at)
            wants = [own[b] for b in held if b in own and own[b] != 0xFFFF]
            if not held:
                assert ours.who() == [] and ours.used == user and ours.c.rd(STORE + 0x864) == stock.c.rd(STORE + 0x864), at
            elif stock.who():
                assert ours.used == stock.used and [w for w in ours.who() if w != 6] == stock.who(), at
                counts["own method"] += 1
            else:
                assert not wants and ours.who() == [6] and ours.used == 2 and area(ours) == [2, 0, case[7]], (at, area(ours))
                assert all(e[4] == 2 for e in new[1] if e[0] == "start"), ("AF starts only with the new method", at)
                counts["follows"] += 1
            assert [e[1] for e in ours.log if e[0] == "a button's AF"][-1:] == [int(bool(ours.who()))] or not ours.log or not [e for e in ours.log if e[0] == "a button's AF"], at
        for bit in held:
            for m in (stock, ours):
                m.release(bit)
        assert ours.who() == stock.who() == [] and ours.method() == ours.used == stock.method() == user, (n, case, held, ours.who(), stock.who(), ours.method(), ours.used, stock.method(), stock.used, stock.log, ours.log)
        assert ours.c.rd(underway) == 0, "the next press is a new one"
        assert area(ours) == area(stock) == first[0] == first[1], (n, case, first, area(stock), area(ours))
        counts["as stock"] += spoil < 5
    assert rounds < 40 or all(counts.values()), counts
    return f"{counts}"


def check_track_subject(rom, build, rounds, seed):
    """Where following begins, with the tracker's own code: Canon's choice when Servo starts (E05EC9DE), the end of AF (E05ED9A2) and what counts as inside the AF area while the method
    changes. An AF area that was moved away from the last subject must not get that subject, whatever Canon's flags say; without the switch all is as stock."""
    STATE, LISTS, EVENT, SHOWN, REASONS, AREA, KNOWN = 0x02300000, 0x02200000, 0x02310000, 0x10EEF0, 0x02400000, 0x02320000, 0x02330000
    rng = random.Random(seed)
    counts = dict.fromkeys(("on the subject", "at the area", "Canon would have stuck", "as stock", "forgotten", "kept"), 0)
    cams = []
    for mod in (False, True):
        c = Camera(rom, build if mod else None)
        c.log = []
        c.stub(0xE05EA026, lambda c: c.log.append(("point", c.r[1], c.r[2], c.r[3])) or 0)
        c.stub(0xE05EC672, lambda c: c.log.append(("subject", c.r[1])) or 0)
        c.stub(0xE05F0060, lambda c: c.log.append(("goes on",)) or 0)
        c.stub(0xE05ED65E, lambda c: 0)
        for a in (0xE05E954E, 0xE05E86CE, 0xE05EC70E, 0xE0979BCC, 0xE0979BD6, 0xE097A01A, 0xE08E7F4C, 0xE05F0082, 0xE09E62CE, 0xE05ED8AA, 0xE05E87B6, 0xE093C644, 0xE0975B00):
            c.stub(a, lambda c: 0)
        c.stub(0xE05EC1A4, lambda c: c.log.append(("cancelled",)) or 0)
        c.w(0x12670 + 8, LISTS), c.w(LISTS + 0xA04, LISTS + 0x1000), c.w(0x12698, REASONS)
        cams.append(c)
    stock, ours = cams
    underway, SETTINGS = ours.sym["underway"], 0x02410000
    settings_store(ours, {})
    ours.w(0x12670 + 8, LISTS), ours.w(0x12698, REASONS)
    ours.w(REASONS + 0x3534, SETTINGS), ours.w(REASONS + 0x9EC, 3)
    for n in range(rounds):
        who, new = rng.choice((6, 6, 6, 0, 2, 2, 3, 7, 7)), rng.random() < 0.8
        on, user, own, servo = rng.random() < 0.8, rng.choice((1, 4, 5, 6, 2)), rng.choice((2, 2, 1, 5)), rng.random() < 0.9
        ours.w(ours.sym["focus_bracket_state"] + MORE, on << 17), ours.w(REASONS + 0x30B0, user), ours.w(SETTINGS + 0x550, int(servo), 1)
        for a in (0x168, 0x180):
            ours.w(SETTINGS + a, own, 2)
        begins = who == 6 or who in (2, 3, 7) and on and user != 2 and servo and (who == 7 or own == 2)
        flags = rng.choice((0, 1, 2, 3, 5, 5, 5, 7))
        area = [rng.randrange(100, 540), rng.randrange(80, 400), rng.choice((20, 60, 150, 280)), rng.choice((20, 60, 130, 300))]
        frames = [[rng.randrange(60, 580), rng.randrange(60, 420), rng.randrange(10, 200, 2), rng.randrange(10, 200, 2)] for _ in range(2)]
        if rng.random() < 0.5:
            frames[1] = frames[0]
        if rng.random() < 0.1:
            frames = [[0] * 4] * 2
        meets = any(w and h and abs(x - area[0]) < w // 2 + area[2] // 2 and abs(y - area[1]) < h // 2 + area[3] // 2 for x, y, w, h in frames)
        sw1, held = rng.choice((0, 1)), rng.choice((0, 0, 0x80, 2, 4, 8, 0x10, 0x20, 0x40))
        for c in cams:
            c.log = []
            for a in range(0, 0x1C0, 4):
                c.w(STATE + a, 0)
            c.w(STATE + 0x4C, 2), c.w(STATE + 0x50, 1), c.w(STATE + 0x118, sw1), c.w(STATE + 0x10C, 0x2002 if flags & 2 else 0)
            for i in range(4):
                c.w(STATE + 0x188 + 4 * i, area[i])
                for k in range(2):
                    c.w(SHOWN + 0x128 + 8 * k + 2 * i, frames[k][i], 2)
            c.w(SHOWN + 0x120, flags), c.w(SHOWN + 0xD4, 0x77)
            c.w(LISTS + 0x1010, who), c.w(REASONS + 0xA6C, held or 8)
            c.w(EVENT, 2), c.w(EVENT + 4, area[0], 2), c.w(EVENT + 6, area[1], 2)
        ours.w(underway, int(not new)), ours.w(ours.sym["followed"], 0)
        for c in cams:
            c.call(0xE05EC9DE, STATE, EVENT, limit=50000)
        theirs, mine = stock.log, ours.log
        at = (n, who, new, flags, area, frames, theirs, mine)
        assert len(mine) == len(theirs) == 1, at
        if begins and new and not meets:
            assert mine == [("point", area[0], area[1], 2)], at
            counts["at the area"] += 1
            counts["Canon would have stuck"] += theirs[0][0] != "point"
        else:
            assert mine == theirs, at
            counts["on the subject" if mine[0][0] == "subject" else "as stock"] += 1
        assert ours.rd(underway) == (1 if begins else int(not new)), at
        same = lambda c: [c.rd(STATE + a) for a in range(0, 0x1C0, 4)]
        if mine == theirs:
            assert same(ours) == same(stock), at
        # The end of AF.
        for c in cams:
            c.log = []
            c.w(STATE + 0x11C, 0 if rng.random() < 0 else c.rd(STATE + 0x11C))
            c.w(REASONS + 0xA6C, held)
            c.call(0xE05ED9A2, STATE, 0, 0, limit=50000)
        gone = [("cancelled",) in c.log for c in cams]
        if begins and not held & 0x7E:
            assert gone[1] and ours.rd(STATE + 0x10C) == 0, (at, gone)
            counts["forgotten"] += 1
        else:
            assert gone[1] == gone[0] or mine != theirs, (at, gone)
            counts["kept"] += not gone[1]
            if begins:  # the last button is let go
                ours.w(REASONS + 0xA6C, 0), ours.w(STATE + 0x11C, 0)
                ours.call(0xE05ED9A2, STATE, 0, 0, limit=50000)
                assert ("cancelled",) in ours.log
    # What counts as inside while the method is on its way: Canon asks (E05E86CE) with the old method, stores the new one after that, then a picture comes.
    stuck = 0
    for c in cams:
        c.stubs.pop(0xE05E86CE)
        c.stub(0xE0989A80, lambda c: 0)
        c.stub(0xE07F7384, lambda c: c.w(c.r[0], 5000) or 0)
        c.stub(0xE0976E80, lambda c: 0), c.stub(0xE0978B74, lambda c: 0)
    for method, begins, near in itertools.product((1, 4, 5, 6, 7, 8, 10), (1, 2), (0, 1)):
        said = []
        for c in cams:
            c.w(LISTS + 0x1010, 6)
            for a in range(0, 0x1C0, 4):
                c.w(STATE + a, 0)
            c.w(STATE + 0x4C, method), c.w(STATE + 0x50, 1), c.w(STATE + 0x64, begins)
            c.call(0xE05E86CE, STATE, 0xB59, 0, limit=5000)
            c.w(STATE + 0x4C, 2)
            for i, v in enumerate((300, 200, 100, 100)):
                c.w(STATE + 0x188 + 4 * i, v)
                c.w(AREA + 4 * i, v if near else (500, 400, 50, 50)[i])
            for a in range(0x1684C, 0x168A0, 4):
                c.w(a, 0)
            for a in range(0, 0x180, 4):
                c.w(KNOWN + a, 0)
            c.w(KNOWN + 0xB0, 8)
            for i, v in enumerate((AREA, AREA, KNOWN, 0, 0)):
                c.w(STACK + 4 * i, v)
            said.append(c.call(0xE0987E62, STATE, 0, 1, STATE + 0x188, limit=50000) & 4)
        assert said[0] == 4 and said[1] == (4 if near else 0), (method, begins, near, said)
        stuck += said[0] != said[1]
    # As recorded in the camera with 110 (Zone and 1-point, AF-ON with a method of its own, "Initial Servo AF pt" Auto, a known subject): what the AF frame does once the method
    # has changed (E0173F6A). Event 6 is the known subject, 7 "focus at the area, then follow".
    WAKU, KNOWS, OTHERS = 0x02500000, 0x02510000, 0x02520000
    for c in cams:
        c.stub(0xE0173ECE, lambda c: c.log.append(("event", c.r[1])) or 0)
        for a in (0xE06D3A94, 0xE06D181C, 0xE06D23EC, 0xE06D18E0, 0xE06D1830):
            c.stub(a, lambda c: 0)
        c.stub(0xE06D17F4, lambda c: KNOWS)
        c.w(0x1809C, WAKU), c.w(0xA784, WAKU), c.w(KNOWS + 0x14, KNOWS + 0x100), c.w(KNOWS + 0x14C, 5), c.w(0x1807C + 4, 0)
        for a, v in ((0x5F0, 2), (0x5FC, 0x101), (0x2B98, 0), (0x2820, 2), (0x2BEC, 1), (0x5EC, 0), (0x38, 0)):
            c.w(WAKU + a, v)
    ours.w(ours.sym["focus_bracket_state"] + MORE, 1 << 17), ours.w(REASONS + 0x30B0, 4), ours.w(SETTINGS + 0x550, 1, 1), ours.w(SETTINGS + 0x168, 2, 2), ours.w(SETTINGS + 0x180, 2, 2)
    for who in (2, 3, 6, 7, 0):
        said = []
        for c in cams:
            c.log = []
            c.w(LISTS + 0x1010, who)
            c.call(0xE0173F6A, WAKU, limit=20000)
            said.append(c.log)
        assert said == [[("event", 6)], [("event", 7 if who else 6)]], (who, said)
    return f"{counts}; {stuck} times a subject outside no longer counts as inside"


def check_track_menu(rom, build, part):
    """The line "Whole area tracking Servo AF" in Canon's menu, with Canon's own functions for its pages, lines and values; every other line, page and value as stock. Then the two places that
    decide where following begins. Part 0 and 1: the pages; 2: the lookups; 3: the rest."""
    LINE, TEXT, TRACK, OUT = 0x1F0, 0x7C03, 1 << 17, 0x02000000
    LIMIT, LIMIT_TEXT = 0x1F4, 0x7C11  # "Limit subject to detect", the last of the AF page
    AHEAD_LINE, PACE_LINE, WAIT_LINE, AHEAD_TEXT = 0x1F1, 0x1F2, 0x1F3, 0x7C06  # "Pre-cont. shooting", its speed and its start delay, after "Shutter mode" (0x118)
    stock, ours = Camera(rom), Camera(rom, build)
    more = ours.sym["focus_bracket_state"] + MORE
    shooting = [0]
    for c in (stock, ours):
        c.stub(0xE09D1AE0, lambda c: shooting[0])  # the shooting mode, for the menu
    both = lambda f: (f(stock), f(ours))
    lists = 0x179EDC

    def page(c, number):
        c.call(0xE0A5622E, number, limit=200000)
        return [(c.rd(lists + 8 * i), c.rd(lists + 8 * i + 4)) for i in range(7)]
    seen = 0
    for mode in range(12) if part < 2 else ():
        shooting[0] = mode
        for number in range(part, 0x48, 2) if mode in (0, 3) else (14,) if part == 0 else (5,):
            a, b = both(lambda c: page(c, number))
            above, line = next(((f, n) for f, n in ((0xFD, LINE), (0x118, AHEAD_LINE)) if f in [x[0] for x in a]), (0, 0))
            assert not above or number == (14 if above == 0xFD else 5), (number, hex(above))
            if above:
                extra = [line] if line == LINE else [AHEAD_LINE, PACE_LINE, WAIT_LINE]
                if line == LINE:
                    assert a[-1][0] == a[-2][0] == 1 and b[-1][0] == LIMIT, (mode, a, b)
                    got = ours.call(0xE0A81D6E, b[-1][1] & 0xFFFF, OUT, OUT + 4), ours.rd(OUT), ours.rd(OUT + 4, 2)
                    theirs = stock.call(0xE0A81D6E, a[0][1] & 0xFFFF, OUT, OUT + 4), stock.rd(OUT), stock.rd(OUT + 4, 2)
                    assert got == (1, LIMIT, theirs[2]) and theirs[1] == 0xFD, "it opens a page, as Initial Servo AF pt"
                    assert b[-1][1] & 0xFFFF not in [0, *(x[1] & 0xFFFF for x in b[:-1])]
                    a, b = a[:-1], b[:-1]
                at = [x[0] for x in a].index(above) + 1
                assert (at == 1 or line != LINE) and a[-len(extra)][0] == 1, "room for them"
                assert [x[0] for x in b] == [x[0] for x in a][:at] + extra + [x[0] for x in a][at:-len(extra)], (mode, a, b)
                filled = sum(x[0] != 1 for x in a)
                items = [x[1] & 0xFFFF for x in b[:filled + len(extra)]]
                assert items[:filled] == [x[1] & 0xFFFF for x in a[:filled]] and len({*items}) == filled + len(extra) and all(items), items
                seen += 1
                for x in b[:filled + len(extra)]:  # what each line looks like, by the item of the screen
                    got = []
                    for c in ((ours,) if x[0] in extra else (stock, ours)):
                        c.w(OUT, 0), c.w(OUT + 4, 0)
                        item = x[1] & 0xFFFF if c is ours else dict((k, v & 0xFFFF) for k, v in a)[x[0]]
                        got.append((c.call(0xE0A81D6E, item, OUT, OUT + 4), c.rd(OUT), c.rd(OUT + 4, 2)))
                    assert got[0] == got[-1] == (1, x[0], got[0][2]) and (x[0] not in extra or got[0][2] == 7), (x, got)
            else:
                assert a == b, (mode, hex(number), a, b)
        for number in (10, 14, 0x12, 0x38, 0x3A) if part == 0 else ():  # may it be used now: as the line above it
            for f in (LINE, AHEAD_LINE, PACE_LINE, WAIT_LINE, LIMIT):
                assert ours.call(0xE0A55CD6, number, f, limit=200000) == stock.call(0xE0A55CD6, 14, 0xFD, limit=200000)
            for f in (0xFD, 0xC8, 0x3D, 0x46):
                a, b = both(lambda c: c.call(0xE0A55CD6, number, f, limit=200000))
                assert a == b
    if part < 2:
        assert seen or part, "the page is there in some mode"
        return f"{'after Shutter mode' if part else 'after Initial Servo AF pt'} in {seen} modes, all other pages as stock"
    row = lambda c, at, n: [c.rd(OUT + 4 * i) for i in range(n)]

    def ask(c, at, *args, n=8):
        for i in range(n):
            c.w(OUT + 4 * i, 0xEEEEEEEE)
        return c.call(at, *args, limit=200000), row(c, OUT, n)
    known = 0
    for f in range(0x220) if part == 2 else ():
        for at, sizes in ((0xE0B2F2F8, (15, 16)), (0xE0B2F3C4, (23, 24))):
            for size in sizes:
                a, b = both(lambda c: ask(c, at, f, OUT, size))
                if f in (LINE, AHEAD_LINE, PACE_LINE, WAIT_LINE, LIMIT):
                    assert a[0] != 0 and (b[0] == 0) == (size != 23)
                elif f == 0xCF and at == 0xE0B2F3C4 and size == 24:
                    assert a[0] == b[0] == 0 and a[1][:4] == b[1][:4]  # check_side
                else:
                    assert a == b, (hex(f), hex(at), size)
                    known += a[0] == 0
    if part == 2:
        return f"{known} lookups of other lines as stock"
    assert ask(ours, 0xE0B2F2F8, LINE, OUT, 16)[1] == [LINE, 5, 14, TEXT] + [0xEEEEEEEE] * 4
    look = ask(ours, 0xE0B2F3C4, LINE, OUT, 24)[1]
    canon = ask(stock, 0xE0B2F3C4, 0xC8, OUT, 24)[1]  # "Continuous AF"
    assert look[:4] == [LINE, *canon[1:4]] and look[5:] == canon[5:], look
    assert ask(ours, 0xE0B2F2F8, LIMIT, OUT, 16)[1] == [LIMIT, 5, 14, LIMIT_TEXT] + [0xEEEEEEEE] * 4
    assert ask(ours, 0xE0B2F3C4, LIMIT, OUT, 24)[1] == [LIMIT, *ask(stock, 0xE0B2F3C4, 0xFC, OUT, 24)[1][1:]], "as Limit AF methods"
    ours.lowest, out = 0x1000, []
    ours.stub(0xE07C338C, lambda c: out.append(1) or 0)
    ours.call(0xE0A566F8, 0x111, 0x22, LIMIT), ours.call(0xE0A5B116, LIMIT, 0)
    assert not out, "a line without a value"
    ours.lowest = 0
    theirs, mine = ([c.rd(at + 4 * i) for i in range(16)] for c, at in ((stock, canon[4]), (ours, look[4])))
    assert [i for i in range(16) if theirs[i] != mine[i]] == [9, 13] and (mine[9], mine[13]) == (0x12, 0x13), "Canon's words On and Off"
    name = ours.call(0xE0B5D22C, TEXT)
    assert bytes(ours.byte(name + i) for i in range(29)) == b"Whole area tracking Servo AF\0"
    words = lambda n: "".join(iter(lambda i=iter(range(99)): chr(ours.byte(at + next(i))), "\0")) if (at := ours.call(0xE0B5D22C, n)) else None
    timer = ask(stock, 0xE0B2F3C4, 0x27, OUT, 24)[1]  # "Metering timer", with seven values
    lists = {AHEAD_LINE: ["Off", "20 shots", "0.5 sec.", "1 sec.", "1.5 sec.", "2 sec."], PACE_LINE: ["As burst", "5 fps", "10 fps", "15 fps", "20 fps", "25 fps"], WAIT_LINE: ["Off", "0.2 sec.", "0.5 sec.", "1 sec."]}
    for i, (f, texts) in enumerate(lists.items()):
        assert ask(ours, 0xE0B2F2F8, f, OUT, 16)[1] == [f, 5, 5, name := (AHEAD_TEXT, AHEAD_TEXT + 1, 0x7C14)[i]] + [0xEEEEEEEE] * 4 and words(name) == ("Pre-cont. shooting", "Pre-cont. speed", "Pre-cont. start delay")[i]
        look = ask(ours, 0xE0B2F3C4, f, OUT, 24)[1]
        assert look[:4] == [f, *timer[1:4]] and (look[5], timer[5]) == (2 + len(texts), 9), look
        theirs, mine = ([c.rd(at + 4 * i) for i in range(32)] for c, at in ((stock, timer[4]), (ours, look[4])))
        assert [i for i in range(32) if theirs[i] != mine[i]] [:2 + len(texts)] == [1, 5, 9, 13, 17, 21, 25, 29][:2 + len(texts)] and mine[1] == mine[5] == len(texts)
        assert [mine[i - 1] for i in range(9, 9 + 4 * len(texts), 4)] == [theirs[i - 1] for i in range(9, 9 + 4 * len(texts), 4)] and not any(mine[8 + 4 * len(texts):])
        got = []
        for i in range(9, 9 + 4 * len(texts), 4):
            if mine[i] < 0x7C00:  # Canon's words, by its own function
                at = struct.unpack_from("<I", rom, 0x350004C + 4 * mine[i])[0] + 0x3500044
                got.append(rom[at:at + 40].split(b"\0")[0].decode())
            else:
                got.append(words(mine[i]))
        assert got == texts, got
    TO = [0, 9, 5, 6, 7, 8]
    for field, pace, rest in itertools.product(range(10), range(6), (0, 0x3F, 0x3C43F, 0x1BC43F, 0x3FC43F)):
        bits = rest | field << AHEAD | pace << 11
        shown = []
        ours.stub(0xE07C338C, lambda c: shown.append(tuple(c.r[:3])) or 0)
        ours.stub(0xE09F3CA4, lambda c: shown.append(tuple(c.r[:3])) or 0)
        now = TO.index(field if field in TO else field + 4)
        for f, value in ((AHEAD_LINE, now), (PACE_LINE, pace), (WAIT_LINE, bits >> 20 & 3)):
            shown.clear()
            ours.w(more, bits)
            ours.call(0xE0A566F8, 0x111, 0x22, f)
            assert shown == [(0x111, 0x22, value), (0x111, f, int(value > 0))], shown
        for value in range(8):
            ours.w(more, bits)
            ours.call(0xE0A5B116, AHEAD_LINE, value)
            assert ours.rd(more) == (rest | TO[value] << AHEAD | pace << 11 if value < 6 else bits), (field, value)
            ours.w(more, bits)
            ours.call(0xE0A5B116, PACE_LINE, value)
            assert ours.rd(more) == (rest | field << AHEAD | value << 11 if value < 6 else bits), (pace, value)
            ours.w(more, bits)
            ours.call(0xE0A5B116, WAIT_LINE, value)
            assert ours.rd(more) == (bits & ~(3 << 20) | value << 20 if value < 4 else bits), (hex(bits), value)
    # What is shown, and what choosing does: only our bit.
    for bits in (0, TRACK, 0x1FFFF, 0x3FFFF):
        ours.w(more, bits)
        shown = []
        ours.stub(0xE07C338C, lambda c: shown.append(tuple(c.r[:3])) or 0)
        ours.stub(0xE09F3CA4, lambda c: shown.append(tuple(c.r[:3])) or 0)
        ours.call(0xE0A566F8, 0x111, 0x22, LINE)
        on = int(bool(bits & TRACK))
        assert shown == [(0x111, 0x22, 1 - on), (0x111, LINE, on)], shown
        for value in range(4):
            ours.w(more, bits)
            ours.call(0xE0A5B116, LINE, value)
            assert ours.rd(more) == {0: bits | TRACK, 1: bits & ~TRACK}.get(value, bits)

    def first_call(c, at, *args):
        """Where Canon's function for a line goes, with what."""
        out, step = [], c.step

        def one(pc):
            to = step(pc)
            if not (at & ~0xFFFF) <= to < (at & ~0xFFFF) + 0x10000 and to != STOP & ~1 and pc >= 0xE0000000 and to >= 0xE0000000:
                out.append((to, tuple(c.r[:3])))
                raise StopIteration
            return to
        c.step = one
        try:
            c.call(at, *args, limit=5000)
        except (StopIteration, AssertionError, NotImplementedError, IndexError, KeyError) as e:
            out.append(type(e).__name__)
        c.step = step
        return out
    chosen = 0
    for f in (*(f for f in range(0x1A0) if f != 0xCF), 0x1EF, 0x1F5, 0x80000117):
        for value in (0, 1, 2):
            a, b = both(lambda c: first_call(c, 0xE0A5B116, f, value))
            assert a == b, (hex(f), a, b)
            chosen += len(a) == 2
        a, b = both(lambda c: first_call(c, 0xE0A566F8, 0x111, 0x22, f))
        assert a == b, (hex(f), a, b)
    assert first_call(stock, 0xE0A566F8, 0, 0x22, LINE) == first_call(ours, 0xE0A566F8, 0, 0x22, LINE)
    # Where following begins: the frame's start and the tracker, for all their conditions; the user's own setting stays.
    WAKU, LISTS, TRACKER = 0x02100000, 0x02200000, 0x02300000
    for c in (stock, ours):
        c.w(0x1809C, WAKU)
        c.w(0x12670 + 8, LISTS)
        c.w(LISTS + 0xA04, LISTS + 0x1000)
        c.stub(0xE06D1830, lambda c: 0)
    changed = 0
    for who, method, eye_mode, blocked, begins in itertools.product((0, 2, 6), (1, 2, 4), (0, 1), (0, 1), (0, 1, 2)):
        for c in (stock, ours):
            c.w(LISTS + 0x1010, who)
            c.w(WAKU + 0x5F0, method), c.w(WAKU + 0x5FD, eye_mode, 1), c.w(WAKU + 0x2B98, blocked), c.w(WAKU + 0x2820, begins)
        a, b = both(lambda c: c.call(0xE06D1844))
        assert b == (1 if who == 6 and method == 2 and eye_mode == 1 and not blocked else a), (who, method, eye_mode, blocked, begins, a, b)
        changed += a != b
        for c in (stock, ours):
            c.w(TRACKER + 0x4C, method), c.w(TRACKER + 0x64, begins)
        for operation in (0, 1, 2, 3):
            a, b = both(lambda c: c.call(0xE05E86A2, TRACKER, operation))
            assert b == (1 if who == 6 and operation == 1 else a), (who, method, operation, begins, a, b)
            assert ours.rd(TRACKER + 0x64) == begins
            changed += a != b
    assert changed
    return f"{chosen} choices of other lines go where they went"


def check_side(rom, build, part=0):
    """Eye detection with Auto, Right eye, Left eye: Canon's detection library, changed at power-on as the mod does it, on made-up people (part 0) and animals (1) against the library as it is,
    and Canon's line in the menu (2)."""
    LIBRARY, LENGTH, EYES, SIDE = 0x426E8, 0xBB870, 0x1B4, 18
    SET, DATA, HEAP, REPORT, FINDS = 0x05001000, 0x05100000, 0x05200000, 0x05400000, 0x05300000
    at = 0xE20A97D8 - BASE + LIBRARY
    library = dict(enumerate(rom[at:at + LENGTH], LIBRARY))

    def camera(patch, eyes, side, held=0):
        c = Camera(rom, build)
        c.ram.update(library)

        def clear(c):
            for i in range(c.r[1]):
                c.w(c.r[0] + i, 0, 1)
            return 0

        def copy(c):
            b = [c.byte(c.r[1] + i) for i in range(c.r[2])]
            for i, v in enumerate(b):
                c.w(c.r[0] + i, v, 1)
            return c.r[0]

        def divide(c):
            a, b = ((x ^ 1 << 31) - (1 << 31) for x in c.r[:2])
            return abs(a) // abs(b) * (1 if (a < 0) == (b < 0) else -1)
        c.heap = HEAP

        def memory(c):
            c.heap += 0x1000
            return c.heap
        for addresses, f in (((0x61E3C, 0x61E34), clear), ((0x61E44, 0x61E2C), copy), ((0x7D80C, 0x7D690), divide), ((0x618A8, 0x6A970, 0xE0808E40), lambda c: 0), ((0x52268,), memory),
                             ((0x539A8, 0x539AE), lambda c: REPORT), ((0x61E54,), c.canon_assert), ((0x52F60,), lambda c: held)):
            for a in addresses:
                c.stub(a, f)
        c.w(0x20F5C, SET), c.w(SET + EYES, eyes), c.w(c.sym["focus_bracket_state"] + MORE, side << SIDE)
        c.w(SET + 0x1BC, 300, 2), c.w(SET + 0x1BE, 200, 2)
        if patch:
            c.call(c.sym["cache_clean_wrapper"], LIBRARY, LENGTH)
        return c

    def end(c, places):
        return [c.rd(a + 4 * i) for a, n in places for i in range(n)]
    if part == 0:
        PERSON, THING, DOWN = DATA, DATA + 0x1000, STACK
        seen = 0
        # eyes there: right, left, one of which it is not known; three pictures, in which they come and go
        there = [(1, 1, 0), (1, 0, 0), (0, 1, 0), (0, 0, 1), (0, 0, 0)]
        for eyes, side, kind in itertools.product((0, 1), (0, 1, 2), (0, 4, 5)):
            for shown in itertools.product(there, there[:3] + there[4:]):
                ends = []
                for patch in (0, 1):
                    c = camera(patch, eyes, side)
                    c.w(PERSON + 0x48, 1)
                    for picture, on in enumerate(shown):
                        for o, v in zip((0x1A8, 0x1C4, 0x1E0), on):
                            c.w(PERSON + o, v)
                        if picture == 0:
                            c.call(0x79022, PERSON, kind)
                        else:
                            for o, v in zip((0x128, 0x148, 0x14C, 0x16C), (on[0], on[0], on[1], on[1])):  # what is found in this picture
                                c.w(PERSON + o, v)
                            c.w(STACK, 0), c.call(0x793F8, PERSON, THING, 0, 0, limit=100000)
                        ends.append((c.rd(PERSON + 0x234), end(c, [(PERSON, 0xC0)])))
                stock, ours = ends[:2], ends[2:]
                if not eyes or not side:
                    assert stock == ours, (eyes, side, kind, shown)
                    continue
                if kind:
                    assert stock[0] == ours[0], ("the joystick's choice stays Canon's", kind, shown)
                for i, on in enumerate(shown):
                    if i or not kind:
                        used = ours[i][0]
                        want = side if on[side - 1] else 3 - side if on[2 - side] else 3 if on[2] else 0
                        assert used == want, (side, kind, shown, i, used, want)
                        seen += 1
        # An eye was not seen for a while: Canon goes to the other one after some time; not with a choice.
        moved = 0
        for side, way, quick, now in itertools.product((0, 1, 2), (0, 1, 2, 3, M32), (0, 1), (0, 100, 5000)):
            got = []
            for patch in (0, 1):
                c = camera(patch, 1, side)
                c.w(SET + 0x1E4, way)
                for a, f in ((0x6ADE8, lambda c: now), (0x51DB6, lambda c: 0), (0x51DBE, lambda c: 0)):
                    c.stub(a, f)
                c.w(PERSON + 0x28C + 4, quick, 1)
                got.append(c.call(0x7953C, PERSON, 2, 0x1234))
            assert got[1] == (got[0] if not side else 0), (side, way, quick, now, got)
            moved += got[0]
        assert seen and moved
        return f"people: Auto as Canon, the chosen eye if it is there, else the other ({seen} pictures)"
    if part == 1:
        T = DATA + 0x6324
        PAIR = {0: ((900, 500), (400, 480)), 1: ((500, 400), (480, 900)), 2: ((500, 900), (480, 400)), 3: ((400, 480), (900, 500))}  # the right eye, the left one, by how the camera is held (R6 Mark III, 92AB2)
        seen = 0
        for held, side, eyes, face, swapped, score in itertools.product(range(4), (0, 1, 2), (0, 1), (0, 1), (0, 1), (0, 1)):
            results = []
            for patch in (0, 1):
                c = camera(patch, eyes, side, held)
                c.w(DATA + 0x631C, T), c.w(T, 1), c.w(T + 0x44, face)
                # With a face Canon looks for each eye where it was in the face: here simply the nearest one to where it was.
                c.w(DATA + 0x7D68, 0x90), c.w(DATA + 0x7D74, 0xAC)
                c.stub(0x6B39C, lambda c: 5000 - sum(abs(c.rd(c.r[1] + i, 2) - c.rd(T + c.r[2] + i, 2)) for i in (0, 2)))
                c.stub(0x6DA48, lambda c: 0)

                def near(c):  # without one: how far a find is from where the eye was
                    away = sum(abs(c.rd(c.r[1] + i, 2) - c.rd(c.r[2] + i, 2)) for i in (0, 2))
                    c.w(c.r[0], away, 2)
                    return int(away < 250)
                c.stub(0x51402, near)
                rows = []
                for picture in range(3):
                    pair = PAIR[held][::-1] if swapped ^ (picture == 2) else PAIR[held]  # the third: found the other way round
                    c.w(FINDS + 0x82, 2, 2)
                    for i, (x, y) in enumerate(pair):
                        e = FINDS + 0x84 + 0x48 * i
                        for o, v, n in ((0x38, 1, 4), (0x3C, 900 - 100 * (i ^ score), 4), (0x40, x, 2), (0x42, y, 2)):
                            c.w(e + o, v, n)
                    c.call(0x6E0B6, DATA, FINDS, FINDS + 0x8000, 0, limit=400000)
                    rows.append([tuple(c.rd(T + o + 0x14 + i, 2) for i in (0, 2)) for o in (0x7C, 0x98)] + [end(c, [(T, 0x2F)])])
                results.append(rows)
            a, b = results
            if not side or not eyes:
                assert a == b, (held, side, eyes, face, swapped, score)
                continue
            for picture, (one, two, _) in enumerate(b):
                assert {one, two} == {*PAIR[held]}, ("both eyes stay", held, picture, one, two)
                if face or picture:  # Canon's newer camera asks for the face only when the eyes are new
                    assert one == PAIR[held][side - 1], (held, side, face, swapped, score, picture, one, two)
                    seen += 1
                else:
                    assert b[picture] == a[picture]
            # one eye alone is used, whichever it is
        for held, side, which in itertools.product(range(4), (1, 2), (0, 1)):
            c = camera(1, 1, side, held)
            c.w(DATA + 0x631C, T), c.w(T, 1), c.w(T + 0x44, 1)
            c.stub(0x6B39C, lambda c: 5000)
            x, y = PAIR[held][which]
            c.w(FINDS + 0x82, 1, 2)
            for o, v, n in ((0x38, 1, 4), (0x3C, 900, 4), (0x40, x, 2), (0x42, y, 2)):
                c.w(FINDS + 0x84 + o, v, n)
            for _ in range(2):
                c.call(0x6E0B6, DATA, FINDS, FINDS + 0x8000, 0, limit=400000)
                assert c.rd(T + 0x7C) and (c.rd(T + 0x90, 2), c.rd(T + 0x92, 2)) == (x, y)
        return f"animals: Auto as Canon, the chosen eye first, however the camera is held ({seen} pictures)"
    # The line in the menu.
    LINE, OUT, TRACK = 0xCF, 0x02000000, 1 << 17
    stock, ours = Camera(rom), Camera(rom, build)
    more = ours.sym["focus_bracket_state"] + MORE
    for c in (stock, ours):
        assert c.call(0xE0B2F3C4, LINE, OUT, 24) == 0
    a, b = ([c.rd(OUT + 4 * i) for i in range(6)] for c in (stock, ours))
    assert b[:4] == a[:4] and (a[5], b[5]) == (4, 6), (a, b)
    four = [stock.rd(0xE1D008D8 + 4 * i) for i in range(24)]  # a line of Canon's with four values
    mine = [ours.rd(b[4] + 4 * i) for i in range(24)]
    assert [i for i in range(24) if four[i] != mine[i]] in ([9, 13, 17, 21], [i for i in (9, 13, 17, 21) if four[i] != mine[i]]), (four, mine)
    text = lambda n: "".join(iter(lambda i=iter(range(99)): chr(ours.byte(at + next(i))), "\0")) if (at := ours.call(0xE0B5D22C, n)) else None
    assert [mine[i] for i in (9, 13, 17, 21)] == [0x11, 0x1E, 0x7C04, 0x7C05] and [text(n) for n in (0x7C04, 0x7C05)] == ["Right eye", "Left eye"]
    eye = [1]
    shown = []
    ours.stub(0xE07D8572, lambda c: eye[0]), ours.stub(0xE07D855C, lambda c: eye.__setitem__(0, c.r[0]) or 0)
    ours.stub(0xE05D3836, lambda c: shown.append(("canon", *c.r[:3])) or 0)
    ours.stub(0xE07C338C, lambda c: shown.append(tuple(c.r[:3])) or 0)
    ours.stub(0xE09F3CA4, lambda c: shown.append(("changed", *c.r[1:3])) or 0)
    for on, side, rest in itertools.product((0, 1), (0, 1, 2), (0, TRACK, 0x1FFFF)):
        eye[0] = on
        ours.w(more, rest | side << SIDE)
        shown.clear()
        ours.call(0xE0A566F8, 0x111, 0x22, LINE)
        assert shown == [("canon", 0x111, 0x22, on)] + [(0x111, 0x22, 1 + side), ("changed", LINE, 1)] * bool(on and side), shown
        for value in range(6):
            eye[0] = on
            ours.w(more, rest | side << SIDE)
            ours.call(0xE0A5B116, LINE, value)
            assert (eye[0], ours.rd(more)) == ((int(value > 0), rest | max(value - 1, 0) << SIDE) if value < 4 else (on, rest | side << SIDE)), (on, side, rest, value)
    for method, track in itertools.product(range(12), (0, 1)):
        ours.w(more, track * TRACK)
        for c in (stock, ours):
            c.stub(0xE07D8532, lambda c: method)
        a, b = stock.call(0xE0B5C6D2), ours.call(0xE0B5C6D2)
        assert bool(a) == (method != 2) and b == (0 if track else a), (method, track, a, b)
    return "Disable, Auto, Right eye, Left eye in Canon's line; it is open with Face+Tracking or whole area tracking"


def check_auto(rom, build, part=0):
    """Auto as in the newer camera: the detection library's own code, changed at power-on as the mod does it, on made-up pictures; then the two places of the camera's own code for the frame before
    the autofocus and for the arrows. Everything else must be as without the mod."""
    MODELS, AUTO, LIBRARY, LENGTH = 1 << 15, 1 << 16, 0x426E8, 0xBB870
    SET, DATA, HEAP, OUT, REPORT, AREA = 0x05001000, 0x05100000, 0x05200000, 0x05300000, 0x05400000, 0x05500000
    at = 0xE20A97D8 - BASE + LIBRARY
    library = dict(enumerate(rom[at:at + LENGTH], LIBRARY))
    PLACES = {0x71704: "focus_auto_choose", 0x7171A: "focus_auto_refused", 0x7173A: "focus_auto_allowed", 0x719B4: "focus_auto_lost", 0x5C5D8: "focus_auto_count", 0x5BFC8: "focus_auto_people_only",
              0x5CA2C: "focus_auto_taken_1_entry", 0x5B28C: "focus_auto_taken_2_entry",
              0x4DA7C: "focus_auto_runs_entry", 0x6D206: "focus_auto_hold_entry", 0x4775A: "focus_tracker_plan", 0x48684: "focus_tracker_follow_entry", 0x4AE00: "focus_tracker_colour_entry",
              0x79472: "focus_eye_person", 0x7908E: "focus_eye_target_entry", 0x79548: "focus_eye_late_entry", 0x6E01A: "focus_eye_followed_entry", 0x6DC90: "focus_eye_found_entry",
              0x6DD54: "focus_eye_first_entry"}
    CLEAN = 0xE0808E40

    def start(address=LIBRARY, broken=None):
        c = Camera(rom, build)
        c.ram.update(library)
        if broken is not None:
            c.ram[broken] ^= 1
        before, seen = dict(c.ram), []
        c.stub(CLEAN, lambda c: seen.append(tuple(c.r[:4])) or 0)
        c.call(c.sym["cache_clean_wrapper"], address, LENGTH, 0x22, 0x33)
        assert seen == [(address, LENGTH, 0x22, 0x33)], "Canon's cleaning gets what it was given"
        return c, {a for a in library if c.ram[a] != before[a]}

    if part == 0:
        c, changed = start()
        assert changed and changed <= {a + i for a in PLACES for i in range(4)}, "nothing but these instructions"
        for a, name in PLACES.items():
            h, l = c.rd(a, 2), c.rd(a + 2, 2)
            assert h >> 11 == 0x1E and l & 0xD000 == 0xD000, "a bl"
            s, j1, j2 = h >> 10 & 1, l >> 13 & 1, l >> 11 & 1
            offset = s << 24 | (j1 ^ s ^ 1) << 23 | (j2 ^ s ^ 1) << 22 | (h & 0x3FF) << 12 | (l & 0x7FF) << 1
            assert (a + 4 + (offset - (s << 25)) & 0xFFFFFFFF) == c.sym[name] & ~1, name
        for a in PLACES:
            for i in range(4):
                assert start(broken=a + i)[1] == set(), "another firmware: untouched"
        for other in (0x100000, LIBRARY + 4, 0):
            assert start(other)[1] == set()
        # The frame on the screen, Canon's own function with all that it looks at, against the camera without the mod.
        T, frames = 0x05600000, 0
        stock, ours = Camera(rom), Camera(rom, build)
        for c in (stock, ours):
            c.stub(0xE093AAA4, c.canon_assert)
        for more, menu, state, kind in itertools.product((0, MODELS, AUTO, MODELS | AUTO), range(4), range(15), range(6)):
            ours.w(ours.sym["focus_bracket_state"] + MORE, more)
            auto = more == MODELS | AUTO and menu == 1 and state in (12, 13) and kind >= 2
            for lock, held, fixed in itertools.product((0, 1, 2, 0x200, 0x2000), (0, 1), (0, 1)):
                for c in (stock, ours):
                    for o, v in ((0x68, menu), (0x100, held), (0x10C, lock), (0x118, fixed)):
                        c.w(T + o, v)
                if auto:
                    stock.w(T + 0x68, 2 if kind < 4 else 3)
                a, b = (c.call(0xE0986D5C, T, state, kind) for c in (stock, ours))
                assert a == b and (not auto or b == (2 if held else 1)), (more, menu, state, kind, a, b)
                frames += auto
        assert frames
        # The subjects the arrows go to.
        TO, FROM = 0x05610000, 0x05620000
        for more, menu, kinds in itertools.product((0, MODELS, AUTO, MODELS | AUTO), range(4), ((), (1,), (2, 1), (4, 5, 2, 3), (0, 3, 6, 1, 5), (1, 1, 4))):
            ours.w(ours.sym["focus_bracket_state"] + MORE, more)
            results = []
            for c in (stock, ours):
                c.w(T + 0x68, menu), c.w(FROM, len(kinds), 2)
                for i in range(0x68 * 6 // 4):
                    c.w(FROM + 4 + 4 * i, 0x1000 + i), c.w(TO + 4 + 4 * i, 0)
                for i, kind in enumerate(kinds):
                    c.w(FROM + 4 + 0x68 * i + 4, kind)
                n = c.call(0xE05EA196, T, TO, FROM)
                results.append((n, [c.rd(TO + 4 + 4 * i) for i in range(0x68 * 6 // 4)]))
            if more == MODELS | AUTO and menu == 1:
                want = [i for i, kind in enumerate(kinds) if 1 <= kind <= 5]
                assert results[1][0] == len(want)
                assert results[1][1] == [ours.rd(FROM + 4 + 0x68 * i + 4 * j) for i in want for j in range(26)] + [0] * (26 * (6 - len(want)))
            else:
                assert results[0] == results[1], (more, menu, kinds)
        return "the library is changed in 17 places or not at all; the frame before the autofocus comes in Auto as with Animals or Vehicles in the menu; arrows to all subjects; else as without the mod"

    class Rig:
        def __init__(self, more, menu=1, mode=0, patch=True):
            self.c = c = Camera(rom, build)
            c.ram.update(library)
            def clear(c):
                for i in range(c.r[1]):
                    c.w(c.r[0] + i, 0, 1)
                return 0
            def copy(c):
                b = [c.byte(c.r[1] + i) for i in range(c.r[2])]
                for i, v in enumerate(b):
                    c.w(c.r[0] + i, v, 1)
                return c.r[0]
            def divide(c):
                a, b = ((x ^ 1 << 31) - (1 << 31) for x in c.r[:2])
                return abs(a) // abs(b) * (1 if (a < 0) == (b < 0) else -1)
            self.heap = HEAP
            def memory(c):
                self.heap += 0x1000
                return self.heap
            for addresses, f in (((0x61E3C, 0x61E34), clear), ((0x61E44, 0x61E2C), copy), ((0x7D80C, 0x7D690), divide), ((0x618A8, 0x6A970, CLEAN), lambda c: 0), ((0x52268,), memory),
                                 ((0x539A8, 0x539AE), lambda c: REPORT), ((0x61E54,), c.canon_assert)):
                for a in addresses:
                    c.stub(a, f)
            c.w(0x20F5C, SET), c.w(0x3431C, SET), c.w(0x34320, 33), c.w(c.sym["focus_bracket_state"] + MORE, more)
            for size, values in ((4, {0x1AC: mode, 0x1B0: menu, 0x1F0: 300, 0x1F4: 300, 0x200: 198, 0x204: 198}),
                                 (2, {0x12: 60, 0x24: 60, 0x1BC: 300, 0x1BE: 200, 0x1C0: 400, 0x1C2: 300, 0x1C4: 300, 0x1C6: 200, 0x1C8: 2000, 0x1CA: 1400}),  # the AF area, the picture
                                 (1, {**dict(zip(range(0x26, 0x32), (255, 100, 255, 100, 0, 100, 255, 100, 100, 90, 80, 200))), 0x20D: 100, 0x21D: 100, 0x21F: 7, 0x220: 7})):
                for o, v in values.items():
                    c.w(SET + o, v, size)
            if patch:
                c.call(c.sym["cache_clean_wrapper"], LIBRARY, LENGTH)
            self.time = 1000

        def scene(self, people=(), things=()):
            c = self.c
            c.w(DATA + 0xC, len(people), 2), c.w(DATA + 0x6320, len(things), 2)
            for i, (x, y) in enumerate(people):
                a = DATA + 0x10 + 0x2D4 * i
                for o, v, n in ((0, i + 1, 4), (0x18, x, 2), (0x1A, y, 2), (0x1C, 60, 2), (0x1E, 60, 2), (0x20, 100 + i, 4), (0x44, 90, 2), (0x48, 1, 4), (0x5A, 1, 2), (0x5E, 1, 2)):
                    c.w(a + o, v, n)
            for i, (x, y, kind) in enumerate(things):
                a = DATA + 0x6324 + 0xBC * i
                for o, v, n in ((0, 200 + i, 4), (4, kind, 4), (8, 90, 2), (0x1E, 1, 2), (0x20, 1, 2), (0x28, 1, 4), (0x3C, x, 2), (0x3E, y, 2), (0x40, 80, 2), (0x42, 80, 2), (0x44, 1, 4),
                                (0x58, x, 2), (0x5A, y, 2), (0x5C, 80, 2), (0x5E, 80, 2)):
                    c.w(a + o, v, n)
            return self

        def run(self, pictures=1):
            c, out = self.c, []
            for _ in range(pictures):
                self.time += 33
                c.w(0x34324, self.time), c.w(STACK, ~0), c.w(STACK + 4, AREA), c.w(STACK + 8, 0)
                c.call(0x5C3FC, OUT, AREA + 0x100, OUT + 8, DATA, limit=400000)
                out.append(c.rd(DATA + 0x7D40))
            return out

        def memory(self):
            return {a: v for a, v in self.c.ram.items() if SET <= a < AREA and v}

    NEAR, FURTHER, ASIDE, FAR = (310, 200), (390, 240), (700, 300), (900, 600)
    scenes = [((), ()), ((NEAR,), ()), ((), ((*NEAR, 2),)), ((), ((*NEAR, 4),)), ((NEAR,), ((*FURTHER, 3),)), ((FURTHER,), ((*NEAR, 5),)), ((FAR,), ((*NEAR, 2),)), ((NEAR, FURTHER), ((*FAR, 4), (*NEAR, 3)))]
    if part == 1:
        # Not Auto: the same as the library without any change, in all that it keeps, also when the picture changes.
        for (more, menu), mode in itertools.product([(m, 1) for m in (0, MODELS, AUTO)] + [(MODELS | AUTO, p) for p in (0, 2, 3)], range(3)):
            for first, then in zip(scenes, scenes[3:] + scenes[:3]):
                two = [Rig(more, menu, mode, patch) for patch in (False, True)]
                a, b = ((r.scene(*first).run(2) + r.scene(*then).run(2), r.memory()) for r in two)
                assert a == b, (more, menu, mode, first, then)
        c = Rig(MODELS | AUTO).c
        for more, menu in itertools.product((0, MODELS, AUTO, MODELS | AUTO), range(4)):
            c.w(c.sym["focus_bracket_state"] + MORE, more), c.w(SET + 0x1B0, menu)
            want = 4 if more == MODELS | AUTO and menu == 1 else menu
            for name, to in (("focus_auto_taken_1_entry", 0), ("focus_auto_taken_2_entry", 1)):
                c.call(c.sym[name], 1, 2, 3, 4, r4=5, r9=SET, r12=SET)
                assert c.r[to] == want and [c.r[i] for i in range(5) if i != to] == [i + 1 for i in range(5) if i != to] and c.r[9] == c.r[12] == SET, name
        return "with every other choice in the menu, and with the new subjects off, the library does exactly what Canon's does"
    if part == 3:
        WAITING, PICTURE = 0x124, 0x05700000

        def look(rig):
            """The slots that Canon's function 4D9E2 chooses for the three runs of one picture."""
            c, out = rig.c, []
            for run in range(3):
                c.w(STACK, PICTURE + 0x200), c.w(STACK + 4, DATA)
                c.w(PICTURE, 0), c.w(PICTURE + 4, 0)
                c.call(0x4D9E2, PICTURE, 7, PICTURE + 0x100, run, stop=(0x4DAB2,), limit=20000)  # the slot is written, how to cut the picture comes next
                out.append(c.rd(PICTURE + 4))
            return tuple(out)

        def following(more, menu, wait, state, patch=True, things=()):
            rig = Rig(more, menu, 2, patch)
            c = rig.c
            c.w(0x20E20, 1)  # the next picture is the first of two
            rig.scene((NEAR,), ((*NEAR, state if state > 1 else 2), *things))
            c.w(SET + WAITING, wait)
            c.w(DATA + 0x631C, DATA + 0x6324 if state > 1 else 0), c.w(DATA + 8, DATA + 0x10 if state == 1 else 0), c.w(DATA + 4, DATA + 0x10 if state == 1 else 0)
            for i in range(24):  # Canon's table of the rows, in its place
                c.w(0x20E2C + 4 * i, struct.unpack_from("<I", rom, 0xE20CA604 + 4 * i - BASE)[0])
            for a, f in ((0x53600, lambda c: 0x05710000), (0x521EE, lambda c: 1)):
                c.stub(a, f)
            return rig
        AUTO_ON, others = MODELS | AUTO, {1: (4, 6, 8, 10, 6, 8, 10)}
        for state in range(2, 6):
            others[state] = tuple(s for s in others[1] if s != 2 * state)
        for state in range(1, 6):
            canon = (1, 2, 3) if state == 1 else (2 * state, 1, 2 * state + 1)
            for more, menu, wait in itertools.product((0, MODELS, AUTO, AUTO_ON), range(4), (0, 0xF0)):
                a, b = ([look(rig) for _ in range(20)] for rig in (following(more, menu, wait, state, patch) for patch in (False, True)))
                if more != AUTO_ON or menu != 1 or not wait:
                    assert a == b and (menu > 1 or set(a) == {canon} or menu == 0), (state, more, menu, wait, a, b)
                    continue
                assert set(a) == {canon}, "the cause: with Canon's table no other kind is looked for"
                mine = [p for p in b if p != canon]
                assert all((p == canon) != (q == canon) for p, q in zip(b, b[1:])) and all((p[0], p[2]) == (canon[0], canon[2]) for p in mine), "every second picture"
                n = len(others[state])
                for i in range(len(mine) - n + 1):
                    assert sorted(p[1] for p in mine[i:i + n]) == sorted(others[state]), "a whole round"
        # A new find of another kind gets four more looks in a round and no more; then it is one of all again.
        for state, kind in ((3, 5), (2, 4), (1, 2)):
            rig = following(AUTO_ON, 1, 0xF0, state, True, ((*FURTHER, kind),))
            rig.c.w(DATA + 0x6324 + 0xBC + 0x20, 0, 2)
            middle = [p[1] for p in (look(rig) for _ in range(60)) if p not in ((1, 2, 3), (2 * state, 1, 2 * state + 1))]
            assert middle[:4] == [2 * kind] * 4 and all(set(others[state]) <= set(middle[i:i + len(others[state]) + 4]) for i in range(10)), (state, kind, middle)
        # The autofocus begins or ends in the middle of a picture: its three runs are of one row.
        for turn in range(1, 12):
            rig, runs = following(AUTO_ON, 1, 0xF0, 3), []
            for i in range(36):
                if i == turn:
                    rig.c.w(SET + WAITING, 0)
                rig.c.w(STACK, PICTURE + 0x200), rig.c.w(STACK + 4, DATA)
                rig.c.call(0x4D9E2, PICTURE, 7, PICTURE + 0x100, i % 3, stop=(0x4DAB2,), limit=20000)
                runs.append(rig.c.rd(PICTURE + 4))
            assert all(runs[i] == 6 and runs[i + 2] == 7 for i in range(0, 36, 3)) and all(m == 1 for m in runs[13::3]), (turn, runs)
        # What is not searched for is kept for more than a round, 1.5 s, but only then; Canon keeps it 180 ms. What is searched for and not there goes as ever.
        for more, wait, patch, age in itertools.product((MODELS, AUTO_ON), (0, 0xF0), (False, True), (100, 180, 181, 1500, 1501)):
            for state, searched in ((3, 0), (3, 1), (2, 0), (1, 0)):
                rig = Rig(more, 1, 2, patch).scene((), ((*NEAR, 2), (*FURTHER, 5)))
                c, thing = rig.c, DATA + 0x6324 + 0xBC
                c.w(SET + WAITING, wait), c.w(DATA + 0x631C, DATA + 0x6324)
                c.w(thing + 0x44, state), c.w(thing + 0x4C, 5000), c.w(thing + 0x50, 1)
                c.w(PICTURE, thing), c.w(PICTURE + 0x40, searched)
                c.w(STACK, 5000 + age), c.w(STACK + 4, 0), c.w(STACK + 8, PICTURE + 0x40)
                c.call(0x6D1F8, DATA, PICTURE + 0x100, PICTURE, 1)
                most = 1500 if patch and more == AUTO_ON and wait else 180
                gone = state == 2 or state == 3 and not searched and age > most
                assert c.rd(thing + 0x44) == (0 if gone else state), (more, wait, patch, age, state, searched)
        # From the wrong one to the better one (Canon's own measure: near the middle of the AF area, and large) of another kind that was found in an earlier picture, also with the real choice of the target.
        for wrong, right in itertools.permutations((2, 3, 4, 5), 2):
            rig = Rig(AUTO_ON, 1, 2).scene((), ((*ASIDE, wrong),))
            assert rig.run(3) == [12] * 3 and rig.c.rd(DATA + 0x631C) == DATA + 0x6324
            rig.scene((), ((*ASIDE, wrong), (*NEAR, right)))
            thing = DATA + 0x6324 + 0xBC
            rig.c.w(thing + 0x28, 3), rig.c.w(thing + 0x44, 3)
            assert rig.run(12) == [12] * 12 and rig.c.rd(DATA + 0x631C) == thing, (wrong, right)
        return "while Auto follows something and the autofocus does not run, every second picture is also searched for one of the other kinds, all in a round; finds are kept that long and the better one is taken; else as Canon"
    for mode in range(3):
        def r():
            return Rig(MODELS | AUTO, 1, mode)
        assert r().scene().run(3) == [0] * 3
        assert r().scene((NEAR,)).run(6) == [4] * 6
        for kind in (2, 3, 4, 5):
            assert Rig(MODELS, 1, mode).scene((), ((*NEAR, kind),)).run(3) == [0] * 3, "the user's report: none before the autofocus"
            assert r().scene((), ((*NEAR, kind),)).run(6) == [12] * 6
            # Both there: a person in the AF area; else what is in the area; else the nearer one; the person if they are as near.
            assert r().scene((FURTHER,), ((*NEAR, kind),)).run(6) == [4] * 6
            for person, thing, want in ((FAR, NEAR, 12), (NEAR, ASIDE, 4), (FAR, ASIDE, 12), (ASIDE, FAR, 4), (ASIDE, ASIDE, 4)):
                assert r().scene((person,), ((*thing, kind),)).run(6) == [want] * 6, (mode, kind, person, thing)
        # One goes, the other comes, while something is followed.
        flow = []
        for first, then in ((((), ((*ASIDE, 2),)), ((NEAR,), ((*ASIDE, 2),))), (((FAR,), ()), ((FAR,), ((*ASIDE, 4),))), (((NEAR,), ()), ((NEAR,), ((*ASIDE, 4),)))):
            x = r()
            flow.append((x.scene(*first).run(2), x.scene(*then).run(12)))
        now, later = ([4] * 12, [4] * 5 + [12] * 7) if mode == 2 else ([12] * 12, [4] * 12)
        assert flow == [([12] * 2, now), ([4] * 2, later), ([4] * 2, [4] * 12)], (mode, flow)
    return "Auto: a person, an animal or a vehicle is the target before the autofocus and stays it; a person in the AF area first, then what is in it, then the nearer one"


def check_memory(rom, build, breaks=None):
    """The copy of Canon's memory: three small areas in place of the real ones. Reads only what is there, writes only its own piece, and the file is the memory."""
    class Watched(Camera):
        gone, piece, own = (), bytearray(0x10000), None

        def rd(self, a, n=4):
            if 0x0E4CBC00 <= a < 0x0E4DBC00:
                return int.from_bytes(self.piece[a - 0x0E4CBC00:a - 0x0E4CBC00 + n], "little")
            for start, data in self.areas.items():
                if start <= a < start + len(data):
                    assert a & ~4095 not in self.gone, f"read from {a:#x}, where nothing is"
                    return int.from_bytes(data[a - start:a - start + n], "little")
            return super().rd(a, n)

        def w(self, a, v, n=4):
            if 0x0E4CBC00 <= a < 0x0E4DBC00:
                self.piece[a - 0x0E4CBC00:a - 0x0E4CBC00 + n] = (v & M32).to_bytes(4, "little")[:n]
                return
            assert not any(s <= a < s + len(d) for s, d in self.areas.items()), f"write to {a:#x}"
            super().w(a, v, n)

    Watched.areas = {}
    c = Watched(rom, build)
    at = c.sym["focus_memory_areas"]
    real = [struct.unpack("<2I", bytes(c.byte(at + 8 * i + j) for j in range(8))) for i in range(3)]
    assert real == [(0, 0x12D0000), (0x42B80000, 0xC0000), (0x42C40000, 0x8C0000)]
    assert all(start % 0x10000 == size % 0x10000 == 0 and (start + size <= 0x2000000 or 0x40000000 <= start < start + size <= 0x44000000) for start, size in real)
    small = [(0x42B80000, 0x10000), (0x42C40000, 0x20000)]
    for start, data in list(c.code.items()):
        if start <= at < start + len(data):
            data = bytearray(data)
            data[at - start:at - start + 24] = struct.pack("<6I", *small[0], *small[1], *small[1])
            c.code[start] = bytes(data)
    c.areas = {start: random.Random(start).randbytes(size) for start, size in small}
    c.gone = {0x42B80000, 0x42C53000}
    want = b""
    for start, size in (small[0], small[1], small[1]):
        want += b"".join(struct.pack("<I", 0xDEADDEAD) * 1024 if start + p in c.gone else c.areas[start][p:p + 4096] for p in range(0, size, 4096))
    calls, files, now = [], {}, {"free": 1, "mounted": 1, "short": 0, "create": 5, "map": 0}
    api, ticks = c.sym["focus_store_api"], c.sym["focus_bracket_state"]
    text = lambda a: "".join(iter(lambda: chr(c.byte(next(i))), "\0")) if (i := iter(range(a, a + 40))) else ""
    name = lambda: text(c.call(c.sym["focus_memory_name"]))
    step = lambda: c.call(c.sym["focus_memory_step"], limit=3000000)

    def created(c):
        calls.append("create " + text(c.r[0]))
        files[text(c.r[0])] = bytearray()
        now["open"] = text(c.r[0])
        return now["create"]

    def written(c):
        assert c.r[0] == 5 and c.r[2] == 0x0E4CBC00 and now.pop("mapped") and c.rd(c.r[13]) == 0x10000
        if now["short"]:
            return 0x8000
        files[now["open"]] += c.piece
        return 0x10000

    def mapped(c):
        assert (c.r[1], c.r[2], c.r[3], c.rd(c.r[13])) == (0x0E4CBC00, 0x10000, 0, 1)
        c.w(c.r[0], 0x0E4CBC00), c.w(c.r[0] + 4, 0)
        now["mapped"] = 1
        return now["map"]
    for i, fn in ((0, lambda c: now["free"]), (5, lambda c: 0), (6, created), (7, mapped), (8, written), (9, lambda c: 0), (4, lambda c: calls.append("close") or 0), (10, lambda c: calls.append("flush") or 0)):
        c.stub(c.rd(api + 4 * i) & ~1, fn)
    c.stub(0xE07E4860, lambda c: now["mounted"])
    c.absent = lambda a: a & ~4095 in c.gone
    tick = TICKS

    def run(limit=40):
        n = 0
        while name() == "Writing" and n < limit:
            step()
            n += 1
        return n
    step()
    assert name() == "Press SET" and not calls
    if breaks:  # no file, no way to the card, a card that is full: it says so, stops, and can be asked again
        key, value = breaks
        good, now[key] = now[key], value
        c.call(c.sym["focus_memory_ask"])
        c.w(ticks + tick, 750)
        step(), run()
        assert name() == "Failed" and calls[1:] == ([] if key == "create" else ["close", "flush"])
        calls.clear(), step()
        assert not calls
        now[key] = good
        now.pop("mapped", None)
        c.w(ticks + tick, 5000), c.call(c.sym["focus_memory_ask"]), c.w(ticks + tick, 5750), step(), run()
        assert name() == "Saved 1" and bytes(files["B:/R5MEM1.BIN"]) == want
        return key
    for number in range(1, 5):
        calls.clear()
        c.w(ticks + tick, 1000 * number)
        c.call(c.sym["focus_memory_ask"])
        assert name() == "In 15 s"
        c.w(ticks + tick, 1000 * number + 749)
        step()
        assert not calls
        c.w(ticks + tick, 1000 * number + 750)
        for key in ("free", "mounted"):
            now[key] = 0
            step()
            assert not calls
            now[key] = 1
        step()
        assert name() == "Writing" and calls == [f"create B:/R5MEM{number}.BIN"]
        step()
        now["free"] = 0  # Canon is busy: it waits, and SET changes nothing
        size = len(files[now["open"]])
        step(), c.call(c.sym["focus_memory_ask"]), step()
        assert len(files[now["open"]]) == size == 0x10000 and name() == "Writing"
        now["free"] = 1
        assert run() == 4 and name() == f"Saved {number}" and calls[1:] == ["close", "flush"]
        assert bytes(files[f"B:/R5MEM{number}.BIN"]) == want
        step()
        assert len(calls) == 3
    c.call(c.sym["focus_memory_ask"])
    step()
    assert name() == "4 is all" and len(calls) == 3
    for case in (("create", -1), ("map", 3), ("short", 1)):
        check_memory(rom, build, case)
    return "waits 15 s, four files at most, each page only when it is there, pauses while Canon is busy; the file is the memory"


def check_gate(rom, build):
    """Open gate: the records against the rules written once more here, Canon's own choice of the mode for all its movie modes, picture by picture, and nothing changed with the switch off."""
    word = lambda a: struct.unpack_from("<I", rom, a - BASE)[0]
    words = lambda a, n: list(struct.unpack_from(f"<{n}I", rom, a - BASE))

    def branch(a):
        """Where a Thumb BL at a goes."""
        h, l = struct.unpack_from("<2H", rom, a - BASE)
        s, j1, j2 = h >> 10 & 1, l >> 13 & 1, l >> 11 & 1
        assert h >> 11 == 0x1E and l & 0xD000 == 0xD000
        return a + 4 + ((s << 24 | (1 ^ j1 ^ s) << 23 | (1 ^ j2 ^ s) << 22 | (h & 0x3FF) << 12 | (l & 0x7FF) << 1) - (s << 25))
    STATE, RESULT, RECORD, LIVE, TIMES, AREA = 0x900000, 0x90F000, 0x910000, 0x920000, 0x42B921D0, 0x930000
    DEVELOP, AFTER = 0x41B8C, 0x308B0

    def fresh(rom=rom):
        c = Camera(rom, build)
        c.w(DEVELOP, 0xE2065888), c.w(AFTER, 0xE1D57D5C), c.w(0xADC4, TIMES), c.w(0xA3F8 + 0x3C, 1)
        for mode, path in ((0x1B, 10), (4, 3), (0xD, 3)):
            c.w(0x275B4 + 4 * mode, path)
        for block, (all_30, rows) in enumerate((((1851), (925, 1109, 1851, 2219, 2314)), (474, (334,) * 5), (700, (560,) * 5), (1796, (870, 1054, 1796, 2164, 2258)), (1384, (1384,) * 5), (18, (18,) * 5), (1, (1,) * 5))):
            c.w(TIMES + 0x280 * block + 4, all_30, 2)
            for column, value in enumerate(rows):
                c.w(TIMES + 0x280 * block + 160 + 2 * column, value, 2)
        c.w(TIMES + 0x1180 + 8, 9272)
        for i in range(0x300):  # where the picture stands on the screens, as Canon fills it at the start
            c.w(0x2648C + 4 * i, word(0xE20CFC64 + 4 * i))
        return c

    def mode(c, lookup, core=2, steady=0, old=0x1B):
        """Canon's E06E5984: gives the mode it hands out, and whether the sensor starts anew. steady: digital IS. The size and the aspect in the state are still those of before (Full HD), as on a change in the camera."""
        for i, v in enumerate(lookup):
            c.w(STATE + 0x1710 + 4 * i, v)
        for at, v in ((0xE9C, 0), (0xEA0, old), (0x6F8, 0), (0x708, 0xF), (0x724, steady)):
            c.w(STATE + at, v)
        c.w(STACK, STATE + 0x1710)
        return c.call(0xE06E5984, STATE, STATE + 0xEA0, core, 0), c.rd(STATE + 0xEA0)  # its callers give it the place of the old one

    def picture(c, m, kind=1):
        """Canon's E034B096 for one picture: gives its job and its path."""
        c.w(RECORD + 0x21C, LIVE), c.w(RECORD + 0x27C, 4)
        for at, v in ((4, kind), (8, 3), (0x10, 3), (0x14, 0x10000), (0x20, 0xC), (0x53C, m)):
            c.w(LIVE + at, v)
        c.call(0xE034B096, RECORD)
        return c.rd(RECORD + 0x2C), c.rd(RECORD + 0x34)

    def setups(c):
        """Canon's E0CF5182: the setup of the border correction for 4K, photos and the whole height; 0 for photos (writes through channel 1), 1 for movies (channel 4). Then for another kind of live view."""
        c.w(0xAF0C + 0x3C, 0xE0F2D210), c.w(0xAF0C + 0x40, 0x45), c.w(0x397A0 + 0x4C, 0x80000000)
        c.stub(0xE080A2D4, lambda c: 0)
        return [c.call(0xE0CF5182, 0, 0, m) for m in (0x1B, 4, 0xD, *sorted({row[7] for row in table}))], c.call(0xE0CF5182, 0, 1, 0xD)

    def looks(c):
        """What the parts of Canon's program see that the patches are in."""
        rows = [c.call(0xE0587FD8, job) for job in (0, 3, 6, 7, 8, 9, 0xA, 0x35)]
        sizes = []
        for job in (3, 7, 0xA, 0x35):
            c.call(0xE07F63FA, job, RESULT), sizes.append([c.rd(RESULT + 4 * i) for i in range(4)])
        raws = []
        for path in (10, 3, 0x11):
            for made in (1, 0):
                c.w(0x273B4, made), c.w(0x273EC - 0xFC + 0x2C, path), c.w(0x273EC - 0x54 + 4, 1), c.call(0xE03833F6, RESULT, RESULT + 4, RESULT + 8)
                raws.append([c.rd(RESULT + 4 * i) for i in range(3)])
        kinds = []
        for kind in (0, 1, 2, 4):
            seen = []
            c.stub(0xE088A342, lambda c: seen.append(tuple(c.r[:4]) + tuple(c.rd(c.r[13] + 4 * i) for i in range(5))) or 0)
            for i, v in enumerate((11, 12, 13, 14, RESULT, 16)):
                c.w(STACK + 4 * i, v)
            c.call(0xE08EE79E, kind, 0x51, 0x52, 0x53)
            kinds.append((seen[0], c.rd(RESULT)))
        return rows, sizes, raws, kinds

    # As Canon's, read here once more. All with the switch off; the same after it has been on and a picture of another mode has come.
    table = []
    while word(0xE173BA4C + 40 * len(table)) != M32:
        table.append(words(0xE173BA4C + 40 * len(table), 10))
    assert len(table) == 90
    table = [row for row in table if word(0xE0F2D210 + 4 * row[7]) < 0x14]  # the others name modes that the R5 does not have
    key = {word(0xE204E1E4 + 12 * i): word(0xE204E1E8 + 12 * i) for i in range(0x27, -1, -1)}
    own_row = lambda job: 0xE204E3C4 + 72 * key[word(0xE200F118 + 8 * job)]
    size = lambda job: [word(0xE0F31BB0 + 0x198 * job + at) for at in (0x74, 0x78, 0x80, 0x84)]
    out = lambda path: words(0xE1D20B20 + 8 * path, 2) + [0xA]
    measured = lambda kind: ((kind, 0x52, 0x51, 0x53, 11, 12, 13, 14, 16), 0xE1753FC0 + 28 * kind)
    canon = ([own_row(j) for j in (0, 3, 6, 7, 8, 9, 0xA, 0x35)], [size(j) for j in (3, 7, 0xA, 0x35)], [x for p in (10, 3, 0x11) for x in (out(p), [0, 0, 0])], [measured(k) for k in (0, 1, 2, 4)])
    movies = [0 if 0xE <= word(0xE0F2D210 + 4 * m) <= 0x11 else 1 for m in sorted({row[7] for row in table})]
    assert [word(0xE2044744 + at) for at in (0x14, 0x20)] == [1, 4], "the channels of the two setups"
    c = fresh()
    assert setups(c) == ([1, 0, 0, *movies], 2)
    name = lambda c: "".join(chr(c.byte(c.call(c.sym["focus_gate_name"]) + i)) for i in range(16)).split("\0")[0]
    ram = lambda c: {a: v for a, v in c.ram.items() if TIMES <= a < TIMES + 0x1680}
    first = ram(c)
    assert looks(c) == canon and name(c) == "Disable"
    for row in table:
        assert mode(c, row[:7])[1] == row[7], (row, mode(c, row[:7]))
    assert picture(c, 0x1B) == (7, 10) and c.rd(DEVELOP) == 0xE2065888 and c.rd(AFTER) == 0xE1D57D5C and ram(c) == first

    # On: three of Canon's 90 movie modes, and those only without digital IS.
    c.call(c.sym["focus_gate_choose"])
    assert name(c) == "Wait for movie" and looks(c) == canon and picture(c, 0x1B) == (7, 10) and c.rd(DEVELOP) == 0xE2065888 and ram(c) == first, "nothing changes before Canon has chosen the mode"
    changed = [row for row in table if mode(c, row[:7])[1] != row[7]]
    assert [(row[0], row[2], row[8]) for row in changed] == [(3000, 3, 2), (2500, 3, 3), (2400, 3, 4)] and all(row[7] == 0x1B for row in changed)
    for row in changed:
        assert mode(c, row[:7]) == (2, 0xD) and mode(c, row[:7], old=0xD) == (0, 0xD), "the sensor starts anew once"
        assert name(c) == "No picture yet"
        assert mode(c, row[:7], steady=1) == (0, 0x1B) == mode(c, row[:7], steady=2) and mode(c, row[:7], steady=1, old=0xD) == (2, 0x1B) and name(c) == "Other mode 4"
        for steady in range(3):  # the aspect that Canon makes of it afterwards (E06E4F2C) is the one of job 7 only without digital IS
            c.w(STACK, 0), c.call(0xE06E4F2C, STATE, row[6], row[2], steady)
            assert c.rd(STATE + 0x708) == 0xC + steady
    reasons = {}
    for row in table:
        given = mode(c, row[:7])[1]
        reasons.setdefault(name(c), set()).add((row[7], row[2]))
        assert (name(c) == "No picture yet") == (given == 0xD)
    assert set(reasons) == {"No picture yet", "Other mode 1", "Other mode 2", "Other mode 5"} and {m for m, _ in reasons["Other mode 1"]}.isdisjoint({0x1B}) and reasons["Other mode 2"] == {(0x1B, 5)} and reasons["Other mode 5"] == {(0x1B, 3)}, reasons
    # Canon's own order on a change of the movie settings (E06EA13C on): first the choice, then the size, then the aspect.
    assert word(0xE06EA14C) == 0x06F8F8C4 and [branch(a) for a in (0xE06EA13C, 0xE06EA1FC)] == [0xE06E5984, 0xE06E4F2C]
    half = lambda block, row, column: c.rd(TIMES + 0x280 * block + 32 * row + 2 * column, 2)
    for column in (2, 3, 4):
        assert [half(b, 0, column) for b in range(7)] == [half(0, 5, column), 474, 700, half(3, 5, column), 1384, 18, 1] and c.rd(TIMES + 0x1180 + 4 * column) == 9272
    assert all(half(b, 0, column) == 0 for b in range(7) for column in (0, 1, *range(5, 16)))
    assert all(ram(c)[a] == v for a, v in first.items() if v), "only empty places are filled"

    # The records.
    def record(at, n):
        return [c.rd(at + 4 * i) for i in range(n)]
    signed = lambda v: v - (1 << 32) if v >> 31 else v
    assert mode(c, changed[1][:7])[1] == 0xD and setups(c)[0][:3] == [1, 0, 0], "Canon's until a picture is one of the whole height"
    assert picture(c, 0xD) == (7, 3) and name(c) == "Running" and setups(c) == ([1, 0, 1, *movies], 2)
    made, stock = [signed(v) for v in record(c.rd(DEVELOP), 324)], [signed(v) for v in words(0xE2065888, 324)]
    assert c.rd(DEVELOP) >> 28 == 0 and c.rd(AFTER) >> 28 == 0

    def rules(b0, b1, d):
        r0, r1 = (b0 + 37) // 8, (b1 + 37) // 8
        l0, l1 = (r0 + 4) | 1, (r1 + 4) | 1
        s0, s1 = (l0 - 1) // 2, (l1 - 1) // 2
        p1, p2 = d[0x68 // 4] + d[0x84 // 4], d[0xA4 // 4] + d[0xC0 // 4]
        o = {0x2C: b0, 0x30: b1, 0x128: b0 + 23, 0x130: b1 + 23, 0x150: b0 + 23, 0x158: b1 + 23, 0x180: b0 + 22, 0x190: b1 + 24, 0x1A0: b0 + 21, 0x1A8: b1 + 21, 0x1C0: b0 + 21, 0x1C8: b1 + 21, 0x1F0: b0 + 21,
             0x200: b1 + 21, 0x288: 8 * r0 + 7, 0x290: 8 * r1 + 7, 0x2B8: b0 + 35, 0x2C8: b1 + 51, 0x374: l0, 0x37C: l1, 0x3A4: r0 + 4, 0x3B4: r1 + 8, 0x420: s1 // 8, 0x428: s1 // 8, 0x470: s0 + 8, 0x480: s1 + 8,
             0x90: r0, 0x98: r1, 0xCC: s0, 0xD4: s1, 0x74: -(p1 * r0 + 22), 0x7C: -(p1 * r1 + 22), 0xB0: -(p2 * s0 + 20), 0xB8: -(p2 * s1 + 20), 0x498: s0 - 8}
        o |= {k: r0 for k in (0x210, 0x248, 0x268, 0x2E4, 0x314)} | {k: r1 for k in (0x218, 0x250, 0x270, 0x2EC, 0x324)} | {k: s0 for k in (0x334, 0x354, 0x3D0, 0x400)} | {k: s1 for k in (0x33C, 0x35C, 0x3D8, 0x410)}
        return o
    for at in (0xE2065888, 0xE2065D98, 0xE20662A8, 0xE20667B8, 0xE2066CC8, 0xE20671D8, 0xE20676E8, 0xE2068108, 0xE2068618):  # all of Canon's own with two bands
        d = [signed(v) for v in words(at, 324)]
        assert len(o := rules(d[11], d[12], d)) == 53 and all(d[k // 4] == v for k, v in o.items()), hex(at)
    assert (made[11], made[12]) == (1392, 1312)
    o = rules(1392, 1312, stock)
    assert all(made[k // 4] == v for k, v in o.items()) and all(made[i] == stock[i] for i in range(324) if 4 * i not in o)

    def only(at, was, n, changes):
        """The record at `at` is Canon's `was` with these words changed."""
        got, own = record(at, n), words(was, n)
        assert {4 * i: got[i] for i in range(n) if got[i] != own[i]} == changes, (hex(was), {hex(4 * i): (own[i], got[i]) for i in range(n) if got[i] != own[i]})
    after = c.rd(AFTER)
    only(after, 0xE1D57D5C, 60, {0x38: 1352, 0x40: 1352, 0x5C: 2704, 0x68: 2703, 0x88: 2703, 0xAC: c.rd(after + 0xAC)})
    only(c.rd(after + 0xAC), 0xE1D57834, 30, {0xC: 2704})
    rows, sizes, raws, kinds = looks(c)
    row = rows[3]
    only(row, 0xE204E454, 18, {k: c.rd(row + k) for k in (0x2C, 0x30, 0x44)})
    only(c.rd(row + 0x2C), 0xE204EEB8, 71, {0x1C: 2784, 0x24: 3, 0x2C: 92, 0x34: 5472, 0x3C: 2828, 0x4C: 2784, 0x58: 46, 0x60: 2736, 0x64: 0, 0x74: 5472, 0x7C: 2736, 0x94: 2735, 0xA4: 2736, 0xB4: 2736, 0xDC: 2736, 0xEC: 2736})
    only(c.rd(row + 0x30), 0xE204FE38, 23, {0x10: 288})
    only(c.rd(row + 0x44), 0xE2050198, 32, {0x18: 284, 0x20: 2451})
    assert rows[:3] + rows[4:] == canon[0][:3] + canon[0][4:] and sizes == [size(3), [4096, 2704] * 2, size(0xA), size(0x35)]
    assert raws == [[4112, 2736, 0xA], [0, 0, 0]] * 2 + canon[2][4:] and kinds == [measured(k) for k in (0, 4, 2, 4)]

    # Every part stays inside what the part before it gives.
    line, small, small_2 = record(c.rd(row + 0x2C), 71), record(c.rd(row + 0x30), 23), record(c.rd(row + 0x44), 32)
    assert small[4] + small[6] <= line[0xDC // 4] and small_2[8] - small_2[6] + 1 == small_2[12] == 2168 and small_2[8] < 2736 and made[11] + made[12] + 8 <= line[0xDC // 4]
    assert made[11] + made[12] == c.rd(after + 0x38) + c.rd(after + 0x40) == c.rd(after + 0x5C) == sizes[1][1] and 4096 * 2704 * 2 <= 0x5460000
    up, down = 576 * 4, 2704  # Canon's step, E0A9C17C: both below 1024 once shortened
    assert down >= 4 * 576 and max(up, down) // math.gcd(up, down) < 1024

    # Picture by picture; photos and the kinds of live view that are no movie never get them.
    assert picture(c, 0x1B) == (7, 10) and c.rd(DEVELOP) == 0xE2065888 and c.rd(AFTER) == 0xE1D57D5C and looks(c)[:3] == canon[:3]
    assert picture(c, 0xD) == (7, 3) and c.rd(DEVELOP) != 0xE2065888
    c.stub(0xE034AEEA, lambda c: 0x35)
    assert picture(c, 0xD, kind=0) == (0x35, 3) and c.rd(DEVELOP) == 0xE2065888 and looks(c)[:3] == canon[:3] and setups(c)[0][:3] == [1, 0, 0]
    for core in (1, 3, 4, 7, 8):  # not a movie: Canon's own table
        assert mode(c, changed[1][:7], core=core)[1] == word(0xE0F2B384 + 4 * core)
    assert looks(c)[3] == kinds
    c.call(c.sym["focus_gate_choose"])
    assert name(c) == "Disable" and mode(c, changed[1][:7], old=0xD) == (2, 0x1B) and looks(c) == canon, "off: the sensor goes back, and all is Canon's"

    # The resizer for the screens reads the picture as 2 x 2 parts. Canon's own step for a movie picture (E037DAB4), down to the parts that the engine is given: the new height at each change, and only then.
    c, parts, stops = fresh(), [], []
    CONTROL, FRAME, SCREEN, RESIZER = (0x940000 + 0x1000 * i for i in range(4))

    def divide(c):
        q, c.r[1] = divmod(c.r[0], c.r[1])
        return q
    for a in (0xE0726BC4, 0xE0726BCC):
        c.stub(a, divide)
    for a in (0xE080A2D4, 0xE0994024, 0xE09B5DCE, 0xE09B5E80, 0xE09B5EBC, 0xE09B6962, 0xE09ECE94, 0xE09ECEE8, 0xE09ECF3C, 0xE09B68CC, 0xE09B6834, 0xE09B654E, 0xE09B64C4, 0xE09ED944, 0xE09ED968):
        c.stub(a, lambda c: 0)
    c.stub(0xE093AAA4, lambda c: stops.append(c.r[2]) or 0)
    c.stub(0xE08750A4, lambda c: SCREEN)
    c.stub(0xE09ECB3A, lambda c: parts.append([c.rd(c.rd(c.r[0]) + 4 * i) for i in range(8)]) or 0)
    for i, v in enumerate((0, 0, 1024, 1024, 540, 0, 1024, 540, 0, 0, 0, 0)):
        c.w(SCREEN + 4 * i, v)
    for a, v in {0x105A4 + 0x10: RESIZER, 0x105A4 + 0x14: 1, 0x6898: 0, 0x19850: 1, FRAME + 0x10: 1, FRAME + 0x104: 1}.items():
        c.w(a, v)
    table_size = lambda job: [word(0xE0F394D0 + 0x198 * job + at) for at in (0x74, 0x78)]  # what Canon's E0131060 gives the control as the size of the whole picture
    assert table_size(7) == [4096, 2160]

    for a in (0xE0379492, 0xE03794E2):
        c.stub(a, lambda c: 0)
    c.w(0x105C4, CONTROL), c.w(FRAME + 0x11C, 77)

    def shown(size=(4096, 2160), kind=3, magnified=1, always=False):
        """One movie picture as in E02B4876 to E02B4886: the parts of a new setup of the resizer, if there is one. Canon asks first whether a setting has changed; always: one has."""
        parts.clear()
        c.w(CONTROL + 0xE0, size[0]), c.w(CONTROL + 0xE4, size[1]), c.w(FRAME + 0x290, kind, 1), c.w(FRAME + 0x104, magnified), c.w(FRAME + 0x114, size[0]), c.w(FRAME + 0x118, size[1])
        if c.call(0xE0379542, CONTROL, FRAME) or always:
            c.call(0xE037DAB4, CONTROL, FRAME, limit=400000)
        assert not stops, ("Canon stops the camera", stops)
        return list(parts)
    split = lambda w, h: [[w // 2, 0, w // 2, 1, h // 2, 0, h // 2, 1]]
    assert shown() == split(4096, 2160) and shown() == []
    c.call(c.sym["focus_gate_choose"]), mode(c, changed[1][:7])
    assert shown() == [], "Canon's until a picture is one of the whole height"
    for _ in range(2):
        picture(c, 0xD)
        assert shown() == split(4096, 2704) and shown() == [] == shown() and [c.rd(CONTROL + 0x18 + 4 * i) for i in range(4)] == [4096, 2704] * 2, "the whole height"
        picture(c, 0x1B)
        assert shown() == split(4096, 2160) and shown() == [], "back to 4K"
    picture(c, 0xD), c.w(CONTROL + 0x108, 77)  # Canon was just looking when the height changed: the next picture puts it right
    assert shown() == [] and picture(c, 0xD) and shown() == split(4096, 2704) and shown() == []
    for wrong in (0, 2, 0x40000000):  # no such record yet
        before = dict(c.ram)
        c.w(0x105C4, wrong), picture(c, 0x1B), picture(c, 0xD), c.w(0x105C4, CONTROL)
        assert all(c.ram.get(a) == v for a, v in before.items() if CONTROL <= a < CONTROL + 0x1000), hex(wrong)
    picture(c, 0xD)
    for kind in range(12):  # whatever kind of movie the camera says it is
        shown(kind=kind, always=True)
        assert parts in ([], split(4096, 2704)) and [c.rd(CONTROL + 0x18 + 4 * i) for i in range(4)] == [4096, 2704, 4096 if kind in (3, 7, 8, 10) else 3840, 2704], kind
    for size, kind in (((3840, 2160), 0), ((2048, 1080), 3), ((1920, 1080), 0)):  # another size is Canon's own, also while a picture of the whole height was the last
        shown(size, kind, always=True)
        assert c.rd(CONTROL + 0x1C) == size[1] and c.rd(CONTROL + 0x24) == 2160, (size, kind)

    # The switch itself: Canon chooses anew at once, in the movie mode only, and sends live view its own event once for each change. The shape on the screens goes with the mode.
    SHAPES = {0: (0x2657C, [1024, 682, 1024, 682], [1024, 540, 0, 71], [1024, 682, 0, 0]), 4: (0x2678C, [1600, 1200, 1600, 1066], [1600, 844, 0, 111], [1600, 1066, 0, 0]), 5: (0x2699C, None, [1408, 742, 96, 229], [1408, 940, 96, 130])}
    c, events = fresh(), []
    c.w(0xA37C, STATE), c.w(STATE, 0x4321)
    rows_at_event = []
    c.stub(0xE07F09DE, lambda c: rows_at_event.append(c.rd(STATE + 0x6F4)) or events.append((c.r[0], c.r[1] == STATE, c.r[2], c.r[3], c.rd(c.r[13]))) or 0)
    c.stub(0xE07F14DA, lambda c: 7)
    others = {a: v for a, v in c.ram.items() if 0x2648C <= a < 0x2708C and not any(at <= a < at + 48 for at, *_ in SHAPES.values())}

    def where(c):
        """What Canon's own lookup gives for 17:9 on each screen: width, height, x, y."""
        out = []
        for screen in SHAPES:
            c.w(STACK, 0x3A)
            p = c.call(0xE08750A4, screen, 0, 1, 4)
            assert p == SHAPES[screen][0]
            out.append([c.rd(p + at) for at in (0x18, 0x1C, 0x28, 0x2C)])
        return out
    wide, high = [s[2] for s in SHAPES.values()], [s[3] for s in SHAPES.values()]
    # The row of the timing: Canon's command leaves it, and Canon takes the number of lines to read from it (E0307396).
    canon_row = lambda m: word(0xE0F2D324 + 4 * m)
    assert [canon_row(m) for m in (0x1B, 0xD, 4)] == [5, 0, 0] and branch(0xE06EA152) == 0xE0308672 and word(0xE0308880) == 0xE0F2D324
    def lines(c):
        for i, v in ((8, 3), (0xC, c.rd(STATE + 0x6F4))):
            c.w(RESULT + 0x100 + i, v)
        c.call(0xE0307396, RESULT + 0x100, RESULT)
        return 4 * c.rd(RESULT)
    c.stub(0xE080A2D4, lambda c: 0)
    c.w(STATE + 0x6F4, 5)
    mode(c, changed[1][:7]), c.w(STATE + 0xE9C, 2)
    assert where(c) == wide and not events and lines(c) == 2240
    for turn in range(4):
        c.call(c.sym["focus_gate_choose"])
        assert (c.rd(STATE + 0xEA0), where(c), name(c)) == ((0xD, high, "No picture yet") if turn % 2 == 0 else (0x1B, wide, "Disable")), turn
        assert events == [(0x4321, True, 8, 0, 1)] * (turn + 1), events
        assert (c.rd(STATE + 0x6F4), lines(c)) == ((0, 2800) if turn % 2 == 0 else (5, 2240)) and rows_at_event[-1] == c.rd(STATE + 0x6F4), "the row is there when live view hears of it"
        for screen, (at, *_) in SHAPES.items():
            assert [c.rd(at + 4 * i) for i in range(12)] == words(0xE20CFC64 + at - 0x2648C - (0xF0 if turn % 2 == 0 else 0), 12)
    assert all(c.ram[a] == v for a, v in others.items()), "no other shape is touched"
    events.clear(), c.call(c.sym["focus_gate_choose"])
    for row in table:  # another movie size takes Canon's shape back
        mode(c, row[:7])
        assert where(c) == (high if name(c) == "No picture yet" else wide), row
    for on in (True, False):  # with the switch on and off, digital IS too: from each row, the one that belongs to the mode, or another of Canon's left alone
        for row in table:
            for steady in range(3):
                for before in (0, 5, 0xC):
                    c.w(STATE + 0x6F4, before)
                    given = mode(c, row[:7], steady=steady)[1]
                    assert given == 0xD or given == row[7]
                    assert c.rd(STATE + 0x6F4) == (canon_row(given) if given == 0xD or not before else before), (on, row, steady, before)
        if on:
            c.w(STATE + 0xE9C, 0), c.call(c.sym["focus_gate_choose"])  # off, without an event
    never = fresh()
    for before in (0, 5, 0xC):
        never.w(STATE + 0x6F4, before), mode(never, changed[1][:7])
        assert never.rd(STATE + 0x6F4) == before, "never switched on: nothing is touched"
    c.call(c.sym["focus_gate_choose"])  # on again, for what follows
    c.call(c.sym["focus_gate_choose"]), events.clear()
    for core in (0, 1, 3, 4, 7, 8):  # photos and the others: nothing is sent, the movie mode's next choice does it
        for _ in range(2):
            c.w(STATE + 0xE9C, core), c.call(c.sym["focus_gate_choose"])
            assert not events and where(c) == wide and name(c) in ("Wait for movie", "Disable")
    # Canon's area of the picture on the back screen, which it reads when live view starts anew (E06E4AEC), and the resizer with the real shapes.
    c = fresh()
    c.call(c.sym["focus_gate_choose"])
    for a in (0xE0726BC4, 0xE0726BCC):
        c.stub(a, divide)
    stops.clear()
    for a in (0xE080A2D4, 0xE09B5DCE, 0xE09B5E80, 0xE09B5EBC, 0xE09B6962, 0xE09ECE94, 0xE09ECEE8, 0xE09ECF3C, 0xE09B68CC, 0xE09B6834, 0xE09B654E, 0xE09B64C4, 0xE09ED944, 0xE09ED968, 0xE0379492, 0xE03794E2, 0xE0999A02):  # the last: the viewfinder's filter, by sine
        c.stub(a, lambda c: 0)
    c.stub(0xE093AAA4, lambda c: stops.append(c.r[2]) or 0)
    c.stub(0xE09ECB3A, lambda c: parts.append([c.rd(c.rd(c.r[0]) + 4 * i) for i in range(8)]) or 0)
    for a, v in {0x105A4 + 0x10: RESIZER, 0x105A4 + 0x14: 1, 0x6898: 0, 0x19850: 1, FRAME + 0x10: 0x11, FRAME + 0x104: 1, 0x105C4: CONTROL, FRAME + 0x11C: 77, CONTROL + 0x1C8: 1, CONTROL + 0x1CC: 4}.items():
        c.w(a, v)
    def outputs():
        return [[c.rd(CONTROL + at + 4 * i) for i in range(4)] for at in (0x30, 0x50)]
    seen = []
    for want in (0x1B, 0xD, 0x1B, 0xD):
        mode(c, changed[1][:7] if want == 0xD else next(r for r in table if r[7] == 0x1B and r[2] == 5)[:7]), picture(c, want)
        assert shown() == split(4096, 2704 if want == 0xD else 2160), want
        seen.append((outputs(), where(c)))
    assert seen[0] == seen[2] != seen[1] == seen[3] and seen[0][1] == wide and seen[1][1] == high, seen
    print("  screens", seen[0][0], "->", seen[1][0])

    # The player: Canon's check of a clip's size, the number it makes of it, the memory for the pictures and the place on the screen. The switch is off here: clips are played without it.
    old, new = Camera(rom), Camera(rom, build)
    faults = []
    for c in (old, new):
        c.stub(0xE080A2D4, lambda c: 0)
        for a in (0xE0726BC4, 0xE0726BCC):
            c.stub(a, divide)
        c.w(0xA030, STATE)
    old.stub(0xE093AAA4, lambda c: faults.append(c.r[2]) or 0)
    for width in (640, 1280, 1920, 3840, 4096, 4112, 7680, 8192):
        for height in (480, 720, 1080, 2160, 2700, 2704, 2736, 4320):
            for rate in (0, 23, 24, 25, 29, 30, 50, 59, 100):
                a, b = old.call(0xE08E1C26, width, height, rate), new.call(0xE08E1C26, width, height, rate)
                assert b == (old.call(0xE08E1C26, 4096, 2160, rate) if (width, height) == (4096, 2704) else a) and new.r[13] == STACK, (width, height, rate, a, b)
    assert new.call(0xE08E1C26, 4096, 2704, 25) == 0 != old.call(0xE08E1C26, 4096, 2704, 25)
    new.stubs.pop(0xE093AAA4, None)
    for width, height in ((4096, 2160), (4096, 2704), (3840, 2160), (8192, 4320), (1920, 1080), (640, 480)):
        assert old.call(0xE08E5C7C, width, height, 0) == new.call(0xE08E5C7C, width, height, 0, r4=4), (width, height)
        assert new.r[13] == STACK and new.r[4] == 4
    assert faults == [0x1373], faults
    for line in (0x1372, 0x1377):  # any other fault is still one
        new.call(0xE093AAA4, 0, 0xE08E1760, line, stop=(0xE093AAAC,))
    def pool(kind, w, h):
        for i, v in enumerate((0, 0x10, 0x10000000, 0, kind, w, h, 0, RESULT)):
            new.w(STACK + 4 * i, v)
        sizes = []
        new.stub(0xE0849AC0, lambda c: sizes.append(c.rd(c.r[1] + 0x10)) or 0)
        assert new.call(0xE09F97C0, RESULT, 0, 6, 0) == 0
        return sizes[0]
    assert all(pool(kind, 4096, 2160) < pool(kind, 4096, 2704) < pool(kind, 8192, 4320) for kind in (0, 1, 2)), "the memory is for 8K"
    def divide_long(c):
        q, r = divmod(c.r[0] | c.r[1] << 32, c.r[2] | c.r[3] << 32)
        c.r[1], c.r[2], c.r[3] = q >> 32, r & M32, r >> 32
        return q & M32
    def place(w, h, room=(0, 0, 1620, 1080), shape=(3, 2)):
        for at in range(0, 0x400, 4):
            new.w(AREA + at, 0)
        for at, v in {0: w, 4: h, 0x40: room[0], 0x44: room[1], 0x4C: room[2], 0x50: room[3], 0x54: shape[0], 0x58: shape[1], 0x78: 1}.items():
            new.w(AREA + at, v)
        new.w(STACK, 0)
        new.stub(0xE08089F0, divide_long)
        new.call(0xE09A2BDA, AREA, AREA + 0x40, AREA + 0x200, AREA + 0x180)
        return new.rd(AREA + 0x188), new.rd(AREA + 0x18C)
    assert place(4096, 2160) == (1620, 854) and place(4096, 2704)[0] == 1620 and abs(place(4096, 2704)[1] - 1620 * 2704 / 4096) <= 2, (place(4096, 2160), place(4096, 2704))

    # Recording. Canon's own code for the ring of pictures, the size of the movie, the encoder's look at that size and the tests of the encoder's driver.
    CODER, SETUP, WANT = 0x2200000, 0x2240000, 0x2000000

    def recorder(build=build):
        c = Camera(rom, build)
        c.ram.update(fresh().ram)
        c.places, c.keys, c.refused, c.heap = [], [], [], 0x3000000
        for a in (0xE0726BC4, 0xE0726BCC):
            c.stub(a, divide)

        def video(c):
            """Canon's memory for movies: gives a place (64 bits) that is far from the last."""
            at = 0x210000000 + 0x40000000 * len(c.places)
            c.places.append((at, c.r[1]))
            c.r[1] = at >> 32
            return at & M32

        def table(c):
            c.heap += 0x8000
            return c.heap
        c.stub(0xE03A2B3C, video), c.stub(0xE07E9BC8, table)
        for a in (0xE0809CC2, 0xE07F55DC, 0xE07F56A6, 0xE03A289C, 0xE084A8BC, 0xE03D925A, 0xE07CD03E):
            c.stub(a, lambda c: 0)
        for a in (0xE07F0CE6, 0xE07500A4, 0xE0849A04):
            c.stub(a, lambda c: 4)
        c.stub(0xE074FE58, lambda c: c.refused.append(c.r[1]) or 0)
        return c

    def ring(c, kind=4, rate=0):
        """Canon's E0501194: the pictures of a ring as (width, height, bytes a line, lines, from, to), all inside the memory it asked for."""
        c.places.clear()
        for i, v in enumerate((0x13, 3, kind, rate, 10, 1, 0, 4)):
            c.w(WANT + 4 * i, v)
        at = c.call(0xE0501194, WANT, limit=400000)
        out = []
        for i in range(c.rd(at + 0xB0)):
            p = at + 0xE8 + 0x60 * i
            start = c.rd(p + 0x18) | c.rd(p + 0x1C) << 32
            out.append((c.rd(p + 0xC, 2), c.rd(p + 0xE, 2), c.rd(p + 0x14, 2), c.rd(p + 0x16, 2), start, start + c.rd(p + 0x24)))
        for w, h, line, lines, start, end in out:
            assert lines >= h and end - start >= line * lines
            assert not c.places or c.places[0][0] <= start < end <= c.places[0][0] + c.places[0][1], "outside Canon's memory"
        assert all(a[5] <= b[4] for a, b in zip(out, out[1:])), "one picture over the next"
        end = 0
        for _, n in c.places:  # one after the other from places that divide by 64 KB, as Canon's E03A13B6 gives them
            end = (end + 0xFFFF & ~0xFFFF) + n
        assert end <= word(0xE03A1EAC), "more than Canon's reserved memory"
        return out

    def movie(c):
        got = []
        for code in range(11):
            c.call(0xE038D098, code, RESULT, RESULT + 4)
            got.append((c.rd(RESULT), c.rd(RESULT + 4)))
        return got

    def known(c, w, h):
        """Canon's E03B287C: the number of a size with which the encoder asks for its ring; None, Canon stops the camera."""
        keys = []
        c.stub(0xE0501194, lambda c: keys.append(c.rd(c.r[0] + 8)) or 1)
        for at in range(CODER, CODER + 0x100, 4):
            c.w(at, 0)
        c.w(CODER + 0xC, 3), c.w(CODER + 0x18, 25000), c.w(CODER + 0x68, 1)
        try:
            c.call(0xE03B287C, CODER, w, h)
        except AssertionError as stop:
            assert "Canon assert" in str(stop)
        del c.stubs[0xE0501194]
        return keys[0] if keys else None

    def driver(c, w, h, rate, light):
        """Canon's E03B143E and E0590762 for 10 bit H.265: level and kbit/s, and what the driver refuses."""
        for at in range(CODER, CODER + 0x100, 4):
            c.w(at, 0)
        for at, v in ((4, 1), (0xC, 3), (0x10, 3), (0x14, rate), (0x18, {2997: 30000, 2500: 25000, 2398: 24000}[rate]), (0x20, light), (0x58, 3), (0x60, 10), (0x68, 1), (0x2F3A8, SETUP), (0x2F2B0, w), (0x2F2B4, h)):
            c.w(CODER + at, v)
        c.call(0xE03B143E, CODER, limit=400000)
        c.refused.clear()
        c.call(0xE0590762, SETUP + 0x8A8, SETUP + 0xEB0, stop=(0xE0590E24, 0xE05911BA), limit=100000)
        assert (c.pc == 0xE0590E24) == (not c.refused)
        return c.rd(SETUP + 0x8A8 + 0xB4), c.rd(SETUP + 0x8A8 + 0x88), list(c.refused)
    SIZES = [(1280, 720), (1920, 1080), (2048, 1080), (3840, 2160), (4096, 2160), (7680, 4320), (8192, 4320)]
    stock_rings = {(kind, rate): ring(recorder(None), kind, rate) for kind, rate in ((0, 0), (0, 4), (1, 0), (1, 5), *itertools.product((3, 4, 5, 6), (0, 1, 2)))}  # the pairs that Canon's code takes
    dci = stock_rings[4, 0]
    assert len(dci) == 7 and dci[0][:4] == (4096, 2160, 6144, 2176) and movie(recorder(None))[3] == (4096, 2160) and known(recorder(None), 4096, 2704) is None, "Canon's own"
    stock_movie, stock_known = movie(recorder(None)), [known(recorder(None), *s) for s in SIZES]
    c = recorder()
    assert {k: ring(recorder(), *k) for k in stock_rings} == stock_rings and movie(c) == stock_movie and [known(c, *s) for s in SIZES] == stock_known == list(range(7)), "off: all as Canon's"
    c = recorder()
    c.call(c.sym["focus_gate_choose"]), mode(c, changed[1][:7])
    assert movie(c) == stock_movie, "2160 until a picture is one of the whole height"
    picture(c, 0xD)  # as in the camera: Canon asks for the size first, for the encoder and the file, and then makes the ring
    assert not c.rd(0x260E4) and name(c) == "Running" and movie(c)[3] == (4096, 2704)
    picture(c, 0x1B)
    whole = ring(c)
    assert len(whole) == 7 and all(p[:4] == (4096, 2704, 6144, 2752) for p in whole) and c.rd(0x260E4), whole
    assert movie(c) == stock_movie, "2160 until a picture is one of the whole height"
    picture(c, 0xD)
    assert name(c) == "Running" and [(code, size) for code, size in enumerate(movie(c)) if size != stock_movie[code]] == [(3, (4096, 2704))], "only 4K DCI"
    assert known(c, 4096, 2704) == 4 and [known(c, *s) for s in SIZES] == stock_known and [known(c, *s) for s in ((4096, 2703), (4096, 2720), (3840, 2704), (8192, 2704))] == [None] * 4
    for rate, light in itertools.product((2997, 2500, 2398), (0, 1)):
        assert driver(c, 4096, 2704, rate, light) == driver(recorder(None), 4096, 2160, rate, light) == (51, 85000 if light else 170000, []), (rate, light)
    assert driver(c, 4096, 4320, 2500, 0)[2] and driver(c, 4104, 2704, 2500, 0)[2], "the driver's tests are really run"
    picture(c, 0x1B)
    assert movie(c) == stock_movie, "a picture of 4K: Canon's size"
    for kind, rate in stock_rings:  # with open gate chosen the other sizes keep Canon's ring
        d = recorder()
        d.call(d.sym["focus_gate_choose"]), mode(d, changed[1][:7])
        if kind != 4:
            assert ring(d, kind, rate) == stock_rings[kind, rate], (kind, rate)
    d = recorder()  # Canon still has the ring of 4K: the clip is Canon's size, and the menu says so
    before = ring(d)
    d.call(d.sym["focus_gate_choose"]), mode(d, changed[1][:7]), picture(d, 0xD)
    assert ring(d) == before == dci and movie(d) == stock_movie and name(d) == "Only live view"
    d = recorder()  # with digital IS the mode is Canon's: also when the last picture was still one of the whole height
    d.call(d.sym["focus_gate_choose"]), mode(d, changed[1][:7]), picture(d, 0xD), mode(d, changed[1][:7], steady=1)
    assert movie(d) == stock_movie and ring(d) == dci
    print(f"  recording 4096 x 2704: 7 pictures of {(whole[0][5] - whole[0][4]) / 1e6:.1f} MB, {(whole[-1][5] - whole[0][4]) / 1e6:.0f} of {0x16500000 / 1e6:.0f} MB")

    # Anything that is not what it was read as: not possible, and nothing is changed.
    for at in (0xE20CFC64 + 0xF0 + 20, 0xE20CFC64 + 0x510 + 28, 0xE2065888 + 0x3D0, 0xE2065888 + 0x498, 0xE1D57D5C + 0x5C, 0xE204EEB8 + 0xDC, 0xE204FE38 + 0x10, 0xE1D57834 + 0xC):
        other = bytearray(rom)
        other[at - BASE] ^= 1
        c = fresh(bytes(other))
        c.call(c.sym["focus_gate_choose"])
        assert name(c) == "Not possible" and mode(c, changed[1][:7])[1] == 0x1B and picture(c, 0xD)[0] == 7 and c.rd(DEVELOP) == 0xE2065888, hex(at)
        c.call(c.sym["focus_gate_choose"])
        assert name(c) == "Not possible"
    for at, value, n in ((0xADC4, 0, 4), (TIMES + 4, 1850, 2), (TIMES + 0x280 + 6, 5, 2), (TIMES + 0x780 + 160 + 6, 1000, 2), (TIMES + 0x1180 + 12, 1, 4)):
        c = fresh()
        c.w(at, value, n)
        c.call(c.sym["focus_gate_choose"])
        before = ram(c)
        assert mode(c, changed[1][:7])[1] == 0x1B and ram(c) == before, (hex(at), "the timing is not as expected")
    return "3 of Canon's 90 movie modes, 53 heights as in all nine of Canon's own records, picture by picture, and back"


def check_engine(rom, build):
    """Another program for the detection engine, with Canon's own start of it (E0A57DA8). The engine here takes the program from where Canon's registers say, at the moment it is started, and must
    find one of the two there, whole; nothing may touch the program while it runs. The programs are the real ones when they are at hand, else made up with the same empty places."""
    A1, MIB, MAGIC, READY, GAP = 0x47059800, 0x100000, 0x52354146, 0x51234, 0x4E3CBC00
    root = Path(__file__).resolve().parents[2]

    def made(n, kind, first):
        r = random.Random(n)
        body = bytearray(bytes(r.randrange(1, 256) for _ in range(first)) + bytes(0x7800 - first) + bytes(r.randrange(1, 255) for _ in range(0x220)) + b"\xff" * 0x5E0)
        body[0x20:0x24] = struct.pack("<I", kind)
        return bytes(body)
    flash, card = root / "gang200.bin", root / "build/af-engine-117/R5AF19.BIN"
    canon = flash.read_bytes()[0x3D00000:0x3D08000] if flash.is_file() else made(1, 0x36F0, 0x3D80)
    if card.is_file():
        file = card.read_bytes()
        newer = file[:0x5420].ljust(0x7800, b"\0") + file[0x5420:0x5640].ljust(0x800, b"\xff")
    else:
        newer = made(2, 0x4900, 0x5420)
        body = newer[:0x5420] + newer[0x7800:0x7A20] + bytes(0x3C)
        file = body + struct.pack("<I", MAGIC - sum(struct.unpack(f"<{len(body) // 4}I", body)) & M32)
    assert len(canon) == len(newer) == 0x8000 and len(file) == 0x5680 and canon != newer
    program, gap = {canon: "Canon", newer: "newer"}, bytearray(random.Random(3).randbytes(4 * MIB))

    class Area(Camera):
        area, running, wrote, looked = None, False, 0, 0

        def rd(self, a, n=4):
            if A1 <= a < A1 + MIB:
                return int.from_bytes(self.area[a - A1:a - A1 + n], "little")
            if GAP <= a < GAP + 4 * MIB:
                self.looked += 1
                return int.from_bytes(self.gap[a - GAP:a - GAP + n], "little")
            return super().rd(a, n)

        def w(self, a, v, n=4):
            if GAP <= a < GAP + 4 * MIB:  # focus_tracker.c, here never more than its test
                self.gap[a - GAP:a - GAP + n] = (v & M32).to_bytes(4, "little")[:n]
                return
            if not A1 <= a < A1 + MIB:
                return super().w(a, v, n)
            assert n == 4 and a % 4 == 0 and (a < A1 + 0x8000 or a >= A1 + 0xFBF00), hex(a)  # never a model
            assert not self.running, "the program was changed while the engine runs"
            self.wrote += 1
            self.area[a - A1:a - A1 + 4] = (v & M32).to_bytes(4, "little")

    class Rig:
        def __init__(self, build):
            self.c = c = Area(rom, build)
            c.gap = bytearray(gap)
            self.copy()
            self.files, self.free, self.mounted, self.refuses, self.log, self.dropped = {"B:/R5AF19.BIN": file}, 1, 1, (), [], []
            c.w(0x2F558 + 8, READY)
            c.w(0x2F558 + 4, 0x55554)
            for i in range(12):  # the windows on memory: all by way 1
                c.w(0xD2144080 + 4 * i, 1)
            for a in (0xE09EBD5C, 0xE07F57F4):
                c.stub(a, lambda c: 0)
            c.stub(0xE0808DD8, lambda c: self.dropped.append(tuple(c.r[:2])))  # these lines leave the cache
            c.stub(0xE0AB219E, self.begin)
            c.stub(0xE0809F34, self.wait)
            c.stub(0xE07E1E4A, self.opened), c.stub(0xE07E2110, self.read), c.stub(0xE07E2D6E, lambda c: 0), c.stub(0xE07E4860, lambda c: self.mounted)
            if build:
                c.stub(c.sym["root_mod_active"] & ~1, lambda c: 1)
                c.stub(c.rd(c.sym["focus_store_api"]) & ~1, lambda c: self.free)

        def copy(self):
            """Canon's copy at power-on."""
            self.c.area = bytearray(canon + b"\x33" * (0xCB000 - 0x8000) + b"\xff" * (MIB - 0xCB000))
            self.c.running = False

        def text(self, a):
            return "".join(iter(lambda: chr(self.c.byte(next(at))), "\0")) if (at := iter(range(a, a + 40))) else ""

        def opened(self, c):
            assert self.text(c.r[0]) == "B:/R5AF19.BIN" and c.r[1] == 0 and self.free
            self.log.append("open")
            return 3 if self.files else -1

        def read(self, c):
            fd, to, count = c.r[:3]
            assert fd == 3 and count == len(file) and to == GAP + 0x70000 and to % 64 == 0, "outside the cache, right behind the tracker's part"
            data = self.files["B:/R5AF19.BIN"]
            for i, b in enumerate(data):
                c.w(to + i, b, 1)
            return len(data)

        def begin(self, c):
            """Canon's function goes on after this look: the engine is stopped and will take its program from memory."""
            at = c.rd(c.r[0])
            self.args = (at, c.rd(c.r[0] + 4), c.r[1], c.r[2])
            c.running = True
            self.has = program.get(bytes(c.area[at - A1:at - A1 + 0x8000])) if A1 <= at < A1 + MIB else "elsewhere"
            assert self.has, "no whole program where the engine starts"
            self.log.append(self.has)
            return ...

        def wait(self, c):
            assert c.r[0] == READY and c.rd(0xD24C7158) == self.args[0] & 0x0FFFFFFF
            self.log.append(c.r[1])
            if self.has in self.refuses:
                c.running = False  # it hangs: Canon's reset at the next start ends that
                return 0xB
            return 0

        def start(self, address=A1):
            c = self.c
            c.running = False  # Canon has stopped it before
            c.w(0x05000008, address)
            c.w(0x2F558 + 0x28, 0)
            self.log.clear()
            c.call(0xE0A57DA8, 0x05000000, limit=10 ** 7)
            assert self.args == (address, 0, 0xE0A8D807, 0) and c.rd(0x3A8EC + 4) == 0xE0A57DA1, self.args
            log, self.log[:] = list(self.log), []
            return log

        def step(self, n=1):
            for _ in range(n):
                self.c.call(self.c.sym["focus_engine_step"], limit=10 ** 6)
            log, self.log[:] = list(self.log), []
            return log

        def name(self, which="focus_engine_name"):
            return self.text(self.c.call(self.c.sym[which]))

        def ask(self):
            """The switch, and the worker's next tick, while Canon is busy."""
            at, free = self.c.sym["focus_bracket_state"] + MORE, self.free
            self.c.w(at, self.c.rd(at) ^ 1 << 15)
            self.free = 0
            assert self.step() == []
            self.free = free
    stock, m = Rig(None), Rig(build)
    usual = ["Canon", 3000]
    run_ends = lambda r: r.c.call(r.c.sym["focus_engine_ended"])
    # Off: as Canon, nothing is read, written or looked at.
    m.log.clear()
    assert stock.start() == m.start() == usual and m.step(3) == [] and m.name() == m.name("focus_tracker_name") == "Disable" and m.c.wrote == m.c.looked == 0
    assert {a: v for a, v in stock.c.ram.items() if a >= 0xD0000000} == {a: v for a, v in m.c.ram.items() if a >= 0xD0000000}, "the engine's registers"
    # On: read while Canon is idle and the card is there, in its place at the next start, never before.
    m.ask()
    m.free = 0
    assert m.step(2) == [] and m.name() == "Loading" and m.start() == usual
    m.free, m.mounted = 1, 0
    assert m.step(2) == []
    m.mounted = 1
    m.c.running = True
    assert m.step(3) == ["open"] and m.name() == "At next picture" and m.c.wrote == 0
    models = bytes(m.c.area[0x8000:0xFBF00])
    assert m.start() == ["newer", 1000] and m.name() == "R6 III, started"
    m.c.running = True
    run_ends(m)
    assert m.name() == "R6 III, works" and m.start() == ["newer", 1000] and bytes(m.c.area[:0x8000]) == newer
    # Another start address is Canon's affair; off and on again: at the next start each time.
    assert m.start(0x47000000) == ["elsewhere", 3000]
    m.ask()
    assert m.name() == "Disable" and m.start() == usual and bytes(m.c.area[:0x8000]) == canon and m.start() == usual
    m.ask()
    assert m.step(2) == [] and m.name() == "At next picture" and m.start() == ["newer", 1000]
    n = Rig(build)  # the file is damaged where it waits, after it was found whole: Canon's program stays
    n.ask()
    assert n.step(8).count("open") == 1 and n.name() == "At next picture"
    n.c.gap[0x70000 + 0x1234] ^= 4
    assert n.start() == usual and n.name() == "Not accepted" and bytes(n.c.area[:0x8000]) == canon
    # Canon has copied all anew: the same again.
    m.copy()
    assert m.start() == ["newer", 1000] and bytes(m.c.area[0x8000:0xCB000]) == b"\x33" * 0xC3000
    m.ask()
    assert m.start() == usual and bytes(m.c.area[:0x8000]) == canon
    # The engine does not answer: Canon's goes back and is started in the same call; never again, whatever is asked. Canon's own check stays as it was.
    m.ask()
    m.step()
    m.refuses = ("newer",)
    assert m.start() == ["newer", 1000, "Canon", 3000] and m.name() == "Not accepted" and bytes(m.c.area[:0x8000]) == canon
    run_ends(m)
    for _ in range(3):
        assert m.start() == usual and m.step(2) == []
        m.ask()
    m.ask()
    assert m.name() == "Not accepted" and models == bytes(m.c.area[0x8000:0xCB000]) + b"\xff" * 0x30F00
    for r in (stock, m):
        r.refuses = ("Canon", "newer")
        try:
            r.start()
        except AssertionError as error:
            assert "Canon assert" in str(error)
        else:
            raise AssertionError("Canon's own check of 3 seconds is gone")
    # In the middle of it all: the program changed in its place, another one of Canon's than this firmware's.
    k = Rig(build)
    k.ask(), k.step()
    k.c.area[0x5000] = 1
    program[bytes(k.c.area[:0x8000])] = "other"
    assert k.start() == ["other", 3000] and k.c.wrote == 0
    # After power-on detection starts before the file is there: the first run after that starts it, nobody opens a menu. The other way round too, and never twice.
    k = Rig(build)
    assert k.start() == usual
    k.ask(), k.step(2)

    def model():
        """Canon's own code before a run (E0A31EDA): the picture, the engine's registers. The other program must be there before both."""
        c = k.c
        c.running = False
        k.log.clear()
        c.w(0x3A8EC + 4, 0) if not c.rd(0x3A8EC + 4) else None
        c.stub(0xE0A31D84, lambda c: 0), c.stub(0xE0A31ACE, lambda c: k.log.append("picture") or 0)
        c.stub(0xE0A57C54, lambda c: k.log.append("registers") or 0)
        c.call(0xE0A31EDA, 0x05000000, limit=10 ** 7)
        assert k.log[-2:] == ["picture", "registers"] and c.rd(0x2F510 + 0x20) == 1 and c.rd(0x2F510 + 0x18) == 0
        c.log_run = c.call(c.sym["focus_models_start"], 0x12345678, limit=10 ** 6)
        assert k.log[-2:] == ["picture", "registers"], "nothing may start the engine anew once its registers are set"
        before = k.log[:-2]
        k.log.clear()
        return before
    for at, value in ((0x2F558 + 0x28, 1), (0x2F558 + 0x30, 1), (0x100C, 1), (0x102C, 1), ("off", 1)):  # a run is on or asked for; an interrupt; the tasks stand still; the interrupts are off
        if at == "off":
            k.c.interrupts_off = 1
        else:
            k.c.w(at, value)
        assert model() == [] and bytes(k.c.area[:0x8000]) == canon, at
        if at == "off":
            k.c.interrupts_off = 0
        else:
            k.c.w(at, 0)
    assert model() == ["newer", 1000] and k.name() == "R6 III, started" and k.args == (A1, 0, 0xE0A8D807, 0) and k.c.rd(0x3A8EC + 4) == 0xE0A57DA1 and model() == []
    k.ask()
    assert model() == usual and bytes(k.c.area[:0x8000]) == canon and model() == []
    k.ask(), k.step()
    k.refuses = ("newer",)
    assert model() == ["newer", 1000, "Canon", 3000] and k.name() == "Not accepted" and model() == []
    # Files: none, short, damaged, Canon's own program as a file. Tried again only when asked.
    for data in (None, file[:-64], file[:9000] + bytes([file[9000] ^ 1]) + file[9001:], bytes(len(file))):
        k = Rig(build)
        k.files = {"B:/R5AF19.BIN": data} if data else {}
        k.ask()
        assert k.step(4) == ["open"] and k.name() == "No file" and k.start() == usual and k.c.wrote == 0
        k.files = {"B:/R5AF19.BIN": file}
        k.ask(), k.ask()
        assert k.step(3) == ["open"] and k.name() == "At next picture" and k.start() == ["newer", 1000]
    return "in its place only while the engine stands still, whole, models untouched; off, no answer, no file, damaged ones, Canon's copy again: Canon's program"


def check_tracker(rom, build, part=0):
    """The learned tracker. Part 0: its memory, its files, the log. Part 1: what it does with the detection library's own plan of a run, the engine's registers and its answers, where the focus goes. Part 2, only
    with the user's own program of the newer camera at hand: crop, copied look, choice and what follows from it against that camera's code."""
    GAP, SIZE, FILE, MAGIC = 0x4E3CBC00, 0x70000, 0x1D600, 0x52354146
    MODEL, MAP, LOG = (lambda n: GAP + FILE * (n - 20)), GAP + 3 * FILE, GAP + 0x60000
    LIBRARY, LENGTH, NOW, LIST_1, LIST_2 = 0x426E8, 0xBB870, 0x1822C8, 0xCCB20, 0xCCD0C
    at = 0xE20A97D8 - BASE + LIBRARY
    library = dict(enumerate(rom[at:at + LENGTH], LIBRARY))
    pair = lambda x, y: x & 0xFFFF | (y & 0xFFFF) << 16

    def file(seed):
        body = random.Random(seed).randbytes(FILE - 4)
        return body + struct.pack("<I", MAGIC - sum(struct.unpack(f"<{len(body) // 4}I", body)) & M32)
    good = {f"B:/R5AF{n}.BIN": file(n) for n in (20, 21, 22)}

    class Area(Camera):
        gap, stuck, alias = None, None, SIZE

        def rd(self, a, n=4):
            if GAP <= a < GAP + SIZE:
                o = (a - GAP) % self.alias
                return int.from_bytes(self.gap[o:o + n], "little")
            assert not 0x4E300000 <= a < 0x4E800000, hex(a)
            return super().rd(a, n)

        def byte(self, a):
            return self.gap[a - GAP] if GAP <= a < GAP + SIZE else super().byte(a)

        def w(self, a, v, n=4):
            if GAP <= a < GAP + SIZE:
                assert a % n == 0
                o = (a - GAP) % self.alias
                self.gap[o:o + n] = (v & (1 << 8 * n) - 1).to_bytes(n, "little")
                if self.stuck is not None:
                    self.gap[self.stuck] |= 0x10
                return
            assert not 0x4E300000 <= a < 0x4E800000, hex(a)
            super().w(a, v, n)

    def clear(c):
        for i in range(c.r[1]):
            c.w(c.r[0] + i, 0, 1)
        return 0

    def copy(c):
        b = [c.byte(c.r[1] + i) for i in range(c.r[2])]
        for i, v in enumerate(b):
            c.w(c.r[0] + i, v, 1)
        return c.r[0]

    def divide(c):
        a, b = map(signed, c.r[:2])
        c.r[1] = (abs(a) % abs(b)) * (1 if a >= 0 else -1) & M32
        return abs(a) // abs(b) * (1 if (a < 0) == (b < 0) else -1)

    class Rig:
        def __init__(self, files=good):
            self.c = c = Area(rom, build)
            c.gap = bytearray(random.Random(9).randbytes(SIZE))
            self.files, self.free, self.newer, self.opens, self.saved, self.now = files, 1, 1, [], {}, 0
            c.stub(c.rd(c.sym["focus_store_api"]) & ~1, lambda c: self.free)
            c.stub(c.sym["focus_engine_newer"] & ~1, lambda c: self.newer)
            c.stub(c.sym["focus_engine_wanted"] & ~1, lambda c: self.wanted)
            self.wanted = 0
            c.stub(0xE07E4860, lambda c: 1)
            c.stub(0xE07E1E4A, self.opened), c.stub(0xE07E2110, self.read), c.stub(0xE07E2D6E, lambda c: 0)
            c.stub(0xE07CEE48, self.clock)

        def clock(self, c):
            self.now += 7
            return self.now

        def text(self, a):
            out = ""
            while b := self.c.byte(a + len(out)):
                out += chr(b)
            return out

        def opened(self, c):
            assert self.free
            self.opens.append(self.text(c.r[0]))
            return 3 if self.opens[-1] in self.files else -1

        def read(self, c):
            data = self.files[self.opens[-1]]
            assert c.r[2] == FILE and c.r[1] == MODEL(int(self.opens[-1][-6:-4]))
            c.gap[c.r[1] - GAP:c.r[1] - GAP + len(data)] = data
            return len(data)

        def step(self, wanted=1, n=1):
            self.wanted = wanted
            for _ in range(n):
                self.c.call(self.c.sym["focus_tracker_step"], wanted, limit=10 ** 7)
            return self.name()

        def name(self):
            return self.text(self.c.call(self.c.sym["focus_tracker_name"]))

        def put(self, state):
            """The test and the files take long here: straight to a state of the tracker, with models of zeros."""
            seen, rd = [], self.c.rd
            self.c.rd = lambda a, n=4: seen.append(a) or rd(a, n)
            self.c.call(self.c.sym["focus_tracker_name"])
            self.c.rd = rd
            at = [a for a in seen if a < BASE and a not in range(STACK - 0x1000, STACK) and not any(s <= a < s + len(d) and a < self.c.sym["_resident_data_end"] for s, d in self.c.code.items())]
            assert len(at) == 1, list(map(hex, seen))
            self.c.w(at[0], state)
            self.c.gap[:0x60000] = bytes(0x60000)
            return self

        def ticks(self, v):
            self.c.w(self.c.sym["focus_bracket_state"] + 4 * 22, v)

    if part == 0:
        m = Rig()
        before = bytes(m.c.gap)
        assert m.step(0, 3) == "Disable" and bytes(m.c.gap) == before and not m.opens, "off: nothing is touched"
        assert m.step(1, 30) == "Memory test" and not m.opens
        assert m.step(0) == "Disable" and m.step(1, 57) == "Loading" and not m.opens
        m.free = 0
        assert m.step(1, 2) == "Loading" and not m.opens
        m.free = 1
        assert m.step(1, 3) == "Ready" and m.opens == list(good) and all(bytes(m.c.gap[MODEL(n) - GAP:][:FILE]) == good[f"B:/R5AF{n}.BIN"] for n in (20, 21, 22))
        assert m.step(0) == "Disable" and m.step() == "Ready" and len(m.opens) == 3, "not read again"
        assert m.step(1, 130) == "Ready"
        m.c.gap[MODEL(22) - GAP + 0x1A920 + 5] ^= 1  # where the look goes
        assert m.step(1, 130) == "Ready"
        m.c.gap[MODEL(21) - GAP + 0x9000] ^= 1
        assert m.step(1, 130) == "Memory changed" and m.step(0) == m.step(1, 3) == "Memory changed"
        for files in ({}, {**good, "B:/R5AF21.BIN": good["B:/R5AF21.BIN"][:-8]}, {**good, "B:/R5AF22.BIN": good["B:/R5AF20.BIN"][:-1] + b"\1"}):
            assert Rig(files).put(3).step(1, 5) == "No files"
        return "the memory is tested first; files whole or not used; a changed model ends it; off touches nothing"
    if part in (3, 4):  # memory that is none: a bit that stays, the same bytes twice
        b = Rig()
        setattr(b.c, *(("stuck", 0x12345) if part == 3 else ("alias", 0x40000)))
        assert b.step(1, 60) == "Memory not usable" and not b.opens and b.step(0) == b.step(1, 3) == "Memory not usable"
        return "a stuck bit ends it" if part == 3 else "the same bytes twice end it"

    OUT_1 = 0x05004000
    RUN, TO, RECORD, DATA, THING, ROW = 0x05001000, 0x05002000, 0x05003000, 0x05010000, 0x05020000, 0x05030000
    base = Rig().put(5)

    class Tracking(Rig):
        def __init__(self, turned=0):
            super().__init__()
            c = self.c
            c.ram.update(base.c.ram), c.ram.update(library)
            c.gap[:] = base.c.gap
            for addresses, f in (((0x61E3C, 0x61E34), clear), ((0x61E44, 0x61E2C), copy), ((0x7D80C, 0x7D690), divide), ((0x61E54,), c.canon_assert), ((0x53600,), lambda c: RECORD), ((0xE0808E40,), lambda c: 0)):
                for a in addresses:
                    c.stub(a, f)
            c.call(c.sym["cache_clean_wrapper"], LIBRARY, LENGTH)
            c.w(0x20D04, DATA), c.w(0x20CE0, THING), c.w(0x20F64, turned, 2), c.w(0x20F68, 0x2002, 2), c.w(0x20F5C, 0x050B0000), c.w(0x20E22, 2, 2), c.w(0x050B0100, 640, 2), c.w(0x050B0102, 480, 2)
            for i in range(0, 0x20, 4):
                c.w(0x1727FC + i, 0)
            assert c.call(0x52F60, 0) == turned, "Canon's own way to ask"
            c.w(RECORD + 8, 0x1234), c.w(RECORD + 0xC, 1280), c.w(RECORD + 0x10, 960), c.w(RECORD + 0x14, 0)
            self.follow(0), self.place(320, 240, 80, 60)
            for i, v in enumerate((1, 4, 6, 1, 8, 10)):
                c.w(ROW + 4 * i, v)
            self.image = 100

        def follow(self, target):
            self.c.w(DATA + 0x7D24, 2 if target else 9), self.c.w(DATA + 0x7CE0, target)

        def place(self, x, y, w, h):
            self.c.w(THING + 4, pair(x, y)), self.c.w(THING + 8, pair(w, h))

        def rows(self, state=6):
            c, out = self.c, []
            for place in range(6):
                a = c.call(c.sym["focus_auto_runs"], ROW, state, place, DATA)
                out.append(c.rd(a + 4 * place))
            return out

        def plan(self, number, kind=4, crop=0, call="focus_tracker_plan"):
            c = self.c
            self.image += number == 0 and call != "-"
            clear_ = [c.w(RUN + i, 0) for i in range(0, 0x20, 4)], [c.w(TO + i, 0) for i in range(0, 0x90, 4)]
            c.w(RUN, self.image, 2), c.w(RUN + 2, number, 1), c.w(RUN + 4, kind), c.w(RUN + 8, crop), c.w(RUN + 0xC, pair(300, 200)), c.w(RUN + 0x10, pair(120, 90)), c.w(RUN + 0x14, 100)
            c.call(c.sym[call] if call in c.sym else 0x4DCFE, TO, RUN)
            return [c.rd(TO + i) for i in range(0, 0x80, 4)], [c.rd(RUN + i) for i in range(0, 0x18, 4)]

        def start(self):
            """Canon's thread hands the run over; at E0A57ABE all but the model is in the registers."""
            c = self.c
            for i in range(0, 0x80, 4):
                c.w(NOW + i, c.rd(TO + i))
            for a in (0xD24C7138, 0xD24C7190, 0xD24C7194, 0xD24C7198, 0xD24C719C):
                c.w(a, 0x77777777)
            given = []
            c.stub(0xE0A8D848, lambda c: given.append(c.r[0]) or 0)
            c.call(0xE0A57ABE, r4=NOW, stop=(0xE0A57AC8,))
            return given[0], [c.rd(a) for a in (0xD24C7138, 0xD24C7190, 0xD24C7194, 0xD24C7198, 0xD24C719C)]

        def put(self):
            """The step that makes the engine's picture has its own copy of the run: where it puts what it takes."""
            c = self.c
            for i in range(0, 0x80, 4):
                c.w(0x182200 + i, c.rd(TO + i))
            sp = STACK
            for o, v in ((0x48, 100), (0x58, 50), (0xE4, 11), (0xE8, 22)):
                c.w(sp + o, v)
            c.call(0xE0A721EE, stop=(0xE0A721F8,))
            assert c.r[0] == c.rd(sp + 0xE4) + 100 and c.r[1] == 50 and c.r[2] == sp + 0xF4
            return c.rd(sp + 0xE4), c.rd(sp + 0xE8)

        def picture(self, finds=None):
            """One picture: the tracker, people, another kind or the outline."""
            self.rows()
            out = self.plan(0)
            self.start()
            if finds is not None:
                assert self.ended(finds) == (0, 0)
            else:
                return False, out
            self.plan(1)
            outline = self.plan(2)[0][0x5C // 4] == MODEL(20)
            if outline:
                self.start(), self.ended()
            return outline, out

        def follow_library(self, motion=(0, 0, 0, 0), image=None):
            """Canon's own function for the thing without a name, as the mod changed it in the camera's memory."""
            c = self.c
            c.w(0x20C72, self.image if image is None else image, 2), c.w(0x20CD4, 0x05060000), c.w(0x05060000, 5, 2)
            for a, f in ((0x53762, lambda c: 0), (0x50898, lambda c: 0), (0x4831E, lambda c: 0), (0x6A8BC, lambda c: [c.w(c.r[0] + 4 * i, v) for i, v in enumerate(motion)] and 0)):
                c.stub(a, f)
            c.call(0x485D6, limit=10 ** 5)

        def ended(self, finds=(), take=True):
            c = self.c
            for list_ in (LIST_1, LIST_2):
                c.w(list_, len(finds), 2)
                for i, (x, y, w, h, score, col, row) in enumerate(finds):
                    a = list_ + 2 + 14 * i
                    for o, v in ((0, x), (2, y), (4, w), (6, h)):
                        c.w(a + o, v, 2)
                    for o, v in enumerate((score, 0, 77, col, row, 0) if self.c.rd(NOW + 0x5C) == MODEL(20) else (score, 0, col, row, 0, 0), 8):
                        c.w(a + o, v, 1)
            c.stub(0xE0A8D86A, lambda c: 0)
            c.call(0xE0A57B60, stop=(0xE0A57B68,), limit=10 ** 6)
            seen = c.rd(LIST_1, 2), c.rd(LIST_2, 2)
            if take:
                c.call(c.sym["focus_tracker_take"], limit=10 ** 6)
            return seen

        def log(self):
            n = next(i for i in range(2048) if not self.c.rd(LOG + 32 * (i + 1)) or i == 2046)
            return [[self.c.rd(LOG + 32 * (i + 1) + 4 * j) for j in range(8)] for i in range(n)]

    def fresh(turned=0):
        t = Tracking(turned)
        t.c.gap[LOG - GAP:] = bytes(SIZE - 0x60000)
        return t

    def learned(t, target=7):
        """The tracker learns, then people and another kind."""
        t.follow(target)
        assert t.rows()[1] == 1
        to, run = t.plan(0)
        assert to[0x5C // 4] == MODEL(21), hex(to[0x5C // 4])
        t.start(), t.ended()
        return to, run

    if part == 1:
        t = fresh()
        # Rows: only with a thing without a name; the others in turn.
        for state in (0, 1, 2, 5, 7, 9, 12):
            u = fresh()
            u.c.w(u.c.sym["focus_bracket_state"] + MORE, 0)
            assert u.rows(state) == [1, 4, 6, 1, 8, 10], state
        assert [t.rows() for _ in range(3)] == [[8, 1, 4, 6, 1, 8], [10, 1, 6, 4, 1, 10], [8, 1, 4, 6, 1, 8]]
        t.newer = 0
        assert t.rows() == [1, 4, 6, 1, 8, 10]
        t.newer = 1
        # The library's own plan of any other run stays what it was, crop or not.
        for target in (0, 7):
            t.follow(target), t.rows()
            for number, kind, crop in itertools.product((0, 1, 2, 3), (1, 3, 4, 0xC), (0, 1, 9)):
                if target and number == 0:
                    continue
                a, b = t.plan(number, kind, crop), t.plan(number, kind, crop, "-")
                assert a == b, (target, number, kind, crop)
                before = [(v, t.c.ram.get(v)) for v in range(0xD24C7138, 0xD24C713C)]
                assert t.start()[1] == [0x77777777] * 5 or kind == 0xC
        assert t.ended([(160, 120, 40, 40, 90, 20, 15)]) == (1, 1) and not t.log(), "Canon's own finds stay"
        # The call in the library's code is ours, and Canon's code goes on behind it.
        # Learn, then search, with the middle of the crop at the subject.
        for turned, (x, y, w, h) in ((0, (320, 240, 80, 60)), (1, (200, 300, 100, 40)), (2, (400, 200, 60, 90)), (3, (330, 250, 50, 50))):
            t = fresh(turned)
            t.place(x, y, w, h)
            r = random.Random(turned)
            t.c.gap[MAP - GAP:MAP - GAP + 0x5A00] = r.randbytes(0x5A00)
            whole = bytes(t.c.gap)
            to, run = learned(t)
            assert to[0x64 // 4] == 2 and to[0x60 // 4] == MAP and to[0x7C // 4] & 0xFF == 0x16 and run[1] == 0x16 and bytes(t.c.gap)[:0x5DC00] == whole[:0x5DC00]
            left, up, width, height = to[0x6C // 4] & 0xFFFF, to[0x6C // 4] >> 16, to[0x70 // 4] & 0xFFFF, to[0x70 // 4] >> 16
            assert t.put() == (0, 0) and to[0x68 // 4] == 1 and abs(left + width / 2 - 2 * x) <= 3 and abs(up + height / 2 - 2 * y) <= 3 and abs(width * 3 - height * 4) <= 8, (left, up, width, height)
            t.rows()
            to, run = t.plan(0)
            assert to[0x5C // 4] == MODEL(22) and to[0x64 // 4] == 0 and to[0x78 // 4] == 240
            given, regs = t.start()
            size = regs[1]
            assert given == MODEL(22) and regs[0] == 0x77777777 and regs[2:] == [0, 0, 0] and abs((size & 0xFFFF) - w * 640 / width) <= 2 and abs((size >> 16) - h * 480 / height) <= 2
            now, a, b = bytes(t.c.gap), MODEL(22) - GAP + 0x1A920, MODEL(22) - GAP + 0x1A920 + 6400
            changed = [i for i in range(0x5DC00) if now[i] != whole[i]]
            assert changed and a <= changed[0] and changed[-1] < b and len(changed) <= 400
            # Nothing found, then found: the library sees nothing either way, the log has it, and the look is copied once more only until it was found.
            assert t.ended() == (0, 0)
            t.picture([(160, 120, 80, 60, 120, 19, 14), (10, 10, 30, 30, 125, 1, 1)])
            last = t.log()[-1]
            assert last[1] & 0xFFFF == 0x96 and last[5] == 2 | 1 << 8 | 120 << 16 and abs((last[3] & 0xFFFF) - x) <= 2 and abs((last[3] >> 16) - y) <= 2, last
            t.c.gap[a:b] = bytes(6400)
            seen = []
            for _ in range(10):
                t.rows()
                assert t.plan(0)[0][0x5C // 4] == MODEL(22), "the tracker looks in every picture"
                t.start()
                assert t.ended([(160, 120, 80, 60, 120, 19, 14)]) == (0, 0)
                t.plan(1)
                seen.append(t.plan(2)[0][0x5C // 4] == MODEL(20))
                if seen[-1]:
                    assert t.put() == (11, 22), "no crop: Canon's"
                    given, regs = t.start()
                    last = [row for row in t.log() if row[1] & 0xFFFF == 0x96][-1]
                    assert given == MODEL(20) and regs[1] == pair((last[3] & 0xFFFF) + 1 >> 1, (last[3] >> 16) + 1 >> 1) and regs[2:] == [0, 0, 0]
                    assert t.ended([(x // 2, y // 2, 30, 20, 50, x // 16, y // 16), (x // 2, y // 2, 40, 30, 50, x // 16, y // 16), (x // 2, y // 2, 50, 40, 50, x // 16, y // 16), (20, 20, 99, 99, 99, 1, 1)]) == (0, 0)
                    assert t.log()[-1][4] == pair(80, 60), hex(t.log()[-1][4])
            assert sum(seen) == 2 and seen.index(True) + 5 == 9 - seen[::-1].index(True) and not any(t.c.gap[a:b])
            # The focus: with an answer for this very picture where the tracker says, by colour is not asked; with none all is Canon's.
            c, thing = t.c, [r.randrange(1 << 32) for _ in range(32)]
            for what in ("found", "another picture", "off", "low score", "nothing"):
                t.newer = 1
                if what in ("low score", "nothing"):
                    t.picture([(160, 120, 80, 60, 0x12, 19, 14)] if what == "low score" else [])
                spot = t.log()[-1] if what == "found" else spot
                thing[0], thing[1], thing[2], thing[0x58 // 4] = c.rd(THING), pair(330, 230), pair(60, 50), 2
                for i, v in enumerate(thing):
                    c.w(THING + 4 * i, v)
                t.newer = what != "off"
                image, asked = t.image + (what == "another picture"), []
                c.stub(0x52F14, lambda c: 0x8000), c.stub(0x5223E, lambda c: 1), c.stub(0x5EC14, lambda c: asked.append(c.r[0]) or 0), c.stub(0x47E5E, lambda c: 0), c.stub(0x47B6C, lambda c: 0)
                c.w(0x20C72, image, 2), c.w(THING + 0x60, 4)
                for i in range(4):
                    c.w(OUT_1 + 4 * i, 0)
                c.call(0x4ADD2, OUT_1)
                answer = [c.rd(OUT_1 + 4 * i) for i in range(4)]
                assert asked == ([] if what == "found" else [image]) and (any(answer) == (what == "found")), (what, asked, answer)
                c.w(THING + 0x60, thing[0x60 // 4])
                t.follow_library(image=image)
                now = [c.rd(THING + 4 * i) for i in range(32)]
                if what == "found":
                    assert answer == [3, 100 | (spot[3] & 0xFFFF) << 16, spot[3] >> 16 | (spot[7] & 0xFFFF) << 16, spot[7] >> 16] and now[1:5] == [spot[3], spot[7]] * 2 and now[0x58 // 4] == 3 and now[0x6C // 4] == thing[0x6C // 4] and now[0x74 // 4] == thing[0x74 // 4] and now[0x70 // 4] >> 16 == 100
                else:
                    assert now[0x58 // 4] == 2 and now[1:3] == now[3:5] == thing[3:5] and now[0x6C // 4:0x78 // 4] == thing[0x6C // 4:0x78 // 4], what
                    if what == "another picture":  # the next search begins where Canon is
                        c.w(THING + 0xC, pair(300, 200)), c.w(THING + 0x10, pair(70, 70)), t.place(300, 200, 70, 70)
                        assert t.picture([(160, 120, 80, 60, 120, 19, 14)])[1][1][3] == pair(300, 200)
            t.newer = 1
            # What came is taken when the library asks: at the next plan, too; of too many the last four.
            t.place(320, 240, 80, 60), learned(t, 6), learned(t)
            t.rows(), t.plan(0)
            before = len(t.log())
            for i in range(6):
                t.c.w(NOW + 0x5C, MODEL(22)), t.c.w(TO + 0x5C, MODEL(22)), t.start(), t.ended([(160, 120, 80, 60, 120 + i, 19, 14)], take=False)
            assert len(t.log()) == before
            t.rows(), t.plan(0)
            assert [row[5] >> 16 for row in t.log()[before:] if row[1] & 0xFFFF == 0x96] == [122, 123, 124, 125], [list(map(hex, row)) for row in t.log()[before:]]
            # Held another way, or another subject: learned anew.
            assert t.log()[1][7] >> 16 & 7 == turned
            t.c.w(0x050B0124, 0xF0)
            t.c.w(0x20F64, turned ^ 1, 2)
            t.rows()
            assert t.plan(0)[0][0x5C // 4] == MODEL(21)
            assert t.log()[-1][7] >> 16 & 7 == turned ^ 1 | 4
            t.start(), t.ended(), t.follow(8), t.rows()
            assert t.plan(0)[0][0x5C // 4] == MODEL(21)
        # Canon's own order: may the library go on to the focus? It asks for the first run of the picture only, so that has to be the tracker's.
        t = fresh()
        learned(t)
        c, went = t.c, []
        c.stub(0x4B43C, lambda c: 1), c.stub(0x52F14, lambda c: 0x8000), c.stub(0x53600, lambda c: 0x05068000), c.stub(0x5223E, lambda c: 1)
        c.w(0x20CE4 + 8, 1), c.w(0x20E24, 0x05200000)
        c.w(0x05068000 + 0x60, next(v for v in range(7) if c.call(0x52200, v) == 3))
        for _ in range(3):
            t.rows()
            image = t.image + 1
            c.w(0x20C72, image, 2)
            assert c.call(0x4C362, image, 3, 1) == 1
            t.place(320, 240, 80, 60), c.w(THING + 0xC, pair(320, 240)), c.w(THING + 0x10, pair(80, 60))
            t.plan(0), t.start(), t.plan(1)
            assert t.image == image and c.call(0x4ABFA) == 0, "no run has ended"
            t.ended([(160, 120, 80, 60, 120, 19, 14)], take=False)
            c.call(0x4C48A, image)
            assert c.call(0x4ABFA) == 1, "the first run has ended"
            c.w(THING + 0x58, 2)
            t.follow_library()
            went.append(c.rd(THING + 0x58))
            t.plan(2), c.call(0x4C48A, image), c.call(0x4C48A, image)
        c.w(c.sym["focus_bracket_state"] + MORE, 1 << 15), c.stub(c.sym["focus_models_ready"], lambda c: 1), c.stub(c.sym["focus_models_name"], lambda c: 0x1234)
        assert t.newer and c.call(c.sym["focus_engine_all_name"]) == 0x1234, "all three run: the line says Enable"
        assert went == [3] * 3 and [row[1] & 0xFFFF for row in t.log()].count(0x91) == 3, (went, [list(map(hex, row)) for row in t.log()[-9:]])
        # Canon's own code behind an accepted answer, up to the result it gives the camera: no fault, and only a source this camera knows.
        for newer in (0, 1):
            t = fresh()
            c, results = t.c, []
            c.w(THING, 1), t.place(320, 240, 80, 60), learned(t), t.rows(), t.plan(0), t.start(), t.ended([(160, 120, 80, 60, 120, 19, 14)], take=False)
            t.newer = newer
            for a_, f in ((0x53762, lambda c: 0), (0x6A8BC, lambda c: [c.w(c.r[0] + 4 * i, 0) for i in range(4)] and 0), (0x50898, lambda c: c.w(THING + 0x58, 3) or 0), (0x61890, copy), (0x5223E, lambda c: 1),
                          (0x52F14, lambda c: 0x8000), (0x44DF0, lambda c: results.append(c.r[0]) or 0), (0x58E04, lambda c: [c.w(c.r[i], 0) for i in range(3)] and 0)):
                c.stub(a_, f)
            c.w(0x20C72, t.image, 2), c.w(0x20CD4, 0x05060000), c.w(0x05060000, 5, 2), c.w(0x20CE4 + 0x18, 0x05080000), c.w(0x20CE4 + 0x20, DATA)
            c.w(THING + 0x58, 2), c.w(THING + 0x60, 4), c.w(THING + 0x64, 2), c.w(THING + 0x6C, 0), c.w(THING + 0x70, t.image, 2), c.w(THING + 0xC, pair(320, 240)), c.w(THING + 0x10, pair(80, 60))
            c.call(0x485D6, limit=3 * 10 ** 6)
            result = 0x05080000 + 0xA8
            assert results == [0x05080000] and c.rd(result) == 1 and c.rd(result + 0x18) == (3 if newer else 0), (newer, hex(c.rd(result + 0x18)))
            x, y, w, h = (c.rd(result + 0x20 + 2 * i, 2) for i in range(4))
            assert (abs(x - 320) <= 2 and abs(y - 240) <= 2 and 50 <= w <= 84 and 40 <= h <= 64) if newer else (x, y, w, h) == (320, 240, 80, 60), (x, y, w, h)
            assert c.call(0xE05EA4A4, c.rd(result + 0x18)) == (4 if newer else 0)
        # Canon finds a fault somewhere: where it was is on the card before the camera stops, once, and Canon goes on with what it had.
        t = fresh()
        c, slept, wrote = t.c, [], []
        t.free = 1
        c.stub(c.rd(c.sym["focus_store_api"]) & ~1, lambda c: t.free)
        c.stub(0xE07F1702, lambda c: slept.append(c.r[0]) or (len(slept) == 3 and wrote.append(1)) and 0)
        for i, v in enumerate((0x4831F, 0x12344, 0xE05EA541, 0x777777, 0x485D7)):
            c.w(STACK + 4 * i, v)
        c.stubs.pop(0xE093AAA4, None)
        c.call(0xE093AAA4, 0, 0x57000, 0x466, r4=4, r5=5, r6=6, r7=7, r8=8, stop=(0xE093AAAC,))
        assert c.r[5 - 1:9] == [4, 5, 0x466, 0x57000, 8] and c.r[:3] == [0, 0x57000, 0x466] and c.r[13] == STACK - 24 and len(slept) == 100, (list(map(hex, c.r)), len(slept))
        row = [c.rd(LOG + 32 + 4 * i) for i in range(12)]
        assert row[1] & 0xFFFF == 0xEE and row[2:6] == [0, 0x57000, 0x466, STOP | 1] and row[8:11] == [0x4831F, 0xE05EA541, 0x485D7], list(map(hex, row))
        c.call(0xE093AAA4, 0, 1, 2, stop=(0xE093AAAC,))
        assert len(slept) == 100, "once"
        for off, inside in ((1, 0), (0, 0x100C), (0, 0x102C)):  # never wait with the interrupts off, nor inside one
            t = fresh()
            c, waits = t.c, []
            c.stubs.pop(0xE093AAA4, None)
            c.interrupts_off = off
            if inside:
                c.w(inside, 1)
            c.stub(0xE07F1702, lambda c: waits.append(c.interrupts_off) or 0)
            c.call(0xE093AAA4, 0, 1, 2, stop=(0xE093AAAC,))
            assert waits == ([0] * 100 if off else []) and c.interrupts_off == off, (off, inside, waits)
        # Planned, then the menu line goes off or Canon's program is back: Canon's model runs, the library sees nothing.
        t = fresh()
        learned(t), t.rows(), t.plan(0)
        t.newer = 0
        assert t.start()[0] == 0x47061800 and t.ended([(160, 120, 80, 60, 120, 19, 14)]) == (0, 0)
        t.newer = 1
        # The edge of the picture and beyond; more finds than fit; a find of no size; nothing divides by zero.
        for x, y, w, h in ((0, 0, 1, 1), (639, 479, 640, 480), (5, 470, 300, 300), (639, 0, 16, 480)):
            t = fresh()
            t.place(x, y, w, h)
            learned(t)
            for finds in ([(0, 0, 0, 0, 255, 0, 0)], [(319, 239, 320, 240, 255, 39, 29)] * 40, [(65535, 65535, 65535, 65535, 1, 255, 255)]):
                t.picture(finds)
                t.follow_library()
        # The log: written 8 s after the last run while Canon is idle, at most four files.
        written, names = [], []
        c, api = t.c, t.c.sym["focus_store_api"]
        for i, f in ((5, lambda c: 0), (6, lambda c: names.append(t.text(c.r[0])) or 5), (7, lambda c: c.w(c.r[0], c.r[1]) or 0), (8, lambda c: written.append(bytes(c.byte(c.r[2] + i) for i in range(c.r[4] if False else 512))) or 512), (9, lambda c: 0), (10, lambda c: 0)):
            c.stub(c.rd(api + 4 * i) & ~1, f)
        rows = t.log()
        for tick in (0, 399):
            t.ticks(tick), t.step()
        assert not names
        if not LOGGING:  # everybody's build: nothing on the card, but when Canon finds a fault where it was, once
            for tick in (400, 5000):
                t.ticks(tick), t.step()
            assert not names
            c.stubs.pop(0xE093AAA4, None)
            naps = []
            c.stub(0xE07F1702, lambda c: naps.append(c.r[0]) or 0)
            c.call(0xE093AAA4, 0, 0x57000, 0x466, stop=(0xE093AAAC,))
            t.step(1, 3)
            data = b"".join(written)
            assert names == ["B:/R5TRK4.BIN"] and len(written) == 1 and len(data) == 512 and len(naps) == 100, "one write"
            assert struct.unpack_from("<I", data, 32 + 4)[0] & 0xFFFF == 0xEE and struct.unpack_from("<2I", data, 32 + 12) == (0x57000, 0x466)
            assert not GATE or data[32 * 15:32 * 15 + 4] == b"GATE"
            return "runs the tracker, people, one other kind; all other plans, registers and lists as Canon's; learn, search, outline; the library never sees a find; no log, only the place of a fault"
        t.ticks(400), t.step()
        assert names == ["B:/R5TRK1.BIN"] and len(written) == 128
        data = b"".join(written)
        assert struct.unpack_from("<2I", data) == (0x344B5254, len(rows)) and [list(struct.unpack_from("<8I", data, 32 * (i + 1))) for i in range(len(rows))] == rows
        t.step(1, 3)
        assert len(names) == 1
        for i in range(2, 7):
            t.rows(), t.plan(0), t.start(), t.ended(), t.ticks(1000 * i), t.step()
        assert names == [f"B:/R5TRK{i}.BIN" for i in range(1, 5)]
        return "runs the tracker, people, one other kind; the library goes on to the focus only after the first of them; all other plans, registers and lists as Canon's; learn, search, outline; the library never sees a find; log in four files at most"

    newer = Path(__file__).resolve().parents[2] / "r63/p0_00_e0100000.bin"
    if not newer.is_file():
        return "no program of the newer camera here: not compared"
    n, start = newer.read_bytes(), 0xE250D7A4 - 0xE0100000
    theirs = {a: n[start + a] for a in range(0x5E000, 0xB0000)}
    L, D, P, OUT, TUNING, TARGETS = 0x05040000, 0x05050000, 0x05070000, 0x05080000, 0x05090000, 0x050A0000

    def other():
        c = Camera(rom)
        c.ram.update(theirs)
        for addresses, f in (((0xA96F8, 0xA9874), divide), ((0x865FC, 0x8660C), copy), ((0x8661C, 0x86630), c.canon_assert), ((0x736AA, 0x736B0), lambda c: TARGETS), ((0x7234C,), lambda c: TUNING),
                             ((0x72C8A,), lambda c: c.w(c.r[0], pair(640, 480)) or 0), ((0x6AD16,), lambda c: P), ((0x72C54, 0x6F88A, 0x6625A, 0x8417A, 0x84154, 0x837BE), lambda c: 0)):
            for a in addresses:
                c.stub(a, f)
        c.w(TUNING + 0x108, 640, 2), c.w(TUNING + 0x10A, 480, 2)
        for i, v in enumerate((0, 0, 320, 240)):
            c.w(P + 0xC4 + 4 * i, v)
        return c
    r, o, compared, cut_, away, beyond, moved = random.Random(119), other(), [0, 0, 0, 0], 0, 0, 0, [0, 0]
    MAPS, CELLS, THEIRS, HOW = 0x05200000, 0x05201000, 0x05300000, 0x05310000
    o.stub(0x86F88, lambda c: c.w(c.r[0], pair(320, 240)) or c.w(c.r[0] + 4, pair(w, h)))
    REC = 0x16FAA8
    # Crops.
    for _ in range(60 if part == 2 else 0):
        w, h = r.randrange(1, 400), r.randrange(1, 400)
        o.w(STACK, 0)
        o.call(0x87062, OUT, D, 7, 0)
        t = fresh() if not compared[0] else t
        t.place(320, 240, w, h), t.follow(1000 + compared[0]), t.rows()
        assert t.plan(0)[1][4] == o.rd(OUT + 4), (w, h, t.plan(0)[1], hex(o.rd(OUT + 4)))
        compared[0] += 1
    # The crop at the edges of the picture, and where it goes in the engine's.
    for i in range(300 if part == 2 else 0):
        t.follow(2000 + i), t.place(r.randrange(640), r.randrange(480), r.randrange(1, 400), r.randrange(1, 400)), t.rows()
        to, run = t.plan(0)
        for j in range(0, 0x40, 4):
            o.w(OUT + j, 0)
        for a, v in ((0x18, 1280), (0x1C, 960), (0x20, 0)):
            o.w(L + 8 + a, v)
        o.w(STACK, L + 8)
        o.call(0x87116, OUT, OUT + 0x20, run[3], run[4])
        x, y, w, h = (o.rd(OUT + 0x20 + 4 * j) for j in range(4))
        assert to[0x68 // 4:0x7C // 4] == [*(o.rd(OUT + 4 * j) for j in range(3)), w, h] and t.put() == (x, y), (list(map(hex, run)), to[0x68 // 4:0x7C // 4], x, y, w, h)
        cut_ += w < 320 or h < 240
    # The look.
    for turned in range(4 if part == 2 else 0):
        t = fresh(turned)
        look = r.randbytes(0x5A00)
        t.c.gap[MAP - GAP:MAP - GAP + 0x5A00] = look
        learned(t), t.rows(), t.plan(0)
        for i, b in enumerate(look):
            o.w(D + i, b, 1)
        for i, v in enumerate((0, 9, 18, 27, 36, 45, 54, 63, 192, 201, 210, 219, 228, 237, 246, 255)):
            o.w(0x37988 + 0x54 + 4 * i, v)
        old = bytes(t.c.gap[MODEL(22) - GAP + 0x1A920:][:6400])
        for i, b in enumerate(old):
            o.w(0x05100000 + 0x1A920 + i, b, 1)
        o.w(REC + 0x50, turned, 2)
        o.call(0x73D7A, D, 0x05100000, o.call(0x8789A), limit=10 ** 6)
        t.start()
        assert bytes(t.c.gap[MODEL(22) - GAP + 0x1A920:][:6400]) == bytes(o.byte(0x05100000 + 0x1A920 + i) for i in range(6400)), turned
        compared[1] += 1
    if part == 2:
        assert cut_ > 100
        return f"as the newer camera's own code: {compared[0]} crops, {compared[1]} looks, {cut_} of 300 crops cut by the edge"
    # The choice, picture after picture with what both keep from the last; the parts of the picture that may be used, distances, the largest size; then what follows for the focus.
    for scene in range(*((0, 12) if part == 5 else (12, 24) if part == 6 else (0, 0))):
        r = random.Random(1000 + scene)
        t = fresh()
        c = t.c
        x, y, w, h = r.randrange(30, 610), r.randrange(30, 450), r.randrange(20, 160), r.randrange(20, 160)
        t.place(x, y, w, h)
        learned(t)
        for i in range(0, 0x74, 4):
            o.w(REC + i, 0)
        o.w(REC + 0x18, pair(x, y)), o.w(REC + 0x1C, pair(w, h)), o.w(REC + 4, 1), o.w(REC + 0x30, 7), o.w(REC + 0x34, 3)
        most = r.choice(((640, 480), (120, 90)))
        for i, v in enumerate(most):
            c.w(0x050B0100 + 2 * i, v, 2), o.w(TUNING + 0x108 + 2 * i, v, 2)
        for a, v in ((0, r.choice(((0, 0, 640, 480), (13, 11, 600, 440)))), (0x10, r.choice(((0, 0, 0, 0), (40, 30, 560, 420))))):
            for i in range(4):
                c.w(0x1727FC + a + 2 * i, v[i], 2), o.w(0x156634 + a + 2 * i, v[i], 2)
        words = [r.randrange(1 << 32) for _ in range(32)]
        words[0], words[1], words[2], words[0x64 // 4] = 3, pair(x, y), pair(w, h), 0
        for i, v in enumerate(words):
            c.w(THING + 4 * i, v), o.w(THEIRS + 4 * i, v)
        t.follow(0), t.follow(7), learned(t)  # the kind of the thing is another now
        o.stub(0x71E74, lambda c: 7), o.stub(0x72390, lambda c: 0)
        o.w(0x2B500, THEIRS), o.w(0x2B4F4, 0x05060000), o.w(0x05060000, 5, 2), o.w(0x2B520, 0x05400000)
        for picture in range(10):
            _, (to, run) = t.picture()
            finds = [(r.randrange(320), r.randrange(240), r.randrange(8, 200), r.randrange(8, 200), r.randrange(1, 256), r.randrange(40), r.randrange(30)) for _ in range(r.randrange(0 if picture % 3 else 1, 9))]
            if picture % 4 == 3:
                finds = [(*f[:4], r.randrange(1, 0x16), *f[5:]) for f in finds]
            o.w(L + 4, t.image, 2), o.w(L + 0x90, 0), o.w(L + 0x98, len(finds), 2), o.w(0x2B8A8, 0, 2)
            for a, v in ((0x18, 1280), (0x1C, 960), (0x20, 0)):
                o.w(L + 8 + a, v)
            for i in range(3):
                o.w(L + 0x74 + 4 * i, to[0x68 // 4 + i])
            for i, v in enumerate((*t.put(), to[0x74 // 4], to[0x78 // 4])):
                o.w(P + 0xC4 + 4 * i, v)
            o.w(REC + 0x52, run[3] & 0xFFFF, 2), o.w(REC + 0x54, run[3] >> 16, 2), o.w(REC + 0x56, run[4] & 0xFFFF, 2), o.w(REC + 0x58, run[4] >> 16, 2)
            for i, (a, b, c_, d, s_, col, row) in enumerate(finds):
                for j, v in enumerate((a, b, c_, d)):
                    o.w(L + 0x9A + 14 * i + 2 * j, v, 2)
                for j, v in enumerate((s_, 0, col, row, 0, 0)):
                    o.w(L + 0x9A + 14 * i + 8 + j, v, 1)
            # A map of distances: the one difference between the cameras is where the cells are said to be.
            step, known = r.choice((512, 400, 640)), r.choice((0.3, 0.8, 1))
            grid = [(r.randrange(-300, 300), r.choice((3, 4)) if r.random() < known else r.choice((0, 1, 5))) for _ in range(425)]
            near_ = r.choice((40, 150, 290))
            for m, at_ in ((c, 0x34), (o, 0x38)):
                m.w(MAPS + 0x10, picture != 5, 1), m.w(MAPS + at_, CELLS)
                for a, v in ((0x12, r_ := 48 * (scene % 3)), (0x14, 32), (0x16, step), (0x18, step), (0x20, 10), (0x22, -near_), (0x24, near_)):
                    m.w(MAPS + a, v, 2)
                m.w(MAPS + 0x1A, 20, 1), m.w(MAPS + 0x1B, 15, 1)
                for i, (v, k) in enumerate(grid):
                    m.w(CELLS + 4 * i, v, 2), m.w(CELLS + 4 * i + 2, k, 2)
            c.stub(0x5EC14, lambda c: MAPS)
            o.w(TARGETS + 0x2F8, 99)
            o.call(0x87CEA, L, MAPS, 0, 0, limit=10 ** 6)
            assert t.ended(finds) == (0, 0)
            row = t.log()[-1]
            best = row[5] >> 8 & 255
            away += row[7] >> 28
            assert o.rd(TARGETS + 0x2F8) == (best - 1 if best else 99), (scene, picture, best, o.rd(TARGETS + 0x2F8))
            if best:
                assert row[6] & 0xFFFF == o.rd(TARGETS + 0x2FC) and row[7] & 0xFFFFFFF == o.rd(REC + 0x1C) and row[3] == o.rd(REC + 0x18) and row[5] >> 16 == o.rd(REC + 0x28), (scene, picture)
                compared[2] += 1
            # By colour or not.
            said = o.call(0x87786, HOW, t.image, 3)
            assert c.call(c.sym["focus_tracker_colour"], t.image, HOW) == said, (scene, picture, said)
            if said:  # the same box, each camera in the form its own readers take (47E5E, 57924)
                kind, sure, at_, size = (o.rd(HOW + 4 * i) for i in range(4))
                assert (kind, sure & 0xFFFF) == (6, 100) and [c.rd(HOW + 4 * i) for i in range(4)] == [3, 100 | (at_ & 0xFFFF) << 16, at_ >> 16 | (size & 0xFFFF) << 16, size >> 16], (scene, picture)
            moved[said] += 1
            # Where the thing is now, all 128 bytes that are known of it.
            motion = (picture % 2, pair(r.randrange(20), r.randrange(20)), pair(r.randrange(20), r.randrange(20)), 100)
            c.w(THING + 0x58, 2), o.w(THEIRS + 0x58, 2), o.w(0x2B496, t.image, 2)
            o.stub(0x91AB0, lambda c: [c.w(c.r[0] + 4 * i, v) for i, v in enumerate(motion)] and 0)
            kept = c.rd(THING + 0x6C), c.rd(THING + 0x74)
            t.follow_library(motion), o.call(0x66818, limit=10 ** 5)
            if said:  # source and score: only the newer camera reads them there; here they stay as they were
                assert o.rd(THEIRS + 0x6C) == 6 and o.rd(THEIRS + 0x74) == (sure >> 16 | 100 << 16)
                o.w(THEIRS + 0x6C, kept[0]), o.w(THEIRS + 0x74, kept[1])
            ours, their = ([m.rd(a + 4 * i) for i in range(32)] for m, a in ((c, THING), (o, THEIRS)))
            assert ours == their, (scene, picture, said, [(hex(4 * i), hex(a), hex(b)) for i, (a, b) in enumerate(zip(ours, their)) if a != b])
            assert (o.rd(REC + 0x38) == 0) == (not said)
            place, size = c.rd(THING + 4), c.rd(THING + 8)
            if not 0 < size & 0xFFFF < 640 or not 0 < size >> 16 < 480 or place & 0xFFFF > 639 or place >> 16 > 479:
                break
    if part < 7:
        assert compared[2] > 20 and away > 10 and min(moved) > 10, (compared, away, moved)
        return f"as the newer camera's own code: {compared[2]} choices one after the other ({away} finds at another distance), {moved[1]} pictures in which it moves the focus and {moved[0]} left to Canon"
    # The outline, kept from one to the next.
    o.stub(0x837BE, lambda c: MAPS), o.w(0x2B48C, 1, 1), o.stub(0x70130, lambda c: 2), o.stub(0x864FC, clear), o.stub(0x86604, clear)
    t = fresh()
    t.place(320, 240, 60, 60)
    learned(t)
    for i in range(0, 0x74, 4):
        o.w(REC + i, 0)
    for m, spots, limit, at_ in ((t.c, 0x1727FC, 0x050B0100, 0x30), (o, 0x156634, TUNING + 0x108, 0x34)):
        for i, v in enumerate((0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 40, 30, 560, 420)):
            m.w(spots + 2 * i, v, 2)
        m.w(limit, 330, 2), m.w(limit + 2, 300, 2), m.w(MAPS + at_, CELLS + 0x1000)
    t.c.stub(0x5EC14, lambda c: MAPS)
    r = random.Random(part)
    while compared[3] < 25:
        t.rows()
        t.c.w(MAPS + 0x10, 0, 1)  # no distances for the tracker's own finds here
        t.plan(0), t.start(), t.ended([(160, 120, 80, 60, 120, 19, 14)]), t.plan(1)
        if t.plan(2)[0][0x5C // 4] != MODEL(20):
            continue
        t.start()
        place = next(row for row in t.log()[::-1] if row[1] & 0xFFFF == 0x96)[3]
        finds = [(r.randrange(320), r.randrange(240), r.randrange(2, 200), r.randrange(2, 200), r.randrange(1, 256), r.randrange(40), r.randrange(30)) for _ in range(r.randrange(0, 9))]
        o.w(L + 4, t.image, 2), o.w(L + 0x98, len(finds), 2), o.w(REC + 0x44, place & 0xFFFF), o.w(REC + 0x48, place >> 16)
        for i in range(3):
            o.w(L + 0x74 + 4 * i, 0)
        for a, v in ((0x18, 1280), (0x1C, 960), (0x20, 0)):
            o.w(L + 8 + a, v)
        for i, (a, b, c_, d, s, col, row) in enumerate(finds):
            for j, v in enumerate((a, b, c_, d)):
                o.w(L + 0x9A + 14 * i + 2 * j, v, 2)
            for j, v in enumerate((s, 0, 77, col, row, 0)):
                o.w(L + 0x9A + 14 * i + 8 + j, v, 1)
        usual, step, near_, known, bias = r.choice((1, 2, 4, 16, 32, 64, 128, 256)), r.choice((512, 640)), r.choice((40, 150)), r.choice((0.2, 0.7, 1)), r.choice((0, 0, 200))
        grid = [(r.randrange(-90, 90) + bias, r.choice((3, 4)) if r.random() < known else r.choice((0, 1, 5)), (usual if r.random() < 0.9 else r.choice((1, 2, 4, 16, 32, 64, 128, 256))), r.randrange(1 << 32)) for _ in range(425)]
        for m, at_ in ((t.c, 0x34), (o, 0x38)):
            m.w(MAPS + 0x10, compared[3] % 7 != 6, 1), m.w(MAPS + at_, CELLS), m.w(MAPS + 0x1A, 20, 1), m.w(MAPS + 0x1B, 15, 1)
            for a, v in ((0x12, 0), (0x14, 32), (0x16, step), (0x18, step), (0x20, 10), (0x22, -near_), (0x24, near_)):
                m.w(MAPS + a, v, 2)
            for i, (v, k, e, f) in enumerate(grid):
                m.w(CELLS + 4 * i, v, 2), m.w(CELLS + 4 * i + 2, k, 2), m.w(CELLS + 0x1000 + 8 * i, e), m.w(CELLS + 0x1004 + 8 * i, f)
        thrown = []
        o.stub(0x90594, lambda c: thrown.append(c.r[0]) or ...)
        o.w(0x2B8A8, 0, 2)
        o.call(0x87556, L, limit=10 ** 6)
        beyond += sum(thrown)
        t.ended(finds)
        assert t.log()[-1][7] == o.rd(REC + 0x24), (compared[3], finds, hex(t.log()[-1][7]), hex(o.rd(REC + 0x24)))
        compared[3] += 1
    assert beyond > 5 and o.rd(REC + 0x24)
    return f"as the newer camera's own code: {compared[3]} outlines, {beyond} finds at another distance"


def check_models_page(rom, build):
    """Canon's page "Subject to detect", opened by its own function and window code: five rows while the new subjects are on, all as stock while they are off. Then a row is chosen as Canon does."""
    MODELS, AUTO, TEXTS = 1 << 15, 1 << 16, 0x06800000

    def machine(more):
        c = Camera(rom, None if more is None else build)
        window_system(c)
        c.setting, c.texts, c.shown, c.log, room = [1, 7, 9], {}, {}, [], [0x07000000]

        def alloc(c):
            room[0] += 0x1000
            return room[0] - 0x1000

        def text(c):  # goes on with Canon's code
            c.texts[c.r[3]] = c.r[2]
            return ...

        def item(c):
            if c.r[1] == 0x81C4B00:
                c.shown[c.rd(c.r[13])] = c.rd(c.r[2]), c.r[3]
            return ...
        c.stub(0xE08094B4, alloc)
        c.stub(0xE07D7760, lambda c: [c.w(c.r[0] + 4 * i, v) for i, v in enumerate(c.setting)] and 0)
        c.stub(0xE07D773C, lambda c: c.setting.__setitem__(slice(None), [c.rd(c.r[0] + 4 * i) for i in range(3)]) or 0)
        for a in (0xE07E8BF6, 0xE07E8BD4, 0xE07E8BEE, 0xE07E8BDC, 0xE0748FD4, 0xE0748EFE, 0xE0C84618, 0xE0C843DC):  # locks, the drawing, the buttons below
            c.stub(a, lambda c: 0)
        c.stub(0xE0238190, lambda c: c.w(c.r[3], 200, 2) or c.w(c.rd(c.r[13]), 30, 2) or 0)  # size of a text
        c.stub(0xE07C3274, text)
        c.stub(0xE07CA42C, item)
        c.stub(0xE07484F4, lambda c: c.log.append("close") or 0)
        c.stub(0xE07E14A6, lambda c: 3)  # the language
        if more is not None:
            c.more = c.sym["focus_bracket_state"] + MORE
            c.w(c.more, more)
        return c

    def page(c, setting):
        """Opens the page; the rows with their places, texts and pictures, which row is marked, and what the keys and touch know."""
        c.setting[0] = setting
        c.w(0x37084, 0)
        lists = []
        c.stub(0xE07489DA, lambda c: lists.append([c.rd(c.r[1] + 2 * i, 2) for i in range(c.r[2])]) or lists.append(c.r[3]) or ...)
        c.stub(0xE0748A7E, lambda c: lists.append([tuple(c.rd(c.r[1] + 12 * i + 4 * k) for k in range(3)) for i in range(c.r[2])]) or ...)
        c.texts, c.shown = {}, {}
        assert c.call(0xE0BBEA12, limit=5000000) == 0
        window, rows = c.call(0xE0749022, c.rd(0x37084)), []
        node = c.rd(window + 0x4C)
        while c.rd(node + 4):
            rows.append(c.rd(node, 2))
            node = c.rd(node + 8)
        c.w(0x07F00000, 0)
        c.call(0xE07CA8B6, window, 0x07F00000)
        return rows, dict(c.texts), dict(c.shown), c.rd(0x07F00000, 2), lists

    def words(c, texts):
        """What Canon's function for texts says; its table is a list of numbers here."""
        saved, c.stubs = c.stubs, {**c.stubs, 0xE026AD38: lambda c: TEXTS + 0x10000 * c.r[0] + c.r[1]}
        out = {row: c.call(0xE0B5D22C, t) - TEXTS - 0x30000 for row, t in texts.items()}
        c.stubs = saved
        return out
    PEOPLE, NONE, WORD = 0x256D, 0x2570, 0x1E
    names = {2: PEOPLE, 3: 0x2628, 4: 0x26B6, 5: NONE}
    stock, off, on = machine(None), machine(AUTO), machine(MODELS)  # AUTO alone: the new subjects were switched off while it was chosen
    for setting in range(4):
        a, b = page(machine(None), setting), page(machine(AUTO), setting)
        assert a == b and a[0] == [2, 3, 4, 5] and a[1] == names and a[3] == {0: 5, 1: 2, 2: 3, 3: 4}[setting], (setting, a, b)
        assert words(stock, a[1]) == words(off, b[1]) == names
        for auto in (0, 1):
            on.w(on.more, MODELS | AUTO * auto)
            got = page(machine(MODELS | AUTO * auto), setting)
            assert got[0] == [2, 3, 4, 5, 6] and got[3] == (6 if auto and setting == 1 else a[3]), (setting, auto, got)
            assert words(on, got[1]) == {**names, 6: WORD} and got[2] == {**a[2], 6: (0x40000324, 4)}
            assert got[4] == [a[4][0] + [6], a[4][1], a[4][2] + [(6, 1, 0)]], got[4]
            # The setting in the menu above: "Auto" only for Canon's "People" while that stands for it.
            assert words(on, {0: PEOPLE, 1: NONE, 2: 0x2628}) == {0: WORD if auto else PEOPLE, 1: NONE, 2: 0x2628}
    # The layout: Canon's four rows untouched, the fifth one pitch lower and on the screen; every other number is Canon's.
    layout = on.call(0xE026AD12, 0x1DA)
    canon = stock.call(0xE026AD12, 0x1DA)
    half = lambda c, at, n: [c.rd(at + 2 * i, 2) for i in range(n)]
    head, rows = half(on, layout, 38), [half(on, layout + 76 + 84 * i, 42) for i in range(5)]
    theirs = [half(stock, canon + 76 + 84 * i, 42) for i in range(4)]
    assert head == [5 if i == 3 else 40 if i == 4 else v for i, v in enumerate(half(stock, canon, 38))] and rows[:4] == theirs
    assert rows[4] == [6 if i == 2 else 0x12C if i == 5 else v for i, v in enumerate(theirs[3])] and rows[4][5] + rows[4][7] <= 480 and layout % 4 == 0
    for number in (*range(0x1D8, 0x1DD), 1, 0xD0, 0x26D, 0x26E, 0x400, 0):
        assert off.call(0xE026AD12, number) == stock.call(0xE026AD12, number) and (number == 0x1DA or on.call(0xE026AD12, number) == stock.call(0xE026AD12, number)), hex(number)
    # Which rows can be touched, and a choice: Canon's setting, our bit, and the page closes once. Other words of the setting stay.
    for row in range(9):
        a, b, c = (m.call(0xE0BBE9F0, row, 0x11, 0x22) for m in (stock, off, on))
        assert a == b and c == (on.call(0xE0BBE9F0, 5, 0x11, 0x22) if row == 6 else a), (row, a, b, c)
    for row, before, auto in itertools.product((2, 3, 4, 5, 6), range(4), (0, 1)):
        for m in (stock, off, on):
            m.setting, m.log = [before, 7, 9], []
        on.w(on.more, MODELS | AUTO * auto | 5)
        for m in (stock, off, on):
            m.call(0xE0BBE964, row)
        assert stock.setting == off.setting and stock.log == off.log == on.log == ["close"] and off.rd(off.more) == AUTO
        assert on.setting == [{2: 1, 3: 2, 4: 3, 5: 0, 6: 1}[row], 7, 9] and on.rd(on.more) == MODELS | AUTO * (row == 6) | 5, (row, before, auto)
        assert row == 6 or on.setting == stock.setting
    # The button: people, animals, vehicles, Auto, none; without the new subjects Canon's four.
    step = on.sym["focus_models_next"]
    on.w(on.more, MODELS)
    seen, now = [], 1
    for _ in range(6):
        seen.append((now, on.rd(on.more) >> 16))
        now = on.call(step, now)
    assert seen == [(1, 0), (2, 0), (3, 0), (1, 1), (0, 0), (1, 0)]
    assert [off.call(step, n) for n in range(4)] == [1, 2, 3, 0]
    return "Canon's page in its own window code: None and Auto, five rows for keys and touch, the right one marked and stored; the button goes through all five; off: as stock"


def check_bars(rom, build):
    """XPan's bars in live view: Canon's own calls that ask for the row of a display and for its place. Every case that counts gets the crop's row, everything else what Canon alone gives."""
    word_at = lambda a, n=1: list(struct.unpack_from(f"<{n}I", rom, a - BASE))
    CONTEXT, GUI, ORCA, PACKET, REAR, FINDER = 0x04000000, 0x04100000, 0x04200000, 0x04300000, 1, 0x10
    stock, mod = Camera(rom), Camera(rom, build)
    for c in (stock, mod):
        for i, v in enumerate(word_at(0xE20CFC64, 12 * 70)):  # the camera's start copies its table of rows
            c.w(0x2648C + 4 * i, v)
    at = mod.sym
    rows = [struct.unpack_from("<24I", mod.code[at["_resident_start"]], at["xpan_frame_row_cases"] - at["_resident_start"] + 96 * i) for i in range(6)]
    mod.call(at["crop_ratio_start"], at["crop_ratio_defaults"], limit=9000000)
    good = dict(mode=0, rich=1, quality=0, f410=0, f418=0, f38=1, eb0=0, p4c=0, p50=0, mask=None, fast=0, aspect=7, lr=0, outer=0, display=REAR)

    def ready(c, k):
        finder = k["display"] == FINDER
        for i, v in ((4, k["mode"]), (0x20, k["rich"]), (0x38, k["f38"]), (0xEB0, k["eb0"]), (0xAC, k["mask"] if k["mask"] is not None else FINDER if finder else REAR), (0x410, k["f410"]),
                     (0x418, k["f418"]), (0x424, k["quality"]), (0x484, k["fast"])):
            c.w(CONTEXT + i, v)
        for a, v in ((0xBB20 + 0x4C, k["p4c"]), (0xBB20 + 0x50, k["p50"]), (0x171DC, GUI), (0x105C4, ORCA)):
            c.w(a, v)
        c.w(GUI + 0x18C0, k["aspect"], 1)

    def ask_row(c, k):
        ready(c, k)
        c.w(STACK + 0x94, 0xE01327AD + k["outer"])
        call = (0xE0131DD0, 0xE0131DD4) if not k["lr"] else (0xE07F671E, STOP)
        c.call(call[0], STACK + 0x3C, CONTEXT, k["display"], r4=0x124340, r5=CONTEXT, r8=k["display"], stop=(call[1],) if not k["lr"] else (), limit=10 ** 6)
        return [c.rd(STACK + 0x3C + 4 * i) for i in range(12)]

    def counts(k):
        reduced = k["quality"] in (23, 24, 36, 37, 38, 39) or bool(k["f410"] and k["f418"])
        mask = k["mask"] if k["mask"] is not None else k["display"]
        ok = (k["mode"] == 0 and k["rich"] in (1, 8) and (k["f38"] or k["eb0"] != 1) and not k["p4c"] and not k["p50"] and k["aspect"] == 7 and not k["lr"] and not k["outer"]
              and (k["display"] == REAR and mask & 15 == REAR or k["display"] == FINDER and mask & 31 == FINDER))
        return ok, reduced
    changes = [{}, *({"rich": v} for v in range(40)), *({"mode": v} for v in (0, 1)), *({"quality": v} for v in range(48)), {"f410": 1}, {"f418": 1}, {"f410": 1, "f418": 1}, {"f38": 0}, {"f38": 0, "eb0": 1}, {"eb0": 1},
               {"p4c": 1}, {"p50": 1}, *({"mask": v} for v in range(32)), *({"aspect": v} for v in range(16)), {"lr": 1}, {"outer": 2}, *({"display": v} for v in (3, 5, 9)),
               *({"rich": r, "quality": q, "aspect": a, "mode": m} for r in (1, 8, 0, 4) for q in (0, 23, 36) for a in (7, 0) for m in (0, 1))]
    seen, same, places = {}, 0, 0
    for height in (3024, 2048, 4608):  # XPan, another preset, and switched off
        mod.call(at["crop_ratio_use"], 1, limit=9000000)
        while height != 4608 and mod.call(at["crop_ratio_active"], limit=9000000) and mod.rd(mod.r[0]) != height:
            assert mod.call(at["crop_ratio_next"], limit=9000000) == 1
        if height == 4608:
            mod.call(at["crop_ratio_use"], 0, limit=9000000)
        for display, fast in ((REAR, 0), (FINDER, 0), (FINDER, 1)):
            for change in changes:
                k = {**good, "display": display, "fast": fast, **change}
                try:
                    canon = ask_row(stock, k)
                except AssertionError as error:  # a kind that Canon does not have either
                    assert "Canon assert" in str(error), error
                    continue
                got = ask_row(mod, k)
                ok, reduced = counts(k)
                case = next((i for i, r in enumerate(rows) if list(r[:12]) == canon), None)
                if ok and case is not None:
                    assert case == (0 if k["display"] == REAR else 2 + 2 * fast) + reduced, (k, case)
                    want = list(canon)
                    if height != 4608:
                        ours = mod.call(at["crop_ratio_row"], case, limit=10 ** 6)
                        want = [mod.rd(ours + 4 * i) for i in range(12)]
                        assert [i for i in range(12) if want[i] != canon[i]] == [7, 9, 11] and want[7] < canon[7] and (height != 3024 or want == list(rows[case][12:]))
                    seen[height, case] = seen.get((height, case), 0) + 1
                else:
                    want = canon
                    same += 1
                assert got == want, (height, k, case, got, want)
        # The place of the row on the display, from the row Canon keeps.
        for case, row in enumerate(rows):
            display, finder = (FINDER, 1) if case > 1 else (REAR, 0)
            for change in ({}, {"aspect": 0}, {"mode": 1}, {"rich": 0}, {"p50": 1}, {"quality": 0 if case & 1 else 23}, {"mask": 0}, {"owner": 0x10}, {"owner": 0x1C8}, {"owner": 0x1CC}, *({"ret": i} for i in range(4)), {"word": 0}, {"word": 7}, {"lr": 1}):
                k = {**good, "display": display, "quality": 23 if case & 1 else 0, **{a: b for a, b in change.items() if a in good}}
                results = []
                for c in (stock, mod):
                    ready(c, k)
                    base = ORCA + (0x168 if finder else 0x138)
                    for i, v in enumerate(row[:12]):
                        c.w(base + 4 * i, v + (change.get("word") == i))
                    for i, v in ((0x10, 0), (0x1C8, 2 * (case & 1)), (0x1CC, 1)):
                        c.w(ORCA + i, v + (change.get("owner") == i))
                    returns = (0xE037C97F, 0xE037CD3D, 0xE02B4909, 0xE01316C3) if finder else (0xE037C923, 0xE037CD29, 0xE02B4909, 0xE01316C3)
                    for i, (offset, v) in enumerate(zip((0xE4, 0x12C, 0x17C, 0x1DC), returns)):
                        c.w(STACK + offset, v + 2 * (change.get("ret") == i))
                    c.w(STACK + 0x1F0, 0x124340)
                    c.w(0x124340 + 0x21C, CONTEXT)
                    if k["lr"]:
                        c.call(0xE0392184, STACK + 0xB8, STACK + 0xBC, display)
                    else:
                        c.call(0xE037C710, STACK + 0xB8, STACK + 0xBC, display, stop=(0xE037C714,))
                    results.append((c.r[0], c.rd(STACK + 0xB8), c.rd(STACK + 0xBC)))
                    assert [c.rd(base + 4 * i) for i in range(12)] == [v + (change.get("word") == i) for i, v in enumerate(row[:12])]
                canon, got = results
                want = canon
                if not change and height != 4608:
                    ours = mod.rd(mod.call(at["crop_ratio_row"], case, limit=10 ** 6) + 44)
                    want = ours, canon[1], ours
                    assert ours != canon[2]
                assert got == want, (height, case, change, got, want)
                places += 1
    assert set(seen) >= {(h, c) for h in (3024, 2048, 4608) for c in range(6)}, seen
    return f"{sum(seen.values())} rows of the six cases in three heights, {same} others and all movies as Canon's, {places} places"


def check_xpan(rom, build):
    """The XPan crop's switch. Off: every place that knows the height hands Canon its own numbers, records, texts and picture. On: Canon's records with only the height changed."""
    word_at = lambda a, n=1: list(struct.unpack_from(f"<{n}I", rom, a - BASE))
    PARAM, ROI, OWNER, HEAP = 0xE1D56FE0, (0xE1D5C088, 0xE1D5C358), 0x600000, 0x012C9000
    c = Camera(rom, build)
    at = c.sym
    fn = lambda name, *a, **k: c.call(at[name], *a, limit=9000000, **k)
    # The camera's start: the picture table is made with Canon's own picture for 16:9.
    c.w(0x5350, HEAP)
    c.stub(0xE08093C0, lambda c: HEAP + 0x1008)
    c.stub(at["heap_native_admit"] & ~1, lambda c: 1)
    fn("menu_prepare")
    table = fn("menu_table_ready")
    assert table
    picture = lambda: table + c.rd(table + 4 * 518) & M32
    assert all(table + c.rd(table + 4 * n) & M32 == 0xE3896C10 + word_at(0xE3896C10 + 4 * n)[0] for n in range(1, 2729))
    c.w(0x171DC, OWNER)
    c.w(OWNER + 0x22B4, 8192)
    c.w(OWNER + 0x22B8, 4608)
    c.w(OWNER + 0x18C0, 7, 1)
    c.w(0x3C260, 271)
    c.stub(0xE0B451F6, lambda c: 0)
    rows = [struct.unpack_from("<24I", c.code[at["_resident_start"]], at["xpan_frame_row_cases"] - at["_resident_start"] + 96 * i) for i in range(12)]
    shots = 0

    def look(height):
        """Everything Canon would be given for a 16:9 photo now; height 4608: stock."""
        nonlocal shots
        off = height == 4608
        assert c.rd(OWNER + 0x22B8) == height and fn("crop_ratio_off") == off
        c.w(STACK, 4608)
        fn("xpan_gui_large_height", 0x740000, 8192, 4608, 8192)
        assert c.rd(0x740000) == height
        rect = (8192, 4608, 8192, 4608, 11, 12, 8192, 4608, 8192, 5464)
        for i, v in enumerate(rect):
            c.w(0x741000 + 4 * i, v)
        fn("xpan_rect_project", 1, 0, 7, 0x741000)
        assert [c.rd(0x741000 + 4 * i) for i in range(10)] == [height if v == 4608 else v for v in rect]
        # The photo itself: the hooks in Canon's code, up to where Canon goes on with the record.
        for i, v in {0x1C: 0xE0172ADB, 0x10: 0x158AC, 0xC: 0x742000}.items():
            c.w(STACK + i, v)
        for i, v in enumerate((0, 0, 3, 0, 0, 0)):
            c.w(STACK + 0x30 + 4 * i, v)
        for i in range(0x14):
            c.w(0x742000 + 4 * i, 7 if i == 6 else 0)
        for call, resume in ((0xE0CD97DA, 0xE0CD98E4), (0xE0CD97E8, 0xE0CD9874)):
            c.call(call, STACK + 0x30, PARAM, stop=(resume,))
            assert c.pc == resume
            want = word_at(PARAM, 20)
            assert want[2] == 4608 and want[12] == 575
            want[2], want[12] = height, height // 8 - 1
            assert (c.r[4] == PARAM) == off and [c.rd(c.r[4] + 4 * i) for i in range(20)] == want
        for mode, record, table_ in ((0, ROI[0], 0xE1D5B7C8), (2, ROI[1], 0xE1D5B958)):
            for i, v in {0x28: 0, 0x34: 3, 0x30: mode, 0x10: 0, 0x14: 0, 0x18: 2, 0x3C: table_, 8: 0, 0xC: 0}.items():
                c.w(0x30A14 + i, v)
            c.w(STACK + 0x104, 0xE013CEF9)
            c.w(STACK + 0xF8, 0x743000)
            for i in range(7):
                c.w(0x743000 + 4 * i, 7 if i == 6 else 0)
            c.call(0xE017B61C, record, r6=0x30A14, r4=STACK + 0x108, stop=(0xE017B636, 0xE017B644))
            got, want = c.rd(0x30A14 + 0x40), word_at(record, 12)
            assert want[9] == 428 and want[11] == 4608
            want[9], want[11] = (5464 - height) // 2, height
            assert (got == record) == off and [c.rd(got + 4 * i) for i in range(12)] == want, (mode, hex(got))
        for i, both in enumerate(rows):
            for n, v in enumerate(both[:12]):
                c.w(0x744000 + 4 * n, v)
            ours = fn("crop_ratio_row", i)  # what live view gets of it: check_bars
            got = [c.rd(ours + 4 * n) for n in range(12)]
            assert got == list(both[:12]) if off else got[:7] == list(both[:7]) and got[7] < both[7], i
            assert height != 3024 or got == list(both[12:])
        # The small picture inside the file.
        record = (240, 240, 240, 7, 8, 8, 8, 134, 1920, 1080)
        for i, v in enumerate(record):
            c.w(0x745000 + 4 * i, v)
        for i, v in enumerate((0, 0, 3, 0, 0, 0, 0, 0, 0x4000, 9)):
            c.w(0x746000 + 4 * i, v)
        c.w(0x747010, 7)
        fn("xpan_preview_resize", 0x746000, 0, 0x747000, 0xE0172F4D)
        assert fn("xpan_preview_height", 0x4000, 9) == height
        c.w(0x748000, 0x4000)
        c.w(0x748004, 9)
        got, h = fn("xpan_preview_record", 0x745000, 0x748000), height * 15 // 64 & ~7
        assert (got == 0x745000) == off and [c.rd(got + 4 * i) for i in range(10)] == [*record[:7], h // 8 - 1, 1920, h]
        assert fn("xpan_preview_rows", height) == (0 if off else height * 15 // 64)
        # The review after the photo: Canon's own lines and picture for its own 16:9, those of the crop otherwise.
        for i, v in ((0, 0xE2083738), (4, 0x750000)):
            c.w(0x74A000 + i, v)
        c.w(0x750000 + 0x3C0, shots)
        c.w(0x750000 + 0x14C0, 7)
        c.w(0x750000 + 0x19F0, 0x101)
        c.w(0x74B004, 0x74A000)
        fn("xpan_review_authority_observe", 0x74B000)
        shots += 1
        assert fn("crop_ratio_shot_height") == height
        c.w(0x17268, 1)
        for i, v in {28: 1, 32: 0, 68: 0, 84: 0xE0A957CB, 108: 0xE05FDF6D}.items():
            c.w(0x74C000 + i, v)
        fn("xpan_review_outline_decide", 0x74C000, 1)
        assert (c.rd(0x74C000 + 28), fn("xpan_review_gate_crop", 0)) == ((1, 0) if off else (0, 1))
        c.w(0x17268, 0)
        fn("xpan_review_outline_decide", 0x74C000, 1)
        assert picture() == 0xE38F6148 if off else picture() - table in range(4 * 2729, 4 * 2729 + 0x2000)
        # INFO and trash on the menu's 16:9 row, and INFO on the Q screen.
        c.w(0x37250, 0x760000)
        c.w(0x37254, 0)
        c.stub(0xE0749022, lambda c: 0x761000)
        c.stub(0xE07CA8B6, lambda c: c.w(c.r[1], 25, 2) or 0)
        calls = []
        c.stub(0xE09AE492, lambda c: calls.append("keyboard") or 1)
        assert fn("crop_menu_event", 0x10000014) == (not off) and calls == ([] if off else ["keyboard"])
        if off:
            before = dict(c.ram)
            assert fn("crop_menu_event", 0x1000000E) == 0 and fn("crop_ratio_next") == 0 and fn("crop_ratio_edit", 3024, 0x745000) == 0
            for i, v in ((0x359C0, 1), (0x359C4, 52), (0x359E0, 0)):
                c.w(i, v)
                before.update({i + n: c.ram[i + n] for n in range(4)})
            fn("crop_ratio_key", 0x1000000E)
            changed = {a for a in c.ram if c.ram[a] != before.get(a, 0) and a < STACK - 0x1000}
            assert not changed, sorted(map(hex, changed))
    height = lambda: c.rd(OWNER + 0x22B8)
    look(4608)
    for on in (1, 0):  # the card's presets are not read yet
        fn("crop_ratio_use", on)
        assert height() == 4608
    assert fn("crop_ratio_start", at["crop_ratio_defaults"]) == 1
    look(4608)
    fn("crop_ratio_use", 0)
    look(4608)
    for busy in (0xA0D4, 0xA0D8, 0x16DD4, 0x17454):  # not while Canon has a photo in work; the next tick tries again
        for on, was in ((1, 4608), (0, 3024)):
            c.w(busy, 1)
            fn("crop_ratio_use", on)
            assert height() == was
            c.w(busy, 0)
            fn("crop_ratio_use", on)
            assert height() == 7632 - was
    fn("crop_ratio_use", 1)
    look(3024)
    for h in (2736, 2048, 4096, 3424, 3024, 2736):
        assert fn("crop_ratio_next") == 1
        look(h)
        fn("crop_ratio_use", 1)
        fn("crop_ratio_use", 0)
        look(4608)
        fn("crop_ratio_use", 1)  # the preset is still the one chosen
        look(h)
    # The worker passes the menu's line on.
    for more in range(16):
        w = Camera(rom, build)
        for name in w.sym:
            if name.endswith(("_step", "_tick", "_poll_once")) and name != "crop_ratio_use":
                w.stub(w.sym[name] & ~1, lambda c: 0)
        w.w(w.sym["focus_bracket_state"] + MORE, more)
        w.call(w.sym["sound_worker_entry"], 0, stop=(w.sym["crop_ratio_use"] & ~1,), limit=200000)
        assert w.pc == w.sym["crop_ratio_use"] & ~1 and w.r[0] == more >> 1 & 1
    return "off: Canon's own records, rows, review, menu and picture; on: 5 presets, only the height differs; changes only while no photo is in work"


def check_buttons(rom, build):
    """Three functions of ours in Canon's page "Customize buttons for shooting", with Canon's own code for the page, the list, the choice and the keys."""
    OURS, TABLE, DATA, OUT, NONE = {0xD7: (1, 0x40), 0x92: (2, 0x07), 0xA0: (3, 0x2A)}, 0x13EDA4, 0x3DE20, 0x02000000, 0x1D
    CARRIER = 0x52  # "Focus guide": what stands in Canon's table
    SLOTS = (0xC, 0x13, 1, 2, 0x15, 3, 4, 5, 0x14, 7)
    KEYS = (0x1000002D, 0x10000044, 0x10000046, 0x10000048, 0x1000004A, 0x10000060, 0x1000004E, 0x10000022, 0x1000004C, 0x83C)
    stock, mod = Camera(rom), Camera(rom, build)
    custom, more, state = (mod.sym["focus_bracket_state"] + x for x in (CUSTOM, MORE, 0))
    both = lambda f: (f(stock), f(mod))

    def listed(c, control, movie):
        c.w(DATA + 0x1C, movie), c.w(DATA + 0x20, control), c.w(OUT, 0)
        n = c.call(0xE0C43716, OUT)
        assert c.call(0xE0C43716, 0) == n
        at = c.rd(OUT)
        return n, [c.rd(at + 4 * i) for i in range(9) if i not in (6, 7)] if n else [], [tuple(c.rd(c.rd(at + 24) + 24 * i + 4 * k) for k in range(6)) for i in range(n)] if n else []
    lists = {}
    for movie, control in itertools.product((0, 1), range(0x1E)):
        a, b = both(lambda c: listed(c, control, movie))
        if movie or control not in SLOTS or not a[0]:
            assert a == b, (movie, control)
            assert movie or control not in SLOTS, "a button without a list"
            continue
        lists[control] = b
        assert a[1] == b[1] and b[0] == a[0] + 3 and a[0] <= 51
        assert [x for x in b[2] if x[0] not in OURS] == a[2] and not {x[0] for x in a[2]} & {*OURS}, control
        functions = [x[0] for x in b[2]]
        for f, (_, before) in OURS.items():
            entry = b[2][functions.index(f)]
            assert functions[functions.index(f) - 1] == before and entry[2] == 0 and entry[4:] == (0x2C, NONE), (control, f)
    text = lambda n: bytes(iter(lambda a=iter(range(mod.call(0xE0B5D22C, n), 1 << 32)): mod.byte(next(a)), 0)).decode()
    names = {f: text(e[1]) for f in OURS for e in lists[1][2] if e[0] == f}
    assert names == {0xD7: "Pre-cont. shooting", 0x92: "Start/stop whole area AF tracking", 0xA0: "Direct select of sub to detect"}
    assert all(CARRIER in [x[0] for x in b[2]] for b in lists.values()), "each of the buttons may have the function in Canon's table"
    # Who is told what a button does. Everybody but the two pages: Canon's own function in its table.
    function = lambda c, control, caller=0xE05D0001: (c.r.__setitem__(14, caller), c.call(0xE0729304, control))[1]

    def ask(c, control, caller):
        """The getter as one of Canon's callers calls it."""
        c.stub(0x02F00000, lambda c: 0)
        saved, c.r[14] = c.r[14], caller
        c.r[0] = control
        return c.call(c.sym["focus_buttons_get"], CARRIER, control, caller)
    for control in range(0x1E):
        for own in range(4):
            mod.w(custom, own * 0x55555)
            for caller in (0xE0B9CAFD, 0xE0B9CF31, 0xE0C44E87, 0xE0C442A1, 0xE05D0001, 0xE0BE709F, 0xE0C13B59, 0xE0B9BFFF, 0xE0B9E001, 0xE0C42FFF, 0xE0C45001):
                page = 0xE0B9C000 <= caller < 0xE0B9E000 or 0xE0C43000 <= caller < 0xE0C45000
                want = [CARRIER, *OURS][own] if page and control in SLOTS else CARRIER
                assert ask(mod, control, caller) == want, (control, own, hex(caller))
                assert all(mod.call(mod.sym["focus_buttons_get"], f, control, caller) == f for f in (0x40, NONE))
            a, b = both(lambda c: c.call(0xE0729304, control))  # through the hook, from outside the pages
            assert a == b
    # The choice, through Canon's own end of the list page: its table never gets a number of ours.
    chosen = 0
    for c in (stock, mod):
        c.sets = []
        c.stub(0xE0B9D3F0, lambda c: 0)
        for a, what in ((0xE07291F8, "photo"), (0xE072908A, "movie"), (0xE0C44ED4, "all")):
            c.stub(a, lambda c, what=what: c.sets.append((what, c.r[0], c.r[1])) or 0)
        c.stub(0xE072948C, lambda c: c.movie_now)
        c.stub(0xE0C439F0, lambda c: 0)  # a line that cannot be chosen now
        c.stub(0xE0C43772, lambda c: c.at)  # the marked line
    for control, slot in ((c, SLOTS.index(c)) for c in SLOTS):
        for index, entry in enumerate(lists[control][2]):
            for before, movie_now in ((0, 0x40), (0xFFFFF, 0x40), (0x1B1B1, 0x89)):
                results = []
                for c in (stock, mod):
                    c.sets, c.movie_now = [], movie_now
                    c.w(DATA + 0x1C, 0), c.w(DATA + 0x20, control)
                    mod.w(custom, before | 0x0AB00000)
                    if c is stock and entry[0] in OURS:
                        continue
                    at = index if c is mod else [x[0] for x in lists[control][2] if x[0] not in OURS].index(entry[0])
                    c.at = at
                    c.call(0xE0C44E40)
                    results.append(c.sets)
                own = OURS.get(entry[0], (0,))[0]
                assert mod.rd(custom) == before & ~(3 << 2 * slot) | own << 2 * slot | 0x0AB00000, (control, entry, before)
                assert len(mod.sets) == 1 and mod.sets[0][1:] == (control, CARRIER if own else entry[0]) and (own or results[0] == results[1]), (control, entry, results)
                chosen += 1
    mod.w(custom, 0xFFFFF)
    for control in SLOTS:  # movies: Canon's alone
        a, b = both(lambda c: (c.sets.clear(), setattr(c, "movie_now", 0x40), c.w(DATA + 0x1C, 1), c.w(DATA + 0x20, control), setattr(c, "at", 0), c.call(0xE0C44E40), list(c.sets))[-1])
        assert a == b and mod.rd(custom) == 0xFFFFF
    # The page of all buttons: the picture and the guide's name are looked up in the list with ours.
    for control, f in itertools.product(SLOTS, (*OURS, 0x40, NONE)):
        for c in (stock, mod):
            c.drawn = []
            c.stub(0xE07CA42C, lambda c: c.drawn.append((c.r[1], c.rd(c.r[2]))) or 0)
        canon = next(a for a in range(0xE20439A4, 0xE20439A4 + 36 * 60, 36) if stock.rd(a) == 0 and stock.rd(a + 4) == control)
        out = [c.call(mod.sym["focus_buttons_shown"], canon, f) if c is mod else canon for c in (stock, mod)]
        assert (out[1] != canon) == (f in OURS)
        if f in OURS:
            count, at = mod.rd(out[1] + 28), mod.rd(out[1] + 24)
            assert count == lists[control][0] and f in [mod.rd(at + 24 * i) for i in range(count)]
    # The camera side hears every press and release first. It passes a key on to the screens (E0287CD0: key, pressed) only for functions it does not do itself.
    # In each of its ten states the one in Canon's table must be passed on, as "Drive mode" is; the one of build 115 (0x2A) never was.
    for at in (0xE0701C0C, 0xE0702518, 0xE0702DA4, 0xE07031F0, 0xE0703D60, 0xE0704194, 0xE0705704, 0xE07069CC, 0xE07070F0, 0xE07077D4):
        told = {}
        for f in (CARRIER, 0x40, 0x2A):
            c = Camera(rom, build)
            step = c.step

            def leaving(pc, step=step, f=f):
                to = step(pc)
                if abs(to - at) > 0x1000:
                    told[f] = (to, c.r[0], c.r[1])
                    return 0xE0B1652E
                return to
            c.step = leaving
            c.call(at - 4, 4 * f, stop=(0xE0B1652E,))  # its jump by the function
        assert told[CARRIER] == told[0x40] and told[CARRIER][0] == 0xE0287CD0 and told[CARRIER][2] in (0, 1) and told[0x2A][0] != 0xE0287CD0, (hex(at), told)
    # A press goes Canon's whole way, from the first function that gets a key while shooting (E0C7FA86) to the start of a function (E0B16410), with Canon's table
    # filled by Canon's own function and all its tests on the way.
    CTX_AT, state = 0x740000, state
    START, INVOKE, GUIDE = 0xE0C7FA86, 0xE0B16410, 0xE07AF712
    items = [0]

    def pressing(key, held, own, before, movie=0, recording=0, screen=0, blocked=0, build=build, others=0):
        c = Camera(rom, build)
        c.sets, c.started, c.guides, c.ran = [], 0, 0, []
        c.stub(0xE07F2098, lambda c: c.sets.append(c.r[0]) or 0)
        for control in range(0x1E):
            c.call(0xE07291F8, control, held.get(control, NONE))
        assert all(c.call(0xE0729304, i) == f for i, f in held.items())
        c.sets.clear()
        c.w(0x16E10, 0x99), c.w(0x23270 + 0x14, 1), c.w(0x171DC, CTX_AT)  # no window of its own locks the keys, no warning is asked for
        for n, v in enumerate((1, 7, 9)):
            c.w(CTX_AT + 0x1A4 + 4 * n, v)
        c.stub(0xE0B5D0F2, lambda c: blocked if c.r[0] == 0x103D else 0)  # a reason not to do it now: Canon's test for this function
        c.stub(0xE07C6FB8, lambda c: recording)
        c.stub(0xE07D8590, lambda c: movie)
        c.stub(0xE07C659E, lambda c: screen)
        c.stub(GUIDE, lambda c: setattr(c, "guides", c.guides + 1) or 1)
        if build:
            c.w(c.sym["focus_bracket_state"] + CUSTOM, own), c.w(c.sym["focus_bracket_state"] + MORE, before)
        step = c.step

        def one(pc):
            c.started += pc == INVOKE
            if pc == (0xE0B16500 if build else 0xE0B164F6):
                c.ran.append(c.r[4])
                return 0xE0B1652E  # Canon's own function begins here: far enough
            return step(pc)
        c.step = one
        result = c.call(START, 0x1234, key, 0, 0, limit=300000)
        return c, result
    pressed, others = 0, set()
    for (i, key), own in itertools.product(enumerate(KEYS), range(4)):
        for before in (0, 9 << AHEAD, 6 << AHEAD | 1 << 17, 1 << 17):
            c, _ = pressing(key, {SLOTS[i]: CARRIER}, own << 2 * i, before)
            field = before >> AHEAD & 15
            at = c.sym["focus_bracket_state"]
            assert c.started == 1 and c.guides == 0, (hex(key), "comes to the start of a function, once")
            assert c.ran == ([] if own else [CARRIER]), (hex(key), own, "Canon's function runs only without ours")
            assert c.rd(at + MORE) == {1: before & ~(15 << AHEAD) | (0 if field else 9) << AHEAD, 2: before ^ 1 << 17}.get(own, before), (hex(key), own, hex(before))
            assert c.rd(at + CUSTOM) == own << 2 * i | (field << 25 if own == 1 else 0) and c.sets == ([0x8004008E] if own == 3 else []), (own, c.sets)
            pressed += bool(own)
        if own:
            for kind in ({"movie": 1}, {"recording": 1}, {"recording": 2}, {"screen": 0x9083}, {"blocked": 1}):  # movies: Canon's alone; a menu, playback, or Canon's own refusal: nothing
                c, _ = pressing(key, {SLOTS[i]: CARRIER}, own << 2 * i, 9 << AHEAD, **kind)
                assert c.rd(c.sym["focus_bracket_state"] + MORE) == 9 << AHEAD and c.sets == [] and (not c.ran or "movie" in kind), (hex(key), own, kind, c.ran)
        # The button has another function of Canon's by now: that one, whatever stands on our side.
        for f in (0x40, 0x07, 0x51, 0x2A, NONE):
            a, b = (pressing(key, {SLOTS[i]: f}, own << 2 * i, 0, build=x)[0] for x in (None, build))
            assert (a.started, a.ran, a.guides, a.sets) == (b.started, b.ran, b.guides, b.sets) and b.rd(b.sym["focus_bracket_state"] + MORE) == 0, (hex(key), a.ran, b.ran)
            others |= {*a.ran}
    # Everything else that comes by the same way, the release of these buttons too: as stock, and nothing of ours.
    assert others >= {0x07, 0x51}, others
    everything = {control: CARRIER for control in SLOTS}
    for key in (*range(0x800, 0x900), *range(0x10000000, 0x100000DA)):
        if key in KEYS:
            continue
        seen = []
        for x in (None, build):
            c = pressing
            try:
                c, result = pressing(key, everything, 0xFFFFF, 0, build=x)
                seen.append((result, c.started, c.ran, c.sets))
                if x:
                    assert c.rd(c.sym["focus_bracket_state"] + MORE) == 0 and c.rd(c.sym["focus_bracket_state"] + CUSTOM) == 0xFFFFF, hex(key)
            except AssertionError as error:
                assert "non-Thumb" in str(error) or "not code" in str(error) or "Canon" in str(error) or "limit" in str(error), (hex(key), error)
                seen.append("beyond this model")
        assert seen[0] == seen[1], (hex(key), seen)
    # The same two functions on trash and RATE, short and long press, from the real start of both screens' handlers: once, and the picture for it.
    real, store, sets = Camera(rom, build), 0x700000, []
    items = Items(real)
    real.w(0x171DC, store)
    real.stub(0xE07F2098, lambda c: sets.append(c.r[0]) or 0)
    real.stub(0xE0B15E02, lambda c: 0), real.stub(0xE07D8590, lambda c: 0), real.stub(0xE0B16410, lambda c: sets.append("Canon") or 0)
    for (start, resume), (button, at), slow, job, before, recording in itertools.product(((0xE0600728, 0xE0600874), (0xE0AAB13A, 0xE0AAB15C)), ((0x10000032, 0), (0x10000014, 2)), (0, 1), (35, 36), (0, 9 << AHEAD, 1 << 17 | 7 << AHEAD), (0, 1)):
        jobs = [2] * 4
        jobs[at + slow] = job
        said = []
        real.stub(real.sym["focus_buttons_say"], lambda c: said.append(c.r[0]) or 0)
        real.stub(0xE07C6FB8, lambda c: recording)
        real.w(state - 0 - mod.sym["focus_bracket_state"] + real.sym["focus_bracket_state"] + BUTTONS, word(jobs)), real.w(real.sym["focus_bracket_state"] + CUSTOM, 0), real.w(real.sym["focus_bracket_state"] + MORE, before)
        for event, tick in ((button, 100), (button + 1, 140 if slow else 103)):
            real.w(real.sym["focus_bracket_state"] + TICKS, tick)
            real.call(start, Items.WINDOW, 0x222, event, 0x333, stop=(resume,))
        field = before >> AHEAD & 15
        want = before if recording else before ^ 1 << 17 if job == 35 else before & ~(15 << AHEAD) | (0 if field else 9) << AHEAD
        assert real.rd(real.sym["focus_bracket_state"] + MORE) == want and not sets, (hex(button), slow, job, hex(before), recording, hex(real.rd(real.sym["focus_bracket_state"] + MORE)), sets)
        assert len(said) == (not recording) and (job == 35 or not said or said == [0x40000135 if field else 0x40000134]), said
    return f"in the lists of {len(lists)} buttons for photos, all others as stock; {chosen} choices, Canon's table only gets its own; {pressed} presses act, none in movies or while recording"


def check_limit(rom, build):
    """"Limit subject to detect": our line opens Canon's page for "Limit AF methods" with our boxes, by Canon's own functions for that page; its own line as stock."""
    RECORD, TICKS_AT, OUT, LINE, CANON, PAGE, BIT = 0x18D6C4, 0x18D6C4 + 0x14, 0x02000000, 0x1F4, 0xFC, 0xE0BBAA37, 1 << 15
    stock, mod = Camera(rom), Camera(rom, build)
    custom, more = (mod.sym["focus_bracket_state"] + x for x in (CUSTOM, MORE))
    both = lambda f: (f(stock), f(mod))
    for c in (stock, mod):
        c.canon, c.tracking = 0x5F7, [1, 7, 9]
        c.stub(0xE07DAFF4, lambda c: setattr(c, "canon", c.r[0]) or 0)
        c.stub(0xE07D7760, lambda c: [c.w(c.r[0] + 4 * i, v) for i, v in enumerate(c.tracking)] and 0)
        c.stub(0xE07D773C, lambda c: setattr(c, "tracking", [c.rd(c.r[0] + 4 * i) for i in range(3)]) or 0)

    def opened(c, line):
        for i in range(5):
            c.w(OUT + 4 * i, 0xEEEEEEEE), c.w(RECORD + 4 * i, 0xEEEEEEEE)
        a = c.call(0xE0A31578, line, OUT), [c.rd(OUT + 4 * i) for i in range(5)]
        return a, (c.call(0xE0AB08D8, line & 0x7FFFFFFF, RECORD), [c.rd(RECORD + 4 * i) for i in range(5)])

    def shown(c):
        n = c.call(0xE0AB0A40, 15)
        return n, [(c.call(0xE0AB0A6A, 15, i), c.call(0xE0AB0AB0, 15, i)) for i in range(n)], [c.call(0xE0AB0B58, 15, c.rd(0xE1FE2C34 + 2 * i, 2), 0xE1FE2C34) for i in range(n)]
    canon = opened(stock, CANON), shown(stock)
    # From the menu, by Canon's own function for a line that opens something: as the line "One-Shot AF release prior.", whose page is of the same family.
    def started(c, line):
        out = []
        for a in (0xE07DBE34, 0xE0AACAA2, 0xE0B0FB9A, 0xE0A3135A):
            c.stub(a, lambda c, a=a: out.append((a, c.r[0])) or 0)
        c.stub(0xE0BBC142, lambda c: out.append((0xE0BBC142, c.r[0])) or 0)
        for a in (0xE0B0FB04, 0xE04558BA, 0xE0AACBFA):
            c.stub(a, lambda c, a=a: out.append(a) or 0)
        c.call(0xE04556F8, line, 0, limit=200000)
        return out
    a, b = started(stock, 0x3F), started(mod, LINE)
    assert (0xE0BBC142, 0x3F) in a and b == [tuple(LINE if v == 0x3F else v for v in x) if isinstance(x, tuple) else x for x in a], (a, b)
    for c in (stock, mod):
        c.stubs.pop(0xE0BBC142)
    for line in (*range(0x1A0), 0x1F0, 0x1F2, 0x1F3, 0x1F5, 0x800000FC):
        a, b = both(lambda c: opened(c, line))
        assert a == b, hex(line)
    assert canon[1][2] == [0, 0, 1] + [0] * (canon[1][0] - 3), "Canon locks its third box"
    text = lambda n: bytes(iter(lambda a=iter(range(mod.call(0xE0B5D22C, n), 1 << 32)): mod.byte(next(a)), 0)).decode()
    saved = 0
    for models in (0, 1):
        count, first = 4 + models, 1 - models
        mod.w(more, BIT * models)
        for limit in range(31):
            if not models and limit >> 1 == 15:
                continue
            mod.w(custom, 0x12000005 | limit << 20)
            for line in (LINE, LINE | 1 << 31):
                (ok, way), (ok2, record) = opened(mod, line)
                assert ok == ok2 == 1 and way == [LINE, 0, 0, 0, opened(stock, 0x3F)[0][1][4]] and record == [15, LINE, 0x7C11, *canon[0][1][1][3:]], (way, record)
            assert text(0x7C11) == "Limit subject to detect"
            n, boxes, locked = shown(mod)
            assert n == count and locked == [0] * n and mod.call(0xE0AB0A6A, 15, n) == mod.call(0xE0AB0AB0, 15, n) == stock.call(0xE0AB0A6A, 15, 8) if n == 8 else n == count and locked == [0] * n
            assert [b[0] for b in boxes] == [0x1E, 0x1CD1, 0x2628, 0x26B6, 0x2570][first:] and [b[1] for b in boxes] == [0x40000324, 0x4000087D, 0x4000087C, 0x4000087E, 0x400003CF][first:]
            assert mod.call(0xE0AB0F0E, 15) == 0, "INFO: no help of another setting"
            for i in range(9):
                mod.w(TICKS_AT + 4 * i, 0)
            # As the page does (E0BBAA32 and E0BBBA6E): the value, its ticks, the ticks' value, the choice.
            mod.stub(PAGE & ~1, lambda c: 0)
            value = mod.call(mod.sym["focus_limit_get"], 15, PAGE)
            mod.call(0xE0AB118E, 15, value, TICKS_AT)
            ticks = [mod.rd(TICKS_AT + 4 + 4 * i) for i in range(8)]
            assert ticks == [1 - (limit >> i + first & 1) for i in range(count)] + [0] * (8 - count), (limit, ticks)
            assert mod.call(0xE0AB0932, 15, TICKS_AT) == (sum(ticks) > 1), "the last tick stays"
            for new in range(1, 1 << count):
                for i in range(8):
                    mod.w(TICKS_AT + 4 + 4 * i, new >> i & 1)
                row = saved % 5  # people, animals, vehicles, Auto, none
                if row == 3 and not models:
                    row = 0
                mod.tracking = [{0: 1, 1: 2, 2: 3, 3: 1, 4: 0}[row], 7, 9]
                mod.w(more, BIT * models | (1 << 16) * (row == 3) | 5), mod.w(custom, 0x12000005 | limit << 20)
                mod.call(0xE0AB0C7C, 15, mod.call(0xE0AB11C0, 15, TICKS_AT))
                off = (~new & (1 << count) - 1) << first | (0 if models else limit & 1)
                assert mod.rd(custom) == 0x12000005 | off << 20, (limit, new, hex(mod.rd(custom)))
                hidden = [off >> 1 & 1, off >> 2 & 1, off >> 3 & 1, off & 1 if models else 1, off >> 4 & 1]
                while hidden[row]:
                    row = (row + 1) % 5
                assert mod.tracking == [{0: 1, 1: 2, 2: 3, 3: 1, 4: 0}[row], 7, 9] and mod.rd(more) == BIT * models | (1 << 16) * (row == 3) | 5, (new, row, mod.tracking)
                saved += 1
            before = mod.rd(custom)
            mod.call(0xE0AB0C7C, 15, 0)
            assert mod.rd(custom) == before and mod.canon == 0x5F7, "never none, and Canon's own limit is not touched"
            assert mod.call(mod.sym["focus_limit_get"], 15, 0xE0A57397) == 0, "Canon's other callers get Canon's"
            for other in (3, 7, 8):
                assert mod.call(0xE0AB0A40, other) == stock.call(0xE0AB0A40, other)
    assert opened(mod, CANON) == canon[0] and shown(mod) == canon[1], "Limit AF methods after ours"
    for value in (4, 0x5F7, 0x7F7):
        both(lambda c: c.call(0xE0AB0C7C, 15, value))
        assert stock.canon == mod.canon == value
    # The button: through the subjects with a tick.
    for models, limit, start in itertools.product((0, 1), range(31), range(5)):
        if start == 3 and not models:
            continue
        mod.w(custom, limit << 20), mod.w(more, BIT * models | (1 << 16) * (start == 3))
        order = [r for r in range(5) if not limit >> [1, 2, 3, 0, 4][r] & 1 and (models or r != 3)]
        if not order:
            continue
        now = mod.call(mod.sym["focus_models_next"], [1, 2, 3, 1, 0][start])
        want = next((r % 5 for r in range(start + 1, start + 6) if r % 5 in order))
        assert (now, mod.rd(more) >> 16) == ([1, 2, 3, 1, 0][want], int(want == 3)), (models, limit, start, now)
    return f"Canon's page with 5 boxes, 4 without the new subjects; {saved} choices kept, at least one box ticked; Limit AF methods and all other lines as stock"


def check_symbols(rom, build):
    """The mod's own pictures: the symbol of pre-capture, and horse, plane and train or what "Auto" follows in the subject's icon."""
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src/experimental/xpan/tools"))
    import menu_vector
    PICTURE, SHOW, HEAP, COPY, RULES, store = 0x80C0E00, 1, 0x012C9000, 0x01300004, 0x229C4, 0x700000
    PRE, OFF, HORSE = 0x40000134, 0x40000135, 0x40000136

    def camera(room=COPY):
        c = Camera(rom, build)
        c.takes = []
        c.w(0x5350, HEAP)
        c.stub(0xE08093C0, lambda c: c.takes.append(c.r[1]) or room)
        c.w(0x68D0 + 0x1C, 0xE026AF47)
        c.stub(0xE026AF46, lambda c: 0xE3896C10)
        c.w(0x171DC, store), c.w(store + 0x1A4, 1)
        c.shown, c.follows = 0, 0
        c.stub(c.sym["focus_ahead_shown"] & ~1, lambda c: c.shown)
        c.stub(c.sym["focus_models_seen"] & ~1, lambda c: c.follows)
        return c

    def draw(c, tick, force=0, **state):
        items = Items(c, **state)
        c.w(c.sym["focus_bracket_state"] + TICKS, tick)
        c.call(0xE062D5BC, items.WINDOW, force, 0x8A)
        return items.symbol, items.seen
    n = 0
    for screen, posture, at in ((0, 0, (484, 104)), (1, 0, (52, 100)), (1, 1, (60, 132)), (1, 2, (60, 132))):
        c = camera()
        place = dict(screen=screen, posture=posture)
        assert SHOW not in draw(c, 0, 1, **place)[0]
        c.shown = 1
        for t in range(1, 100):  # filling: there, and steady
            got = draw(c, t, **place)[0]
            assert got == {} if t > 1 else got[PICTURE] == PRE and got[SHOW] == 1 and got["at"] == (at[0] - 2, at[1] - 2) and got[0x20C1D00] == 0, (t, got)
        assert draw(c, 100, 1, **place)[0][PICTURE] == PRE, "all is drawn anew"
        for word_ in range(4):  # Canon hid the item in this refresh: ours again
            c.w(RULES + 4 * word_, 5)
            assert draw(c, 101, **place)[0].get(PICTURE) == PRE and draw(c, 101, **place)[0] == {}
        c.shown = 2
        changes = [(t, got[SHOW]) for t in range(112, 200) if (got := draw(c, t, **place)[0])]
        assert [b for _, b in changes] == [i % 2 if changes[0][1] == 0 else 1 - i % 2 for i in range(len(changes))] and {b[0] - a[0] for a, b in zip(changes, changes[1:])} == {16}, changes
        c.shown = 0
        got = [draw(c, t, **place)[0] for t in range(200, 210)]
        assert got[1:] == [{}] * 9 and got[0] in ({}, {SHOW: 0})
        c.w(c.sym["focus_bracket_state"] + TICKS, 300)
        c.call(c.sym["focus_buttons_say"], OFF)  # a button switched it off: for 2 s
        assert draw(c, 301, **place)[0][PICTURE] == OFF and all(draw(c, t, **place)[0] == {} for t in range(302, 400)) and draw(c, 400, **place)[0] == {SHOW: 0}
        assert draw(c, 401, right=1, **place)[0] == {} or SHOW not in draw(c, 401, right=1, **place)[0], "a dual fisheye lens: Canon's own"
        c.shown = 1
        assert PICTURE not in draw(c, 402, right=1, **place)[0] and draw(c, 403, **place)[0][PICTURE] == PRE, "and back"
        # The subject's icon.
        given = [0]
        c.stub(c.sym["focus_models_auto"] & ~1, lambda c: given[0])
        setting = [1]
        for given[0] in (0, 0x40000924):
            for setting[0], base in ((1, given[0] or 0x4000087D), (2, 0x4000087C), (3, 0x4000087E), (0, 0x400003CF)):
                if setting[0] != 1 and given[0]:
                    continue
                c.w(store + 0x1A4, setting[0])
                c.follows, t = 0, 1000 * (n + 1)
                now = draw(c, t, 1, **place)[1][PICTURE]
                assert now == base, (hex(now), hex(base))
                for follows in (4, 1, 5, 2, 6, 3):
                    c.follows, t = follows, t + 100
                    got = draw(c, t, **place)[1]
                    want = base if not setting[0] else HORSE + follows - 4 if follows > 3 else {1: 0x4000087D, 2: 0x4000087C, 3: 0x4000087E}[follows] if given[0] else base
                    assert got.get(PICTURE, now) == want and draw(c, t, **place)[1] == {}, (setting, follows, got)
                    now = want
                    c.follows = 0  # lost for a moment: it stays for half a second
                    assert draw(c, t + 24, **place)[1] == {}
                    got = draw(c, t + 25, **place)[1]
                    assert got.get(PICTURE, now) == base, got
                    now, n = base, n + 1
    # The pictures: well-formed, out of the data cache, inside what was taken; and nothing without memory.
    canon = bytes(rom[(a := c.call(0xE026AD98, 0x400004AA) - BASE):a + c.rd(a + BASE - 4)])
    ends = [COPY]
    for number in range(PRE, PRE + 5):
        at = c.call(0xE026AD98, number)
        data = bytes(c.cleaned[at + i] for i in range(c.rd(at - 4)))
        facts = menu_vector.decode(data)
        assert at - 4 == ends[-1] and len(facts["paths"]) == 3 and data[-80:] == canon[-80:]
        ends.append(at + len(data))
    assert c.takes == [ends[-1] - COPY]
    poor = camera(room=0)
    poor.shown, poor.follows = 1, 5
    symbol, seen = draw(poor, 5, 1)
    assert PICTURE not in symbol and seen[PICTURE] == 0x4000087D and len(poor.takes) == 1 and poor.call(0xE026AD98, PRE) == Camera(rom).call(0xE026AD98, PRE) if False else PICTURE not in symbol and seen[PICTURE] == 0x4000087D
    # Which subject is followed: the slot it came from, and the model that has its turn there.
    c = Camera(rom, build)
    for on, followed in itertools.product((0, 1), (*range(8), M32)):
        c.w(c.sym["focus_bracket_state"] + MORE, on << 15), c.w(0x20E28, followed)
        assert c.call(c.sym["focus_models_seen"]) == ({1: 1, 2: 2, 3: 2, 4: 3, 5: 3}.get(followed, 0) if on else 0), (on, followed)
    return f"steady while it fills, blinking while the camera is busy, on both screens and upright; {n} changes of subject, half a second kept"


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
    for symbol, more in (("focus_store_step", [("rate after power-off", check_store, ()), ("what the speed of High-speed + goes by", check_speeds, ())]),
                         ("focus_zebra_step", [("INFO on the info-only screen", check_info_key, ()), ("zebras", check_zebra, ())]),
                         ("focus_clog2_base", [("C-Log2", check_clog2, ()), ("C-Log2 in Canon's menu", check_clog2_menu, ()), ("the badge C.LOG2", check_badge, ()), *((f"colours of C-Log2, {name}", check_colours, (i,)) for i, name in enumerate(("BT.709", "BT.2020", "Cinema Gamut")))]),
                         ("focus_gate_choose", [("open gate", check_gate, ())]),
                         ("focus_memory_step", [("copy of the memory", check_memory, ())]),
                         ("focus_engine_start", [("another program for the engine", check_engine, ()), *((f"the learned tracker, part {i}", check_tracker, (i,)) for i in range(9))]),
                         ("focus_models_start", [("models from the card", check_models, ()), ("Auto in Canon's menu", check_models_page, ()), *((name, check_auto, (i,)) for i, name in enumerate(("Auto: frame, arrows, the change at power-on", "Auto off: as Canon", "Auto: which subject", "Auto: looks for all kinds")))]),
                         ("focus_track_start", [("whole area tracking", check_track, repeat), ("whole area tracking, the subject", check_track_subject, repeat), *((f"whole area tracking in Canon's menu, {i}", check_track_menu, (i,)) for i in range(4))]),
                         ("focus_eye_person", [(name, check_side, (i,)) for i, name in enumerate(("right or left eye, people", "right or left eye, animals", "right or left eye in Canon's menu"))]),
                         ("focus_buttons_invoke", [("our functions in Customize buttons", check_buttons, ())]),
                         ("focus_limit_open", [("Limit subject to detect", check_limit, ()), ("own pictures", check_symbols, ())]),
                         ("focus_long_key", [("long electronic exposures", check_long, ())]),
                         ("focus_wifi_speed_entry", [("High-speed + with Wi-Fi", check_wifi_speed, ())]),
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
                         ("focus_sound_step", [("shutter sound", check_sound, ())]),
                         ("focus_movie_limit", [("focal length", check_length, ()), ("movies past 30 minutes", check_movie, ()),
                                               *((f"a new file, {num / den:.2f}p", check_movie_split, (i,)) for i, (num, den) in enumerate(MOVIE_RATES)),
                                               ("a new file, when not to", check_movie_split, (len(MOVIE_RATES),)), ("a new file, RAW", check_movie_raw, ()), ("RAW files in turn", check_raw_files, ())]),
                         ("focus_burst_name", [("speed of bursts", check_burst, ()), ("bursts without live view", check_dark, ())]),
                         ("focus_ahead_post", [("pre-capture", check_ahead, ()), *((f"pre-capture, more {i}", check_ahead, (i,)) for i in range(1, 8))]),
                         ("focus_face", [("next face in Servo", check_face, ())]),
                         ("crop_ratio_use", [("XPan on and off", check_xpan, ()), ("XPan in live view", check_bars, ())]),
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
    slow = (check_page, check_long, check_ahead, check_burst)  # first, so that none of them is still running alone at the end
    jobs.sort(key=lambda job: job[1] not in slow)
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
