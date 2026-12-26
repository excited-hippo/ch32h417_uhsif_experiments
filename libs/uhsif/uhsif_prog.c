/* SPDX-License-Identifier: MIT
 * Copyright (c) 2026 Excited hippo
 */

/**
 * @file
 * @brief Open UHSIF driver for the CH32H417 (replaces WCH's libUHSIF.a).
 *
 * The API is documented in uhsif_prog.h, the hardware in docs/UHSIF_manual.md.
 * The driver is a product of agentic reverse engineering: an AI agent worked out what WCH's library
 * does and re-implemented it from the hardware facts in the manual (sec. 2-9).
 *
 * How the DMA works (manual sec. 8):
 * - A program moves data over up to 4 DMA lines (the manual's "threads"), each in one direction.
 *   Each state of the program picks its line (beta 4/5).
 * - A line has 8 buffers, and each buffer has its own DMA socket: buffer b of line l is socket 4*b + l.
 *   A socket points to one descriptor in RAM (buffer address and size), chained to itself.
 * - THREAD_CONFIG[l] says which socket the line uses now. When that buffer is full (IN) or sent (OUT),
 *   the socket raises an interrupt, and the interrupt handler points the line at the next buffer's
 *   socket. The hardware does not take this step by itself, which costs about 1 us per buffer.
 * - The program sees "a buffer is ready" (`buffer_ready`, lambda 26) while the line's current socket
 *   is armed. Software arms the sockets: IN ones at start, and every buffer with UHSIF_Trans_Cfg()
 *   (OUT: queue data, IN: re-arm after reading it).
 *
 * Values marked "WCH" are copied from WCH's library; the meaning of all their bits is not known.
 */
#include <string.h>
#include "uhsif_prog.h"
#include "ch32h417.h"
#include "ch32h417_rcc.h"
#include "ch32h417_gpio.h"

#define BIT( n )                ( 1u << ( n ) )

/* ------------------------------------------------------------------ UHSIF registers (manual sec. 4) */
#define UHSIF_REG( off )        ( *(volatile uint32_t *)( 0x40038000u + ( off ) ) )
#define UHSIF_NREGS             76u             /* register block 0x000..0x12F */

#define REG_CONFIG              0x000u          /* UHSIF_CONFIG */
#define REG_DQ_OEN              0x00Cu          /* [1:0] DQ_OEN_CFG: 0 driven, 1 never (input), 2 with alpha 0 */
#define REG_STATUS              0x010u          /* [31:24] INTERRUPT_STATE */
#define REG_INTR                0x014u          /* pending events, write 1 to clear */
#define REG_CTRL_BUS_DIRECTION  0x024u          /* 2 bits per CTL pin: 1 = output */
#define REG_THREAD_CONFIG( l )  ( 0x0FCu + 4u * ( l ) )
#define REG_WAVE_CTRL_STAT      0x118u
#define REG_WAVE_SWITCH         0x11Cu

#define CONFIG_CLK_SOURCE       BIT( 4 )        /* 1 = internal kernel clock */
#define CONFIG_CLK_OUT          BIT( 5 )        /* drive the clock on the CLK pin */
#define CONFIG_ENABLE           BIT( 31 )

#define INTR_STATE              BIT( 1 )        /* a state with `interrupt;` (beta 18) ran */
#define INTR_LINE( l )          BIT( 11 + ( l ) )   /* a socket of line l has an event */

#define THREAD_SOCKET_MASK      0x1Fu           /* [4:0] the socket the line uses now */
#define THREAD_WM_CFG           BIT( 7 )        /* set on IN lines (WCH) */
#define THREAD_BURST_WCH        ( 4u << 8 )     /* [11:8] BURST, as WCH's interrupt handler writes it */
#define THREAD_WATERMARK( wm )  ( (uint32_t)( wm ) << 16 )
#define THREAD_OUT              BIT( 30 )       /* direction: 1 = OUT */
#define THREAD_ENABLE           BIT( 31 )
#define THREAD_KEEP_AT_SETUP    0xFF7Fu         /* bits kept from the reset value: BURST, socket (WCH) */

#define WAVE_VALID              BIT( 0 )        /* WAVE_CTRL_STAT: the program is valid */
#define WAVE_PAUSE              BIT( 1 )
#define WAVE_GO                 BIT( 0 )        /* WAVE_SWITCH: jump to DESTINATION_STATE */

