#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Excited hippo
"""uhsif_asm.py - back end of the UHSIF tools.

Programs are written in the readable language (.uhs, tools/uhsif_lang.py, tools/UHSIF_LANGUAGE.md),
which compiles through this module. This module holds:
  * the program model (State, Program) and the condition / truth-table code
  * compile_program(): state numbering, 16-bit transition LUTs, the 96-bit waveform descriptors (entering edge
    carries the entered state's properties; alpha rule), the 76-register image (build_regs)
  * emit_header() (C header for the open driver uhsif_prog.c), emit_dot()

No command line of its own: use uhsif_lang.py.
"""
import importlib.util
import os
import re

HERE = os.path.dirname(os.path.abspath(__file__))

# ----------------------------------------------------------------------------- vocabulary (manual sec. 6-7)
ACTIONS = {"USER0": 0, "USER1": 1, "USER2": 2, "USER3": 3, "DR_DATA": 6, "IN_DATA": 7,
           "COUNT_CTRL": 12, "LD_CTRL_COUNT": 13, "COUNT_ADDR": 14, "LD_ADDR_COUNT": 15,
           "COUNT_DATA": 16, "LD_DATA_COUNT": 17, "INTR_CPU": 18, "COMMIT": 29,
           "IN_ADDR_B4": 4, "IN_ADDR_B5": 5, "PKT_END": 30}
INPUTS = {**{f"CTL{i}": i for i in range(16)},
          "CTRL_CNT_HIT": 18, "ADDR_CNT_HIT": 19, "DATA_CNT_HIT": 20, "CTRL_CMP": 21, "ADDR_CMP": 22,
          "DATA_CMP": 23, "DMA_WM": 24, "DMA_RDY": 26, "DMA_RDY_A": 25, "DMA_NOT_RDY": 27,
          "ONE": 28, "CPU_LAMBDA": 30}
ONE = 28
A_DQ_OEN = 1 << 2

