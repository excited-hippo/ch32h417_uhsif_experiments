# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Excited hippo
# =============================================================================
# Build one example -> <name>_V3F.elf/.hex + <name>_V5F.elf/.hex. Used by ../build.sh, which finds the example
# (cmake/find_example.sh) and passes EXAMPLE_DIR. Manual use:
#   cmake -S cmake -B build/<name> -DCMAKE_TOOLCHAIN_FILE=cmake/toolchain.cmake -DEXAMPLE_DIR=<abs path>
#   cmake --build build/<name>
#
# Two layouts (nothing of the SDK is copied or changed):
#
# 1. This repo's examples (examples/<name>/):
#      *.c, *.h, *.uhs        the application, on the V5F
#      Common/                files of both cores (debug printf)
#      V3F/, V5F/             each core's own files and linker script (V3F/main.c: wakes the V5F, sleeps)
#      libs/uhsif/            the open UHSIF driver
#      build/<name>/gen/      uhsif_state_machine.h/.c generated from the example's .uhs
#      SDK SRC/Core, SRC/Peripheral, SRC/Startup
#
# 2. SDK examples (WCH's layout: Common/, V3F/User/, V5F/User/), built as in WCH's IDE projects: the files and
#    build settings of each core come from its <core>/.project and <core>/.cproject (wch_project.cmake).
# =============================================================================
cmake_minimum_required(VERSION 3.20)

# ---------- the example ----------
# build.sh passes the example's folder; its name is used for the files and targets.
get_filename_component(REPO "${CMAKE_CURRENT_LIST_DIR}/.." ABSOLUTE)
if(NOT EXAMPLE_DIR OR NOT IS_DIRECTORY "${EXAMPLE_DIR}")
    message(FATAL_ERROR "set -DEXAMPLE_DIR=<absolute path of the example> (build.sh does this)")
endif()

set(EX_DIR "${EXAMPLE_DIR}")
get_filename_component(EXAMPLE "${EX_DIR}" NAME)
string(REPLACE " " "_" EXAMPLE "${EXAMPLE}")          # one SDK folder has a space

# An SDK example has V3F/User or V5F/User; anything else is one of this repo's examples.
if(IS_DIRECTORY "${EX_DIR}/V3F/User" OR IS_DIRECTORY "${EX_DIR}/V5F/User")
    set(LAYOUT sdk)
else()
    set(LAYOUT repo)
endif()

project(${EXAMPLE} C ASM)
message(STATUS "Example: ${EX_DIR} (layout: ${LAYOUT})")

# ---------- paths ----------
set(EXAM      "${REPO}/ch32h417/EVT/EXAM")
set(SRC       "${EXAM}/SRC")
set(UHSIF_LIB "${REPO}/libs/uhsif")
set(TOOLS     "${REPO}/tools")

if(NOT IS_DIRECTORY "${SRC}")
    message(FATAL_ERROR "SDK not found at ${EXAM}: run 'git submodule update --init'")
endif()

# ---------- user defines ----------
# build.sh -DNAME=VALUE: a define for all sources (and -DUHS=<name>, see below).
set(USER_DEFS "" CACHE STRING "extra defines NAME=VALUE;... (build.sh -DNAME=VALUE)")
if(USER_DEFS)
    add_compile_definitions(${USER_DEFS})
    message(STATUS "Extra defines: ${USER_DEFS}")
endif()

# ---------- build settings ----------
# Defaults: what almost all of WCH's projects use. SDK examples override them from <core>/.cproject.
set(BUILD_FPU      FALSE)       # hardware float: rv32imafc / ilp32f
set(BUILD_OPT      "-Os")       # optimization level and extra optimization flags
set(BUILD_DEFS     "")          # -D from the IDE project
set(BUILD_NANO     TRUE)        # newlib-nano
set(BUILD_LINKOPTS "")          # float printf/scanf, WCH's printf library

# The SDK's peripheral drivers, built into both cores.
file(GLOB PERIPHERAL_SOURCES "${SRC}/Peripheral/src/*.c")

# gdb commands wch_b / wch_c (cmake/gdbinit), in every build folder.
configure_file("${CMAKE_CURRENT_LIST_DIR}/gdbinit" "${CMAKE_BINARY_DIR}/gdbinit" COPYONLY)

