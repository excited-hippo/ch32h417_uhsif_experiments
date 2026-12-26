#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Excited hippo
"""
uhsif_dis.py - disassembler for CH32H417 UHSIF state programs (see docs/UHSIF_manual.md).

A program consists of:
  * Wavedata          N entries x {left[3 words], right[3 words]} (96-bit waveform descriptors)
  * WavedataPosition  state number -> Wavedata entry (de-duplication map)
  * Transition        up to 32 x 16-bit truth tables (transition functions)
  * RegValue          76 x 32-bit config registers (UHSIF register block 0x000..0x12F), optional

Descriptor layout:
  [7:0] NEXT_STATE  [12:8] Fa  [17:13] Fb  [22:18] Fc  [27:23] Fd  [32:28] f0  [37:33] f1
  [45:38] Alpha_Left  [53:46] Alpha_Right  [85:54] Beta[31:0]  [93:86] REPEAT_COUNT
  [94] BETA_DEASSERT  [95] VALID
Semantics: the LEFT (RIGHT) descriptor stored for state S is the left (right) edge leaving S.
NEXT_STATE is the target; all other fields describe the state being entered: its outputs
(alpha/beta), repeat count, and its own outgoing conditions: left edge taken if f0(Fa..Fd),
else right edge if f1(Fa..Fd). LUT bit X = result when (in3,in2,in1,in0) = X, in0 = Fa.

Input sources:
  --lib FILE.a|FILE.o --prog NAME   WCH libUHSIF.a style symbols: UhsifWavedata_NAME,
                                    UhsifWavedataPosition_NAME, UhsifTransition_NAME
                                    (NAME = MASTER | Slave_FPGA | Slave_SOC). Registers:
                                    UhsifRegValue_MASTER for MASTER, else UhsifRegValue.
  --header FILE.h                   any C file with arrays named *Wavedata*, *WavedataPosition*,
                                    *Transition*, *RegValue* (e.g. the generated uhsif_state_machine.c).
  --raw FILE.bin --base B --wave ADDR:N [--pos ADDR:N] (--lut ADDR:N | --lut-values v,v,..)
        [--regs ADDR]               raw image; addresses are runtime addresses, file offset = ADDR - B.

Output: text listing (default), --dot (Graphviz), --json.
Names for lambdas/alphas/betas come from DEFAULT_NAMES below; override with --names names.json
({"lambda": {"26": "START"}, "beta": {"7": "IN_DATA"}, "alpha": {"2": "dq_oen"}}).
Names ending in '?' are unconfirmed guesses.
"""
import argparse
import os
import itertools
import json
import re
import struct
import sys

# ----------------------------------------------------------------------------- names
DEFAULT_NAMES = {
    # Confirmed on hardware unless marked '?'.
    # Lambdas 0..15 = CTL0..15 = UHSIF_PORT(15-n).
    "lambda": {**{str(i): f"CTL{i}" for i in range(16)},
               "18": "CTRL_CNT_HIT", "19": "ADDR_CNT_HIT", "20": "DATA_CNT_HIT",
               "21": "CTRL_CMP", "22": "ADDR_CMP?", "23": "DATA_CMP", "24": "DMA_WM",
               "25": "DMA_RDY", "26": "DMA_RDY_B", "27": "DMA_NOT_RDY", "28": "ONE",
               "29": "PKT_EVT(b30)", "30": "CPU_LAMBDA", "31": "ONE_31?"},
    "beta": {"0": "USER0", "1": "USER1", "2": "USER2", "3": "USER3", "4": "IN_ADDR?(b4)", "5": "IN_ADDR?(b5)",
             "6": "DR_DATA", "7": "IN_DATA", "12": "COUNT_CTRL", "13": "LD_CTRL_COUNT", "14": "COUNT_ADDR",
             "15": "LD_ADDR_COUNT", "16": "COUNT_DATA", "17": "LD_DATA_COUNT", "18": "INTR_CPU",
             "29": "COMMIT", "30": "PKT_END?"},
    "alpha": {"2": "dq_oen"},
}

