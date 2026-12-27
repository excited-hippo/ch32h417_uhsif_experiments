# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Excited hippo
# CMake toolchain file: WCH RISC-V GCC (riscv32-wch-elf), from MounRiver's MRS toolchain.
# The toolchain is not part of this repo. Its root (the folder with Toolchain/ and OpenOCD/) comes from
# -DWCH_TOOLCHAIN=..., the environment variable WCH_TOOLCHAIN (build.sh passes it on) or the line
# WCH_TOOLCHAIN=... in the repo's .MRS_PATH file (see README.md), in this order.

cmake_minimum_required(VERSION 3.20)

set(CMAKE_SYSTEM_NAME Generic)
set(CMAKE_SYSTEM_PROCESSOR riscv32)

if(NOT WCH_TOOLCHAIN)
    set(WCH_TOOLCHAIN "$ENV{WCH_TOOLCHAIN}")
endif()
if(NOT WCH_TOOLCHAIN AND EXISTS "${CMAKE_CURRENT_LIST_DIR}/../.MRS_PATH")
    file(STRINGS "${CMAKE_CURRENT_LIST_DIR}/../.MRS_PATH" _mrs REGEX "^[ \t]*WCH_TOOLCHAIN=" LIMIT_COUNT 1)
    string(REGEX REPLACE "^[ \t]*WCH_TOOLCHAIN=[\"']?([^\"']*)[\"']?[ \t]*$" "\\1" WCH_TOOLCHAIN "${_mrs}")
endif()
if(NOT WCH_TOOLCHAIN OR NOT IS_DIRECTORY "${WCH_TOOLCHAIN}")
    message(FATAL_ERROR "WCH_TOOLCHAIN not set or not found ('${WCH_TOOLCHAIN}'): point it to the MRS toolchain "
                        "folder (the one with Toolchain/ and OpenOCD/), or write it to .MRS_PATH (see README.md)")
endif()
set(WCH_TOOLCHAIN "${WCH_TOOLCHAIN}" CACHE PATH "MRS toolchain root (Toolchain/ and OpenOCD/)")
list(APPEND CMAKE_TRY_COMPILE_PLATFORM_VARIABLES WCH_TOOLCHAIN)   # CMake's compiler test needs it too

file(GLOB _gcc_dirs "${WCH_TOOLCHAIN}/Toolchain/RISC-V Embedded GCC*")
list(SORT _gcc_dirs)
list(REVERSE _gcc_dirs)                               # newest GCC first (GCC15 before GCC12)
list(GET _gcc_dirs 0 _gcc)
set(CROSS "${_gcc}/bin/riscv32-wch-elf-")

set(CMAKE_C_COMPILER   "${CROSS}gcc")
set(CMAKE_ASM_COMPILER "${CROSS}gcc")
set(CMAKE_OBJCOPY      "${CROSS}objcopy" CACHE FILEPATH "")
set(CMAKE_OBJDUMP      "${CROSS}objdump" CACHE FILEPATH "")
set(CMAKE_SIZE         "${CROSS}size"    CACHE FILEPATH "")

# Flags shared by every build. Architecture, optimization level and C library variant are set per target in
# CMakeLists.txt (add_core), because SDK examples choose them in their .cproject.
set(CMAKE_C_FLAGS_INIT   "-msmall-data-limit=8 -msave-restore -fmessage-length=0 -fsigned-char -ffunction-sections -fdata-sections -fno-common -std=gnu99 -g -Wa,-defsym,mucounteren=0x320")
set(CMAKE_ASM_FLAGS_INIT "-msmall-data-limit=8 -msave-restore -x assembler-with-cpp")
set(CMAKE_EXE_LINKER_FLAGS_INIT "-nostartfiles --specs=nosys.specs -Wl,--gc-sections")

set(CMAKE_FIND_ROOT_PATH_MODE_PROGRAM NEVER)
set(CMAKE_FIND_ROOT_PATH_MODE_LIBRARY ONLY)
set(CMAKE_FIND_ROOT_PATH_MODE_INCLUDE ONLY)
set(CMAKE_TRY_COMPILE_TARGET_TYPE STATIC_LIBRARY)
