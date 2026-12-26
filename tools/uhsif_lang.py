#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Excited hippo
"""uhsif_lang.py - readable protocol language for the CH32H417 UHSIF (.uhs) -> C header.

Says WHAT the pins do; the compiler works out the hardware mechanics (CTL lines, beta numbers,
polarity register, repeat counts, counter limits incl. the one-clock offset of the hit flag, DMA
direction, pin modes) and warns about the known traps. Compiles through the back end in uhsif_asm.py into
the C header for the driver (uhsif_prog.c); uhsif_sim.py simulates the same tables.

Example (examples/bus8080/bus8080.uhs, an 8080-style parallel bus):

    // 8080-style parallel bus write: CS# low per burst, one command word (D/C low), then data words (D/C high).
    // Every word: WR# low one clock, high one clock; the receiver takes D0..D7 when WR# rises.

    bus 8;
    pin_remap 2;
    clock internal 25 MHz output PC0;            // UHSIF clock also on PC0 (scope)
    data out;

    output CS = PB14 idle high;
    output WR = PB13 idle high sample_edge rising;
    output DC = PB12 idle low;                // high = data word
    counter_data words step 1;
    param WORDS = 63;                         // data words per burst

    start IDLE;
    state IDLE { clear words; wait 3; if (buffer_ready) goto CMD; }
    state CMD  { CS low; WR low;  DC low;  send_dma_word; goto CMDH; }
    state CMDH { CS low; WR high; DC low;  send_dma_word; goto DAT; }      // WR# rises: command taken
    state DAT  { CS low; WR low;  DC high; send_dma_word; step words; goto DATH; }
    state DATH { CS low; WR high; DC high; send_dma_word;                  // WR# rises: data taken
                 if (words == WORDS) goto IDLE; else goto DAT; }

Top level:
    bus 8|16|24|32;            pin_remap 0|1|2;   (UHSIF_PORT_RM: moves PORT0-7 = CTL8-15; default 2)
    clock internal N MHz [output PF11|PC0|PF14|PD9];  |  clock internal div N [output PIN];
    clock external rising|falling [pin PF11|PC0|PF14|PD9];
    data out | in | bidir;     (data pins: always output / always input / per state: `data_pins in|out;`)
    output NAME = PIN|CTLn [idle high|low] [sample_edge rising|falling];
                               (idle: level when a state doesn't mention it, default low;
                                sample_edge: the receiver takes the data on this pin edge -> checked)
    input NAME = PIN|CTLn [pull_up|pull_down];
                               counter_data|counter_addr|counter_ctrl NAME [step N] [down];
    param NAME = VALUE;        watermark N;     start STATE;
    reg 0xOFF = VALUE;         (escape hatch: raw config register, applied last)
    dma_line [N] out | in;     (DMA direction of line N, default 0; normally derived from send/receive_dma_word)
State statements:
    NAME high | low;           send_dma_word [line N];  receive_dma_word [line N];  commit;  interrupt;
    line N;                    (DMA line 0..3 of this state: its send/receive_dma_word, commit and
                                buffer_ready/buffer_empty; default 0; each line has one direction)
    data_pins in | out;        (only with `data bidir`: out = drive the data pins in this state; states with
                                send_dma_word drive anyway; all others do not drive)
    step C;  clear C;          wait N;         (the state lasts N clocks)
    pulse;                     (actions only on the first clock of the state, then deasserted for the rest
                                of the wait; descriptor bit BETA_DEASSERT; EXPERIMENTAL, see docs/UHSIF_manual.md)
    raw_beta N;                (escape hatch: assert action bit N, e.g. unknown bits for experiments)
    raw_alpha N;               (escape hatch: early output alpha N while in this state)
    goto S;   if (COND) goto S;   else goto S;   else if (COND) goto S;     (at most 2 exits)
Conditions: NAME == high|low (NAME alone = high), buffer_ready, buffer_empty, cpu_flag,
            C == VALUE|PARAM, lambda[n] (escape hatch: raw input n), !, &&, ||, ( ).

usage: uhsif_lang.py prog.uhs [-o header.h]      (warnings on stderr; --tables prints the result)
"""
import argparse
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import uhsif_asm  # noqa: E402
from uhsif_asm import AsmError, State, Program  # noqa: E402