/* the program: 32 exit functions (LUTs) and up to 256 states, each a left and a right 3-word descriptor */
#define UHSIF_LUT( n )          ( *(volatile uint32_t *)( 0x40038180u + 4u * ( n ) ) )
#define STATE_LEFT( n, w )      ( *(volatile uint32_t *)( 0x4003A000u + 16u * ( n ) + 4u * ( w ) ) )
#define STATE_RIGHT( n, w )     ( *(volatile uint32_t *)( 0x4003B000u + 16u * ( n ) + 4u * ( w ) ) )
#define MAX_LUTS                32u
#define MAX_STATES              256u

/* ------------------------------------------------------------------ DMA sockets (manual sec. 8) */
#define SOCK_REG( s, reg )      ( *(volatile uint32_t *)( 0x40039000u + 0x40u * ( s ) + ( reg ) ) )
#define SCK_DSCR                0x00u           /* [15:0] descriptor address >> 5 */
#define SCK_SIZE                0x04u
#define SCK_COUNT               0x08u           /* bytes moved into / out of the buffer */
#define SCK_STATUS              0x0Cu
#define SCK_INTR                0x10u           /* events, write 1 to clear */
#define SCK_INTR_MASK           0x14u           /* the events that interrupt */

#define NLINES                  4u
#define NBUF                    UHSIF_NBUF      /* buffers per line */
#define NSOCKETS                32u
#define SOCKET_OF( line, buf )  ( 4u * ( buf ) + ( line ) )

#define DSCR_FLAGS_WCH          0x06010000u     /* SCK_DSCR upper bits (WCH) */
#define STATUS_ARM              BIT( 31 )       /* the buffer may be used; lambda 26 while set */
#define STATUS_RESTART          BIT( 30 )       /* pulsed before re-arming (WCH) */
#define STATUS_IN_SETUP         0x0C000000u     /* first setup of an IN socket (WCH) */
#define STATUS_OUT_SETUP        0x05000000u     /* first setup of an OUT socket (WCH) */
#define INTR_MASK_OUT           0x180u          /* WCH */
#define INTR_MASK_IN_DEFAULT    0xC1u           /* WCH's Slave FPGA demo (its other demos: 0xC0) */
#define INTR_CLEAR_AT_START     0x1C1u          /* WCH */

/* socket events (SCK_INTR): meanings not known; the handler follows WCH's order */
#define EV_STAY                 BIT( 0 )        /* set: the line stays on its socket (WCH) */
#define EV_6                    BIT( 6 )
#define EV_7                    BIT( 7 )
#define EV_8                    BIT( 8 )

/* ------------------------------------------------------------------ RCC / AFIO */
#define RCC_CFGR2               ( *(volatile uint32_t *)0x40021030u )
#define CFGR2_UHSIFDIV          0x3Fu           /* [5:0] divider - 1 */
#define CFGR2_UHSIFSRC_ETH_PLL  0xC0u           /* [7:6] clock source: 0 SYSCLK, 3 ETH PLL */
#define AFIO_PCFR1              ( *(volatile uint32_t *)0x40010000u )
#define PCFR1_UHSIF_RM          ( 0xFu << 6 )   /* [9:8] PORT_RM, [7:6] CLK_RM */

/* ------------------------------------------------------------------ driver state */
/* one DMA descriptor in a 32-byte slot (the hardware addresses descriptors as address >> 5) */
typedef struct
{
    uint32_t buffer;                    /* buffer address */
    uint32_t sync;                      /* 1 = OUT (WCH) */
    uint32_t chain;                     /* next descriptor, address >> 5: here itself */
    uint32_t size;                      /* [31:16] bytes to move, [15:0] buffer size */
    uint32_t pad[ 4 ];
} dscr_t;

typedef struct
{
    uint8_t  used;
    uint8_t  out;                       /* 1 = OUT line, 0 = IN line */
    uint8_t  queued_since_start;        /* OUT: buffers queued since start, up to NBUF */
    uint16_t watermark;
    uint32_t buf_size;                  /* bytes per buffer */
} line_t;

static dscr_t line_dscr[ NLINES ][ NBUF ] __attribute__( ( aligned( 32 ) ) );
static line_t lines[ NLINES ];
static const uhsif_line_cb_t *line_callbacks;
static void ( *volatile state_callback )( uint8_t state );

