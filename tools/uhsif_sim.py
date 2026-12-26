#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Excited hippo
"""uhsif_sim.py - clock-by-clock simulator for CH32H417 UHSIF programs.

Runs a program (a .uhs source, or a generated C header, e.g. from WCH's tables) and shows what the pins
do: a text timing diagram, a VCD file (GTKWave, PulseView, ...) and/or an HTML page, plus optional SPI /
UART decoding of the simulated signals.

Hardware behaviour modelled (each point measured on the board, see UHSIF_manual.md):
  * one state step per clock; a state lasts REPEAT + 1 clocks before its exits are checked; actions are
    asserted on every clock of the state (on the first one only with `pulse`); exits: left if f0, else
    right if f1, else stay (checked again every clock)
  * the descriptor of the edge entering a state carries that state's properties; alpha outputs of the
    entering edge apply when the state is LEFT (left/right edge), i.e. they show in the following state
  * DR_DATA puts one word from the DMA buffer on the data pins FOR THAT CLOCK ONLY (pins read 0 in a
    clock without DR_DATA); each DR_DATA clock takes exactly one word
  * counters: COUNT_x adds the increment, LD_x loads the reset value (both at the end of the clock);
    x_CNT_HIT is true when the counter value at the START of the clock equals the limit
    (= one clock after the count reaching the limit)
  * CTL outputs: CTRL_BUS_SELECT source (alpha 0-3, beta 0-3), CTRL_BUS_POLARITY 1 = asserted low
  * DMA lines: a state's line = beta 4 + 2 * beta 5 (UHSIF_CONFIG.THREAD_IN_STATE); DR_DATA / IN_DATA and the
    DMA flags below belong to that line; each line has its own buffer
  * DMA_RDY (lambda 25/26) = data left in the line's (output) stream; DMA_NOT_RDY (27) its inverse;
    watermark (24) = words left <= the line's watermark
  * data pins: AD_CONFIG.DQ_OEN_CFG 0 = always driven, 1 = never, 2 = driven while alpha 0 is set (`data bidir`);
    alpha 0 is placed like the CTL alpha outputs (its timing against DR_DATA is not measured per clock);
    undriven pins show as '-' (VCD: z)
  * alpha 1 with UHSIF_CONFIG.DOUT_POP_EN: takes a word of the line on every clock and puts it on the pins
    (shown only while driven, see above), as DR_DATA
  * IN_DATA stores one word per clock: the driven value (a state that receives with alpha 0 reads back
    the driven word, measured), else the next word of --rx (0 when none is left)
  * pulse (BETA_DEASSERT): actions only on the first clock - but DR_DATA still takes a word on EVERY clock of
    the state (pins read 0 after the first): measured on the board
  * state 0 (START): one clock, then its left edge
  * CLK pin with CLK_OUT: high in the first half of each clock, low in the second (phase relative to the
    data pins NOT measured)
Not modelled (assumed): DMA_RDY of an IN line = space left in its buffer (--rx-size words), not measured;
banked states (BUS_CONFIG2), comparators, the pin timing of received data, external clock timing.

examples:
  uhsif_sim.py examples/bus8080/bus8080.uhs --param WORDS=3 \\
               --hex 2C2C010102020303 --bits 0-7
               (--hex goes to the first line that sends; --line 2=5566 for another one)
  uhsif_sim.py examples/logic16/logic16.uhs --rx 0102030405 --rx-size 8 --clocks 30
               (receiving: --rx gives the pin values)
"""
import argparse
import html
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import uhsif_asm  # noqa: E402
import uhsif_dis  # noqa: E402

P07 = [["PF12", "PF13", "PE7", "PE8", "PE9", "PE10", "PE11", "PE12"],
       ["PF12", "PF13", "PE7", "PC1", "PC2", "PC3", "PB0", "PB1"],
       ["PC1", "PC2", "PC3", "PB0", "PB1", "PE10", "PE11", "PE12"]]