# ---------- one core ----------
# add_core(CORE SOURCES INCLUDES LINKER_SCRIPT STARTUP LIBS); build settings from the BUILD_* variables
function(add_core CORE SOURCES INCLUDES LD STARTUP LIBS)
    set(T "${EXAMPLE}_${CORE}")
    add_executable(${T} ${SOURCES} ${PERIPHERAL_SOURCES} "${SRC}/Core/core_riscv.c" "${STARTUP}")
    target_include_directories(${T} PRIVATE ${INCLUDES} "${SRC}/Peripheral/inc" "${SRC}/Core")

    if(BUILD_FPU)
        set(arch -march=rv32imafc_zba_zbb_zbc_zbs_xw -mabi=ilp32f)
    else()
        set(arch -march=rv32imac_zba_zbb_zbc_zbs_xw -mabi=ilp32)
    endif()

    target_compile_definitions(${T} PRIVATE Core_${CORE} ${BUILD_DEFS})
    target_compile_options(${T} PRIVATE ${arch} $<$<COMPILE_LANGUAGE:C>:${BUILD_OPT}>)
    target_link_options(${T} PRIVATE ${arch})
    
    if(BUILD_NANO)
        target_link_options(${T} PRIVATE --specs=nano.specs)
    endif()

    # Print a single line with the build settings for this core.
    set(settings "${arch}")
    list(APPEND settings ${BUILD_OPT})
    if(BUILD_DEFS)
        list(APPEND settings "-D: ${BUILD_DEFS}")
    endif()
    if(NOT BUILD_NANO)
        list(APPEND settings "no newlib-nano")
    endif()
    list(APPEND settings ${BUILD_LINKOPTS})
    list(JOIN settings " " settings)
    message(STATUS "${CORE}: ${settings}")

    if(LAYOUT STREQUAL "sdk")      # WCH's examples are written for an older GCC: keep these as warnings
        target_compile_options(${T} PRIVATE $<$<COMPILE_LANGUAGE:C>:-Wno-error=incompatible-pointer-types
            -Wno-error=int-conversion -Wno-error=implicit-function-declaration>)
    endif()

    set(lopts "")
    set(llibs "")
    foreach(o ${BUILD_LINKOPTS})
        if(o MATCHES "^-l")
            list(APPEND llibs "${o}")
        else()
            list(APPEND lopts "${o}")
        endif()
    endforeach()

    target_link_options(${T} PRIVATE ${lopts})
    target_link_libraries(${T} PRIVATE ${LIBS} ${llibs} m)     # after the objects: printf variant, libm (sinf etc.)
    target_link_options(${T} PRIVATE -T "${LD}" "-Wl,-Map=${T}.map")

    set_target_properties(${T} PROPERTIES LINK_DEPENDS "${LD}" SUFFIX ".elf")
    add_custom_command(TARGET ${T} POST_BUILD
        COMMAND ${CMAKE_OBJCOPY} -O ihex   $<TARGET_FILE:${T}> ${T}.hex
        COMMAND ${CMAKE_OBJCOPY} -O binary $<TARGET_FILE:${T}> ${T}.bin
        COMMAND ${CMAKE_OBJDUMP} -h -C -d $<TARGET_FILE:${T}> > ${T}.lst
        COMMAND ${CMAKE_SIZE} --format=berkeley $<TARGET_FILE:${T}>
        VERBATIM)
    message(STATUS "${CORE}: linker script ${LD}")
endfunction()

# ============================================================================= SDK example
# Each core as WCH's IDE project builds it: files and settings from wch_project.cmake.
if(LAYOUT STREQUAL "sdk")
    include("${CMAKE_CURRENT_LIST_DIR}/wch_project.cmake")

    foreach(CORE V3F V5F)
        if(NOT IS_DIRECTORY "${EX_DIR}/${CORE}/User")
            message(STATUS "${CORE}: no ${CORE}/User, skipped")
            continue()
        endif()

        wch_core_project("${EX_DIR}" ${CORE})
        add_core(${CORE} "${WCH_SOURCES}" "${WCH_INCLUDES}" "${WCH_LD}" "${WCH_STARTUP}" "${WCH_LIBS}")
    endforeach()

    return()
endif()

# ============================================================================= this repo's example
# The application, the example's Common/, V3F/ and V5F/ folders, and the UHSIF driver of libs/uhsif/.