void uhsif_state_intr_set( void ( *cb )( uint8_t state ) )
{
    state_callback = cb;
}

static uint32_t dscr_size( uint32_t bytes, uint32_t buf_size )
{
    return ( bytes << 16 ) | buf_size;
}

static dscr_t *dscr_of_socket( uint32_t sock )
{
    return (dscr_t *)( 0x20000000u | ( ( SOCK_REG( sock, SCK_DSCR ) & 0xFFFFu ) << 5 ) );
}

/* ------------------------------------------------------------------ pins */
typedef struct
{
    GPIO_TypeDef *port;
    uint16_t pin;
} pin_t;

#define PA( n ) { GPIOA, (uint16_t)BIT( n ) }
#define PB( n ) { GPIOB, (uint16_t)BIT( n ) }
#define PC( n ) { GPIOC, (uint16_t)BIT( n ) }
#define PD( n ) { GPIOD, (uint16_t)BIT( n ) }
#define PE( n ) { GPIOE, (uint16_t)BIT( n ) }
#define PF( n ) { GPIOF, (uint16_t)BIT( n ) }

/* UHSIF_PORT0..7 depend on PORT_RM (RM Table 9-33); PORT8..47 are fixed */
static const pin_t port0_7[ 3 ][ 8 ] = {
    { PF( 12 ), PF( 13 ), PE( 7 ), PE( 8 ), PE( 9 ), PE( 10 ), PE( 11 ), PE( 12 ) },
    { PF( 12 ), PF( 13 ), PE( 7 ), PC( 1 ), PC( 2 ), PC( 3 ),  PB( 0 ),  PB( 1 )  },
    { PC( 1 ),  PC( 2 ),  PC( 3 ), PB( 0 ), PB( 1 ), PE( 10 ), PE( 11 ), PE( 12 ) },
};
static const pin_t port8_47[ 40 ] = {
    PE( 13 ), PE( 14 ), PE( 15 ), PB( 10 ), PB( 11 ), PB( 12 ), PB( 13 ), PB( 14 ),   /* PORT8..15  */
    PD( 10 ), PD( 11 ), PD( 12 ), PD( 13 ), PD( 14 ), PD( 15 ), PF( 0 ),  PF( 1 ),    /* PORT16..23 */
    PF( 2 ),  PC( 6 ),  PC( 7 ),  PC( 8 ),  PC( 9 ),  PA( 13 ), PA( 14 ), PA( 15 ),   /* PORT24..31 */
    PC( 10 ), PC( 11 ), PC( 12 ), PD( 0 ),  PD( 1 ),  PD( 2 ),  PD( 3 ),  PD( 4 ),    /* PORT32..39 */
    PD( 5 ),  PD( 6 ),  PD( 7 ),  PF( 3 ),  PF( 4 ),  PF( 5 ),  PE( 0 ),  PE( 1 ),    /* PORT40..47 */
};
static const pin_t clk_pin[ 4 ] = { PF( 11 ), PC( 0 ), PF( 14 ), PD( 9 ) };   /* by CLK_RM */

#define PORT_DATA( n )          ( 16u + ( n ) ) /* DATA n = PORT(16 + n) */
#define PORT_CTL( n )           ( 15u - ( n ) ) /* CTL n = PORT(15 - n) */

static pin_t port_pin( uint8_t port_rm, uint32_t port )
{
    return ( port < 8u ) ? port0_7[ port_rm ][ port ] : port8_47[ port - 8u ];
}

static void pin_mode( pin_t p, GPIOMode_TypeDef mode )
{
    GPIO_InitTypeDef g = { 0 };

    if( (uint8_t)mode == UHSIF_PIN_KEEP )
        return;
    g.GPIO_Pin = p.pin;
    g.GPIO_Speed = GPIO_Speed_Very_High;
    g.GPIO_Mode = mode;
    GPIO_Init( p.port, &g );
}

/* pin modes from the program: a pin the UHSIF drives is AF push-pull, any other one an input;
 * the program's ctl_mode / clk_mode override that */
