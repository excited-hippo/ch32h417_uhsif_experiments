/* SPDX-License-Identifier: MIT
 * Copyright (c) 2026 Excited hippo
 */
/* bus8080: 8080-style parallel bus write (see bus8080.c, bus8080.uhs) */
#include "debug.h"
#include "bus8080.h"

int main( void )
{
    SystemAndCoreClockUpdate( );                /* sets SystemClock, used for the clock choice */
    Delay_Init( );
    USART_Printf_Init( 115200 );
    printf( "bus8080, SYSCLK %u Hz\r\n", (unsigned)SystemClock );

    Bus8080_Start( );                           /* runs on its own from here (DMA + interrupt) */

    while( 1 )
    {
    }
}