P07 = [["PF12", "PF13", "PE7", "PE8", "PE9", "PE10", "PE11", "PE12"],
       ["PF12", "PF13", "PE7", "PC1", "PC2", "PC3", "PB0", "PB1"],
       ["PC1", "PC2", "PC3", "PB0", "PB1", "PE10", "PE11", "PE12"]]
P8 = ("PE13 PE14 PE15 PB10 PB11 PB12 PB13 PB14 PD10 PD11 PD12 PD13 PD14 PD15 PF0 PF1 PF2 PC6 PC7 PC8 PC9 "
      "PA13 PA14 PA15 PC10 PC11 PC12 PD0 PD1 PD2 PD3 PD4 PD5 PD6 PD7 PF3 PF4 PF5 PE0 PE1").split()
CLK_PINS = ["PF11", "PC0", "PF14", "PD9"]
# hardware counter: (step beta, clear beta, hit lambda, limit register)
COUNTERS = {"data": (16, 17, 20, 0x09C), "addr": (14, 15, 19, 0x088), "ctrl": (12, 13, 18, 0x07C)}
ACT = {"send_dma_word": 6, "receive_dma_word": 7, "commit": 29, "interrupt": 18}
SYSCLK_HZ = 400e6
GPIO_OUT_PP, PIN_KEEP = 0x10, 0xFF
GPIO_IPU, GPIO_IPD = 0x48, 0x28                 # GPIOMode_TypeDef: input with pull-up / pull-down


class Lang:
    def __init__(self):
        self.bus, self.remap, self.data = 8, 2, "out"
        self.clock = ("internal", 7, None)       # (kind, div|edge, wanted Hz)
        self.clock_pin, self.clock_out = "PD9", False
        self.outputs = {}                        # name -> dict(ctl, idle, beta, edge)
        self.inputs = {}                         # name -> ctl
        self.input_pull = {}                     # name -> pull_up | pull_down (pin mode IPU / IPD)
        self.counters = {}                       # name -> dict(hw, step, down)
        self.params = {}                         # name -> default value
        self.watermark = 1
        self.regs = {}                           # raw register overrides (escape hatch)
        self.dma_dirs = {}                       # line -> 'out' / 'in' if given explicitly
        self.start = None
        self.states = {}
        self.order = []
        self.warnings = []

    def ctl_of(self, pin, line):
        m = re.fullmatch(r"CTL(\d+)", pin)
        if m and int(m.group(1)) < 16:
            return int(m.group(1))
        table = P07[self.remap] + P8
        for n in range(16):
            if table[15 - n] == pin:
                return n
        pins = ", ".join(f"{table[15 - n]}=CTL{n}" for n in range(16))
        raise AsmError(f"line {line}: {pin} is not a control pin with pin_remap {self.remap} ({pins})")


def strip(src):
    src = re.sub(r"/\*.*?\*/", lambda m: "\n" * m.group(0).count("\n"), src, flags=re.S)
    return re.sub(r"//[^\n]*", "", src)


def parse(src):
    L = Lang()
    src = strip(src)
    pos, n = 0, len(src)
    state_re = re.compile(r"\s*state\s+(\w+)\s*\{")
    while pos < n:
        m = state_re.match(src, pos)
        if m:
            end = src.find("}", m.end())
            if end < 0:
                raise AsmError(f"state {m.group(1)}: missing '}}'")
            parse_state(L, m.group(1), src[m.end():end], src.count("\n", 0, m.end()) + 1)
            pos = end + 1
            continue
        semi = src.find(";", pos)
        if semi < 0:
            if src[pos:].strip():
                raise AsmError(f"missing ';' near '{src[pos:].strip()[:40]}'")
            break
        stmt = src[pos:semi]
        if stmt.strip():
            line = src.count("\n", 0, pos + len(stmt) - len(stmt.lstrip())) + 1
            parse_top(L, stmt.strip(), line)
        pos = semi + 1
    return L


