# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Excited hippo
# =============================================================================
# Reads WCH's IDE project of one core of an SDK example (<core>/.project, <core>/.cproject): which files it
# builds and with which settings. Only parsing, no targets; CMakeLists.txt builds from the result.
#
#   wch_core_project(EX_DIR CORE)
#     needs SRC (the SDK's EVT/EXAM/SRC) and sets in the caller's scope:
#       WCH_SOURCES WCH_INCLUDES WCH_LIBS   *.c/*.S, include folders, *.a libraries
#       WCH_LD WCH_STARTUP                  linker script, startup file
#       BUILD_FPU BUILD_OPT BUILD_DEFS BUILD_NANO BUILD_LINKOPTS   build settings (see CMakeLists.txt)
#
# Files: the whole <core>/ folder (User/, FreeRTOS/, ...) + the folders <core>/.project links in (Common, shared
# libraries such as ../NetLib), minus the files <core>/.cproject excludes; *.c, *.h folders and *.a libraries
# from all of them; the example's own debug.c, linker script and startup file win over the SDK's.
# Settings from <core>/.cproject: FPU, optimization level and flags, -D defines, newlib-nano, float
# printf/scanf, WCH's printf library. Not read: include paths and the flags all of WCH's projects share.
# =============================================================================

# A setting of the IDE project: the 'value' of the <option> whose superClass ends in .option.<KEY>.
function(cproject_value CP KEY OUT)
    string(REPLACE "." "\\." k "${KEY}")
    if(CP MATCHES "superClass=\"[^\"]*\\.option\\.${k}\"[^>]*value=\"([^\"]*)\"")
        set(${OUT} "${CMAKE_MATCH_1}" PARENT_SCOPE)
    else()
        set(${OUT} "" PARENT_SCOPE)
    endif()
endfunction()

# The build settings, read from a .cproject (CP: its text). Unset options keep the defaults.
function(read_cproject CP)
    set(BUILD_FPU FALSE)
    cproject_value("${CP}" "target.isa.fp" fp)
    if(fp MATCHES "\\.single$")
        set(BUILD_FPU TRUE)
    endif()

    cproject_value("${CP}" "optimization.level" lvl)
    string(REGEX REPLACE ".*\\." "" lvl "${lvl}")
    set(opt -Os)
    foreach(pair none:-O0 optimize:-O1 more:-O2 most:-O3 size:-Os fast:-Ofast debug:-Og)
        string(REPLACE ":" ";" pair "${pair}")
        list(GET pair 0 name)
        if(lvl STREQUAL name)
            list(GET pair 1 opt)
        endif()
    endforeach()
    cproject_value("${CP}" "optimization.other" other)
    string(REPLACE "&quot;" "\"" other "${other}")
    separate_arguments(other UNIX_COMMAND "${other}")
    set(BUILD_OPT ${opt} ${other})

    # -D list: the <listOptionValue> entries inside the c.compiler.defs option
    set(BUILD_DEFS "")
    string(FIND "${CP}" ".option.c.compiler.defs\"" p)
    if(p GREATER -1)
        string(SUBSTRING "${CP}" ${p} -1 rest)
        string(FIND "${rest}" "</option>" e)
        string(FIND "${rest}" ">" gt)
        string(SUBSTRING "${rest}" 0 ${gt} tag)
        if(e GREATER -1 AND NOT tag MATCHES "/$")      # <option .../> has no values
            string(SUBSTRING "${rest}" 0 ${e} block)
            string(REGEX MATCHALL "<listOptionValue[^>]*value=\"[^\"]*\"" vals "${block}")
            foreach(v ${vals})
                string(REGEX REPLACE ".*value=\"([^\"]*)\"" "\\1" v "${v}")
                string(REPLACE "&quot;" "\"" v "${v}")
                list(APPEND BUILD_DEFS "${v}")
            endforeach()
        endif()
    endif()

    set(BUILD_NANO TRUE)
    cproject_value("${CP}" "c.linker.usenewlibnano" nano)
    if(nano STREQUAL "false")
        set(BUILD_NANO FALSE)
    endif()

    set(BUILD_LINKOPTS "")
    cproject_value("${CP}" "c.linker.useprintffloat" v)
    if(v STREQUAL "true")
        list(APPEND BUILD_LINKOPTS "-u" "_printf_float")
    endif()
    cproject_value("${CP}" "c.linker.usescanffloat" v)
    if(v STREQUAL "true")
        list(APPEND BUILD_LINKOPTS "-u" "_scanf_float")
    endif()
    cproject_value("${CP}" "c.linker.printfloat" v)       # WCH's printf with float (toolchain libprintfloat.a)
    if(v STREQUAL "true")
        list(APPEND BUILD_LINKOPTS "-lprintfloat")
    endif()
    cproject_value("${CP}" "c.linker.printf" v)            # WCH's printf without float (libprintf.a)
    if(v STREQUAL "true")
        list(APPEND BUILD_LINKOPTS "-lprintf")
    endif()

    foreach(var BUILD_FPU BUILD_OPT BUILD_DEFS BUILD_NANO BUILD_LINKOPTS)
        set(${var} "${${var}}" PARENT_SCOPE)
    endforeach()
endfunction()

# The first file of the list that exists, in OUT (empty if none).
function(first_existing OUT)
    set(${OUT} "" PARENT_SCOPE)
    foreach(cand ${ARGN})
        if(EXISTS "${cand}")
            set(${OUT} "${cand}" PARENT_SCOPE)
            return()
        endif()
    endforeach()