P8 = ("PE13 PE14 PE15 PB10 PB11 PB12 PB13 PB14 PD10 PD11 PD12 PD13 PD14 PD15 PF0 PF1 PF2 PC6 PC7 PC8 PC9 "
      "PA13 PA14 PA15 PC10 PC11 PC12 PD0 PD1 PD2 PD3 PD4 PD5 PD6 PD7 PF3 PF4 PF5 PE0 PE1").split()
CLK_PINS = ["PF11", "PC0", "PF14", "PD9"]
BETA_NAMES = {v: k for k, v in uhsif_asm.ACTIONS.items()}


# ----------------------------------------------------------------------------- loading
def load_program(path):
    """-> dict(wave=[6 words per state], luts, regs, names)"""
    if path.endswith(".uhs"):
        import uhsif_lang
        L, P, res, params, _ = uhsif_lang.compile_file(path)
        for w in L.warnings:
            print("compiler warning:", w, file=sys.stderr)
        return {"wave": res["wave"], "luts": res["luts"], "regs": res["regs"], "names": res["names"],
                "params": params, "ctl_names": {o["ctl"]: n for n, o in L.outputs.items()}}
    wave, pos, luts, regs = uhsif_dis.load_header(path)
    if pos:
        wave = [wave[p] for p in pos]
    if regs is None:
        regs = list(uhsif_asm.BASE_REGS)
    return {"wave": [list(w) for w in wave], "luts": luts, "regs": regs,
            "names": [f"S{i}" for i in range(len(wave))]}


# ----------------------------------------------------------------------------- stimulus
def unescape(s):
    return s.encode().decode("unicode_escape")


def make_stream(a):
    """data words for the output thread, as the firmware would prepare them"""
    if a.hex:
        base = bytes.fromhex(a.hex.replace(" ", ""))
    else:
        base = unescape(a.text or "").encode("latin-1")
    out = []
    if a.format == "bytes":
        for b in base:
            out += [b] * a.copies
    elif a.format == "bits":                     # one word per bit (bit 0), MSB first, `copies` per bit
        for b in base:
            for i in range(7, -1, -1):
                out += [(b >> i) & 1] * a.copies
    elif a.format == "uart":                     # 8N1, `copies` words per bit, `gap` idle bits after
        for b in base:
            for lvl in [0] + [(b >> i) & 1 for i in range(8)] + [1]:
                out += [lvl] * a.copies
        out += [1] * (a.copies * a.gap)
    return out * a.repeat


# ----------------------------------------------------------------------------- engine
def dma_lines(p):
    """-> (lines that send, lines that receive), from the DR_DATA / IN_DATA states of the program
    (and alpha 1 with DOUT_POP_EN)"""
    send, recv = set(), set()
    pop = p["regs"][0] >> 7 & 1
    wave = p["wave"]

    def descs(w):
        return [(side, d) for side, d in ((0, uhsif_dis.decode_desc(w[0:3])), (1, uhsif_dis.decode_desc(w[3:6])))
                if d["valid"]]

    def line_of(d):
        return (d["beta"] >> 4 & 1) | (d["beta"] >> 5 & 1) << 1
    for w in wave:
        for _, d in descs(w):
            if d["beta"] >> 6 & 1:
                send.add(line_of(d))
            if d["beta"] >> 7 & 1:
                recv.add(line_of(d))
            if pop and d["next"] < len(wave):        # alpha of this edge shows in the next state's successor
                for side, e in descs(wave[d["next"]]):
                    if (d["alpha_l"], d["alpha_r"])[side] >> 1 & 1:
                        send.add(line_of(e))
    return sorted(send), sorted(recv)