static void pins_setup( const uhsif_prog_t *p )
{
    uint32_t ctl_dir = p->regs[ REG_CTRL_BUS_DIRECTION / 4u ];
    uint32_t data_driven = ( p->regs[ REG_DQ_OEN / 4u ] & 3u ) != 1u;
    pin_t clk = clk_pin[ p->clk_rm ];
    uint32_t i;

    RCC_HB2PeriphClockCmd( RCC_HB2Periph_AFIO | RCC_HB2Periph_GPIOA | RCC_HB2Periph_GPIOB |
                           RCC_HB2Periph_GPIOC | RCC_HB2Periph_GPIOD | RCC_HB2Periph_GPIOE |
                           RCC_HB2Periph_GPIOF, ENABLE );
    AFIO_PCFR1 = ( AFIO_PCFR1 & ~PCFR1_UHSIF_RM ) | ( (uint32_t)p->port_rm << 8 ) | ( (uint32_t)p->clk_rm << 6 );

    if( p->clk_mode != 0u )
        pin_mode( clk, (GPIOMode_TypeDef)p->clk_mode );
    else if( ( p->regs[ REG_CONFIG / 4u ] & CONFIG_CLK_OUT ) != 0u )
        pin_mode( clk, GPIO_Mode_AF_PP );
    else if( !p->clock_internal )
        pin_mode( clk, GPIO_Mode_IPD );                         /* external clock input (as WCH) */

    for( i = 0; i < p->bus_bits; i++ )
        pin_mode( port_pin( p->port_rm, PORT_DATA( i ) ), data_driven ? GPIO_Mode_AF_PP : GPIO_Mode_IN_FLOATING );

    for( i = 0; i < 16u; i++ )
    {
        uint32_t is_output = ( ( ctl_dir >> ( 2u * i ) ) & 3u ) == 1u;
        GPIOMode_TypeDef mode = p->ctl_mode[ i ] ? (GPIOMode_TypeDef)p->ctl_mode[ i ]
                                                 : is_output ? GPIO_Mode_AF_PP : GPIO_Mode_IN_FLOATING;

        pin_mode( port_pin( p->port_rm, PORT_CTL( i ) ), mode );
    }
}

/* ------------------------------------------------------------------ DMA lines */
/* the 8 buffers of a line (bufs = 8 x buf_size bytes): one self-chained descriptor and one socket each.
 * IN buffers are armed at once; OUT buffers when they are queued. */
static void line_setup( uint8_t line, uint8_t out, uint8_t *bufs, uint32_t buf_size, uint16_t watermark,
                        uint8_t in_intr_mask )
{
    volatile uint32_t *thread = &UHSIF_REG( REG_THREAD_CONFIG( line ) );
    uint32_t b;

    for( b = 0; b < NBUF; b++ )
    {
        dscr_t *d = &line_dscr[ line ][ b ];
        uint32_t sock = SOCKET_OF( line, b );

        d->buffer = (uint32_t)bufs + buf_size * b;
        d->sync = out ? 1u : 0u;
        d->chain = (uint32_t)d >> 5;
        d->size = dscr_size( buf_size, buf_size );
        SOCK_REG( sock, SCK_DSCR ) = ( ( (uint32_t)d >> 5 ) & 0xFFFFu ) | DSCR_FLAGS_WCH;
        SOCK_REG( sock, SCK_SIZE ) = buf_size;
        SOCK_REG( sock, SCK_COUNT ) = 0;
        if( out )
        {
            SOCK_REG( sock, SCK_STATUS ) |= STATUS_OUT_SETUP;
            SOCK_REG( sock, SCK_INTR_MASK ) = INTR_MASK_OUT;
        }
        else
        {
            SOCK_REG( sock, SCK_STATUS ) |= STATUS_ARM | STATUS_IN_SETUP;
            SOCK_REG( sock, SCK_INTR_MASK ) = in_intr_mask;
        }
    }

    /* after the block reset the socket field is the line's buffer 0 */
    *thread = ( *thread & THREAD_KEEP_AT_SETUP ) | THREAD_WATERMARK( watermark ) | ( out ? 0u : THREAD_WM_CFG )
            | ( out ? THREAD_OUT : 0u ) | THREAD_ENABLE;
    SOCK_REG( 0, SCK_STATUS ) |= STATUS_ARM;                    /* socket 0, whatever the line (WCH) */

    lines[ line ].used = 1;
    lines[ line ].out = out;
    lines[ line ].queued_since_start = 0;
    lines[ line ].watermark = watermark;
    lines[ line ].buf_size = buf_size;
}