def parse_top(L, s, line):
    s = " ".join(s.split())
    if m := re.fullmatch(r"bus (8|16|24|32)", s):
        L.bus = int(m.group(1))
    elif m := re.fullmatch(r"pin_remap ([012])", s):
        L.remap = int(m.group(1))
    elif m := re.fullmatch(r"clock internal (?:([\d.]+) ?MHz|div (\d+))(?: output (PF11|PC0|PF14|PD9))?", s, flags=re.I):
        if m.group(1):
            hz = float(m.group(1)) * 1e6
            L.clock = ("internal", max(0, min(63, round(SYSCLK_HZ / hz) - 1)), hz)
        else:
            L.clock = ("internal", int(m.group(2)), None)
        if m.group(3):
            L.clock_pin, L.clock_out = m.group(3), True
    elif m := re.fullmatch(r"clock external (rising|falling)(?: pin (PF11|PC0|PF14|PD9))?", s):
        L.clock = ("external", m.group(1), None)
        L.clock_pin = m.group(2) or L.clock_pin
    elif m := re.fullmatch(r"data (out|in|bidir)", s):
        L.data = m.group(1)
    elif m := re.fullmatch(r"output (\w+) = (\w+)((?: (?:idle (?:high|low)|sample_edge (?:rising|falling)))*)", s):
        if len(L.outputs) == 4:
            raise AsmError(f"line {line}: more than 4 outputs (the hardware has 4 user outputs, beta 0-3)")
        opts = m.group(3)
        idle = re.search(r"idle (high|low)", opts)
        edge = re.search(r"sample_edge (rising|falling)", opts)
        L.outputs[m.group(1)] = {"ctl": L.ctl_of(m.group(2), line), "pin": m.group(2),
                                 "idle": idle.group(1) if idle else "low", "beta": len(L.outputs),
                                 "edge": edge.group(1) if edge else None}
    elif m := re.fullmatch(r"input (\w+) = (\w+)(?: (pull_up|pull_down))?", s):
        L.inputs[m.group(1)] = L.ctl_of(m.group(2), line)
        if m.group(3):
            L.input_pull[m.group(1)] = m.group(3)
    elif m := re.fullmatch(r"counter_(data|addr|ctrl) (\w+)((?: (?:step \d+|down))*)", s):
        hw = m.group(1)
        if any(c["hw"] == hw for c in L.counters.values()):
            raise AsmError(f"line {line}: counter_{hw} already used (one each: data, addr, ctrl)")
        st = re.search(r"step (\d+)", m.group(3))
        step = int(st.group(1)) if st else 1
        if not 1 <= step <= 255 or (hw == "ctrl" and step != 1):
            raise AsmError(f"line {line}: step 1..255 (counter_ctrl: only 1)")
        L.counters[m.group(2)] = {"hw": hw, "step": step, "down": "down" in m.group(3)}
    elif m := re.fullmatch(r"param (\w+) = (\d+|0x[0-9a-fA-F]+)", s):
        L.params[m.group(1)] = int(m.group(2), 0)
    elif m := re.fullmatch(r"reg (0x[0-9a-fA-F]+|\d+) = (0x[0-9a-fA-F]+|\d+)", s):
        off = int(m.group(1), 0)
        if off % 4 or off >= 0x130:
            raise AsmError(f"line {line}: reg 0x{off:x} is not one of the 76 config registers")
        L.regs[off] = int(m.group(2), 0)
    elif m := re.fullmatch(r"dma_line (?:([0-3]) )?(out|in)", s):
        L.dma_dirs[int(m.group(1) or 0)] = m.group(2)   # explicit DMA direction (otherwise from send/receive)
    elif m := re.fullmatch(r"watermark (\d+)", s):
        L.watermark = int(m.group(1))
    elif m := re.fullmatch(r"start (\w+)", s):
        L.start = m.group(1)
    else:
        raise AsmError(f"line {line}: cannot understand '{s}'")


def set_line(st, name, n):
    if n > 3:
        raise AsmError(f"state {name}: line 0..3")
    if st.get("dma_line", n) != n:
        raise AsmError(f"state {name}: line {st['dma_line']} and line {n}: a state uses one DMA line")
    st["dma_line"] = n


