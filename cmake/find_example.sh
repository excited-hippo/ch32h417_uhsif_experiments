# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Excited hippo
# Sourced by build.sh, flash.sh and debug.sh: find an example by name or path.
#
#   find_example ARG   sets EX_DIR (absolute), EX_NAME (folder name), EX_FILE (prefix of the output files:
#                      EX_NAME with spaces as _), EX_KIND (repo|sdk), EX_REL (path shown to the user) and
#                      EX_BUILD (build folder); exits with a message when ARG is unknown or ambiguous.
# ARG is either a name (searched in examples/ and in the SDK's EVT/EXAM/) or a path relative to examples/,
# to the SDK's EVT/EXAM/, to the repo, or absolute. An SDK example is a folder with V3F/User or V5F/User.

SDK_EXAM="$REPO/ch32h417/EVT/EXAM"

_is_sdk_example() { [ -d "$1/V3F/User" ] || [ -d "$1/V5F/User" ]; }

_set_example() {    # _set_example ABS_DIR
    EX_DIR="$(cd "$1" && pwd)"
    EX_NAME="$(basename "$EX_DIR")"
    EX_FILE="${EX_NAME// /_}"
    case "$EX_DIR/" in
        "$REPO/examples/"*)
            EX_KIND=repo; EX_REL="examples/${EX_DIR#"$REPO/examples/"}"; EX_BUILD="$REPO/build/$EX_NAME" ;;
        "$SDK_EXAM/"*)
            EX_KIND=sdk; EX_REL="${EX_DIR#"$SDK_EXAM/"}"; EX_BUILD="$REPO/build/sdk/$EX_REL" ;;
        *)
            if _is_sdk_example "$EX_DIR"; then EX_KIND=sdk; else EX_KIND=repo; fi
            EX_REL="$EX_DIR"; EX_BUILD="$REPO/build/other/$EX_NAME" ;;
    esac
}

list_examples() {
    echo "Examples in this repo (examples/):"
    ls "$REPO/examples" | sed 's/^/  /'
    if [ -d "$SDK_EXAM" ]; then
        echo "SDK examples (ch32h417/EVT/EXAM/):"
        find "$SDK_EXAM" -type d -path "*/V[35]F/User" -not -path "$SDK_EXAM/SRC/*" \
            | sed "s|^$SDK_EXAM/||; s|/V[35]F/User\$||" | sort -u | sed 's/^/  /'
    fi
}

find_example() {
    local arg="${1%/}" hits=() d
    [ -n "$arg" ] || { echo "ERROR: no example given"; exit 1; }
    if [ "${arg#*/}" != "$arg" ] || [ "${arg#/}" != "$arg" ]; then          # a path
        for d in "$REPO/examples/$arg" "$SDK_EXAM/$arg" "$REPO/$arg" "$arg"; do
            if [ -d "$d" ] && { _is_sdk_example "$d" || [ "$(dirname "$(cd "$d" && pwd)")" = "$REPO/examples" ]; }; then
                _set_example "$d"; return 0
            fi
        done
        echo "ERROR: no example at '$arg' (paths are relative to examples/, ch32h417/EVT/EXAM/ or the repo)"
        exit 1
    fi
    [ -d "$REPO/examples/$arg" ] && hits+=("$REPO/examples/$arg")              # a name
    if [ -d "$SDK_EXAM" ]; then
        while IFS= read -r d; do
            _is_sdk_example "$d" && hits+=("$d")
        done < <(find "$SDK_EXAM" -type d -name "$arg" -not -path "$SDK_EXAM/SRC/*" -not -path "*/V[35]F/*" | sort)
    fi
    if [ "${#hits[@]}" -eq 0 ]; then
        echo "ERROR: no example named '$arg' ('$0' without arguments lists them)"
        exit 1
    fi
    if [ "${#hits[@]}" -gt 1 ]; then
        echo "ERROR: '$arg' is ambiguous, give the path instead:"
        for d in "${hits[@]}"; do _set_example "$d"; echo "  $0 $EX_REL"; done
        exit 1
    fi
    _set_example "${hits[0]}"
}