/* pulse RESTART, then arm: the order WCH's library uses */
static void socket_rearm( uint32_t sock )
{
    SOCK_REG( sock, SCK_STATUS ) |= STATUS_RESTART;
    SOCK_REG( sock, SCK_STATUS ) &= ~STATUS_RESTART;
    SOCK_REG( sock, SCK_STATUS ) |= STATUS_ARM;
}

uint8_t UHSIF_Trans_Cfg( uint8_t line, uint8_t buf, uint32_t len )
{
    line_t *ln;
    uint32_t sock;

    if( line >= NLINES || !lines[ line ].used )
        return 0xB1;                                            /* WCH's error codes */
    if( buf >= NBUF )
        return 0xD1;
    ln = &lines[ line ];
    sock = SOCKET_OF( line, buf );

    if( ln->out )
    {
        dscr_t *d = &line_dscr[ line ][ buf ];

        /* the first time after start the socket is fresh: set the length and arm it, nothing more */
        if( ln->queued_since_start < NBUF )
        {
            ln->queued_since_start++;
            if( len < ln->buf_size )
                d->size = dscr_size( len, ln->buf_size );
            SOCK_REG( sock, SCK_STATUS ) |= STATUS_ARM;
            return 0;
        }
        SOCK_REG( sock, SCK_COUNT ) = 0;
        d->size = dscr_size( len, ln->buf_size );
    }
    else
    {
        /* a buffer ended early by `commit` may have a shorter size now: restore the full size */
        if( SOCK_REG( sock, SCK_COUNT ) < ln->buf_size )
            dscr_of_socket( sock )->size = dscr_size( ln->buf_size, ln->buf_size );
        SOCK_REG( sock, SCK_COUNT ) = 0;
    }
    socket_rearm( sock );
    return 0;
}

/* ------------------------------------------------------------------ interrupt */
/* a state with `interrupt;` ran.
 * The hardware keeps one interrupt bit and one state number: a second `interrupt;` state within about
 * 120-140 ns (measured, CPU idle) overwrites the first (docs/UHSIF_manual.md section 7). Clear first,
 * then read the state: if the second state comes in between, its bit is set again and it gets its own
 * interrupt, so an interrupt is lost only when the two states are closer than about 110 ns (reading
 * first would lose the second one whenever it comes between the read and the clear). */
static void state_event( void )
{
    UHSIF_REG( REG_INTR ) = INTR_STATE;
    if( state_callback )
        state_callback( (uint8_t)( UHSIF_REG( REG_STATUS ) >> 24 ) );
}

/* a buffer of `line` is done: it is the line's current socket. Move the line on to its next buffer,
 * clear the event, then tell the application. */
static void line_event( uint32_t line )
{
    const line_t *ln = &lines[ line ];
    uint32_t sock = UHSIF_REG( REG_THREAD_CONFIG( line ) ) & THREAD_SOCKET_MASK;
    uint32_t next_sock = ( sock + NLINES ) % NSOCKETS;
    uint32_t events = SOCK_REG( sock, SCK_INTR );

    if( ( events & EV_STAY ) == 0u )
        UHSIF_REG( REG_THREAD_CONFIG( line ) ) = THREAD_ENABLE | THREAD_BURST_WCH | THREAD_WATERMARK( ln->watermark )
                                               | ( ln->out ? THREAD_OUT : THREAD_WM_CFG ) | next_sock;

    /* write 1 to clear; read-modify-write as WCH does */
    if( ( events & EV_7 ) != 0u )
        SOCK_REG( sock, SCK_INTR ) |= EV_7;
    else if( ( events & EV_6 ) != 0u )
    {
        SOCK_REG( sock, SCK_INTR ) |= EV_6;
        if( ( events & EV_STAY ) != 0u )
            SOCK_REG( sock, SCK_INTR ) |= EV_STAY;
    }
    else if( ( events & EV_8 ) != 0u )
        SOCK_REG( sock, SCK_INTR ) |= EV_8;

    if( !line_callbacks )
        return;
    if( ln->out )
    {
        if( line_callbacks->out[ line ] )
            line_callbacks->out[ line ]( );
    }
    else if( line_callbacks->in[ line ] )
        line_callbacks->in[ line ]( SOCK_REG( sock, SCK_COUNT ) );
}

