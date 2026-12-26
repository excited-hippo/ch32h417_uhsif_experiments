/* SPDX-License-Identifier: MIT
 * Copyright (c) 2026 Excited hippo
 */
/* bus8080.h - 8080-style parallel bus write on the UHSIF (see bus8080.c) */
#ifndef __BUS8080_H
#define __BUS8080_H

#include <stdint.h>

/* protocol values; clock, buffers sent, errors: UhsifStatus (uhsif_prog.h) */
typedef struct
{
    uint32_t word_hz;           /* words per second inside a burst (UHSIF clock / 2) */
} bus8080_state_t;

extern bus8080_state_t Bus;
void Bus8080_Start( void );

#endif
