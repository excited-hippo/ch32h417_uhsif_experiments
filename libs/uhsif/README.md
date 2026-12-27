# libs/uhsif: open UHSIF driver

Starts a UHSIF state machine on the CH32H417 (V5F core) without WCH's `libUHSIF.a`. Two files:
`uhsif_prog.c` and `uhsif_prog.h`.

The driver is a product of agentic reverse engineering: an AI agent worked out what `libUHSIF.a` does
and rewrote it from the hardware facts in `docs/UHSIF_manual.md`, checked on the board.

The state machine comes from a `.uhs` file. The build (`cmake/CMakeLists.txt`) compiles it with
`tools/uhsif_lang.py` into `uhsif_state_machine.h/.c`, and `uhsif_prog.h` includes that header automatically.
That gives the application `UHSIF_PROG`, the `UHSIF_PARAM_<NAME>` IDs and `uhsif_word_t`.
Define `UHSIF_NO_STATE_MACHINE` to leave it out.

## API

| Function | What |
|---|---|
| `UHSIF_BUFFERS(Buf)` | declares the 8 DMA buffers of a line: `Buf[UHSIF_NBUF][UHSIF_BUF_SIZE / sizeof(uhsif_word_t)]`, 32-byte aligned, in the 512 KB SRAM (linker section `.da1`) |
| `uhsif_clock_find(hz)` | the possible UHSIF clock nearest to `hz` (SYSCLK 400 MHz or ETH PLL 500 MHz ÷ 1…64, max `UHSIF_CLK_MAX`: 125 MHz by default, WCH's specified maximum); changes nothing |
| `uhsif_clock_set(hz)` | sets that clock (starts the ETH PLL if needed, else falls back to SYSCLK); returns the real clock; details in `UhsifStatus` |
| `uhsif_param_set(&UHSIF_PROG, UHSIF_PARAM_X, v)` | sets a `param` of the `.uhs`; call before starting |
| `uhsif_out_loop_start(&UHSIF_PROG, Buf, UHSIF_BUF_SIZE, len)` | output: queues the 8 buffers (`len` bytes each) and re-queues every sent buffer, forever |
| `uhsif_prog_start_lines(p, bufs, hook, cb)` | general start with every DMA line the program uses (`p->line_dir`, generated from `send/receive_dma_word line N`): `bufs[l]` = 8 buffers for line l, 0 for unused lines; IN lines are armed, queue OUT buffers with `UHSIF_Trans_Cfg(l, b, len)`; callbacks per finished buffer (`cb->in[l]`, `cb->out[l]`) |
| `uhsif_prog_start(p, rx_buf, tx_buf, hook, cb)` | the same for two lines: `rx_buf` = line 0 (IN, or OUT with `line0_out`), `tx_buf` = line 1 as OUT, or 0 |
| `uhsif_state_intr_set(cb)` | `cb(state)` is called from the interrupt when a state with `interrupt;` runs; `state` is its index, `UHSIF_STATE_<NAME>` in the generated header. Works with both start functions. Keep `interrupt;` states at least about 150 ns apart: closer, the earlier one is lost or reported as the later one |
| `UHSIF_Trans_Cfg(line, buf, len)` | re-arms one buffer (IN: `len` = 0; OUT: bytes to send) |
| `uhsif_prog_stop()` | stops the engine |
| `UhsifStatus` | `clk_hz`, `src`, `div`, `err` (last start), `sent` (buffers sent by `uhsif_out_loop_start`) |

`UHSIF_NBUF` is 8 (the hardware has 8 DMA sockets per line). `UHSIF_BUF_SIZE` defaults to 16384 bytes; it can be
changed with `-DUHSIF_BUF_SIZE=...` (untested above 16 KB).

## Minimal output example

```c
#include "uhsif_prog.h"

UHSIF_BUFFERS( Buf );

void start( void )
{
    uhsif_clock_set( 25000000 );
    /* ... fill Buf[0..7] ... */
    uhsif_param_set( &UHSIF_PROG, UHSIF_PARAM_WORDS, 63 );
    uhsif_out_loop_start( &UHSIF_PROG, Buf[ 0 ], UHSIF_BUF_SIZE, UHSIF_BUF_SIZE );
}
```

## Rules worth knowing

Details and measurements are in `docs/UHSIF_manual.md`.
- **One word per `send_dma_word` clock:** the data pins carry a word only in that clock, so a word that must stay
  on the pins for 2 clocks is stored twice.
- **The interrupt:** `UHSIF_IRQHandler` is in the driver. It handles each finished buffer: one interrupt per
  buffer, not per word.
- **Tested so far:** 8-bit buses only. 16/32-bit output still needs the PC6 (DATA9) SWPMI switch.
- **Signal level:** the UHSIF pins are 1.8 V by default on the evaluation board (VIO18).
