#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Excited hippo
"""uhsif_decomp.py - turn UHSIF tables (wave / LUTs / registers) back into the readable language (.uhs).

Used by `uhsif_dis.py --uhs`. Reconstructs outputs (CTL line, idle level), inputs, counters (step,
direction, comparison value incl. the one-step offset of the hit flag), states (levels, actions, wait,
conditions as expressions). Anything without a language feature becomes an escape hatch
(raw_beta / raw_alpha / lambda[n] / reg), and the result is verified: compiling the .uhs again must give
the identical tables (wave, LUTs, registers); otherwise a comment at the top says what differs.

Names come from our own headers (comment block written by uhsif_lang.py: states, outputs, inputs,
counters, params, sample edges); for other tables generic names are used (S1.., OUT0.., IN3.., cnt_data).
Not supported: banked states (BUS_CONFIG2; WCH's slave FIFO programs), beta-deassert ("pulse").
"""
import os
import re
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import uhsif_dis  # noqa: E402
import uhsif_lang  # noqa: E402

CLK_PINS = ["PF11", "PC0", "PF14", "PD9"]
CNT = {"data": {"step": 16, "clear": 17, "hit": 20, "cfg": 0x094, "limit": 0x09C},
       "addr": {"step": 14, "clear": 15, "hit": 19, "cfg": 0x080, "limit": 0x088},
       "ctrl": {"step": 12, "clear": 13, "hit": 18, "cfg": 0x074, "limit": 0x07C}}
ACTS = {6: "send_dma_word", 7: "receive_dma_word", 29: "commit", 18: "interrupt"}
CONST_ONE = (28, 31)


class DecompError(Exception):
    pass


def header_meta(text):
    """names etc. from a header written by uhsif_lang.py / uhsif_asm.py"""
    meta = {"states": None, "outputs": {}, "inputs": {}, "counters": {}, "params": {}}
    m = re.search(r"\* states: (.*)", text)
    if m:
        meta["states"] = [x.split(" ", 1)[1] for x in m.group(1).split(", ")]
    for m in re.finditer(r"\*\s+output (\w+)\s+\S+\s+CTL(\d+), user output \d+, idle \w+(?:, sampled on the (\w+) edge)?", text):
        meta["outputs"][int(m.group(2))] = (m.group(1), m.group(3))
    for m in re.finditer(r"\*\s+input\s+(\w+)\s+\S+\s+CTL(\d+)", text):
        meta["inputs"][int(m.group(2))] = m.group(1)
    for m in re.finditer(r"\*\s+counter (\w+)\s+(data|addr|ctrl)", text):
        meta["counters"][m.group(2)] = m.group(1)
    for m in re.finditer(r"param (\w+): regs\[0x([0-9A-Fa-f]+)/4\]", text):          # older generated files
        meta["params"][int(m.group(2), 16)] = m.group(1)
    for m in re.finditer(r"UHSIF_PARAM_(\w+)_DEFAULT \w+\s+/\* regs\[0x([0-9A-Fa-f]+)/4\]", text):
        meta["params"][int(m.group(2), 16)] = m.group(1)
    for k in ("port_rm", "clk_rm", "div", "watermark", "clock_internal"):
        m = re.search(r"\." + k + r" = (\d+)", text)
        if m:
            meta[k] = int(m.group(1))
    return meta


def reduced_expr(lut, slots, name_of):
    """LUT over the 4 input slots -> expression; constant-1 slots folded away"""
    vars_ = []
    for lam in slots:
        if lam not in CONST_ONE and lam not in vars_:
            vars_.append(lam)
    new = 0
    for y in range(1 << len(vars_)):
        x = 0
        for i, lam in enumerate(slots):
            bit = 1 if lam in CONST_ONE else (y >> vars_.index(lam)) & 1
            x |= bit << i
        if lut >> x & 1:
            # replicate over unused positions so lut_expr sees no dependency on them
            for z in range(16):
                if z & ((1 << len(vars_)) - 1) == y:
                    new |= 1 << z
    names = [name_of(l) for l in vars_] + ["_unused"] * (4 - len(vars_))
    return uhsif_dis.lut_expr(new, names)