# ----------------------------------------------------------------------------- registers
REG_NAMES = {
    0x000: "UHSIF_CONFIG", 0x004: "UHSIF_BUS_CONFIG", 0x008: "UHSIF_BUS_CONFIG2",
    0x00C: "UHSIF_AD_CONFIG", 0x010: "UHSIF_STATUS", 0x014: "UHSIF_INTR", 0x018: "UHSIF_INTR_MASK",
    0x024: "UHSIF_CTRL_BUS_DIRECTION", 0x028: "UHSIF_CTRL_BUS_DEFAULT",
    0x02C: "UHSIF_CTRL_BUS_POLARITY", 0x030: "UHSIF_CTRL_BUS_TOGGLE",
    0x074: "UHSIF_CTRL_COUNT_CONFIG", 0x078: "UHSIF_CTRL_COUNT_RESET", 0x07C: "UHSIF_CTRL_COUNT_LIMIT",
    0x080: "UHSIF_ADDR_COUNT_CONFIG", 0x084: "UHSIF_ADDR_COUNT_RESET", 0x088: "UHSIF_ADDR_COUNT_LIMIT",
    0x08C: "UHSIF_STATE_COUNT_CONFIG", 0x090: "UHSIF_STATE_COUNT_LIMIT",
    0x094: "UHSIF_DATA_COUNT_CONFIG", 0x098: "UHSIF_DATA_COUNT_RESET", 0x09C: "UHSIF_DATA_COUNT_LIMIT",
    0x0A0: "UHSIF_CTRL_COMP_VALUE", 0x0A4: "UHSIF_CTRL_COMP_MASK",
    0x0A8: "UHSIF_DATA_COMP_VALUE", 0x0AC: "UHSIF_DATA_COMP_MASK",
    0x0B0: "UHSIF_ADDR_COMP_VALUE", 0x0B4: "UHSIF_ADDR_COMP_MASK", 0x0B8: "UHSIF_DATA_CTRL",
    0x10C: "UHSIF_LAMBDA_STAT", 0x110: "UHSIF_ALPHA_STAT", 0x114: "UHSIF_BETA_STAT",
    0x118: "UHSIF_WAVEFORM_CTRL_STAT", 0x11C: "UHSIF_WAVEFORM_SWITCH",
    0x120: "UHSIF_WAVEFORM_SWITCH_TIMEOUT", 0x12C: "UHSIF_BETA_DEASSERT",
}
for i in range(16):
    REG_NAMES[0x034 + 4 * i] = f"UHSIF_CTRL_BUS_SELECT[{i}]"
for base, name in ((0x0BC, "UHSIF_INGRESS_DATA"), (0x0CC, "UHSIF_EGRESS_DATA"),
                   (0x0DC, "UHSIF_INGRESS_ADDRESS"), (0x0EC, "UHSIF_EGRESS_ADDRESS"),
                   (0x0FC, "UHSIF_THREAD_CONFIG")):
    for i in range(4):
        REG_NAMES[base + 4 * i] = f"{name}[{i}]"


def _bit(v, n):
    return (v >> n) & 1


def _f(v, lo, n):
    return (v >> lo) & ((1 << n) - 1)


