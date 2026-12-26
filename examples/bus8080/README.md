# bus8080

An 8080-style parallel bus **write** (the bus of parallel LCDs like the ILI9341, and of many FPGAs). The whole
protocol is in the state machine (`bus8080.uhs`): CS#, WR#, D/C and the burst length (a hardware counter). The CPU
only fills the buffers with bytes.

> **Note:** this example is a showcase of the UHSIF. The chip already supports the 8080 parallel interface natively
> with its FMC ("Intel 8080 mode", for LCD controllers).

## Build and run

```sh
./build.sh bus8080                    # UHSIF clock 25 MHz -> 12.5 M words/s inside a burst
./build.sh bus8080 -DBUS_MHZ=50       # UHSIF clock in MHz (up to 125)
./build.sh bus8080 -DBURST_DATA=15    # data words per burst
./flash.sh bus8080
./debug.sh bus8080 rate UhsifStatus+8 # buffers sent per second (25 MHz: about 1491)
```

## Signals

| Signal | Pin | |
|---|---|---|
| D0–D7 | PD10, PD11, PD12, PD13, PD14, PD15, PF0, PF1 | data |
| CS# | PB14 | low during a burst |
| WR# | PB13 | low 1 clock, high 1 clock per word; **data valid at its rising edge** |
| D/C | PB12 | low = command word, high = data word |
| CLK | PC0 | UHSIF clock (only for watching it) |

The pins are **1.8 V** by default on the evaluation board (I/O bank VIO18).

One burst: CS# low → command word `0x2C` (D/C low) → 63 data words (D/C high): the burst number (0…255),
then 1, 2, 3 … 62 → CS# high for 3 clocks (131 clocks per burst).

## Logic analyzer

- Threshold about **0.7 V** (1.8 V signals).
- Decoder **Parallel**: clock = WR#, rising edge, D0–D7 as data. Optional: D/C as D8, so commands show as `02C`
  and data words as `1xx`.
- Trigger: CS# falling edge.

Expected per burst: `2C`, `n`, `01`, `02` … `3E`.

## The state machine (`bus8080.uhs`)

```
output CS = PB14 idle high;
output WR = PB13 idle high sample_edge rising;
output DC = PB12 idle low;
counter_data words step 1;
param WORDS = 63;

state IDLE { clear words; wait 3; if (buffer_ready) goto CMD; }
state CMD  { CS low; WR low;  DC low;  send_dma_word; goto CMDH; }
state CMDH { CS low; WR high; DC low;  send_dma_word; goto DAT; }
state DAT  { CS low; WR low;  DC high; send_dma_word; step words; goto DATH; }
state DATH { CS low; WR high; DC high; send_dma_word;
             if (words == WORDS) goto IDLE; else goto DAT; }
```

- **Two clocks per word:** WR# is made by the states (low, then high). `send_dma_word` drives the data pins only
  in its own clock, so both clocks send, and the firmware stores every byte twice.
- **The burst length** is a param (`WORDS`): the firmware sets it with `uhsif_param_set` (`-DBURST_DATA`).
- **Simulate without hardware:**
  ```sh
  python3 tools/uhsif_sim.py examples/bus8080/bus8080.uhs --text "Hello world"
  ```

## Firmware

| File | What |
|---|---|
| `main.c` | clocks, printf, `Bus8080_Start()` |
| `bus8080.c` | UHSIF clock (`uhsif_clock_set`), fills the buffers with bursts, sets `WORDS` (`uhsif_param_set`), starts the endless output (`uhsif_out_loop_start`) |
| `bus8080.h` | `Bus8080_Start()`, `Bus.word_hz` |
| `Common/`, `V3F/`, `V5F/` | board files from WCH's UHSIF example: debug printf, system and interrupt setup, linker scripts; `V3F/main.c` starts the V5F |

## Status

- On the board at 25 MHz: 1490 buffers/s (1491 calculated).
- Logic analyzer: values, D/C, clock and WR# timing checked with the decoder on earlier versions of this program
  (the same states, before and with a READY input); this version not yet.
