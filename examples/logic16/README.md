# logic16

A **16-channel logic analyzer**: the UHSIF samples the 16 data pins on every clock and the DMA stores them as
16-bit words. The whole sampler is two states in `logic16.uhs`; the CPU only looks at the samples afterwards.

A built-in test signal needs no wiring: a timer drives two of the data pins itself (D2 and D3, 100 kHz), so the
capture always contains a known signal.

## Build and run

```sh
./build.sh logic16                     # 10 M samples/s, test signal 100 kHz on D2 / D3
./build.sh logic16 -DSAMPLE_MHZ=25     # sample rate in MHz
./build.sh logic16 -DTEST_KHZ=0        # no test signal: all 16 pins are inputs
./flash.sh logic16
```

Every 2 s the firmware makes a new capture (65536 samples) and prints on the debug UART how many samples
found each pin high and how many low.

**Debug UART:** UART6 TX on **PA12** (header P5, pin 27, labelled OTG_FS_DP), 115200 baud, 8N1, transmit only (no RX
pin). Connect it to the RX of a USB-serial adapter, and its GND to the board. PA12 is not one of the 1.8 V UHSIF
pins. It is also the D+ line of the full-speed USB connectors (the USB-C P1 and the USB-A P4), so keep those
unplugged while you read the UART.

Part of a capture on the board, with nothing connected (counted from the samples read over the probe):

```
capture 3: 65536 samples, bad count 0
D0  PD10:      0 high /  65536 low
D1  PD11:      0 high /  65536 low
D2  PD12:  32743 high /  32793 low      <- test signal, 50 %
D3  PD13:  13072 high /  52464 low      <- test signal, 20 %
...
D6  PF0 :  65536 high /      0 low      <- pulled up by an Ethernet LED (see Inputs)
```

## Inputs

| Channel | Pin | Channel | Pin |
|---|---|---|---|
| D0 | PD10 | D8 | PF2 (pulled up, see below) |
| D1 | PD11 | D9 | PC6 |
| D2 | PD12 (test signal 50 %) | D10 | PC7 |
| D3 | PD13 (test signal 20 %) | D11 | PC8 |
| D4 | PD14 | D12 | PC9 |
| D5 | PD15 | D13 | PA13 |
| D6 | PF0 (pulled up, see below) | D14 | PA14 |
| D7 | PF1 | D15 | PA15 |

The pins are **1.8 V** inputs by default on the evaluation board (I/O bank VIO18). 

**D6 (PF0) and D8 (PF2) are pulled up** on the evaluation board, so they read high when nothing drives them. Each is
wired through a 0 Ω link (R23 / R24) to an LED of the Ethernet jack, and from there through 1 kΩ (R21 / R22) and
a diode to 3.3 V. They still work as inputs for a signal that drives them, but it has to pull low against that path,
and the LED may glow faintly.

## The state machine (`logic16.uhs`)

```
bus 16;
clock internal 10 MHz;
data in;

start WAIT;
state WAIT { if (buffer_ready) goto RUN; }
state RUN  { receive_dma_word; if (!buffer_ready) goto WAIT; }
```

- **RUN** stores one sample per clock and stays in itself while the DMA has space: one state with no exit taken
  is a loop of one clock.
- **WAIT**: when all 8 buffers are full, the program waits there until the firmware re-arms them
  (`Logic16_Rearm()`), so a capture is never overwritten while the CPU reads it.
- **Simulate without hardware** (`--rx`: the pin values, `--rx-size`: buffer size):
  ```sh
  python3 tools/uhsif_sim.py examples/logic16/logic16.uhs --rx 0102030405 --rx-size 8 --clocks 30
  ```

## Firmware

| File | What |
|---|---|
| `main.c` | the application: the test signal (TIM4 on PD12/PD13), a capture every 2 s (the first one, started before the test signal, is skipped), the report on the UART |
| `logic16.c` | the sampler: sample rate (`uhsif_clock_set`), starts the UHSIF with line 0 IN (`uhsif_prog_start`), counts full buffers in the interrupt, re-arms them |
| `logic16.h` | `Logic16_Start()`, `Logic16_Done()`, `Logic16_Rearm()`, `Logic` status, `LogicBuf` samples |
| `Common/`, `V3F/`, `V5F/` | board files from WCH's UHSIF example: debug printf, system and interrupt setup, linker scripts; `V3F/main.c` starts the V5F |

## Status

Checked on the board at 10 MHz with the test signal, from the samples read over the probe:
- D2: 100.000 kHz, duty 50.0 %; D3: 100.000 kHz, duty 20.0 %; every period exactly 100 samples inside a block.
- All 8 buffers full (16 KB each), no bad count.
- **A capture is 8 blocks with gaps between them:** 10–12 samples (about 1.1 µs at 10 MHz) are lost at each
  buffer switch (measured with a 1 kHz test signal). The driver moves the line to the next buffer in the
  interrupt, and the program waits meanwhile. Each block of 8192 samples (819 µs) is continuous.
- Not checked: the UART report (the probe's serial port is not wired to UART6 here), sample rates above 10 MHz.