void UHSIF_IRQHandler( void ) __attribute__( ( interrupt( "WCH-Interrupt-fast" ) ) );
void UHSIF_IRQHandler( void )
{
    uint32_t pending = UHSIF_REG( REG_INTR );
    uint32_t line;

    if( ( pending & INTR_STATE ) != 0u )
        state_event( );

    /* one line per interrupt, the lowest one; another pending line interrupts again */
    for( line = 0; line < NLINES; line++ )
        if( ( pending & INTR_LINE( line ) ) != 0u )
        {
            line_event( line );
            return;
        }
}

/* ------------------------------------------------------------------ program start / stop */
/* registers left alone when the image is loaded: status, write-1-to-clear, read-only and live values */
static int reg_is_loaded( uint32_t off )
{
    return !( off == REG_STATUS || off == REG_INTR ||
              ( off >= 0x0BCu && off <= 0x0C8u ) || ( off >= 0x0DCu && off <= 0x0E8u ) ||
              ( off >= 0x10Cu && off <= 0x114u ) );
}

/* the register image, without starting anything, then the LUTs and the states (unused slots cleared) */
static void program_load( const uhsif_prog_t *p )
{
    uint32_t n, w;

    for( n = 0; n < UHSIF_NREGS; n++ )
    {
        uint32_t off = 4u * n;
        uint32_t v = p->regs[ n ];

        if( !reg_is_loaded( off ) )
            continue;
        if( off == REG_WAVE_CTRL_STAT )
            v &= ~( WAVE_VALID | WAVE_PAUSE );                  /* set by program_run() */
        else if( off == REG_WAVE_SWITCH )
            v &= ~WAVE_GO;                                      /* set by program_run() */
        else if( off == REG_CONFIG )
            v |= CONFIG_CLK_SOURCE;                             /* the sockets are set up on the kernel clock */
        UHSIF_REG( off ) = v;
    }
    for( n = 0; n < MAX_LUTS; n++ )
        UHSIF_LUT( n ) = ( n < p->n_luts ) ? p->luts[ n ] : 0u;
    for( n = 0; n < MAX_STATES; n++ )
        for( w = 0; w < 3u; w++ )
        {
            STATE_LEFT( n, w ) = ( n < p->n_states ) ? p->wave[ 6u * n + w ] : 0u;
            STATE_RIGHT( n, w ) = ( n < p->n_states ) ? p->wave[ 6u * n + 3u + w ] : 0u;
        }
}

/* program valid, go to DESTINATION_STATE, then the program's own UHSIF_CONFIG (e.g. its external clock;
 * WCH: clear ENABLE, write, set ENABLE), clear the events of each line's first socket, enable the IRQ */
static void program_run( const uhsif_prog_t *p )
{
    uint32_t config = p->regs[ REG_CONFIG / 4u ];
    uint32_t line;

    UHSIF_REG( REG_WAVE_CTRL_STAT ) |= WAVE_VALID;
    UHSIF_REG( REG_WAVE_SWITCH ) |= WAVE_GO;
    UHSIF_REG( REG_CONFIG ) &= ~CONFIG_ENABLE;
    UHSIF_REG( REG_CONFIG ) = config & ~CONFIG_ENABLE;
    UHSIF_REG( REG_CONFIG ) = config | CONFIG_ENABLE;
    for( line = 0; line < NLINES; line++ )
        if( lines[ line ].used )
            SOCK_REG( SOCKET_OF( line, 0u ), SCK_INTR ) |= INTR_CLEAR_AT_START;
    NVIC_EnableIRQ( UHSIF_IRQn );
}

static uint8_t prog_check( const uhsif_prog_t *p, uint8_t *const bufs[ NLINES ], const uint8_t line_dir[ NLINES ] )
{
    uint32_t line;

    if( !p || !p->regs || !p->luts || !p->wave || p->port_rm > 2u || p->clk_rm > 3u )
        return UHSIF_PROG_BAD_ARGS;
    for( line = 0; line < NLINES; line++ )
        if( line_dir[ line ] && !bufs[ line ] )
            return UHSIF_PROG_BAD_ARGS;                         /* a line of the program has no buffers */
    if( p->n_states > MAX_STATES || p->n_luts > MAX_LUTS )
        return UHSIF_PROG_TOO_BIG;
    if( p->bus_bits != 8u && p->bus_bits != 16u && p->bus_bits != 24u && p->bus_bits != 32u )
        return UHSIF_PROG_BAD_WIDTH;
    return UHSIF_PROG_OK;
}

