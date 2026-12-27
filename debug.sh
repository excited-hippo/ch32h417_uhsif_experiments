#!/bin/bash
# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Excited hippo
# debug.sh <example> <command>      (example: name or path, as for build.sh; WCH-LinkE, OpenOCD from WCH_TOOLCHAIN)
#   reset                  reset the chip and run both cores
#   read SYMBOL [WORDS]    print a V5F variable from the ELF (default 1 word); SYMBOL+OFFSET reads a struct
#                          field, e.g. UhsifStatus+8 (the driver's 'sent' counter)
#   rate SYMBOL [SECONDS]  reset, run 2 s, then read a counter twice SECONDS apart (default 5): increase per second
#   uhsif_regs             dump the UHSIF register block (0x40038000, 76 words)
#   gdb [v5f|v3f]          start OpenOCD in the background and open gdb on a core (default v5f) with its ELF
#                          (gdb: $GDB, else the system gdb-multiarch or gdb if it supports RISC-V, else WCH's
#                          GCC12 riscv-wch-elf-gdb, whose TUI (layout src/split) does not work; the GCC15 gdb
#                          needs libpython3.8, so it is not used). Run 'reset' afterwards.
#                          In gdb: wch_b LOCATION = breakpoint, wch_c = reset and run to it, wch_d =
#                          delete breakpoints (cmake/gdbinit). Quit gdb normally (do not kill it).
#   server                 run OpenOCD in the foreground for your own gdb: port 3333 = V3F, 3334 = V5F
#                          (gdb and server first clear the hardware breakpoints left on both cores)
#   Note: connecting the WCH-LinkE to a running chip switches the HSE oscillator off, which stops the UHSIF
#   output. 'read' and 'uhsif_regs' attach without a reset (values as they were); 'rate' starts with a reset.
set -e
REPO="$(cd "$(dirname "$0")" && pwd)"
. "$REPO/cmake/find_example.sh"
EX="$1"; CMD="$2"
[ -n "$EX" ] && [ -n "$CMD" ] || { sed -n '4,/^set -e/{/^#/p}' "$0" | sed 's/^# \?//'; exit 1; }
[ -n "$WCH_TOOLCHAIN" ] || [ ! -f "$REPO/.MRS_PATH" ] || . "$REPO/.MRS_PATH"   # see README: Quick start
[ -n "$WCH_TOOLCHAIN" ] || { echo "ERROR: set WCH_TOOLCHAIN or write it to .MRS_PATH (see README)"; exit 1; }
OCD_DIR="$WCH_TOOLCHAIN/OpenOCD/OpenOCD/bin"
GCC_BIN="$(ls -d "$WCH_TOOLCHAIN/Toolchain/RISC-V Embedded GCC"* | sort | tail -1)/bin"
find_example "$EX"
ELF="$EX_BUILD/${EX_FILE}_V5F.elf"

ocd() { (cd "$OCD_DIR" && timeout 60 ./openocd -f wch-dual-core.cfg -c init "$@" -c shutdown 2>&1); }
addr_of() {    # SYMBOL or SYMBOL+OFFSET (bytes, e.g. UhsifStatus+8)
    [ -f "$ELF" ] || { echo "ERROR: $ELF not found: ./build.sh $EX first" >&2; exit 1; }
    local sym="${1%%+*}" off=0 a
    [ "$sym" != "$1" ] && off="${1#*+}"
    a=$("$GCC_BIN/riscv32-wch-elf-nm" "$ELF" | awk -v s="$sym" '$3==s {print "0x"$1}')
    [ -n "$a" ] || { echo "ERROR: no symbol '$sym' in $ELF" >&2; exit 1; }
    printf '0x%08x\n' $(( a + off ))
}
clear_triggers() {   # both cores: halt, clear the 4 hardware triggers (a killed gdb session leaves them set,
                     # and they survive a reset), resume
    local args=() t i
    for t in 0 1; do
        args+=(-c "targets wch_riscv.cpu.$t" -c halt)
        for i in 0 1 2 3; do args+=(-c "reg tselect $i" -c "reg tdata1 0"); done
        args+=(-c resume)
    done
    ocd "${args[@]}" >/dev/null
}
v5f_read() {   # v5f_read ADDR WORDS: halt the V5F, read, resume
    ocd -c "targets wch_riscv.cpu.1" -c halt -c "mdw $1 $2" -c resume | grep "^0x"
}

case "$CMD" in
    reset)
        ocd -c "reset halt" -c "targets wch_riscv.cpu.1" -c resume -c "targets wch_riscv.cpu.0" -c resume >/dev/null
        echo "==> reset, both cores running" ;;
    read)
        v5f_read "$(addr_of "$3")" "${4:-1}" ;;
    rate)
        A=$(addr_of "$3"); T="${4:-5}"
        ocd -c "reset halt" -c "targets wch_riscv.cpu.1" -c resume -c "targets wch_riscv.cpu.0" -c resume -c "sleep 2000" \
            -c "targets wch_riscv.cpu.1" -c halt -c "mdw $A" -c resume -c "sleep $((T * 1000))" \
            -c halt -c "mdw $A" -c resume | grep "^0x" | awk -v t="$T" -v s="$3" \
            '{v[NR]=strtonum("0x"$2)} END {printf "%s: %d -> %d, %.1f per second\n", s, v[1], v[2], (v[2]-v[1])/t}' ;;
    uhsif_regs)
        v5f_read 0x40038000 76 ;;
    gdb)
        case "${3:-v5f}" in
            v5f|V5F) CORE=V5F; PORT=3334; NUM=5 ;;
            v3f|V3F) CORE=V3F; PORT=3333; NUM=3 ;;
            *)       echo "ERROR: unknown core '$3' (v5f or v3f)"; exit 1 ;;
        esac
        ELF="$EX_BUILD/${EX_FILE}_${CORE}.elf"
        [ -f "$ELF" ] || { echo "ERROR: $ELF not found: ./build.sh $EX first"; exit 1; }
        G="${GDB:-}"
        if [ -z "$G" ]; then                    # a system gdb with RISC-V support (its TUI works)
            for c in gdb-multiarch gdb; do
                if command -v "$c" >/dev/null && "$c" -batch -nx -ex "set architecture riscv:rv32" >/dev/null 2>&1; then
                    G="$(command -v "$c")"; break
                fi
            done
        fi
        [ -n "$G" ] || G="$(ls "$WCH_TOOLCHAIN"/Toolchain/*GCC12*/bin/riscv-wch-elf-gdb 2>/dev/null | head -1)"
        [ -n "$G" ] || { echo "ERROR: no gdb with RISC-V support found (set GDB=...)"; exit 1; }
        clear_triggers
        (cd "$OCD_DIR" && exec ./openocd -f wch-dual-core.cfg >/tmp/debug_sh_openocd.log 2>&1) &
        OCD_PID=$!
        trap 'kill $OCD_PID 2>/dev/null' EXIT
        sleep 2
        echo "==> $G on the $CORE, port $PORT (OpenOCD log: /tmp/debug_sh_openocd.log); quit gdb to stop OpenOCD"
        echo "    wch_b LOCATION: breakpoint; wch_c: reset and run to it; wch_d: delete breakpoints"
        "$G" -q -ex "set \$wch_core = $NUM" -x "$EX_BUILD/gdbinit" -ex "target extended-remote :$PORT" "$ELF" ;;
    server)
        clear_triggers
        cd "$OCD_DIR" && exec ./openocd -f wch-dual-core.cfg ;;
    *)
        echo "ERROR: unknown command '$CMD'"; exit 1 ;;
esac