# ---------- the .uhs file ----------
# -DUHS=<name> picks <name>.uhs; without it the example must have exactly one .uhs (or none).
file(GLOB UHS_FILES CONFIGURE_DEPENDS "${EX_DIR}/*.uhs")

set(UHS_PICK "")
foreach(d ${USER_DEFS})
    if(d MATCHES "^UHS=(.+)$")
        set(UHS_PICK "${CMAKE_MATCH_1}")
    endif()
endforeach()

list(LENGTH UHS_FILES uhs_count)
set(UHS "")
if(UHS_PICK)
    set(UHS "${EX_DIR}/${UHS_PICK}.uhs")
    if(NOT EXISTS "${UHS}")
        message(FATAL_ERROR "-DUHS=${UHS_PICK}: no ${UHS_PICK}.uhs in ${EX_DIR}")
    endif()
elseif(uhs_count EQUAL 1)
    set(UHS "${UHS_FILES}")
elseif(uhs_count GREATER 1)
    set(names "")
    foreach(f ${UHS_FILES})
        get_filename_component(n "${f}" NAME_WE)
        list(APPEND names "${n}")
    endforeach()
    list(JOIN names ", " names)
    message(FATAL_ERROR "${EX_DIR} has several .uhs files (${names}): choose one with -DUHS=<name>")
endif()

# ---------- UHSIF state machine: the .uhs -> build/<name>/gen/uhsif_state_machine.h/.c ----------
set(GEN   "${CMAKE_BINARY_DIR}/gen")
set(UHS_H "${GEN}/uhsif_state_machine.h")
set(UHS_C "${GEN}/uhsif_state_machine.c")

if(UHS)
    find_program(PYTHON NAMES python3 python REQUIRED)
    file(CONFIGURE OUTPUT "${CMAKE_BINARY_DIR}/uhs_selected.txt" CONTENT "${UHS}\n")   # a new choice regenerates

    add_custom_command(
        OUTPUT  "${UHS_H}" "${UHS_C}"
        COMMAND "${CMAKE_COMMAND}" -E make_directory "${GEN}"
        COMMAND "${PYTHON}" "${TOOLS}/uhsif_lang.py" "${UHS}" --state-machine "${GEN}"
        DEPENDS "${UHS}" "${TOOLS}/uhsif_lang.py" "${TOOLS}/uhsif_asm.py" "${CMAKE_BINARY_DIR}/uhs_selected.txt"
        COMMENT "uhsif_lang: ${UHS} -> gen/uhsif_state_machine.h/.c"
        VERBATIM)
    add_custom_target(uhs_state_machine DEPENDS "${UHS_H}" "${UHS_C}")
    message(STATUS "UHSIF state machine: ${UHS}")
endif()

# ---------- V5F: the application, the UHSIF driver and the generated state machine ----------
file(GLOB V5F_APP CONFIGURE_DEPENDS "${EX_DIR}/*.c")
set(V5F_APP ${V5F_APP} "${UHSIF_LIB}/uhsif_prog.c")
set(V5F_APP_INCLUDES "${EX_DIR}" "${UHSIF_LIB}")

if(UHS)
    list(APPEND V5F_APP "${UHS_C}")
    list(APPEND V5F_APP_INCLUDES "${GEN}")
    set_source_files_properties("${UHS_C}" PROPERTIES GENERATED TRUE)
endif()

# ---------- both cores ----------
# Each core: Common/ + its own folder (with its linker script), and the SDK's startup file.
foreach(CORE V3F V5F)
    string(TOLOWER "${CORE}" c)

    file(GLOB srcs CONFIGURE_DEPENDS "${EX_DIR}/Common/*.c" "${EX_DIR}/${CORE}/*.c")
    set(incs "${EX_DIR}/Common" "${EX_DIR}/${CORE}")
    if(CORE STREQUAL "V5F")
        list(PREPEND srcs ${V5F_APP})
        list(PREPEND incs ${V5F_APP_INCLUDES})
    endif()

    set(ld "${EX_DIR}/${CORE}/Link_${c}.ld")
    if(NOT EXISTS "${ld}")
        message(FATAL_ERROR "${CORE}: no linker script ${ld}")
    endif()

    add_core(${CORE} "${srcs}" "${incs}" "${ld}" "${SRC}/Startup/startup_ch32h417_${c}.S" "")
endforeach()

if(UHS)
    add_dependencies(${EXAMPLE}_V5F uhs_state_machine)
endif()