def decompile(wave, pos, luts, regs, meta=None, title=None):
    meta = meta or {}
    pos = pos if pos is not None else list(range(len(wave)))
    prog = uhsif_dis.Program(wave, pos, luts, regs, {})
    if prog.bank_bits:
        raise DecompError("banked states (BUS_CONFIG2) can't be expressed in .uhs yet")
    n_states = len(pos)
    slot = {s: (wave[pos[s]] if pos[s] < len(wave) else [0] * 6) for s in range(n_states)}

    def edge(s, side):
        w = slot[s][0:3] if side == 0 else slot[s][3:6]
        if not any(w):
            return None
        d = uhsif_dis.decode_desc(w)
        return d if d["valid"] else None

    props = {}
    for s in range(1, n_states):
        p, variants = prog.state_props(s)
        if variants:
            raise DecompError(f"state {s}: entering edges disagree on its properties")
        props[s] = p
    names = list(meta.get("states") or [])
    if len(names) != n_states:
        names = ["START"] + [f"S{i}" for i in range(1, n_states)]
    start_edge = edge(0, 0)
    start = start_edge["next"] if start_edge else 1

    # ---------------------------------------------------------------- configuration
    r = regs
    bus = {0: 8, 1: 16, 2: 24, 3: 32}[(r[1] >> 2) & 3]
    dq = r[3] & 3
    data = {0: "out", 1: "in", 2: "bidir", 3: "in"}[dq]
    if dq == 2:                                     # direction from alpha 2: always input -> plain "in"
        a2 = {p["alpha_l"] & 4 for p in props.values() if p} | {p["alpha_r"] & 4 for p in props.values() if p}
        a2 |= {(r[0x118 // 4] >> 16) & 4}
        if a2 == {4}:
            data = "in"
    base_alpha = 0x04 if data == "in" else 0
    remap = meta.get("port_rm", 2)
    clk_rm = meta.get("clk_rm", 3)
    internal = bool(r[0] & 0x10)
    lines = []
    lines.append(f"bus {bus};")
    lines.append(f"pin_remap {remap};")
    if internal:
        out = f" output {CLK_PINS[clk_rm]}" if r[0] & 0x20 else ""
        lines.append(f"clock internal div {meta.get('div', 0)}{out};")
    else:
        lines.append(f"clock external {'falling' if r[0] & 0x08 else 'rising'} pin {CLK_PINS[clk_rm]};")
    lines.append(f"data {data};")

    # outputs: CTL n driven by user output k (beta k); declared in k order (the compiler allocates in order)
    by_beta = {}
    for n in range(16):
        if (r[0x024 // 4] >> 2 * n & 3) == 1 and 8 <= (r[0x034 // 4 + n] & 0x1F) < 12:
            by_beta.setdefault((r[0x034 // 4 + n] & 0x1F) - 8, n)
    outputs = []                                   # (k, ctl, name, idle, edge)
    k = 0
    while k in by_beta:
        ctl = by_beta[k]
        nm, edge_kind = meta.get("outputs", {}).get(ctl, (f"OUT{k}", None))
        idle = "high" if r[0x02C // 4] >> ctl & 1 else "low"
        outputs.append((k, ctl, nm, idle, edge_kind))
        k += 1
    out_betas = {o[0] for o in outputs}
    table = uhsif_lang.P07[remap] + uhsif_lang.P8
    for k, ctl, nm, idle, ek in outputs:
        lines.append(f"output {nm} = {table[15 - ctl]} idle {idle}" + (f" sample_edge {ek}" if ek else "") + ";")

    # inputs used in conditions
    used_l = set()
    for s, p in props.items():
        if p:
            used_l |= {p[x] for x in ("fa", "fb", "fc", "fd")}
    out_ctls = {o[1] for o in outputs}
    inputs = {}
    for lam in sorted(used_l):
        if lam < 16 and lam not in out_ctls:
            inputs[lam] = meta.get("inputs", {}).get(lam, f"IN{lam}")
            lines.append(f"input {inputs[lam]} = {table[15 - lam]};")

    # counters
    counters = {}
    for hw, c in CNT.items():
        cfg = r[c["cfg"] // 4]
        used = cfg & 1 or any(p and (p["beta"] >> c["step"] & 1 or p["beta"] >> c["clear"] & 1)
                              for p in props.values()) or c["hit"] in used_l
        if not used:
            continue
        step = 1 if hw == "ctrl" else (cfg >> 8 & 0xFF) or 1
        down = not (cfg >> (1 if hw == "ctrl" else 3) & 1)
        nm = meta.get("counters", {}).get(hw, f"cnt_{hw}")
        counters[hw] = {"name": nm, "step": step, "down": down}
        lines.append(f"counter_{hw} {nm} step {step}" + (" down" if down else "") + ";")
    # comparison values (one per counter, as the language requires)
    compare = {}
    for hw, cn in counters.items():
        hit = CNT[hw]["hit"]
        lates = {bool(p["beta"] >> CNT[hw]["step"] & 1) for s, p in props.items()
                 if p and hit in (p["fa"], p["fb"], p["fc"], p["fd"])}
        if len(lates) == 1:
            late = lates.pop()
            limit = r[CNT[hw]["limit"] // 4]
            v = limit + ((-cn["step"] if cn["down"] else cn["step"]) if late else 0)
            pname = meta.get("params", {}).get(CNT[hw]["limit"])
            if pname:
                lines.append(f"param {pname} = {v};")
                compare[hit] = f"{cn['name']} == {pname}"
            else:
                compare[hit] = f"{cn['name']} == {v}"
    wm = (r[0x0FC // 4] >> 16) & 0x3FFF
    if wm != 1:
        lines.append(f"watermark {wm};")
    lines.append("")
    lines.append(f"start {names[start]};")

    # alpha (early outputs) of each state, from the entering edges of its predecessors
    alpha_out = {}
    for t, p in props.items():
        if not p:
            continue
        for side, key in ((0, "alpha_l"), (1, "alpha_r")):
            e = edge(t, side)
            if e:
                alpha_out.setdefault(e["next"], p[key])
    if start not in alpha_out:
        alpha_out[start] = (r[0x118 // 4] >> 16) & 0xFF

    def lam_name(lam):
        if lam in inputs:
            return inputs[lam]
        if lam in compare:
            return f"({compare[lam]})"
        if lam == 26:
            return "buffer_ready"
        if lam == 30:
            return "cpu_flag"
        return f"lambda[{lam}]"

    # ---------------------------------------------------------------- states
    for s in range(1, n_states):
        p = props.get(s)
        body = []
        if p:
            b = p["beta"]
            ln = (b >> 4 & 1) | (b >> 5 & 1) << 1          # beta 4/5: the state's DMA line
            for k, ctl, nm, idle, _ in outputs:
                on = b >> k & 1
                body.append(f"{nm} {('low' if idle == 'high' else 'high') if on else idle};")
            for bit in range(32):
                if not b >> bit & 1 or bit in out_betas or bit in (4, 5):
                    continue
                if bit in ACTS:
                    body.append(ACTS[bit] + (f" line {ln}" if ln and bit in (6, 7) else "") + ";")
                    continue
                hw = next((h for h, c in CNT.items() if bit in (c["step"], c["clear"]) and h in counters), None)
                if hw:
                    body.append(("step " if bit == CNT[hw]["step"] else "clear ") + counters[hw]["name"] + ";")
                else:
                    body.append(f"raw_beta {bit};")
            if ln and not b & 0xC0:
                body.append(f"line {ln};")
            if p["repeat"]:
                body.append(f"wait {p['repeat'] + 1};")
            if p["beta_deassert"]:
                body.append("pulse;")
        extra_alpha = alpha_out.get(s, base_alpha) & ~base_alpha
        sends = bool(p and p["beta"] >> 6 & 1)
        if data == "bidir" and extra_alpha & 4:
            body.append("data_pins in;")
            extra_alpha &= ~4 | (0 if sends else 1)     # alpha 0 next to `data_pins in` stays raw
        if data == "bidir" and extra_alpha & 1:
            if not sends:
                body.append("data_pins out;")          # alpha 0 = drive the pins (implied by send_dma_word)
            extra_alpha &= ~1
        body += [f"raw_alpha {a};" for a in range(8) if extra_alpha >> a & 1]
        exits = []
        if p:
            slots = [p["fa"], p["fb"], p["fc"], p["fd"]]
            for side, fk in ((0, "f0"), (1, "f1")):
                e = edge(s, side)
                if not e:
                    continue
                idx = p[fk]
                lut = luts[idx] if idx < len(luts) else 0
                expr = reduced_expr(lut, slots, lam_name)
                if re.fullmatch(r"\(\w+ == \w+\)", expr):        # a lone comparison: drop the extra ()
                    expr = expr[1:-1]
                exits.append((expr, names[e["next"] & 0xFF]))
        else:                                       # never entered: only its exits are known
            for side in (0, 1):
                e = edge(s, side)
                if e:
                    exits.append(("true", names[e["next"] & 0xFF]))
        for i, (expr, tgt) in enumerate(exits):
            pre = "else " if i else ""
            if expr == "true":
                body.append(f"{pre}goto {tgt};")
            else:
                body.append(f"{pre}if ({'0' if expr == 'false' else expr}) goto {tgt};")
        lines.append(f"state {names[s]} {{ " + " ".join(body) + " }")
    text = "\n".join(lines) + "\n"

    # ---------------------------------------------------------------- verify; registers the language
    # doesn't reproduce become `reg` escapes
    res = compile_text(text)
    diffs = [i for i in range(76) if res["regs"][i] != r[i]]
    if diffs:
        regl = [f"reg 0x{4 * i:03X} = 0x{r[i]:08X};" for i in diffs]
        text = text.replace("\nstart ", "\n// registers without a language equivalent:\n" + "\n".join(regl) + "\n\nstart ", 1)
        res = compile_text(text)
    want_wave = [list(slot[s]) for s in range(n_states)]
    ok = {"wave": [list(w) for w in res["wave"]] == want_wave, "luts": list(res["luts"]) == list(luts[:len(res["luts"])]) and len(res["luts"]) <= len(luts),
          "regs": res["regs"] == list(r)}
    head = [f"// decompiled by uhsif_dis.py --uhs{(' from ' + title) if title else ''}"]
    if all(ok.values()):
        head.append("// verified: compiling this file gives identical tables (states, transition tables, registers)")
    else:
        b0 = behaviour([list(slot[s]) for s in range(n_states)], None, luts)
        b1 = behaviour(res["wave"], None, res["luts"])
        bad = [s for s in b0 if b0[s] != b1.get(s)]
        if not bad and ok["regs"]:
            ok["behaviour"] = True
            head.append("// verified: same behaviour as the original (every state: actions, wait, outputs and next state")
            head.append("// for all input combinations; registers identical); the table layout differs (LUT numbering)")
        else:
            ok["behaviour"] = False
            head.append("// NOT equivalent after recompiling: " + (f"states {', '.join(names[s] for s in bad)}" if bad else "")
                        + ("" if ok["regs"] else " registers"))
    return "\n".join(head) + "\n\n" + text, ok


def behaviour(wave, pos, luts):
    """per state: (beta, repeat, deassert, {input assignment -> (next state, alpha)}); layout-independent"""
    pos = pos if pos is not None else list(range(len(wave)))
    prog = uhsif_dis.Program(wave, pos, luts, None, {})
    out = {}
    for s in range(len(pos)):
        w = wave[pos[s]] if pos[s] < len(wave) else [0] * 6
        p, _ = prog.state_props(s)
        edges = []
        for side in (0, 1):
            ws = w[0:3] if side == 0 else w[3:6]
            d = uhsif_dis.decode_desc(ws) if any(ws) else None
            edges.append(d if d and d["valid"] else None)
        if p is None:                      # never entered: only where its edges go
            out[s] = ("unentered", tuple(e["next"] if e else None for e in edges))
            continue
        slots = [p["fa"], p["fb"], p["fc"], p["fd"]]
        vars_ = sorted({l for l in slots if l not in CONST_ONE})
        table = {}
        for y in range(1 << len(vars_)):
            env = {l: (y >> i) & 1 for i, l in enumerate(vars_)}
            x = sum((1 if slots[i] in CONST_ONE else env[slots[i]]) << i for i in range(4))
            f = [luts[p[k]] >> x & 1 if p[k] < len(luts) else 0 for k in ("f0", "f1")]
            if f[0] and edges[0]:
                table[tuple(sorted(env.items()))] = (edges[0]["next"], p["alpha_l"])
            elif f[1] and edges[1]:
                table[tuple(sorted(env.items()))] = (edges[1]["next"], p["alpha_r"])
            else:
                table[tuple(sorted(env.items()))] = ("stay", None)
        out[s] = (p["beta"], p["repeat"], p["beta_deassert"], table)
    return out


def compile_text(text):
    with tempfile.NamedTemporaryFile("w", suffix=".uhs", delete=False) as f:
        f.write(text)
    try:
        L, P, res, params, extra = uhsif_lang.compile_file(f.name)
    except uhsif_lang.AsmError as e:
        raise DecompError(f"the decompiled text does not compile: {e}")
    finally:
        os.unlink(f.name)
    return res