def decode_reg(off, v):
    """Return a short field decode for the registers we understand."""
    if off == 0x000:
        names = [(31, "ENABLE"), (30, "PP_MODE"), (29, "WCH_B29"), (19, "A7OVERRIDE"), (15, "THREAD_IN_STATE"),
                 (13, "DATA_COMP_TOGGLE"), (12, "CTRL_COMP_TOGGLE"), (11, "ADDR_COMP_TOGGLE"),
                 (10, "ENDIAN_BIG"), (8, "SYNC"), (7, "DOUT_POP_EN"), (6, "DDR_MODE(no effect on CH32H417)"),
                 (5, "CLK_OUT"), (3, "CLK_INVERT"), (2, "DATA_COMP_EN"), (1, "ADDR_COMP_EN"),
                 (0, "CTRL_COMP_EN")]
        s = [n for b, n in names if _bit(v, b)]
        s.append("CLK_SOURCE=" + ("internal" if _bit(v, 4) else "EXTERNAL pin"))
        known = sum(1 << b for b, _ in names) | (1 << 4)
        if v & (1 << 9):
            s.append("bit9(not implemented on CH32H417, ignored)")
        if v & ~known & ~(1 << 9):
            s.append(f"undocumented=0x{v & ~known & ~(1 << 9):08x}")
        return ", ".join(s)
    if off == 0x004:
        return (f"BUS_WIDTH={8 * (1 + _f(v, 2, 2))}-bit, PIN_COUNT={_f(v, 0, 2)}, "
                f"MUX_MODE={_bit(v, 4)}, ADR_CTRL={_f(v, 5, 4)}, CE/WE/DLE/OE/DRQ_PRESENT="
                f"{_bit(v, 9)}{_bit(v, 10)}{_bit(v, 11)}{_bit(v, 12)}{_bit(v, 13)}, "
                f"FIO0/1_PRESENT={_bit(v, 14)}{_bit(v, 15)}, CNTR_PRESENT={_bit(v, 16)}, "
                f"ALE_PRESENT={_bit(v, 17)}")
    if off == 0x008:
        n = _f(v, 0, 3)
        if not n:
            return "STATE_FROM_CTRL=0 (normal)"
        src = [f"bit7<-L{_f(v, 24, 5)}"] + ([f"bit6<-L{_f(v, 16, 5)}"] if n >= 2 else []) + \
              ([f"bit5<-L{_f(v, 8, 5)}"] if n >= 3 else [])
        return f"STATE_FROM_CTRL={n}: state number " + ", ".join(src)
    if off == 0x00C and False:
        pass
    if off == 0x00C:
        dq = {0: "always out", 1: "always in", 2: "alpha dq_oen", 3: "rsvd"}[_f(v, 0, 2)]
        a = {0: "always out", 1: "always in", 2: "beta a_oen", 3: "rsvd"}[_f(v, 2, 2)]
        return (f"DQ_OEN_CFG={dq}, A_OEN_CFG={a}, AIN_SELECT={_f(v, 4, 2)}, "
                f"AOUT_SELECT={_f(v, 6, 2)}, DOUT_SELECT={'data counter' if _bit(v, 8) else 'socket'}, "
                f"AIN_DATA={_bit(v, 9)}, "
                f"ADDRESS_THREAD={_f(v, 16, 2)}, DATA_THREAD={_f(v, 18, 2)}")
    if 0x0FC <= off <= 0x108:
        return (f"ENABLE={_bit(v, 31)}, WATERMARK={_f(v, 16, 14)}, BURST_SIZE=2^{_f(v, 8, 4)}, "
                f"WM_CFG={_bit(v, 7)}, THREAD_SOCK={_f(v, 0, 5)}" + (", WCH_B30" if _bit(v, 30) else "")
                + ("  [watermark 0: lambda 24 (DMA_WM) never fires]" if not _f(v, 16, 14) else ""))
    if off in (0x010, 0x014, 0x018):
        bits = {0: "DONE", 1: "INTR", 2: "SWITCH_TIMEOUT", 3: "CRC_ERROR", 4: "ADDR_CNT_HIT",
                5: "DATA_CNT_HIT", 6: "CTRL_CNT_HIT", 7: "ADDR_COMP_HIT", 8: "DATA_COMP_HIT",
                9: "CTRL_COMP_HIT", 10: "WAVEFORM_BUSY", 11: "B30_EVENT(WCH)"}
        out = [n for b, n in bits.items() if _bit(v, b)]
        if off == 0x010 and v >> 24:
            out.append(f"INTERRUPT_STATE={v >> 24}")
        return ", ".join(out)
    if off == 0x024:
        outs = [f"CTL{i}" for i in range(16) if _f(v, 2 * i, 2) == 1]
        other = [f"CTL{i}={_f(v, 2 * i, 2)}" for i in range(16) if _f(v, 2 * i, 2) > 1]
        return "outputs: " + (", ".join(outs) or "-") + ("; " + ", ".join(other) if other else "")
    if off in (0x028, 0x02C, 0x030):
        return "CTL " + (", ".join(str(i) for i in range(16) if _bit(v, i)) or "-")
    if 0x034 <= off <= 0x070:
        k = v & 0x1F
        src = (f"alpha{k}" if k < 4 else f"beta{k - 8}" if 8 <= k < 12 else
               f"thread{k - 16} empty/full" if 16 <= k < 20 else f"thread{k - 20} partial" if 20 <= k < 24 else
               {24: "current thread empty/full", 25: "current thread partial", 26: "PP_DRQR5"}.get(k, "logic 0"))
        return f"CTL{(off - 0x034) // 4} <- {src}"
    if off == 0x074:
        return (f"ENABLE={_bit(v, 0)}, UP={_bit(v, 1)}, RELOAD={_bit(v, 2)}, SW_RESET={_bit(v, 3)}, "
                f"CONNECT={_f(v, 4, 4)}")
    if off in (0x080, 0x094):
        return (f"ENABLE={_bit(v, 0)}, RELOAD={_bit(v, 1)}, SW_RESET={_bit(v, 2)}, UP={_bit(v, 3)}, "
                f"INCREMENT={_f(v, 8, 8)}")
    if off == 0x08C:
        return f"ENABLE={_bit(v, 0)}, SW_RESET={_bit(v, 1)}"
    if off == 0x118:
        return (f"ALPHA_INIT=0x{_f(v, 16, 8):02x}, CPU_LAMBDA={_bit(v, 11)}, "
                + ("WCH_B12, " if _bit(v, 12) else "") +
                f"ENGINE_STAT={_f(v, 8, 3)}, PAUSE={_bit(v, 1)}, WAVEFORM_VALID={_bit(v, 0)}")
    return ""


