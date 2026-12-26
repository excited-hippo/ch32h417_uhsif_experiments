/* SPDX-License-Identifier: MIT
 * Copyright (c) 2026 Excited hippo
 */
/* logic16.h - 16-channel sampler on the UHSIF (see logic16.c) */
#ifndef __LOGIC16_H
#define __LOGIC16_H

#include <stdint.h>

#define LOGIC_BLOCKS        8               /* DMA buffers per capture */
#define LOGIC_BLOCK_SAMPLES 8192u           /* 16-bit samples per buffer (16 KB) */

typedef struct
{
    uint32_t sample_hz;                     /* UHSIF clock = sample rate */
    uint8_t  err;                           /* uhsif_prog_start() result, 0 = ok */
    volatile uint32_t captures;             /* captures done */
    volatile uint32_t blocks;               /* buffers of the current capture received */
    volatile uint32_t bad_count;            /* buffers whose byte count is not 16 KB */
} logic16_state_t;

extern logic16_state_t Logic;
/* the capture: LOGIC_BLOCKS blocks, each continuous; bit n of a sample = Dn. A few samples are lost between
 * blocks (buffer switch in the interrupt, README.md) */
extern uint16_t LogicBuf[ LOGIC_BLOCKS ][ LOGIC_BLOCK_SAMPLES ];

void Logic16_Start( void );                 /* sets the sample rate and starts the first capture */
int  Logic16_Done( void );                  /* 1: the current capture is complete (all blocks full) */
void Logic16_Rearm( void );                 /* start the next capture */

#endif