# tested register image (WCH slave image as modified by WeAct / our test firmware), 76 words
BASE_REGS = [0] * 76
for off, val in {0x000: 0x80008100, 0x004: 0x00000063, 0x00C: 0x00000046, 0x018: 0x00007800,
                 0x01C: 0x00000082, 0x020: 0x00000782, 0x028: 0x0000FFFF, 0x074: 0x00000006,
                 0x07C: 0x0000FFFF, 0x080: 0x0000010A, 0x088: 0x0000FFFF, 0x090: 0x0000FFFF,
                 0x094: 0x0000010A, 0x09C: 0x0000FFFF, 0x0FC: 0x80010400, 0x100: 0x80010401,
                 0x104: 0x80010402, 0x108: 0x80010403, 0x12C: 0xFFFFFFC1}.items():
    BASE_REGS[off // 4] = val


class AsmError(Exception):
    pass


# ----------------------------------------------------------------------------- conditions
TOKEN = re.compile(r"\s*(lambda\s*\[\s*\d+\s*\]|[A-Za-z_][A-Za-z0-9_]*|\d+|&&|\|\||[!&|()])")


def parse_cond(text, resolve):
    """Parse a condition into a nested tuple; resolve(name) -> (lambda, invert)."""
    toks, pos = [], 0
    text = text.strip()
    while pos < len(text):
        m = TOKEN.match(text, pos)
        if not m:
            raise AsmError(f"bad condition near '{text[pos:]}'")
        toks.append(m.group(1).replace(" ", ""))
        pos = m.end()
    toks.append(None)
    i = 0

    def peek():
        return toks[i]

    def take():
        nonlocal i
        i += 1
        return toks[i - 1]

    def p_or():
        n = p_and()
        while peek() in ("||", "|"):
            take()
            n = ("or", n, p_and())
        return n

    def p_and():
        n = p_not()
        while peek() in ("&&", "&"):
            take()
            n = ("and", n, p_not())
        return n

    def p_not():
        if peek() == "!":
            take()
            return ("not", p_not())
        if peek() == "(":
            take()
            n = p_or()
            if take() != ")":
                raise AsmError(f"missing ')' in '{text}'")
            return n
        t = take()
        if t is None:
            raise AsmError(f"incomplete condition '{text}'")
        if t in ("1", "0"):
            return ("const", t == "1")
        m = re.fullmatch(r"lambda\[(\d+)\]", t)
        lam, inv = (int(m.group(1)), False) if m else resolve(t)
        if not 0 <= lam < 32:
            raise AsmError(f"lambda {lam} out of range")
        return ("not", ("var", lam)) if inv else ("var", lam)

    tree = p_or()
    if peek() is not None:
        raise AsmError(f"unexpected '{peek()}' in condition '{text}'")
    return tree


def cond_vars(t, acc):
    if t[0] == "var":
        acc.append(t[1]) if t[1] not in acc else None
    elif t[0] in ("and", "or"):
        cond_vars(t[1], acc)
        cond_vars(t[2], acc)
    elif t[0] == "not":
        cond_vars(t[1], acc)
    return acc


def cond_eval(t, env):
    k = t[0]
    if k == "const":
        return t[1]
    if k == "var":
        return env[t[1]]
    if k == "not":
        return not cond_eval(t[1], env)
    a, b = cond_eval(t[1], env), cond_eval(t[2], env)
    return (a and b) if k == "and" else (a or b)


def truth_table(t, inputs):
    """16-bit LUT: bit X = value for (D,C,B,A) = X; inputs[0] = A."""
    lut = 0
    for x in range(16):
        env = {lam: bool(x >> i & 1) for i, lam in enumerate(inputs)}
        if cond_eval(t, env):
            lut |= 1 << x
    return lut


# ----------------------------------------------------------------------------- program model
class State:
    def __init__(self, name, line=0):
        self.name, self.line = name, line
        self.actions, self.outputs = [], []
        self.repeat, self.pulse = 0, False
        self.exits = []          # list of (cond_tree, target_name)


class Program:
    def __init__(self):
        self.states = {}
        self.order = []
        self.start = None
        self.cfg = {"bus": 8, "clock": ("external", "rising"), "threads": {}, "counters": {},
                    "comparators": {}, "signals": {}, "pins": {}, "data": "input", "dout": "socket",
                    "regs": {}, "clock_pin": "PD9", "ports": 0}
        self.actions = dict(ACTIONS)

    def resolve_input(self, name):
        if name in self.cfg["signals"]:
            return self.cfg["signals"][name]
        if name in INPUTS:
            return INPUTS[name], False
        raise AsmError(f"unknown input '{name}' (use a signal, a known name or lambda[n])")


# ----------------------------------------------------------------------------- C-like parser
def parse_number(s):
    return int(s, 0)


def pin_source(s):
    if m := re.fullmatch(r"alpha([0-3])", s):
        return int(m.group(1))
    if m := re.fullmatch(r"beta([0-3])", s):
        return 8 + int(m.group(1))
    if m := re.fullmatch(r"thread([0-3])_full", s):
        return 16 + int(m.group(1))
    if m := re.fullmatch(r"thread([0-3])_partial", s):
        return 20 + int(m.group(1))
    raise AsmError(f"pin source '{s}' (alpha0-3, beta0-3, threadN_full, threadN_partial)")


# ----------------------------------------------------------------------------- compiler
def compile_program(prog):
    if not prog.states:
        raise AsmError("no states")
    start = prog.start or prog.order[0]
    if start not in prog.states:
        raise AsmError(f"start state '{start}' not defined")
    for st in prog.states.values():
        for _, tgt in st.exits:
            if tgt not in prog.states:
                raise AsmError(f"state {st.name}: goto unknown state '{tgt}'")
    names = ["START"] + [n for n in prog.order]
    if len(names) > 256:
        raise AsmError("more than 255 states")
    num = {n: i for i, n in enumerate(names)}
    base_alpha = 0
    if prog.cfg["data"] == "input":
        base_alpha = A_DQ_OEN                   # alpha 2 = dq_oen keeps the data lines as inputs
    # data "alpha" (.uhs: data bidir): direction per state, alpha 2 only where the program sets it

    luts = [0x0000]                             # LUT 0 = false (no exit)

    def lut_index(v):
        if v not in luts:
            luts.append(v)
            if len(luts) > 32:
                raise AsmError("more than 32 distinct transition functions")
        return luts.index(v)

    info = {}
    for n in prog.order:
        st = prog.states[n]
        inputs = []
        for cond, _ in st.exits:
            cond_vars(cond, inputs)
        if len(inputs) > 4:
            raise AsmError(f"state {n}: {len(inputs)} distinct inputs, the hardware allows 4")
        f = [lut_index(truth_table(c, inputs)) for c, _ in st.exits] + [0, 0]
        beta = 0
        for b in st.actions:
            beta |= 1 << b
        info[n] = {"inputs": inputs + [ONE] * (4 - len(inputs)), "f0": f[0], "f1": f[1], "beta": beta,
                   "repeat": st.repeat, "pulse": st.pulse,
                   "out": sum(1 << a for a in st.outputs) | base_alpha}

    def descriptor(target):
        """Edge entering `target`: carries the target's properties; alpha = outputs of the states the
        target leaves to (hardware rule: alpha applies when the entered state is left)."""
        i, st = info[target], prog.states[target]
        tl = info[st.exits[0][1]]["out"] if len(st.exits) > 0 else 0    # no such edge: unused
        tr = info[st.exits[1][1]]["out"] if len(st.exits) > 1 else 0
        a, b, c, d = i["inputs"]
        w0 = num[target] | a << 8 | b << 13 | c << 18 | d << 23 | (i["f0"] & 15) << 28
        w1 = (i["f0"] >> 4 & 1) | (i["f1"] & 31) << 1 | tl << 6 | tr << 14 | (i["beta"] & 0x3FF) << 22
        w2 = (i["beta"] >> 10) | (i["repeat"] & 0xFF) << 22 | int(i["pulse"]) << 30 | 1 << 31
        return [w0, w1, w2]

    wave = []
    zero = [0, 0, 0]
    wave.append(descriptor(start) + zero)       # state 0 START -> start (left edge, always taken)
    for n in prog.order:
        st = prog.states[n]
        left = descriptor(st.exits[0][1]) if len(st.exits) > 0 else zero
        right = descriptor(st.exits[1][1]) if len(st.exits) > 1 else zero
        wave.append(left + right)
    regs = build_regs(prog, info[start]["out"] if start in info else base_alpha)
    return {"names": names, "wave": wave, "pos": list(range(len(wave))), "luts": luts, "regs": regs,
            "start": start}


def build_regs(prog, alpha_init):
    c, r = prog.cfg, list(BASE_REGS)
    width = {8: 0, 16: 1, 24: 2, 32: 3}[c["bus"]]
    r[1] = (r[1] & ~0xC) | width << 2
    kind, arg = c["clock"]
    r[0] &= ~((1 << 3) | (1 << 4) | (1 << 5))
    if kind == "external" and arg == "falling":
        r[0] |= 1 << 3
    if kind == "internal":
        r[0] |= 1 << 4
    dq = {"output": 0, "input": 2, "alpha": 2}[c["data"]]
    r[3] = (r[3] & ~0x103) | dq | (0x100 if c["dout"] == "counter" else 0)
    for t, kv in c["threads"].items():
        v = r[0x0FC // 4 + t]
        if "watermark" in kv:
            v = (v & ~(0x3FFF << 16)) | (kv["watermark"] & 0x3FFF) << 16
        if kv.get("enable") == 0:
            v &= ~(1 << 31)
        r[0x0FC // 4 + t] = v
    for name, kv in c["counters"].items():
        if name == "state":
            r[0x08C // 4] = 1
            r[0x090 // 4] = kv.get("limit", 0xFFFF) & 0xFFFF
            continue
        cfg_off, reset_off, limit_off = {"ctrl": (0x074, 0x078, 0x07C), "addr": (0x080, 0x084, 0x088),
                                         "data": (0x094, 0x098, 0x09C)}[name]
        up = not kv.get("down", False)
        if name == "ctrl":
            v = 1 | (2 if up else 0) | (4 if kv.get("reload") else 0)
        else:
            v = 1 | (2 if kv.get("reload") else 0) | (8 if up else 0) | (kv.get("increment", 1) & 0xFF) << 8
        r[cfg_off // 4] = v
        r[reset_off // 4] = kv.get("reset", 0)
        r[limit_off // 4] = kv.get("limit", 0xFFFF)
    for name, kv in c["comparators"].items():
        val_off, en_bit = {"ctrl": (0x0A0, 0), "addr": (0x0B0, 1), "data": (0x0A8, 2)}[name]
        r[val_off // 4] = kv.get("value", 0)
        r[val_off // 4 + 1] = kv.get("mask", 0xFFFFFFFF if name != "ctrl" else 0xFFFF)
        r[0] |= 1 << en_bit
    for ctl, src in c["pins"].items():
        r[0x034 // 4 + ctl] = src
        r[0x024 // 4] = (r[0x024 // 4] & ~(3 << 2 * ctl)) | (1 << 2 * ctl)
    r[0x118 // 4] = (alpha_init & 0xFF) << 16
    for off, v in c["regs"].items():
        r[off // 4] = v
    return r


# ----------------------------------------------------------------------------- outputs
def emit_header(res, prog, src_name):
    regs, wave = res["regs"], res["wave"]
    kind, arg = prog.cfg["clock"]
    lines = [f"/* generated by uhsif_asm.py from {src_name} - do not edit",
             " * states: " + ", ".join(f"{i} {n}" for i, n in enumerate(res["names"])),
             " * use:   #include \"uhsif_prog.h\" then this file; uhsif_prog_start(&UHSIF_PROG, rx_buf, tx_buf, 0)",
             " *        (handles register image, program, clock-source order, sockets, start).",
             " * An external clock must already run at start; the program waits for DMA ready itself. */",
             "#include <stdint.h>",
             f"#define UHSIF_PROG_STATES {len(wave)}",
             "static const uint32_t UhsifProgWavedata[][6] = {"]
    for i, w in enumerate(wave):
        lines.append("    { " + ", ".join(f"0x{x:08X}" for x in w) + f" }},  /* {res['names'][i]} */")
    lines.append("};")
    lines.append("static const uint16_t UhsifProgTransition[] = { "
                 + ", ".join(f"0x{x:04X}" for x in res["luts"]) + " };")
    lines.append("static const uint32_t UhsifProgRegValue[76] = {")
    for i in range(0, 76, 4):
        lines.append("    " + ", ".join(f"0x{x:08X}" for x in regs[i:i + 4]) + ",")
    lines.append("};")
    clk_rm = {"PF11": 0, "PC0": 1, "PF14": 2, "PD9": 3}[prog.cfg["clock_pin"]]
    wm = prog.cfg["threads"].get(0, {}).get("watermark", 1)
    lines.append("#ifdef __UHSIF_PROG_H   /* include uhsif_prog.h first to get the driver description */")
    lines.append("static const uhsif_prog_t UHSIF_PROG = {")
    lines.append(f"    .bus_bits = {prog.cfg['bus']}, .port_rm = {prog.cfg['ports']}, .clk_rm = {clk_rm},"
                 f" .clock_internal = {int(kind == 'internal')}, .clock_falling = {int(kind == 'external' and arg == 'falling')},")
    lines.append(f"    .div = {arg if kind == 'internal' else 0}, .watermark = {wm},"
                 f" .n_states = {len(wave)}, .n_luts = {len(res['luts'])},")
    lines.append("    .regs = UhsifProgRegValue, .luts = UhsifProgTransition, .wave = &UhsifProgWavedata[0][0] };")
    lines.append("#endif")
    lines.append("""/* without the driver: */
static inline void uhsif_load_program( void )
{
    volatile uint32_t *lut = (volatile uint32_t *)0x40038180u;
    volatile uint32_t *wl = (volatile uint32_t *)0x4003A000u, *wr = (volatile uint32_t *)0x4003B000u;
    uint32_t n, k;
    for( n = 0; n < 32; n++ )
        lut[ n ] = ( n < sizeof( UhsifProgTransition ) / 2 ) ? UhsifProgTransition[ n ] : 0;
    for( n = 0; n < 256; n++ )
        for( k = 0; k < 3; k++ )
        {
            wl[ 4 * n + k ] = ( n < UHSIF_PROG_STATES ) ? UhsifProgWavedata[ n ][ k ] : 0;
            wr[ 4 * n + k ] = ( n < UHSIF_PROG_STATES ) ? UhsifProgWavedata[ n ][ 3 + k ] : 0;
        }
}""")
    if kind == "internal":
        lines.append(f"/* internal clock: RCC_CFGR2 (0x40021030) [5:0] UHSIFDIV = {arg} */")
    return "\n".join(lines) + "\n"


def emit_dot(res):
    spec = importlib.util.spec_from_file_location("dis", os.path.join(HERE, "uhsif_dis.py"))
    dis = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(dis)
    p = dis.Program([tuple(w) for w in res["wave"]], res["pos"], res["luts"], res["regs"], dis.DEFAULT_NAMES)
    import io
    buf = io.StringIO()
    dis.print_dot(p, buf)
    return buf.getvalue()

