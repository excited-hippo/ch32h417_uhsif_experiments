/********************************** (C) COPYRIGHT *******************************
 * File Name          : main.c
 * Author             : WCH
 * Version            : V1.0.0
 * Date               : 2025/05/07
 * Description        : Main program body for V3F.
 *********************************************************************************
 * Copyright (c) 2025 Nanjing Qinheng Microelectronics Co., Ltd.
 * Attention: This software (modified or not) and binary are used for
 * microcontroller manufactured by Nanjing Qinheng Microelectronics.
 *******************************************************************************/
/* Modified 2026 for ch32h417_uhsif_experiments from WCH's EVT/EXAM/UHSIF/UHSIF_SLAVE/V3F/User/main.c:
 * removed the USB device code and the Run_Core variants; kept the clock setup, the V5F wake-up and STOP mode;
 * debug UART at 115200 baud (WCH: 921600).
 * This file stays under WCH's terms above (it is not covered by the MIT license of this repo). */
/* V3F firmware of this example.
 * The V3F core starts first after reset: it sets up the clocks, starts the V5F core (which runs the example)
 * and goes to sleep (STOP mode). Based on the V3F main.c of WCH's UHSIF_SLAVE example (Run_Core_V5F there).
 * Keep WCH's STOP mode: with a plain WFI sleep instead, measurements over SWD went wrong (the V5F got
 * restarted during a debugger session).
 * Code for the V3F goes here. */
#include "debug.h"

int main( void )
{
    SystemInit( );
    SystemAndCoreClockUpdate( );

    /* WCH: lowers the current of the VDD12 domain when VDD12 is supplied externally (as on the eval board) */
    PWR_VDD12ExternPower( );
    Delay_Init( );
    USART_Printf_Init( 115200 );
    printf( "V3F: SYSCLK %d Hz, waking the V5F\r\n", (int)SystemClock );

    NVIC_WakeUp_V5F( Core_V5F_StartAddr );
    PWR_EnterSTOPMode( PWR_Regulator_ON, PWR_STOPEntry_WFE );

    while( 1 )
    {
    }
}