def parse_state(L, name, body, line):
    if name in L.states:
        raise AsmError(f"line {line}: state {name} defined twice")
    st = {"name": name, "line": line, "levels": {}, "acts": [], "step": [], "clear": [], "wait": 1, "exits": []}
    for raw in body.split(";"):
        s = " ".join(raw.split())
        if not s:
            continue
        if m := re.fullmatch(r"(\w+) (high|low)", s):
            if m.group(1) not in L.outputs:
                raise AsmError(f"state {name}: '{m.group(1)}' is not an output")
            st["levels"][m.group(1)] = m.group(2)
        elif m := re.fullmatch(r"data_pins (in|out)", s):
            if L.data != "bidir":
                raise AsmError(f"state {name}: 'data_pins' needs 'data bidir;' (direction per state)")
            st["data_in"] = m.group(1) == "in"
        elif m := re.fullmatch(r"(send_dma_word|receive_dma_word) line (\d+)", s):
            set_line(st, name, int(m.group(2)))
            st["acts"].append(m.group(1))
        elif m := re.fullmatch(r"line (\d+)", s):
            set_line(st, name, int(m.group(1)))
        elif s in ACT:
            st["acts"].append(s)
        elif s == "pulse":
            st["pulse"] = True                   # actions only on the first clock of the state
        elif m := re.fullmatch(r"raw_alpha (\d+)", s):
            if int(m.group(1)) > 7:
                raise AsmError(f"state {name}: raw_alpha 0..7")
            st.setdefault("ralpha", []).append(int(m.group(1)))
        elif m := re.fullmatch(r"raw_beta (\d+)", s):
            if int(m.group(1)) > 31:
                raise AsmError(f"state {name}: raw_beta 0..31")
            st.setdefault("raw", []).append(int(m.group(1)))
        elif m := re.fullmatch(r"(step|clear) (\w+)", s):
            if m.group(2) not in L.counters:
                raise AsmError(f"state {name}: unknown counter '{m.group(2)}'")
            st[m.group(1)].append(m.group(2))
        elif m := re.fullmatch(r"wait (\d+)", s):
            st["wait"] = int(m.group(1))
            if not 1 <= st["wait"] <= 256:
                raise AsmError(f"state {name}: wait 1..256 clocks")
        elif m := re.fullmatch(r"(else )?(?:if \((.*)\) )?goto (\w+)", s):
            is_else, cond, tgt = bool(m.group(1)), m.group(2), m.group(3)
            if st["exits"] and not is_else:
                raise AsmError(f"state {name}: the second exit must start with 'else'")
            if is_else and not st["exits"]:
                raise AsmError(f"state {name}: 'else' without an 'if'")
            if st["exits"] and st["exits"][-1][0] is None:
                raise AsmError(f"state {name}: exit after an unconditional 'goto'")
            st["exits"].append((cond, tgt))
        else:
            raise AsmError(f"state {name}: cannot understand '{s}'")
    if len(st["exits"]) > 2:
        raise AsmError(f"state {name}: {len(st['exits'])} exits; the hardware allows 2 per state "
                       f"(split the decision over two states)")
    L.states[name] = st
    L.order.append(name)


def level(L, st, o):
    """pin level (0/1) of output o in state st"""
    return 1 if st["levels"].get(o, L.outputs[o]["idle"]) == "high" else 0