class Sim:
    def __init__(self, p, streams, inputs, bus_bits, rx=(), rx_size=4096):
        self.p, self.r = p, p["regs"]
        self.streams = streams                   # line -> words to send
        self.sp = {ln: 0 for ln in range(4)}     # line -> words taken
        self.got = {ln: [] for ln in range(4)}   # line -> words received
        self.rx, self.rxp, self.rx_size = list(rx), 0, rx_size
        self.rx_lines = set(dma_lines(p)[1])
        self.inputs = inputs                     # CTL input levels {n: 0/1}
        self.bus_mask = (1 << bus_bits) - 1
        r = self.r
        self.dir = r[0x024 // 4]
        self.pol = r[0x02C // 4]
        self.sel = [r[0x034 // 4 + n] & 0x1F for n in range(16)]
        self.clk_out = bool(r[0] & (1 << 5))
        # counters: name -> [cfg_off, reset_off, limit_off, count_beta, load_beta, hit_lambda]
        self.cnt = {"ctrl": (0x074, 0x078, 0x07C, 12, 13, 18), "addr": (0x080, 0x084, 0x088, 14, 15, 19),
                    "data": (0x094, 0x098, 0x09C, 16, 17, 20)}
        self.val = {k: r[v[1] // 4] for k, v in self.cnt.items()}
        self.wm = [(r[0x0FC // 4 + ln] >> 16) & 0x3FFF for ln in range(4)]
        self.dq = r[0x00C // 4] & 3              # DQ_OEN_CFG
        self.pop = bool(r[0] & (1 << 7))         # DOUT_POP_EN
        self.alpha = (r[0x118 // 4] >> 16) & 0xFF
        self.state, self.props, self.in_state = 0, None, 0
        self.trace = []                          # per clock: dict
        self.warn = set()

    def desc(self, state, side):
        w = self.p["wave"][state]
        d = uhsif_dis.decode_desc(w[0:3] if side == 0 else w[3:6])
        return d if d["valid"] else None

    def counter_step(self, name, beta):
        cfg_off, reset_off, limit_off, cb, lb, _ = self.cnt[name]
        cfg = self.r[cfg_off // 4]
        if beta >> lb & 1:
            self.val[name] = self.r[reset_off // 4]
        elif beta >> cb & 1 and cfg & 1:
            up = (cfg >> 1 & 1) if name == "ctrl" else (cfg >> 3 & 1)
            inc = 1 if name == "ctrl" else (cfg >> 8 & 0xFF)
            limit = self.r[limit_off // 4]
            reload = (cfg >> 2 & 1) if name == "ctrl" else (cfg >> 1 & 1)
            if self.val[name] == limit and reload:
                self.val[name] = self.r[reset_off // 4]
            else:
                self.val[name] = (self.val[name] + (inc if up else -inc)) & 0xFFFFFFFF

    def line(self):
        b = 0 if self.props is None else self.props["beta"]
        return (b >> 4 & 1) | (b >> 5 & 1) << 1

    def is_rx(self, ln):
        return ln not in self.streams and ln in self.rx_lines

    def lam(self, n):
        if n < 16:
            return self.inputs.get(n, 0)
        ln = self.line()
        if self.is_rx(ln):
            left = self.rx_size - len(self.got[ln])          # assumed: space left in the IN buffer
        else:
            left = len(self.streams.get(ln, ())) - self.sp[ln]
        for name, v in self.cnt.items():
            if n == v[5]:
                return int(self.val[name] == self.r[v[2] // 4])
        if n in (25, 26):
            return int(left > 0)
        if n == 27:
            return int(left == 0)
        if n == 24:
            return int(left <= self.wm[ln])
        if n in (28, 31):
            return 1
        if n in (21, 22, 23):
            self.warn.add("comparators are not modelled (read as 0)")
        return 0

    def step(self):
        p = self.props
        first = self.in_state == 0
        beta = 0 if p is None else p["beta"]
        pop_only = False
        if p is not None and p["beta_deassert"] and not first:
            pop_only = bool(beta >> 6 & 1)               # measured: DR_DATA still takes a word every clock
            beta = 0
        used = set() if p is None else {p["fa"], p["fb"], p["fc"], p["fd"]}
        lam = {n: self.lam(n) for n in used}             # inputs at the start of this clock
        # outputs during this clock
        ctl = {}
        for n in range(16):
            if (self.dir >> 2 * n & 3) != 1:
                continue
            s = self.sel[n]
            if s < 4:
                asserted = self.alpha >> s & 1
            elif 8 <= s < 12:
                asserted = beta >> (s - 8) & 1
            elif s >= 27:
                asserted = 0
            else:
                asserted = 0
                self.warn.add(f"CTL{n}: source {s} (DMA flag) not modelled")
            ctl[n] = asserted ^ (self.pol >> n & 1)
        ln = self.line()
        st, sp = self.streams.get(ln, ()), self.sp[ln]
        data = 0
        if pop_only and sp < len(st):                    # pulse: word taken, pins read 0
            self.sp[ln] += 1
        if beta >> 6 & 1 or (self.pop and self.alpha >> 1 & 1):   # DR_DATA (or alpha 1 pop): one word
            if sp < len(st):
                data = st[sp] & self.bus_mask
                self.sp[ln] += 1
            else:
                self.warn.add(f"{'DR_DATA' if beta >> 6 & 1 else 'alpha 1'} with no data left on line {ln} "
                              f"(buffer underrun)")
        driven = self.dq == 0 or (self.dq == 2 and self.alpha & 1)
        if beta >> 7 & 1:                                # IN_DATA: one word
            if driven:
                w = data
            elif self.rxp < len(self.rx):
                w, self.rxp = self.rx[self.rxp] & self.bus_mask, self.rxp + 1
            else:
                w = 0
            if len(self.got[ln]) < self.rx_size:
                self.got[ln].append(w)
            else:
                self.warn.add(f"IN_DATA with line {ln}'s buffer full (overrun)")
        self.trace.append({"state": self.state, "beta": beta, "ctl": ctl, "line": ln,
                           "data": data if driven else None})
        for name in self.cnt:
            self.counter_step(name, beta)
        self.in_state += 1
        # exits
        if p is None:                                    # state 0: one clock, then left edge
            self.go(0)
            return
        if self.in_state <= p["repeat"]:
            return
        ins = [p["fa"], p["fb"], p["fc"], p["fd"]]
        x = sum(lam[ins[i]] << i for i in range(4))
        luts = self.p["luts"]

        def f(i):
            return i < len(luts) and (luts[i] >> x & 1)
        if f(p["f0"]) and self.desc(self.state, 0):
            self.go(0)
        elif f(p["f1"]) and self.desc(self.state, 1):
            self.go(1)

    def go(self, side):
        d = self.desc(self.state, side)
        if self.props is not None:                       # alpha of the entering edge, applied on leaving
            self.alpha = self.props["alpha_l"] if side == 0 else self.props["alpha_r"]
        if d is None:
            self.warn.add(f"state {self.state}: edge {side} not valid")
            return
        self.state, self.props, self.in_state = d["next"], d, 0


# ----------------------------------------------------------------------------- signals
def build_signals(sim, show_bits, port_rm, clk_rm, names, ctl_names=None):
    """-> list of (label, values per half-clock)"""
    sigs = []
    n = len(sim.trace)
    if sim.clk_out:
        sigs.append((f"CLK/{CLK_PINS[clk_rm]}", [1 - (i & 1) for i in range(2 * n)]))
    table = P07[port_rm] + P8
    for c in range(16):
        if (sim.dir >> 2 * c & 3) == 1:
            v = [t["ctl"][c] for t in sim.trace]
            nm = (ctl_names or {}).get(c, f"CTL{c}")
            sigs.append((f"{nm}/{table[15 - c]}", [x for x in v for _ in (0, 1)]))
    for b in show_bits:
        v = ["z" if t["data"] is None else t["data"] >> b & 1 for t in sim.trace]
        sigs.append((f"DATA{b}/{table[16 + b]}", [x for x in v for _ in (0, 1)]))
    return sigs


def label_of(sigs, key):
    for lab, v in sigs:
        if lab.split("/")[0] == key or lab.split("/")[-1] == key:
            return v
    raise SystemExit(f"signal '{key}' not in the simulated outputs ({', '.join(l for l, _ in sigs)})")


# ----------------------------------------------------------------------------- decoders
def decode_spi(sigs, opt):
    clk, data = label_of(sigs, opt["clk"]), label_of(sigs, opt["data"])
    cs = label_of(sigs, opt["cs"]) if "cs" in opt else None
    edge = opt.get("edge", "rising")
    frames, cur, bits = [], [], []
    for i in range(1, len(clk)):
        active = cs is None or cs[i] == 0
        if cs is not None and cs[i - 1] == 0 and cs[i] == 1:     # frame end
            if cur or bits:
                frames.append((cur, len(bits)))
            cur, bits = [], []
        if not active:
            continue
        rise = clk[i - 1] == 0 and clk[i] == 1
        fall = clk[i - 1] == 1 and clk[i] == 0
        if (edge == "rising" and rise) or (edge == "falling" and fall):
            bits.append(data[i])
            if len(bits) % 8 == 0:
                cur.append(int("".join(map(str, bits[-8:])), 2))
    return frames


def decode_uart(sigs, opt):
    tx, k = label_of(sigs, opt["tx"]), int(opt["k"]) * 2          # half-clock samples per bit
    out, i, idle, need = [], 1, 0, 10 * k                            # first sync: >= 10 idle bits
    while i < len(tx) - 10 * k:
        idle = idle + 1 if tx[i - 1] == 1 else 0
        if idle >= need and tx[i] == 0:                              # start bit after idle
            need = k
            idle = 0
            b = 0
            for bit in range(8):
                b |= tx[i + k // 2 + (bit + 1) * k] << bit
            out.append(b)
            i += 10 * k - k // 2                                     # middle of the stop bit
            idle = k                                                 # a stop bit counts as idle
            continue
        else:
            i += 1
    return out


def fmt_bytes(bs):
    txt = "".join(chr(b) if 32 <= b < 127 else "." for b in bs)
    return " ".join(f"{b:02X}" for b in bs) + f"   \"{txt}\""


# ----------------------------------------------------------------------------- output
def text_diagram(sim, sigs, names, start, count):
    lines = []
    end = min(len(sim.trace), start + count)
    st_line = ""
    prev = None
    for i in range(start, end):
        s = sim.trace[i]["state"]
        nm = names[s] if s < len(names) else f"S{s}"
        st_line += (nm[:2].ljust(2) if s != prev else "  ")
        prev = s
    w = max(len(l) for l, _ in sigs + [("state", 0)])
    lines.append(f"{'clock':>{w}}  " + "".join(f"{i % 100:<2}" if i % 5 == 0 else "  " for i in range(start, end)))
    lines.append(f"{'state':>{w}}  " + st_line)
    if any(t["line"] for t in sim.trace):
        lines.append(f"{'line':>{w}}  " + "".join(f"{sim.trace[i]['line']} " for i in range(start, end)))
    for lab, v in sigs:
        row = "".join("-" if v[2 * i + h] == "z" else "‾" if v[2 * i + h] else "_"
                      for i in range(start, end) for h in (0, 1))
        lines.append(f"{lab:>{w}}  " + row)
    return "\n".join(lines)


def write_vcd(path, sigs, clock_hz, trace, names):
    half_ps = int(round(1e12 / clock_hz / 2))
    ids = [chr(33 + i) for i in range(len(sigs) + 1)]
    with open(path, "w") as f:
        f.write("$timescale 1ps $end\n$scope module uhsif $end\n")
        for (lab, _), i in zip(sigs, ids):
            f.write(f"$var wire 1 {i} {lab.replace('/', '_')} $end\n")
        f.write(f"$var integer 8 {ids[-1]} state $end\n$upscope $end\n$enddefinitions $end\n")
        last = [None] * (len(sigs) + 1)
        for t in range(2 * len(trace)):
            out = []
            for k, (_, v) in enumerate(sigs):
                if v[t] != last[k]:
                    out.append(f"{v[t]}{ids[k]}")
                    last[k] = v[t]
            st = trace[t // 2]["state"]
            if st != last[-1]:
                out.append(f"b{st:b} {ids[-1]}")
                last[-1] = st
            if out:
                f.write(f"#{t * half_ps}\n" + "\n".join(out) + "\n")


def write_html(path, sigs, sim, names, clock_hz, title):
    n = len(sim.trace)
    px = 8                                       # pixels per half clock
    rowh, lab_w = 34, 150
    width = lab_w + 2 * n * px + 20
    height = rowh * (len(sigs) + 2) + 20
    svg = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
           f'font-family="monospace" font-size="12">']
    y0 = 10
    # state row
    prev, xs = None, 0
    for i in range(n + 1):
        s = sim.trace[i]["state"] if i < n else None
        if s != prev:
            if prev is not None:
                x1, x2 = lab_w + 2 * xs * px, lab_w + 2 * i * px
                nm = names[prev] if prev < len(names) else f"S{prev}"
                svg.append(f'<rect x="{x1}" y="{y0}" width="{x2 - x1}" height="{rowh - 10}" fill="#eef" '
                           f'stroke="#99b"/><text x="{x1 + 3}" y="{y0 + 16}">{html.escape(nm)}</text>')
            prev, xs = s, i
    svg.append(f'<text x="4" y="{y0 + 16}">state</text>')
    for k, (lab, v) in enumerate(sigs):
        y = y0 + rowh * (k + 1)
        svg.append(f'<text x="4" y="{y + 18}">{html.escape(lab)}</text>')
        pts = []
        for t, b in enumerate(v):
            yy = y + ((rowh - 4) // 2 if b == "z" else 4 if b else rowh - 8)
            pts += [f"{lab_w + t * px},{yy}", f"{lab_w + (t + 1) * px},{yy}"]
        svg.append(f'<polyline fill="none" stroke="#06c" stroke-width="1.5" points="{" ".join(pts)}"/>')
    for i in range(0, n, 10):                    # clock grid every 10 clocks
        x = lab_w + 2 * i * px
        svg.append(f'<line x1="{x}" y1="{y0}" x2="{x}" y2="{height - 10}" stroke="#ddd"/>'
                   f'<text x="{x + 2}" y="{height - 2}" fill="#999">{i}</text>')
    svg.append("</svg>")
    ns = 1e9 / clock_hz
    with open(path, "w") as f:
        f.write(f"<!DOCTYPE html><html><head><meta charset='utf-8'><title>{html.escape(title)}</title></head>"
                f"<body style='font-family:sans-serif'><h3>{html.escape(title)}</h3>"
                f"<p>{n} clocks, 1 clock = {ns:.2f} ns. Grid: every 10 clocks.</p>"
                f"<div style='overflow-x:auto'>{''.join(svg)}</div></body></html>")


# ----------------------------------------------------------------------------- main
def parse_kv(s):
    kind, _, rest = s.partition(":")
    return kind, dict(x.split("=", 1) for x in rest.split(",") if x)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("program", help=".uhs source or C header")
    ap.add_argument("--clocks", type=int, default=400, help="clocks to simulate")
    ap.add_argument("--clock-hz", type=float, default=50e6, help="UHSIF clock, for times (VCD/HTML)")
    ap.add_argument("--reg", action="append", default=[], help="register override OFF=VAL (as the firmware)")
    ap.add_argument("--param", action="append", default=[], help=".uhs parameter NAME=VALUE (as the firmware)")
    ap.add_argument("--text", help="data: text (C escapes allowed)")
    ap.add_argument("--hex", help="data: hex bytes")
    ap.add_argument("--line", action="append", default=[],
                    help="data of another line N=HEX (hex bytes, one word each; --text/--hex go to the "
                         "first line that sends)")
    ap.add_argument("--rx", help="received data: hex bytes on the undriven data pins, one per IN_DATA")
    ap.add_argument("--rx-size", type=int, default=4096, help="words per IN buffer (its buffer_ready)")
    ap.add_argument("--format", choices=("bytes", "bits", "uart"), default="bytes")
    ap.add_argument("--copies", type=int, default=1, help="words per byte/bit (firmware repetition)")
    ap.add_argument("--gap", type=int, default=20, help="uart: idle bits after the text")
    ap.add_argument("--repeat", type=int, default=50, help="repeat the data block")
    ap.add_argument("--in", dest="ins", action="append", default=[], help="CTL input level CTLn=0|1")
    ap.add_argument("--bits", default="0", help="data bits to show, e.g. 0 or 0-7")
    ap.add_argument("--ports", type=int, default=2, help="PORT_RM for pin names")
    ap.add_argument("--clk-pin", type=int, default=1, help="CLK_RM for the CLK pin name")
    ap.add_argument("--decode", action="append", default=[],
                    help="spi:clk=CTL1,data=DATA0,cs=CTL0[,edge=falling] | uart:tx=DATA0,k=16")
    ap.add_argument("--show", type=int, default=120, help="clocks in the text diagram (0 = none)")
    ap.add_argument("--from", dest="start", type=int, default=0, help="first clock of the text diagram")
    ap.add_argument("--vcd", help="write a VCD file")
    ap.add_argument("--html", help="write an HTML timing diagram")
    a = ap.parse_args(argv)

    p = load_program(a.program)
    for kv in a.reg:
        off, val = kv.split("=")
        p["regs"][int(off, 0) // 4] = int(val, 0)
    for kv in a.param:
        name, val = kv.split("=")
        pp = p.get("params", {}).get(name)
        if pp is None:
            sys.exit(f"no param '{name}' (params: {', '.join(p.get('params', {})) or 'none'})")
        p["regs"][pp["reg"] // 4] = int(val, 0) - pp["adj"]
    if p["regs"][0x008 // 4] & 0xFF00:
        print("warning: banked states (BUS_CONFIG2) are not modelled", file=sys.stderr)
    send, recv = dma_lines(p)
    stream = make_stream(a)
    first = [ln for ln in send or [0] if ln not in recv]
    streams = {first[0]: stream} if first else {}
    for kv in a.line:
        ln, _, hx = kv.partition("=")
        streams[int(ln)] = list(bytes.fromhex(hx.replace(" ", ""))) * a.repeat
    for ln in streams:
        if ln in recv:
            sys.exit(f"line {ln} receives in this program: give its data with --rx")
    ins = {int(k[3:]): int(v) for k, v in (x.split("=") for x in a.ins)}
    bus_bits = {0: 8, 1: 16, 2: 24, 3: 32}[(p["regs"][1] >> 2) & 3]
    rx = bytes.fromhex(a.rx.replace(" ", "")) if a.rx else ()
    sim = Sim(p, streams, ins, bus_bits, rx, a.rx_size)
    for _ in range(a.clocks):
        sim.step()

    if "-" in a.bits:
        lo, hi = map(int, a.bits.split("-"))
        bits = list(range(lo, hi + 1))
    else:
        bits = [int(x) for x in a.bits.split(",") if x != ""]
    sigs = build_signals(sim, bits, a.ports, a.clk_pin, p["names"], p.get("ctl_names"))

    used = sum(sim.sp.values())
    left = sum(len(v) for v in streams.values()) - used
    print(f"{os.path.basename(a.program)}: {a.clocks} clocks simulated, {used} data words used "
          f"({used / a.clocks:.4f} per clock), {left} left")
    if len(send) > 1 or recv or send not in ([], [0]):
        for ln in send:
            print(f"  line {ln} OUT: {sim.sp[ln]} words sent")
        for ln in recv:
            g = sim.got[ln]
            print(f"  line {ln} IN: {len(g)} words received: {fmt_bytes(g[:16])}{' ...' if len(g) > 16 else ''}")
    if a.show:
        print(text_diagram(sim, sigs, p["names"], a.start, a.show))
    for d in a.decode:
        kind, opt = parse_kv(d)
        if kind == "spi":
            frames = decode_spi(sigs, opt)
            print(f"SPI decode ({len(frames)} frames, sampling on {opt.get('edge', 'rising')} edge):")
            for bs, nbits in frames[:6]:
                print(f"  {nbits:4d} bits: {fmt_bytes(bs)}")
        elif kind == "uart":
            bs = decode_uart(sigs, opt)
            print(f"UART decode ({len(bs)} bytes): {fmt_bytes(bs[:40])}")
    for w in sorted(sim.warn):
        print("warning:", w, file=sys.stderr)
    if a.vcd:
        write_vcd(a.vcd, sigs, a.clock_hz, sim.trace, p["names"])
        print("wrote", a.vcd)
    if a.html:
        write_html(a.html, sigs, sim, p["names"], a.clock_hz, os.path.basename(a.program))
        print("wrote", a.html)


if __name__ == "__main__":
    main()