# ----------------------------------------------------------------------------- descriptors
FIELDS = (("next", 0, 8), ("fa", 8, 5), ("fb", 13, 5), ("fc", 18, 5), ("fd", 23, 5),
          ("f0", 28, 5), ("f1", 33, 5), ("alpha_l", 38, 8), ("alpha_r", 46, 8),
          ("beta", 54, 32), ("repeat", 86, 8), ("beta_deassert", 94, 1), ("valid", 95, 1))


def decode_desc(words):
    v = words[0] | (words[1] << 32) | (words[2] << 64)
    d = {name: (v >> lo) & ((1 << n) - 1) for name, lo, n in FIELDS}
    d["raw"] = tuple(words)
    return d


def bitlist(x):
    return [i for i in range(32) if (x >> i) & 1]


# ----------------------------------------------------------------------------- LUT -> expression
def lut_expr(lut, inputs):
    """Minimal sum-of-products for a 16-bit truth table over inputs[0..3] (in0..in3)."""
    if lut == 0x0000:
        return "false"
    if lut == 0xFFFF:
        return "true"
    # which inputs actually matter
    used = [i for i in range(4)
            if any(((lut >> x) & 1) != ((lut >> (x ^ (1 << i))) & 1) for x in range(16))]
    minterms = {x for x in range(16) if (lut >> x) & 1}
    # implicants: assign each used var to 0/1/don't-care
    implicants = []
    for combo in itertools.product((0, 1, None), repeat=len(used)):
        cover = {x for x in range(16)
                 if all(c is None or ((x >> used[k]) & 1) == c for k, c in enumerate(combo))}
        if cover and cover <= minterms:
            implicants.append((combo, cover))
    # keep prime implicants only
    primes = [p for p in implicants
              if not any(p[1] < q[1] for q in implicants)]
    best = None
    for r in range(1, len(primes) + 1):
        for sel in itertools.combinations(primes, r):
            if set().union(*(s[1] for s in sel)) == minterms:
                cost = sum(sum(c is not None for c in s[0]) for s in sel)
                if best is None or cost < best[0]:
                    best = (cost, sel)
        if best:
            break
    terms = []
    for combo, _ in best[1]:
        lits = [("" if c else "!") + inputs[used[k]] for k, c in enumerate(combo) if c is not None]
        terms.append(" & ".join(lits) if lits else "true")
    return " | ".join(f"({t})" if " & " in t and len(terms) > 1 else t for t in terms)


# ----------------------------------------------------------------------------- loaders
def _ar_members(data):
    if not data.startswith(b"!<arch>\n"):
        return [("", data)]
    out, off = [], 8
    while off + 60 <= len(data):
        hdr = data[off:off + 60]
        name = hdr[:16].decode(errors="replace").strip()
        size = int(hdr[48:58].decode().strip())
        out.append((name, data[off + 60:off + 60 + size]))
        off += 60 + size + (size & 1)
    return out