/* line_dir[l]: UHSIF_LINE_IN / _OUT / 0; bufs[l] for each line in use */
static uint8_t prog_start( const uhsif_prog_t *p, uint8_t *const bufs[ NLINES ], const uint8_t line_dir[ NLINES ],
                           uhsif_hook_t hook, const uhsif_line_cb_t *cb )
{
    uint8_t err = prog_check( p, bufs, line_dir );
    uint32_t buf_size, line;

    if( err != UHSIF_PROG_OK )
        return err;
    buf_size = p->buf_size ? p->buf_size : UHSIF_BUF_SIZE;

    NVIC_DisableIRQ( UHSIF_IRQn );
    (void)memset( lines, 0, sizeof( lines ) );
    line_callbacks = cb;

    /* 1. clock on, block reset, pins */
    RCC_HBPeriphClockCmd( RCC_HBPeriph_UHSIF, ENABLE );
    RCC_HBPeriphResetCmd( RCC_HBPeriph_UHSIF, ENABLE );
    RCC_HBPeriphResetCmd( RCC_HBPeriph_UHSIF, DISABLE );
    pins_setup( p );

    /* 2. kernel clock divider, registers, program. UHSIF_CONFIG is loaded with CLK_SOURCE (internal kernel
     *    clock) whatever the program uses, because the DMA sockets only enable while the engine is clocked
     *    (sec. 10 B); WCH's library does the same. With an external clock: divider 3 (100 MHz) for the setup. */
    RCC_CFGR2 = ( RCC_CFGR2 & ~CFGR2_UHSIFDIV ) | ( ( p->clock_internal ? p->div : 3u ) & CFGR2_UHSIFDIV );
    program_load( p );
    if( hook )
        hook( 0 );

    /* 3. DMA: every line the program uses, with the same watermark (WCH's MASTER program: 1 on line 1 too) */
    for( line = 0; line < NLINES; line++ )
        if( line_dir[ line ] )
            line_setup( (uint8_t)line, line_dir[ line ] == UHSIF_LINE_OUT, bufs[ line ], buf_size, p->watermark,
                        p->in_intr_mask ? p->in_intr_mask : INTR_MASK_IN_DEFAULT );
    if( hook )
        hook( 1 );

    /* 4. start */
    program_run( p );
    if( hook )
        hook( 2 );
    return UHSIF_PROG_OK;
}

uint8_t uhsif_prog_start_lines( const uhsif_prog_t *p, uint8_t *const bufs[ 4 ], uhsif_hook_t hook,
                                const uhsif_line_cb_t *cb )
{
    if( !p || !bufs )
        return UHSIF_PROG_BAD_ARGS;
    return prog_start( p, bufs, p->line_dir, hook, cb );
}

uint8_t uhsif_prog_start( const uhsif_prog_t *p, uint8_t *rx_buf, uint8_t *tx_buf, uhsif_hook_t hook,
                          const uhsif_line_cb_t *cb )
{
    uint8_t *const bufs[ NLINES ] = { rx_buf, tx_buf, 0, 0 };
    uint8_t line_dir[ NLINES ] = { 0 };

    if( !p || !rx_buf )
        return UHSIF_PROG_BAD_ARGS;
    line_dir[ 0 ] = p->line0_out ? UHSIF_LINE_OUT : UHSIF_LINE_IN;
    line_dir[ 1 ] = tx_buf ? UHSIF_LINE_OUT : 0u;
    return prog_start( p, bufs, line_dir, hook, cb );
}

void uhsif_prog_stop( void )
{
    NVIC_DisableIRQ( UHSIF_IRQn );
    RCC_HBPeriphResetCmd( RCC_HBPeriph_UHSIF, ENABLE );       /* engine and sockets back to the reset state */
    RCC_HBPeriphResetCmd( RCC_HBPeriph_UHSIF, DISABLE );
    RCC_HBPeriphClockCmd( RCC_HBPeriph_UHSIF, DISABLE );
    (void)memset( lines, 0, sizeof( lines ) );
}

/* ------------------------------------------------------------------ helpers for applications */
uhsif_status_t UhsifStatus;
static uint32_t regs_ram[ UHSIF_NREGS ];

uint32_t *uhsif_prog_regs( uhsif_prog_t *p )
{
    if( p->regs != regs_ram )
    {
        (void)memcpy( regs_ram, p->regs, sizeof( regs_ram ) );
        p->regs = regs_ram;
    }
    return regs_ram;
}

