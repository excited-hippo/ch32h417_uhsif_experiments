/* SPDX-License-Identifier: MIT
 * Copyright (c) 2026 Excited hippo
 */
/*
 * logic16: 16-channel logic analyzer (sampler: logic16.c, logic16.uhs).
 *
 * The application: a test signal on two of the inputs, then a capture every 2 s, reported on the debug UART:
 * per pin, how many samples found it high and how many low.
 *
 * Test signal: TIM4 PWM on D2 = PD12 (50 %) and D3 = PD13 (20 %). The timer drives these two data pins itself,
 * so the capture shows a known signal without any wire.
 */
#include "debug.h"
#include "logic16.h"

/* ------------------------------------------------------------------ settings (or -DNAME=VALUE) */
#ifndef TEST_KHZ
#define TEST_KHZ        100                 /* test signal on D2 / D3 in kHz (0 = off: all 16 pins are inputs) */
#endif

static const char *const PinName[ 16 ] = { "PD10", "PD11", "PD12", "PD13", "PD14", "PD15", "PF0", "PF1",
                                           "PF2", "PC6", "PC7", "PC8", "PC9", "PA13", "PA14", "PA15" };

uint32_t TestHz;                            /* test signal actually set */

/* ------------------------------------------------------------------ test signal */
static uint32_t test_signal( uint32_t hz )
{
    GPIO_InitTypeDef g = { 0 };
    TIM_TimeBaseInitTypeDef tb = { 0 };
    TIM_OCInitTypeDef oc = { 0 };
    RCC_ClocksTypeDef clk;
    uint32_t tick = 1000000, psc;

    if( !hz )
        return 0;
    RCC_GetClocksFreq( &clk );
    psc = clk.HCLK_Frequency / tick;                /* timer tick 1 MHz, assuming TIM4 runs on HCLK */
    RCC_HB1PeriphClockCmd( RCC_HB1Periph_TIM4, ENABLE );
    RCC_HB2PeriphClockCmd( RCC_HB2Periph_GPIOD | RCC_HB2Periph_AFIO, ENABLE );
    GPIO_PinAFConfig( GPIOD, GPIO_PinSource12, GPIO_AF2 );   /* TIM4_CH1 */
    GPIO_PinAFConfig( GPIOD, GPIO_PinSource13, GPIO_AF2 );   /* TIM4_CH2 */
    g.GPIO_Pin = GPIO_Pin_12 | GPIO_Pin_13;
    g.GPIO_Mode = GPIO_Mode_AF_PP;
    g.GPIO_Speed = GPIO_Speed_Very_High;
    GPIO_Init( GPIOD, &g );

    tb.TIM_Period = tick / hz - 1;
    tb.TIM_Prescaler = psc - 1;
    tb.TIM_ClockDivision = TIM_CKD_DIV1;
    tb.TIM_CounterMode = TIM_CounterMode_Up;
    TIM_TimeBaseInit( TIM4, &tb );
    oc.TIM_OCMode = TIM_OCMode_PWM1;
    oc.TIM_OutputState = TIM_OutputState_Enable;
    oc.TIM_OCPolarity = TIM_OCPolarity_High;
    oc.TIM_Pulse = ( tick / hz ) / 2;               /* D2 = PD12: 50 % */
    TIM_OC1Init( TIM4, &oc );
    oc.TIM_Pulse = ( tick / hz ) / 5;               /* D3 = PD13: 20 % */
    TIM_OC2Init( TIM4, &oc );
    TIM_ARRPreloadConfig( TIM4, ENABLE );
    TIM_Cmd( TIM4, ENABLE );
    return (uint32_t)( (uint64_t)clk.HCLK_Frequency / psc / ( tick / hz ) );
}

/* ------------------------------------------------------------------ report */
/* per pin: how many samples of the capture found it high and how many low */
static void report( void )
{
    const uint16_t *s = LogicBuf[ 0 ];
    const uint32_t total = LOGIC_BLOCKS * LOGIC_BLOCK_SAMPLES;
    uint32_t high[ 16 ] = { 0 };
    uint32_t c, i;

    for( i = 0; i < total; i++ )
        for( c = 0; c < 16; c++ )
            high[ c ] += s[ i ] >> c & 1;

    printf( "capture %u: %u samples, bad count %u\r\n", (unsigned)Logic.captures, (unsigned)total,
            (unsigned)Logic.bad_count );
    for( c = 0; c < 16; c++ )
        printf( "D%-2u %-4s: %6u high / %6u low\r\n", (unsigned)c, PinName[ c ], (unsigned)high[ c ],
                (unsigned)( total - high[ c ] ) );
}

/* ------------------------------------------------------------------ main */
static void wait_capture( void )
{
    uint32_t t;

    for( t = 0; t < 1000 && !Logic16_Done( ); t++ )
        Delay_Ms( 1 );                          /* a capture takes 6.6 ms at 10 MHz */
}

int main( void )
{
    SystemAndCoreClockUpdate( );                /* sets SystemClock, used for the clock choice */
    Delay_Init( );
    USART_Printf_Init( 115200 );
    printf( "logic16, SYSCLK %u Hz\r\n", (unsigned)SystemClock );

    Logic16_Start( );
    TestHz = test_signal( TEST_KHZ * 1000u );   /* after the start: the driver sets up the data pins first */
    printf( "logic16: %u samples/s, %u x %u samples per capture, test signal %u Hz on D2/D3, err %u\r\n",
            (unsigned)Logic.sample_hz, (unsigned)LOGIC_BLOCKS, (unsigned)LOGIC_BLOCK_SAMPLES,
            (unsigned)TestHz, (unsigned)Logic.err );
    wait_capture( );                            /* the first capture started before the test signal: skip it */
    Logic16_Rearm( );

    while( 1 )
    {
        wait_capture( );
        report( );
        Delay_Ms( 2000 );
        Logic16_Rearm( );                       /* next capture */
    }
}