def _elf_sections(obj):
    if obj[:4] != b"\x7fELF" or obj[4] != 1 or obj[5] != 1:
        raise ValueError("not a little-endian ELF32 object")
    shoff, = struct.unpack_from("<I", obj, 0x20)
    shentsize, shnum, shstrndx = struct.unpack_from("<HHH", obj, 0x2E)
    hdrs = [struct.unpack_from("<IIIIIIIIII", obj, shoff + i * shentsize) for i in range(shnum)]
    strtab = hdrs[shstrndx]
    secs = {}
    for h in hdrs:
        name_off, _type, _flags, _addr, off, size = h[:6]
        s = strtab[4] + name_off
        name = obj[s:obj.index(b"\0", s)].decode()
        secs[name] = obj[off:off + size] if _type != 8 else b"\0" * size  # NOBITS
    return secs


def load_lib(path, prog):
    data = open(path, "rb").read()
    secs = {}
    for _, member in _ar_members(data):
        try:
            secs.update(_elf_sections(member))
        except ValueError:
            pass

    lower = {n.lower(): n for n in secs}

    def get(sym):  # WCH mixes case, e.g. UhsifWavedata_MASTER but UhsifTransition_Master
        for prefix in (".rodata.", ".data.", ".bss."):
            n = lower.get((prefix + sym).lower())
            if n is not None:
                return secs[n]
        return None

    wave = get(f"UhsifWavedata_{prog}")
    if wave is None:
        avail = sorted(n.split("UhsifWavedata_")[1] for n in secs if "UhsifWavedata_" in n)
        raise SystemExit(f"no program '{prog}' in {path}; available: {', '.join(avail)}")
    pos = get(f"UhsifWavedataPosition_{prog}")
    lut = get(f"UhsifTransition_{prog}")
    regs = get("UhsifRegValue_MASTER" if prog.upper() == "MASTER" else "UhsifRegValue")
    if lut is None:
        raise SystemExit(f"no UhsifTransition_{prog} table in {path}")
    return (_words6(wave), list(pos) if pos else None,
            list(struct.unpack(f"<{len(lut) // 2}H", lut[:len(lut) // 2 * 2])),
            list(struct.unpack("<76I", regs)) if regs and len(regs) >= 304 else None)


def _words6(blob):
    return [struct.unpack_from("<6I", blob, i * 24) for i in range(len(blob) // 24)]


def _c_numbers(text):
    return [int(x, 0) for x in re.findall(r"0[xX][0-9a-fA-F]+|\b\d+\b", text)]


def load_header(path):
    src = open(path, encoding="utf-8", errors="replace").read()
    src = re.sub(r"/\*.*?\*/|//[^\n]*", "", src, flags=re.S)
    arrays = {}
    for m in re.finditer(r"(\w+)\s*(?:\[[^\]]*\]\s*)+=\s*\{(.*?)\}\s*;", src, flags=re.S):
        arrays[m.group(1)] = m.group(2)

    def find(*must, exclude=()):
        for name, body in arrays.items():
            if all(k.lower() in name.lower() for k in must) and \
                    not any(k.lower() in name.lower() for k in exclude):
                return body
        return None

    wave = find("wavedata", exclude=("position",))
    if wave is None:
        raise SystemExit(f"no *Wavedata* array found in {path}")
    nums = _c_numbers(wave)
    wave6 = [tuple(nums[i:i + 6]) for i in range(0, len(nums) - len(nums) % 6, 6)]
    pos = find("wavedataposition")
    lut = find("transition")
    regs = find("regvalue")
    return (wave6, _c_numbers(pos) if pos else None, _c_numbers(lut) if lut else [0, 0xFFFF],
            _c_numbers(regs) if regs else None)


def _addr_n(s):
    a, _, n = s.partition(":")
    return int(a, 0), int(n, 0)


def load_raw(args):
    data = open(args.raw, "rb").read()
    base = int(args.base, 0)

    def rd(addr, n):
        off = addr - base
        if off < 0 or off + n > len(data):
            raise SystemExit(f"address 0x{addr:x} (+{n}) is outside the image")
        return data[off:off + n]

    wa, wn = _addr_n(args.wave)
    wave = _words6(rd(wa, 24 * wn))
    pos = None
    if args.pos:
        pa, pn = _addr_n(args.pos)
        pos = list(rd(pa, pn))
    if args.lut:
        la, ln = _addr_n(args.lut)
        lut = list(struct.unpack(f"<{ln}H", rd(la, 2 * ln)))
    else:
        lut = [int(x, 0) for x in (args.lut_values or "0,0xffff").split(",")]
    regs = list(struct.unpack("<76I", rd(int(args.regs, 0), 304))) if args.regs else None
    return wave, pos, lut, regs


# ----------------------------------------------------------------------------- model
class Program:
    def __init__(self, wave, pos, lut, regs, names):
        self.wave, self.lut, self.regs, self.names = wave, lut, regs, names
        self.pos = pos if pos is not None else list(range(len(wave)))
        # UHSIF_BUS_CONFIG2.STATE_FROM_CTRL: top state-number bits come from lambdas at runtime
        cfg2 = regs[2] if regs and len(regs) > 2 else 0
        self.bank_bits = min(_f(cfg2, 0, 3), 3)
        self.bank_src = [_f(cfg2, 24, 5), _f(cfg2, 16, 5), _f(cfg2, 8, 5)][:self.bank_bits]
        self.low_mask = 0xFF >> self.bank_bits
        self.edges = []          # (state, side, desc)
        self.enter = {}          # state -> list of descs entering it
        for s, e in enumerate(self.pos):
            if e >= len(wave):
                continue
            for side, words in (("L", wave[e][:3]), ("R", wave[e][3:])):
                if not any(words):
                    continue
                d = decode_desc(words)
                if not d["valid"]:
                    continue
                self.edges.append((s, side, d))
                self.enter.setdefault(d["next"] & self.low_mask, []).append((s, side, d))

    def name(self, kind, n):
        return self.names.get(kind, {}).get(str(n), f"{kind[0].upper()}{n}")

    def inputs(self, d):
        return [self.name("lambda", d[k]) for k in ("fa", "fb", "fc", "fd")]

    def cond(self, d, which):
        idx = d[which]
        if idx >= len(self.lut):
            return f"f{idx}=<LUT out of range>"
        return lut_expr(self.lut[idx], self.inputs(d))

    def state_props(self, s):
        """Properties of state s, taken from the edges that enter it (they should agree)."""
        ents = self.enter.get(s & self.low_mask, [])
        if not ents:
            return None, []
        keys = ("fa", "fb", "fc", "fd", "f0", "f1", "alpha_l", "alpha_r", "beta", "repeat",
                "beta_deassert")
        variants = {tuple(d[k] for k in keys) for _, _, d in ents}
        return ents[0][2], [] if len(variants) == 1 else sorted(variants)


# ----------------------------------------------------------------------------- output
def fmt_set(prog, kind, mask):
    return ", ".join(prog.name(kind, b) for b in bitlist(mask)) or "-"


def print_text(prog, out):
    w = out.write
    w(f"; {len(prog.wave)} wavedata entries, {len(prog.pos)} state slots, "
      f"{len(prog.lut)} transition LUTs\n")
    w("; LUTs: " + "  ".join(f"#{i}=0x{v:04x}" for i, v in enumerate(prog.lut)) + "\n\n")

    if prog.bank_bits:
        bits = ", ".join(f"bit{7 - i}=L{l}" for i, l in enumerate(prog.bank_src))
        w(f"; BANKED STATES: upper {prog.bank_bits} state bit(s) come from inputs at runtime ({bits}).\n"
          f";   NEXT_STATE only selects the low bits; state S+{1 << (8 - prog.bank_bits)}*k is "
          f"state S in bank k.\n\n")
    states = sorted({s for s, _, _ in prog.edges} | set(prog.enter))
    for s in states:
        props, conflicts = prog.state_props(s)
        outs = [(side, d) for st, side, d in prog.edges if st == s]
        if props is None and not outs:
            continue
        bank = s >> (8 - prog.bank_bits) if prog.bank_bits else 0
        tag = f"  = state {s & prog.low_mask} in bank {bank}" if bank else ""
        w(f"STATE {s}{tag}" + (f"   (wavedata entry {prog.pos[s]})" if s < len(prog.pos) else "") + "\n")
        if props is None:
            w("    ; nothing in the tables enters this state: it is a start state (entered via\n"
              "    ; UHSIF_WAVEFORM_SWITCH) or unused, so its own exit conditions are unknown here\n")
        else:
            d = props
            w(f"    actions : beta[{fmt_set(prog, 'beta', d['beta'])}]"
              f"{'  (deassert after 1 clk)' if d['beta_deassert'] else ''}\n")
            # alpha timing (hardware-verified, sec. 17): these are the outputs applied when THIS
            # state is left via its left (if) / right (elif) edge, i.e. visible in the next state
            w(f"    outputs : on leaving via if: alpha[{fmt_set(prog, 'alpha', d['alpha_l'])}]  "
              f"via elif: alpha[{fmt_set(prog, 'alpha', d['alpha_r'])}]\n")
            if d["repeat"]:
                w(f"    repeat  : stays {d['repeat'] + 1} cycles\n")
            w(f"    inputs  : A={prog.inputs(d)[0]} B={prog.inputs(d)[1]} "
              f"C={prog.inputs(d)[2]} D={prog.inputs(d)[3]}\n")
            if conflicts:
                w(f"    ; WARNING: {len(conflicts)} different descriptors enter this state\n")
        for side, d in sorted(outs, key=lambda x: x[0]):
            # condition comes from THIS state's properties (f0 for left, f1 for right)
            if props is not None:
                c = prog.cond(props, "f0" if side == "L" else "f1")
            else:
                c = "?"
            kw = "if  " if side == "L" else "elif"
            tgt = f"STATE {d['next'] & prog.low_mask}" + ("+bank" if prog.bank_bits else "")
            w(f"    {kw} {c:<40s} -> {tgt}   [{side}]\n")
        w("\n")

    notes = check_program(prog)
    if notes:
        w("; ---- checks (known CH32H417 pitfalls, see UHSIF_manual.md) ----\n")
        for n in notes:
            w(f";  ! {n}\n")
        w("\n")

    if prog.regs:
        w("; ---- configuration registers (UHSIF block 0x000-0x12F) ----\n")
        for i, v in enumerate(prog.regs):
            off = 4 * i
            if v == 0:
                continue
            name = REG_NAMES.get(off, f"RSVD_{off:03X}")
            dec = decode_reg(off, v)
            w(f"  +0x{off:03X} {name:<28s} 0x{v:08x}  {dec}\n")


IN_DATA, B4, B5, READY_LAMBDAS = 7, 4, 5, {25, 26, 27}


def check_program(prog):
    """Warn about behaviour verified on hardware (UHSIF_manual.md sec. 5-10)."""
    notes = []
    states = sorted({s for s, _, _ in prog.edges} | set(prog.enter))
    props = {s: prog.state_props(s)[0] for s in states}
    for s, d in props.items():
        if d and d["beta"] >> IN_DATA & 1 and d["beta"] & ((1 << B4) | (1 << B5)):
            notes.append(f"state {s}: IN_DATA together with beta 4/5 captures nothing on hardware "
                         f"(beta 4/5 suppress the sample; WeAct's half sample rate came from this)")
    # capture reachable from a start state before any state that waits for DMA ready
    starts = [s for s in states if props.get(s) is None]
    seen, todo = set(), list(starts)
    while todo:
        s = todo.pop()
        if s in seen:
            continue
        seen.add(s)
        d = props.get(s)
        if d and d["beta"] >> IN_DATA & 1:
            notes.append(f"state {s}: IN_DATA reachable from start state {starts} without first waiting "
                         f"for DMA ready (lambda 25/26): on hardware this captures nothing")
            continue
        gate = d and {d[k] for k in ("fa", "fb", "fc", "fd")} & READY_LAMBDAS
        if gate:
            continue
        todo += [e["next"] & prog.low_mask for st, _, e in prog.edges if st == s]
    if prog.regs:
        c, t0 = prog.regs[0], prog.regs[63] if len(prog.regs) > 63 else 0
        if c >> 6 & 1:
            notes.append("UHSIF_CONFIG.DDR_MODE is set: it has no effect on the CH32H417 (single-edge only)")
        if c >> 4 & 1 and not c >> 5 & 1:          # internal clock without CLK_OUT = slave setup
            notes.append("UHSIF_CONFIG.CLK_SOURCE=internal in the image: WCH's UHSIF_Start forces the external "
                         "clock in slave mode; set it after UHSIF_Start")
        uses24 = any(d and 24 in {d[k] for k in ("fa", "fb", "fc", "fd")} for d in props.values())
        if uses24 and not (t0 >> 16 & 0x3FFF):
            notes.append("program waits on lambda 24 (DMA watermark) but THREAD_CONFIG[0] watermark is 0 "
                         "(and UHSIF_Line_Cfg overwrites it with its water_mark_value argument)")
    return notes


def print_dot(prog, out):
    w = out.write
    w("digraph uhsif {\n  rankdir=LR; node [shape=box, fontname=monospace];\n")
    for s in sorted({s for s, _, _ in prog.edges} | set(prog.enter)):
        props, _ = prog.state_props(s)
        label = f"S{s}"
        if props:
            label += f"\\nbeta[{fmt_set(prog, 'beta', props['beta'])}]"
        w(f'  S{s} [label="{label}"];\n')
    for s, side, d in prog.edges:
        props, _ = prog.state_props(s)
        c = prog.cond(props, "f0" if side == "L" else "f1") if props else "?"
        w(f'  S{s} -> S{d["next"]} [label="{side}: {c}"];\n')
    w("}\n")


def print_json(prog, out):
    edges = [{"state": s, "side": side, "next": d["next"],
              "raw": [f"0x{x:08x}" for x in d["raw"]],
              **{k: d[k] for k, _, _ in FIELDS}} for s, side, d in prog.edges]
    json.dump({"lut": prog.lut, "positions": prog.pos, "edges": edges,
               "regs": prog.regs}, out, indent=1)
    out.write("\n")


# ----------------------------------------------------------------------------- main
def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[1],
                                 formatter_class=argparse.RawDescriptionHelpFormatter,
                                 epilog=__doc__)
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--lib", help="WCH libUHSIF.a or extracted lib.o")
    src.add_argument("--header", help="C file with the tables (e.g. uhsif_state_machine.c)")
    src.add_argument("--raw", help="raw firmware image")
    ap.add_argument("--prog", default="Slave_FPGA", help="program name for --lib")
    ap.add_argument("--base", default="0", help="--raw: runtime address of file offset 0")
    ap.add_argument("--wave", help="--raw: ADDR:COUNT of Wavedata (24-byte entries)")
    ap.add_argument("--pos", help="--raw: ADDR:COUNT of WavedataPosition (bytes)")
    ap.add_argument("--lut", help="--raw: ADDR:COUNT of Transition table (16-bit)")
    ap.add_argument("--lut-values", help="--raw: comma-separated LUT values instead of --lut")
    ap.add_argument("--regs", help="--raw: ADDR of the 76-word register image")
    ap.add_argument("--names", help="JSON file with lambda/alpha/beta names")
    ap.add_argument("--no-default-names", action="store_true", help="use plain L/A/B numbers")
    fmt = ap.add_mutually_exclusive_group()
    fmt.add_argument("--dot", action="store_true", help="Graphviz output")
    fmt.add_argument("--json", action="store_true", help="JSON output")
    fmt.add_argument("--uhs", action="store_true", help="decompile into the readable language (.uhs), verified "
                     "by recompiling (see uhsif_decomp.py)")
    args = ap.parse_args(argv)

    if args.lib:
        wave, pos, lut, regs = load_lib(args.lib, args.prog)
    elif args.header:
        wave, pos, lut, regs = load_header(args.header)
    else:
        if not args.wave:
            ap.error("--raw needs --wave ADDR:COUNT")
        wave, pos, lut, regs = load_raw(args)

    names = {} if args.no_default_names else json.loads(json.dumps(DEFAULT_NAMES))
    if args.names:
        for kind, m in json.load(open(args.names)).items():
            names.setdefault(kind, {}).update({str(k): v for k, v in m.items()})

    if args.uhs:
        import uhsif_decomp
        meta = {}
        if args.header:
            text = open(args.header).read()
            sibling = os.path.splitext(args.header)[0] + ".h"         # state machine: .c tables + .h params
            if args.header.endswith(".c") and os.path.exists(sibling):
                text += open(sibling).read()
            meta = uhsif_decomp.header_meta(text)
        title = args.header or (f"{args.lib} ({args.prog})" if args.lib else args.raw)
        try:
            text, _ = uhsif_decomp.decompile(wave, pos, lut, regs or list(__import__("uhsif_asm").BASE_REGS),
                                             meta, os.path.basename(title))
        except uhsif_decomp.DecompError as e:
            sys.exit(f"cannot decompile: {e}")
        sys.stdout.write(text)
        return
    prog = Program(wave, pos, lut, regs, names)
    (print_dot if args.dot else print_json if args.json else print_text)(prog, sys.stdout)


if __name__ == "__main__":
    try:
        main()
    except BrokenPipeError:  # e.g. piped into head
        sys.exit(0)
