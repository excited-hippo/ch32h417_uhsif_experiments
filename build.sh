#!/bin/bash
# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Excited hippo
# build.sh <example> [clean|rebuild] [-DNAME=VALUE ...]
#   <example>: a name (bus8080, GPIO_Toggle) searched in examples/ and in the SDK's EVT/EXAM/, or a path
#   (GPIO/GPIO_Toggle, examples/bus8080). Output: build/<name>/, SDK examples build/sdk/<path>/
#   (both cores + merged .hex).
#   -DNAME=VALUE: preprocessor define for the example (e.g. -DBUS_MHZ=50), or -DUHS=<name> to pick a .uhs file.
#   Needs WCH_TOOLCHAIN = the MRS toolchain folder (with Toolchain/ and OpenOCD/), from the environment
#   or from the file .MRS_PATH (see README).
set -e
REPO="$(cd "$(dirname "$0")" && pwd)"
. "$REPO/cmake/find_example.sh"

DEFS=""; ARGS=()
for a in "$@"; do
    if [ "${a#-D}" != "$a" ]; then DEFS="${DEFS:+${DEFS};}${a#-D}"; else ARGS+=("$a"); fi
done
EX="${ARGS[0]}"; ACTION="${ARGS[1]:-build}"

if [ -z "$EX" ]; then
    echo "Usage: $0 <example> [clean|rebuild] [-DNAME=VALUE ...]"
    list_examples
    exit 1
fi
[ -d "$REPO/ch32h417/EVT" ] || { echo "ERROR: SDK missing: git submodule update --init"; exit 1; }
find_example "$EX"
[ -n "$WCH_TOOLCHAIN" ] || [ ! -f "$REPO/.MRS_PATH" ] || . "$REPO/.MRS_PATH"   # see README: Quick start
[ -n "$WCH_TOOLCHAIN" ] || { echo "ERROR: set WCH_TOOLCHAIN or write it to .MRS_PATH (see README)"; exit 1; }

B="$EX_BUILD"
N="$EX_FILE"
echo "==> $EX_REL -> ${B#"$REPO/"}"
case "$ACTION" in
    clean)   rm -rf "$B"; echo "==> removed $B"; exit 0 ;;
    rebuild) rm -rf "$B" ;;
    build)   ;;
    *)       echo "ERROR: unknown action '$ACTION' (build, clean, rebuild)"; exit 1 ;;
esac

# other defines than last time: configure from scratch
if [ -f "$B/CMakeCache.txt" ] && { [ "$(sed -n 's/^USER_DEFS:STRING=//p' "$B/CMakeCache.txt")" != "$DEFS" ] ||
                                   [ "$(sed -n 's/^EXAMPLE_DIR:[A-Z]*=//p' "$B/CMakeCache.txt")" != "$EX_DIR" ]; }; then
    rm -rf "$B"
fi
if [ ! -f "$B/CMakeCache.txt" ]; then
    cmake -S "$REPO/cmake" -B "$B" -DCMAKE_TOOLCHAIN_FILE="$REPO/cmake/toolchain.cmake" \
          -DWCH_TOOLCHAIN="$WCH_TOOLCHAIN" -DEXAMPLE_DIR="$EX_DIR" -DUSER_DEFS:STRING="$DEFS"
fi
cmake --build "$B" -j"$(nproc)"

# both cores in one Intel HEX (e.g. for wchisp): V3F without its end records, then V5F
V3="$B/${N}_V3F.hex"; V5="$B/${N}_V5F.hex"
[ -f "$V3" ] && [ -f "$V5" ] && { grep -v -E '^:0[04]0000(01|05)' "$V3"; cat "$V5"; } > "$B/$N.hex"

echo "==> Build complete: $B"