endfunction()

function(wch_core_project EX_DIR CORE)
    string(TOLOWER "${CORE}" c)
    set(proj_dir "${EX_DIR}/${CORE}")
    set(user "${proj_dir}/User")
    set(COMMON "${EX_DIR}/Common")

    # linked folders: name -> absolute path (PARENT-n-PROJECT_LOC/x = n levels above <core>/, then x)
    set(folders "${proj_dir}")                              # the core's folder (User/, and e.g. FreeRTOS/)
    if(EXISTS "${proj_dir}/.project")
        file(READ "${proj_dir}/.project" pj)
        string(REGEX MATCHALL "<link>[^<]*<name>[^<]*</name>[^<]*<type>[^<]*</type>[^<]*<location>[^<]*</location>" links "${pj}")
        foreach(l ${links})
            string(REGEX REPLACE ".*<name>([^<]*)</name>.*" "\\1" name "${l}")
            string(REGEX REPLACE ".*<location>([^<]*)</location>.*" "\\1" loc "${l}")
            if(loc MATCHES "^PARENT-([0-9]+)-PROJECT_LOC/(.*)$")
                set(dir "${proj_dir}")
                foreach(k RANGE 1 ${CMAKE_MATCH_1})
                    get_filename_component(dir "${dir}" DIRECTORY)
                endforeach()
                set(dir "${dir}/${CMAKE_MATCH_2}")
            else()
                get_filename_component(dir "${loc}" ABSOLUTE BASE_DIR "${proj_dir}")
            endif()
            set(link_${name} "${dir}")
            # the SDK's own folders are added by CMakeLists.txt; everything else is a source folder
            if(NOT dir MATCHES "^${SRC}/(Core|Peripheral|Startup|Ld|Debug)$" AND IS_DIRECTORY "${dir}")
                list(APPEND folders "${dir}")
            endif()
        endforeach()
    elseif(IS_DIRECTORY "${COMMON}")
        set(link_Common "${COMMON}")
        list(APPEND folders "${COMMON}")
    endif()
    list(REMOVE_DUPLICATES folders)

    set(sources "")
    set(includes "")
    set(libs "")
    foreach(f ${folders})
        file(GLOB_RECURSE fs "${f}/*.c" "${f}/*.S")
        file(GLOB_RECURSE fl "${f}/*.a")
        file(GLOB_RECURSE fh "${f}/*.h")
        list(APPEND sources ${fs})
        list(APPEND libs ${fl})
        list(APPEND includes "${f}")
        foreach(h ${fh})
            get_filename_component(d "${h}" DIRECTORY)
            list(APPEND includes "${d}")
        endforeach()
    endforeach()
    list(REMOVE_DUPLICATES includes)

    # .cproject: the build settings, and the files left out ('excluding' of the source entry, paths relative
    # to the project)
    read_cproject("")                                       # the defaults
    if(EXISTS "${proj_dir}/.cproject")
        file(READ "${proj_dir}/.cproject" cp)
        read_cproject("${cp}")
        if(cp MATCHES "<entry excluding=\"([^\"]*)\"[^>]*kind=\"sourcePath\"")
            string(REPLACE "|" ";" excl "${CMAKE_MATCH_1}")
            foreach(e ${excl})
                if(NOT e MATCHES "^([^/]+)(/.*)?$")
                    continue()
                endif()
                set(top "${CMAKE_MATCH_1}")
                set(rest "${CMAKE_MATCH_2}")
                if(top STREQUAL "User")
                    set(path "${user}${rest}")
                elseif(DEFINED link_${top})
                    set(path "${link_${top}}${rest}")
                else()
                    set(path "${proj_dir}/${e}")                # a folder of the core itself
                endif()
                list(FILTER sources EXCLUDE REGEX "^${path}(/|$)")
                list(FILTER libs EXCLUDE REGEX "^${path}(/|$)")
                list(FILTER includes EXCLUDE REGEX "^${path}(/|$)")
            endforeach()
        endif()
    endif()

    list(FILTER sources EXCLUDE REGEX "/startup_ch32h417_[^/]*\\.S$")    # the one startup file is chosen below
    # debug.c: the example's own (e.g. Common/Debug) wins over the SDK's
    if(NOT sources MATCHES "/debug\\.c(;|$)")
        list(APPEND sources "${SRC}/Debug/debug.c")
    endif()
    list(APPEND includes "${SRC}/Debug")

    # linker script and startup: the core's own, then Common's, then the SDK's
    first_existing(WCH_LD "${proj_dir}/Ld/Link_${c}.ld" "${proj_dir}/Ld/${CORE}/Link_${c}.ld"
                          "${COMMON}/Ld/${CORE}/Link_${c}.ld" "${SRC}/Ld/${CORE}/Link_${c}.ld")
    first_existing(WCH_STARTUP "${proj_dir}/Startup/startup_ch32h417_${c}.S"
                               "${COMMON}/Startup/startup_ch32h417_${c}.S" "${SRC}/Startup/startup_ch32h417_${c}.S")

    set(WCH_SOURCES "${sources}")
    set(WCH_INCLUDES "${includes}")
    set(WCH_LIBS "${libs}")
    foreach(var WCH_SOURCES WCH_INCLUDES WCH_LIBS WCH_LD WCH_STARTUP
                BUILD_FPU BUILD_OPT BUILD_DEFS BUILD_NANO BUILD_LINKOPTS)
        set(${var} "${${var}}" PARENT_SCOPE)
    endforeach()
endfunction()
