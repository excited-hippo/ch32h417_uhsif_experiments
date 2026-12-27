# Notes for AI agents

This repo holds an open driver, the `.uhs` language and tools for the UHSIF of the WCH CH32H417. Start with
`README.md`, `docs/UHSIF_manual.md` (how the hardware works) and `tools/UHSIF_LANGUAGE.md` (the language and
tools).

## Rules

- **Do not modify `ch32h417/`** (the WCH SDK submodule).
- **Don't name other vendors' programmable interfaces** in the code or the docs, and don't compare the
  UHSIF to them. Describe it on its own terms.
- **Licensing:**
  - New files are MIT. Start them with the SPDX header that the existing files use
    (`SPDX-License-Identifier: MIT`, `Copyright (c) 2026 Excited hippo`).
  - WCH-derived files keep WCH's copyright header and add a note saying what was changed (see `examples/*/V3F/main.c`).
  - `examples/*/Common/`, `V3F/` and `V5F/` are copies of WCH's files. Leave them unmodified unless that's needed.
- **Facts:**
  - Say "measured" only for what was measured on the board, and give the number.
  - Mark anything else as calculated or unverified.
  - The README states that this work is AI-assisted and being verified step by step. Keep that note.

## Build, flash, debug

```sh
echo 'WCH_TOOLCHAIN=/path/to/MRS_Toolchain' > .MRS_PATH   # once (git-ignored); or export WCH_TOOLCHAIN
./build.sh <example> [clean|rebuild] [-DNAME=VALUE ...]   # both cores -> build/<name>/
./flash.sh <example> [v3f|v5f]
./debug.sh <example> reset | read SYMBOL [WORDS] | rate SYMBOL [SECONDS] | uhsif_regs | gdb [v5f|v3f] | server
```

- `./build.sh` with no arguments lists the examples. An example's `.uhs` file is compiled into
  `build/<name>/gen/uhsif_state_machine.{h,c}` at build time (Python 3.8+, standard library only).
- Builds should have 0 warnings.

## Hardware gotchas

- **Probe:**
  - Only one OpenOCD can use the WCH-LinkE. Check `pgrep -af "openocd -f"` first, and stop only the
    processes you started.
  - Attaching the WCH-LinkE to a running chip switches the HSE off, which stops the UHSIF.
    `debug.sh read` and `uhsif_regs` show values as they were. `rate` resets first.
  - Firmware that enables USB high speed blocks SWD (PB8/PB9 are shared). Flashing then needs the board held in
    reset, and the probe and USB3 can't be used at the same time.
- **The V5F core** runs the application. The V3F starts it and then sleeps.
- **Reading data back:**
  - The debug UART (UART6) is not wired to the probe's serial port on the eval board.
  - To read data back, use `debug.sh read` or OpenOCD `dump_image` (about 2 KiB/s).
- **UHSIF I/O voltage:**
  - The UHSIF pins are powered by VIO18, which is 1.8 V by default on the eval board. They are not 5 V or
    3.3 V tolerant at that setting.
  - PF0/PF2 are wired to the Ethernet jack LEDs, so they read high.
- **Code runs from RAM** (it is copied at startup): software breakpoints don't survive a reset. Use `wch_b`,
  `wch_c` and `wch_d` from `cmake/gdbinit`.

## Tools (`tools/`)

| Tool | What it does |
|---|---|
| `uhsif_lang.py` | `.uhs` compiler, used by the build |
| `uhsif_asm.py` | assembler, the compiler's backend |
| `uhsif_sim.py` | clock-by-clock simulator: text, VCD and HTML output; DMA lines (`--line`, `--rx`) |
| `uhsif_decomp.py` | decompiles a table back to `.uhs` |
| `uhsif_dis.py` | disassembler |

When you change the compiler, the simulator or the decompiler:
- Check that every example still compiles.
- Check that decompiling each example and compiling the result gives the same table.
- Keep `tools/UHSIF_LANGUAGE.md` in step with the change.

## Examples (`examples/<name>/`)

- **Layout:** `<name>.uhs` (the state machine), `<name>.c/.h` (the UHSIF part), `main.c` (the application),
  `README.md`, and WCH's `Common/`, `V3F/` and `V5F/`.
- **What goes where:** keep the application logic (test signals, reports) in `main.c`. The `<name>.c` file
  should hold only the interface code.
- **Each README** lists the pins, what to connect, how to run the example, and a Status section with the
  measured results.