# ----------------------------------------------------------------------------- lowering
def lower(L):
    """Lang -> uhsif_asm.Program + extra info for the header"""
    if not L.states:
        raise AsmError("no states")
    P = Program()
    c = P.cfg
    c["bus"], c["ports"], c["clock_pin"] = L.bus, L.remap, L.clock_pin
    c["clock"] = ("internal", L.clock[1]) if L.clock[0] == "internal" else ("external", L.clock[1])
    c["data"] = {"out": "output", "in": "input", "bidir": "alpha"}[L.data]
    c["threads"][0] = {"watermark": L.watermark}
    pol = 0
    for o in L.outputs.values():
        c["pins"][o["ctl"]] = uhsif_asm.pin_source(f"beta{o['beta']}")
        pol |= int(o["idle"] == "high") << o["ctl"]          # idle high = asserted low
    for n, ctl in L.inputs.items():
        c["signals"][n] = (ctl, False)
    if pol:
        c["regs"][0x02C] = pol
    if any("interrupt" in st["acts"] for st in L.states.values()):
        c["regs"][0x018] = uhsif_asm.BASE_REGS[0x018 // 4] | 0x2     # INTR_MASK: enable INTR (beta 18)
    c["regs"].update(L.regs)                      # raw overrides win
    limits, hit_lambda, params = {}, {}, {}

    def resolver(st):
        def resolve(tok):
            if tok in L.inputs:
                return L.inputs[tok], False
            if tok.startswith("__low_") and tok[6:] in L.inputs:
                return L.inputs[tok[6:]], True
            if tok == "buffer_ready":
                return 26, False
            if tok == "buffer_empty":
                return 26, True
            if tok == "cpu_flag":
                return 30, False
            if tok.startswith("__hit_"):
                return hit_lambda[tok[6:]], False
            raise AsmError(f"state {st['name']}: unknown input '{tok}' "
                           f"(inputs: {', '.join(list(L.inputs) + ['buffer_ready', 'buffer_empty', 'cpu_flag'])})")
        return resolve

    for name in L.order:
        st = L.states[name]
        s = State(name)
        for o, od in L.outputs.items():
            if (st["levels"].get(o, od["idle"])) != od["idle"]:         # differs from idle = asserted
                s.actions.append(od["beta"])
        s.actions += [ACT[a] for a in st["acts"]] + st.get("raw", [])
        for cn in st["step"]:
            s.actions.append(COUNTERS[L.counters[cn]["hw"]][0])
        for cn in st["clear"]:
            s.actions.append(COUNTERS[L.counters[cn]["hw"]][1])
        ln = st.get("dma_line", 0)
        s.actions += [b for b, bit in ((4, 1), (5, 2)) if ln & bit]   # beta 4/5: the state's DMA line
        s.outputs += st.get("ralpha", [])                    # early outputs (escape hatch)
        if st.get("data_in"):
            s.outputs.append(2)                              # alpha 2: WCH sets it in receiving states (no effect seen)
        if L.data == "bidir" and (st.get("data_in") is False or "send_dma_word" in st["acts"]) \
                and 0 not in s.outputs:
            s.outputs.append(0)                              # alpha 0: drive the data pins (DQ_OEN_CFG = 2)
        s.repeat = st["wait"] - 1
        s.pulse = st.get("pulse", False)
        for cond, tgt in st["exits"]:
            if cond is None:
                tree = ("const", True)
            else:
                def cmp(m):
                    lhs, rhs = m.group(1), m.group(2)
                    if lhs in L.inputs and rhs in ("high", "low"):
                        return lhs if rhs == "high" else f"__low_{lhs}"
                    if lhs not in L.counters:
                        raise AsmError(f"state {name}: '{lhs} == {rhs}': '{lhs}' is neither an input nor a counter")
                    cnt = L.counters[lhs]
                    hit_lambda[lhs] = COUNTERS[cnt["hw"]][2]
                    late = lhs in st["step"]                     # hit flag one clock (one step) late
                    prev = limits.get(lhs)
                    if prev and (prev[0], prev[1]) != (rhs, late):
                        raise AsmError(f"state {name}: counter '{lhs}' is compared with {rhs} here but with "
                                       f"{prev[0]} in state {prev[2]}; the hardware has one limit per counter")
                    limits[lhs] = (rhs, late, name)
                    return f"__hit_{lhs}"
                text = re.sub(r"(\w+)\s*==\s*(\w+)", cmp, cond)
                tree = uhsif_asm.parse_cond(text, resolver(st))
            s.exits.append((tree, tgt))
        P.states[name] = s
        P.order.append(name)
    for cn, (val, late, sname) in limits.items():
        cnt = L.counters[cn]
        sgn = -1 if cnt["down"] else 1
        adj = sgn * cnt["step"] if late else 0                    # limit = value - adj
        if val in L.params:
            v = L.params[val]
            params[val] = {"reg": COUNTERS[cnt["hw"]][3], "adj": adj, "default": v, "step": cnt["step"]}
        elif re.fullmatch(r"\d+|0x[0-9a-fA-F]+", val):
            v = int(val, 0)
        else:
            raise AsmError(f"'{val}' is neither a number nor a param")
        if not cnt["down"] and v % cnt["step"]:
            raise AsmError(f"counter '{cn}' counts in steps of {cnt['step']}: {v} is never reached")
        if v - adj < 0:
            raise AsmError(f"counter '{cn}': value {v} too small")
        c["counters"][cnt["hw"]] = {"limit": v - adj, "increment": cnt["step"], "down": cnt["down"]}
    for cnt in L.counters.values():
        c["counters"].setdefault(cnt["hw"], {"increment": cnt["step"], "down": cnt["down"]})
    P.start = L.start or L.order[0]
    sends = any("send_dma_word" in L.states[n]["acts"] for n in L.order)
    lines = {}                                               # line -> 'out' / 'in', from the DMA actions
    for n in L.order:
        st = L.states[n]
        ln = st.get("dma_line", 0)
        for a, d in (("send_dma_word", "out"), ("receive_dma_word", "in")):
            if a not in st["acts"]:
                continue
            if lines.get(ln, (d,))[0] != d:
                raise AsmError(f"state {n}: line {ln} is used to {'send' if d == 'out' else 'receive'} here and to "
                               f"{'receive' if d == 'out' else 'send'} in state {lines[ln][1]}: a DMA line has one "
                               f"direction (use another line, e.g. '{a} line 1;')")
            lines.setdefault(ln, (d, n))
    lines = {ln: d for ln, (d, _) in lines.items()}
    for ln, d in L.dma_dirs.items():
        if lines.get(ln, d) != d:
            raise AsmError(f"dma_line {ln} {d} contradicts the program's "
                           f"{'send' if lines[ln] == 'out' else 'receive'}_dma_word on line {ln}")
        lines[ln] = d
    lint(L, sends)
    return P, params, {"line0_out": int(lines.get(0) == "out"), "lines": lines}


# ----------------------------------------------------------------------------- warnings
def lint(L, sends):
    preds = {n: [] for n in L.order}
    for n in L.order:
        for _, t in L.states[n]["exits"]:
            if t not in L.states:
                raise AsmError(f"state {n}: 'goto {t}': no such state")
            preds[t].append(n)
    for n in L.order:
        st = L.states[n]
        if not sends or "send_dma_word" in st["acts"]:
            continue
        for p in preds[n]:
            for o, od in L.outputs.items():
                if not od["edge"]:
                    continue
                a0, a1 = level(L, L.states[p], o), level(L, st, o)
                if (od["edge"] == "rising" and (a0, a1) == (0, 1)) or (od["edge"] == "falling" and (a0, a1) == (1, 0)):
                    L.warnings.append(
                        f"state {n} (line {st['line']}): {o} makes its sample edge ({od['edge']}) here, coming "
                        f"from {p}, but {n} doesn't 'send_dma_word': the data pins read 0 at that edge. "
                        f"Add 'send_dma_word;' to {n} (and store the word once more).")
    for n in L.order:                                        # buffer_ready/empty belong to the state's line
        st = L.states[n]
        for cond, t in st["exits"]:
            ts = L.states[t]
            if cond and re.search(r"\bbuffer_(ready|empty)\b", cond) and \
                    any(a in ts["acts"] for a in ("send_dma_word", "receive_dma_word")) and \
                    ts.get("dma_line", 0) != st.get("dma_line", 0):
                L.warnings.append(f"state {n} (line {st['line']}): tests buffer_ready/buffer_empty of DMA line "
                                  f"{st.get('dma_line', 0)}, then goes to {t}, which uses line {ts.get('dma_line', 0)} "
                                  f"(add 'line {ts.get('dma_line', 0)};' to {n})")
    start = L.start or L.order[0]
    seen, todo = set(), [start]
    while todo:
        n = todo.pop()
        if n in seen:
            continue
        seen.add(n)
        st = L.states[n]
        used = [a for a in st["acts"] if a in ("send_dma_word", "receive_dma_word")]
        if used:
            L.warnings.append(f"state {n} (line {st['line']}): '{used[0]}' can run before any "
                              f"'if (buffer_ready)' (start the program by waiting for it)")
            continue
        for cond, t in st["exits"]:
            if cond is not None and "buffer_ready" in cond:
                continue
            todo.append(t)


# ----------------------------------------------------------------------------- header
def finish_tables(L, res):
    if L.clock_out:
        res["regs"][0] |= 1 << 5                  # UHSIF_CONFIG.CLK_OUT: UHSIF clock on the CLK pin


def header(L, P, res, params, extra_cfg, src_name):
    h = uhsif_asm.emit_header(res, P, src_name)
    h = h.replace("generated by uhsif_asm.py", "generated by uhsif_lang.py", 1)
    ctl_mode = [PIN_KEEP] * 16
    for o in L.outputs.values():
        ctl_mode[o["ctl"]] = GPIO_OUT_PP          # as WCH's pin setup
    for n, pull in L.input_pull.items():
        ctl_mode[L.inputs[n]] = GPIO_IPU if pull == "pull_up" else GPIO_IPD
    clk_mode = f" .clk_mode = 0x{GPIO_OUT_PP:02X}," if L.clock_out else ""
    used = extra_cfg["lines"] or {0: "in"}                    # no DMA action: line 0 IN, as before
    line_dir = ", ".join({"in": "UHSIF_LINE_IN", "out": "UHSIF_LINE_OUT"}.get(used.get(ln), "0") for ln in range(4))
    h = h.replace("    .regs = UhsifProgRegValue,",
                  f"    .line0_out = {extra_cfg['line0_out']},{clk_mode}\n"
                  f"    .line_dir = {{ {line_dir} }},\n"
                  f"    .ctl_mode = {{ {', '.join(f'0x{m:02X}' for m in ctl_mode)} }},\n"
                  f"    .regs = UhsifProgRegValue,", 1)
    table = P07[L.remap] + P8
    extra = [f"/* pins (pin_remap {L.remap}):"]
    for n, o in L.outputs.items():
        extra.append(f" *   output {n:<10} {table[15 - o['ctl']]:<5} CTL{o['ctl']}, user output {o['beta']}, idle {o['idle']}"
                     + (f", sampled on the {o['edge']} edge" if o["edge"] else ""))
    for n, ctl in L.inputs.items():
        extra.append(f" *   input  {n:<10} {table[15 - ctl]:<5} CTL{ctl}")
    for n, cn in L.counters.items():
        extra.append(f" *   counter {n:<9} {cn['hw']}, step {cn['step']}{', down' if cn['down'] else ''}")
    lines = extra_cfg["lines"] or {0: "in"}
    extra.append(f" *   data   DATA0..{L.bus - 1:<4} {table[16]}.. ({L.data}); DMA "
                 + ", ".join(f"line {ln} = {d.upper()}" for ln, d in sorted(lines.items())))
    if L.clock_out:
        extra.append(f" *   clock  output on {L.clock_pin}")
    extra.append(" */")
    if L.clock[2]:
        extra.append(f"#define UHSIF_PROG_CLOCK_HZ {int(L.clock[2])}u   /* wanted UHSIF clock */")
    if params:
        extra.append("/* params: uhsif_param_set( &UHSIF_PROG, UHSIF_PARAM_<NAME>, value ) before starting the program */")
        extra.append("enum { " + ", ".join(f"UHSIF_PARAM_{n}" for n in params) + ", UHSIF_PARAMS };")
        for name, p in params.items():
            extra.append(f"#define UHSIF_PARAM_{name}_DEFAULT {p['default']}u   "
                         f"/* regs[0x{p['reg']:03X}/4] = value - ({p['adj']}) */")
        table = ("static const uhsif_param_t UhsifProgParams[] = { "
                 + ", ".join(f"{{ 0x{p['reg']:03X}, {p['adj']} }}" for p in params.values()) + " };\n")
        h = h.replace("static const uhsif_prog_t UHSIF_PROG = {", table + "static const uhsif_prog_t UHSIF_PROG = {", 1)
        h = h.replace("    .regs = UhsifProgRegValue,",
                      f"    .params = UhsifProgParams, .n_params = {len(params)},\n    .regs = UhsifProgRegValue,", 1)
    return h + "\n".join(extra) + "\n"


def state_machine_files(L, P, res, params, extra, src_name):
    """-> (uhsif_state_machine.h, uhsif_state_machine.c): declarations + param setters / tables.
    The driver header uhsif_prog.h includes the .h automatically when it exists."""
    full = header(L, P, res, params, extra, src_name)
    name = os.path.splitext(src_name)[0]
    # .c: tables and the UHSIF_PROG definition (not static: one definition for the whole firmware)
    a = full.index("#include <stdint.h>")
    b = full.index("/* without the driver: */")
    body = full[a:b].replace("#include <stdint.h>\n", "")
    body = body.replace("#ifdef __UHSIF_PROG_H   /* include uhsif_prog.h first to get the driver description */\n", "")
    body = body.replace("static const uhsif_prog_t UHSIF_PROG = {",
                        "uhsif_prog_t UHSIF_PROG = {          /* changeable (params, overrides); tables above stay const */")
    body = body.rstrip()
    if body.endswith("#endif"):
        body = body[:-len("#endif")].rstrip()
    intro = full[:a]
    pins = full[full.index("/* pins ("):] if "/* pins (" in full else ""
    pins_comment = pins[:pins.index(" */") + 3] if pins else ""
    intro = re.sub(r" \* use: .*?\*/\n", " * tables of the state machine; the application uses uhsif_state_machine.h */\n", intro, flags=re.S)
    body = re.sub(r"#define UHSIF_PROG_STATES \d+\n", "", body)
    c = (intro + pins_comment + "\n#include \"uhsif_prog.h\"          /* includes uhsif_state_machine.h */\n\n"
         + body + "\n")
    # .h: what the application uses
    setters = pins[len(pins_comment):].strip() if pins else ""
    h = [f"/* uhsif_state_machine.h - generated by uhsif_lang.py from {src_name}; do not edit.",
         " * Included automatically by uhsif_prog.h (unless UHSIF_NO_STATE_MACHINE is defined).",
         " * Use: uhsif_param_set( &UHSIF_PROG, UHSIF_PARAM_<NAME>, v ); uhsif_out_loop_start( &UHSIF_PROG, ... ) or uhsif_prog_start( &UHSIF_PROG, ... ).",
         " * Tables (const): uhsif_state_machine.c */",
         "#ifndef __UHSIF_STATE_MACHINE_H", "#define __UHSIF_STATE_MACHINE_H", "",
         f"#define UHSIF_STATE_MACHINE_NAME \"{name}\"",
         f"#define UHSIF_STATE_MACHINE_{re.sub(r'[^A-Za-z0-9_]', '_', name)} 1",
         f"#define UHSIF_PROG_STATES {len(res['wave'])}",
         "",
         "/* state indices, as the uhsif_state_intr_set() callback reports them (states with `interrupt;`) */",
         *[f"#define UHSIF_STATE_{n} {i + 1}" for i, n in enumerate(L.order)],
         "",
         f"/* one bus word (`bus {L.bus};`): what one send_dma_word / receive_dma_word moves */",
         f"#define UHSIF_WORD_BITS {L.bus}",
         {8: "typedef uint8_t  uhsif_word_t;", 16: "typedef uint16_t uhsif_word_t;",
          24: "typedef uint32_t uhsif_word_t;  /* 24-bit bus: 3 or 4 bytes per word in RAM is NOT verified */",
          32: "typedef uint32_t uhsif_word_t;"}[L.bus],
         "",
         "extern uhsif_prog_t UHSIF_PROG;        /* the compiled program; params/overrides change it in place */",
         "", pins_comment, setters, "", "#endif", ""]
    return "\n".join(h), c


def compile_file(path):
    L = parse(open(path).read())
    P, params, extra = lower(L)
    res = uhsif_asm.compile_program(P)
    finish_tables(L, res)
    return L, P, res, params, extra


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("source")
    ap.add_argument("-o", "--output", help="one self-contained header (manual use)")
    ap.add_argument("--state-machine", metavar="DIR",
                    help="write DIR/uhsif_state_machine.h + .c (what the build does)")
    ap.add_argument("--tables", action="store_true", help="print the compiled tables")
    a = ap.parse_args(argv)
    try:
        L, P, res, params, extra = compile_file(a.source)
    except AsmError as e:
        sys.exit(f"{a.source}: error: {e}")
    for w in L.warnings:
        print(f"{a.source}: warning: {w}", file=sys.stderr)
    if a.state_machine:
        h, c = state_machine_files(L, P, res, params, extra, os.path.basename(a.source))
        for ext, text in (("h", h), ("c", c)):
            path = os.path.join(a.state_machine, f"uhsif_state_machine.{ext}")
            open(path, "w").write(text)
            print("wrote", path)
        return
    text = header(L, P, res, params, extra, os.path.basename(a.source))
    if a.tables:
        for i, w in enumerate(res["wave"]):
            print(res["names"][i], " ".join(f"{x:08X}" for x in w))
        print("luts", [hex(x) for x in res["luts"]])
    if a.output:
        open(a.output, "w").write(text)
        print("wrote", a.output)
    elif not a.tables:
        sys.stdout.write(text)


if __name__ == "__main__":
    main()