uint8_t uhsif_param_set( uhsif_prog_t *p, uint32_t id, uint32_t value )
{
    if( !p || id >= p->n_params )
        return UHSIF_PROG_BAD_ARGS;
    uhsif_prog_regs( p )[ p->params[ id ].reg / 4u ] = value - p->params[ id ].adj;
    return UHSIF_PROG_OK;
}

#define ETH_PLL_HZ              500000000u
#define UHSIF_CLK_MAX           125000000u      /* WCH: UHSIF clock up to 125 MHz */
#define CLK_SRC_SYSCLK          0u
#define CLK_SRC_ETH_PLL         1u

static int eth_pll_on( void )
{
    uint32_t timeout = 2000000u;

    RCC_ETH_PLLCmd( ENABLE );
    while( RCC_GetFlagStatus( RCC_FLAG_ETHPLLRDY ) == RESET )
        if( --timeout == 0u )
            return 0;
    return 1;
}

/* the clock nearest to hz: source and divider - 1; on a tie SYSCLK wins (tried first) */
static uint32_t clock_search( uint32_t hz, int allow_eth_pll, uint8_t *src_out, uint8_t *div_out )
{
    const uint32_t src_hz[ 2 ] = { SystemClock, ETH_PLL_HZ };
    uint32_t best_err = 0xFFFFFFFFu, best_hz = 0;
    uint32_t src, d;

    for( src = 0; src < ( allow_eth_pll ? 2u : 1u ); src++ )
        for( d = 1; d <= 64u; d++ )
        {
            uint32_t f = src_hz[ src ] / d;
            uint32_t err = f > hz ? f - hz : hz - f;

            if( f > UHSIF_CLK_MAX || err >= best_err )
                continue;
            best_err = err;
            best_hz = f;
            if( src_out )
                *src_out = (uint8_t)src;
            if( div_out )
                *div_out = (uint8_t)( d - 1u );
        }
    return best_hz;
}

uint32_t uhsif_clock_find( uint32_t hz )
{
    return clock_search( hz, 1, 0, 0 );
}

uint32_t uhsif_clock_set( uint32_t hz )
{
    uint8_t src = CLK_SRC_SYSCLK, div = 0;
    uint32_t f = clock_search( hz, 1, &src, &div );

    if( src == CLK_SRC_ETH_PLL && !eth_pll_on( ) )
        f = clock_search( hz, 0, &src, &div );                  /* the PLL didn't lock: SYSCLK only */
    RCC_CFGR2 = ( RCC_CFGR2 & ~CFGR2_UHSIFSRC_ETH_PLL ) | ( src == CLK_SRC_ETH_PLL ? CFGR2_UHSIFSRC_ETH_PLL : 0u );
    UhsifStatus.src = src;
    UhsifStatus.div = div;
    UhsifStatus.clk_hz = f;
    return f;
}

/* uhsif_out_loop_start(): the same 8 buffers, sent again and again */
static uint32_t loop_len;
static uint8_t loop_next_buf;

static void loop_buffer_sent( void )
{
    UhsifStatus.sent++;
    (void)UHSIF_Trans_Cfg( 0, loop_next_buf, loop_len );        /* the buffers go out in order 0..7 */
    loop_next_buf = (uint8_t)( ( loop_next_buf + 1u ) % NBUF );
}

static const uhsif_line_cb_t loop_callbacks = { .out = { loop_buffer_sent } };

uint8_t uhsif_out_loop_start( const uhsif_prog_t *p, void *bufs, uint32_t buf_size, uint32_t len )
{
    uhsif_prog_t prog;
    uint32_t b;

    if( !p || !p->line0_out || len == 0u || len > buf_size )
        return UhsifStatus.err = UHSIF_PROG_BAD_ARGS;           /* e.g. the program's DMA line is IN */
    prog = *p;
    prog.buf_size = buf_size;
    prog.div = UhsifStatus.div;
    UhsifStatus.sent = 0;
    loop_len = len;
    loop_next_buf = 0;
    UhsifStatus.err = uhsif_prog_start( &prog, (uint8_t *)bufs, 0, 0, &loop_callbacks );
    if( UhsifStatus.err == UHSIF_PROG_OK )
        for( b = 0; b < NBUF; b++ )
            (void)UHSIF_Trans_Cfg( 0, (uint8_t)b, len );
    return UhsifStatus.err;
}
