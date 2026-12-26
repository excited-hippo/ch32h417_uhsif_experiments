# UHSIF protocol language (`.uhs`) and simulator

`.uhs` is a small text language created by this project; it is not a WCH format. WCH programs the UHSIF only with
binary state tables inside its closed library. A `.uhs` file describes the same thing in readable form: pins,
states and the conditions that move between them. The tools here compile it into those tables, simulate it, and
turn existing tables back into `.uhs`.

`.uhs` describes **what the pins do**. The compiler (`uhsif_lang.py`) works out the hardware mechanics:
- CTL lines: the control line behind each pin (e.g. `PB14` → CTL0)
- user-output numbers: each `output` gets one of the 4 hardware user outputs (β 0–3); a state asserts it when
  its level differs from the idle level
- polarity register: one bit per CTL line, set for `idle high` outputs (they are asserted low)
- repeat counts: `wait N` becomes a repeat count of N − 1
- counter limits: `C == N` becomes the counter's limit register, N − step if the same state also steps C (the
  hit flag comes one step late)

It also warns about known traps. It compiles through the back end in `uhsif_asm.py` into a C header for the open
driver `uhsif_prog.c`.

Escape hatches, for hardware bits the language has no name for (unknown bits, experiments; the decompiler also
writes them for anything it can't name):
- `reg 0xOFF = VAL;`: write a config register (offset from 0x40038000), applied after everything generated
- `raw_beta N;`: in a state, turn on action bit N
- `raw_alpha N;`: in a state, drive early output N
- `lambda[n]`: in a condition, test raw input n

The known numbers are in `docs/UHSIF_manual.md` §6–7.

In an example, **`build.sh` compiles the `.uhs` by itself**: `examples/<name>/X.uhs` becomes
`build/<name>/gen/uhsif_state_machine.h` + `.c`, regenerated when the `.uhs`, the compiler or the choice changes; an
error stops the build. **`uhsif_prog.h` includes the state machine automatically** when it exists, so the firmware just uses
`UHSIF_PROG`, the `UHSIF_PARAM_<NAME>` IDs for `uhsif_param_set()` and `uhsif_word_t` / `UHSIF_WORD_BITS` (the `bus` width: one
send/receive word) (define `UHSIF_NO_STATE_MACHINE` to leave it out). Several `.uhs` in one
example: choose one with `build.sh … -DUHS=name` (without it the build stops); the header then defines `UHSIF_STATE_MACHINE_<name>`. By hand:

```
python3 tools/uhsif_lang.py prog.uhs -o uhsif_prog_tables.h      # compile (warnings on stderr)
python3 tools/uhsif_sim.py  prog.uhs [stimulus] [--decode ...]   # simulate before flashing
```

## Example: an 8080-style parallel bus (`examples/bus8080/bus8080.uhs`)

```
// 8080-style parallel bus write: CS# low per burst, one command word (D/C low), then data words (D/C high).
// Every word: WR# low one clock, high one clock; the receiver takes D0..D7 when WR# rises.

bus 8;
pin_remap 2;
clock internal 25 MHz output PC0;            // UHSIF clock also on PC0 (scope)
data out;

output CS = PB14 idle high;
output WR = PB13 idle high sample_edge rising;
output DC = PB12 idle low;                // high = data word
counter_data words step 1;
param WORDS = 63;                         // data words per burst

start IDLE;
state IDLE { clear words; wait 3; if (buffer_ready) goto CMD; }
state CMD  { CS low; WR low;  DC low;  send_dma_word; goto CMDH; }
state CMDH { CS low; WR high; DC low;  send_dma_word; goto DAT; }      // WR# rises: command taken
state DAT  { CS low; WR low;  DC high; send_dma_word; step words; goto DATH; }
state DATH { CS low; WR high; DC high; send_dma_word;                  // WR# rises: data taken
             if (words == WORDS) goto IDLE; else goto DAT; }
```

## Reference

**Top level**
| Statement | Meaning |
|---|---|
| `bus 8\|16\|24\|32;` | data pins DATA0… (PD10…) |
| `pin_remap 0\|1\|2;` | UHSIF_PORT_RM (WCH: PINREMAPn): moves PORT0–7 = CTL8–15; default 2 |
| `clock internal N MHz [output PIN];` / `clock internal div N [output PIN];` | engine clock; `output PF11\|PC0\|PF14\|PD9` drives it on that pin |
| `clock external rising\|falling [pin PIN];` | clock from the CLK pin |
| `data out\|in\|bidir;` | data pins always output / always input / per state (with `bidir`, only states with `send_dma_word` or `data_pins out` drive the pins) |
| `output NAME = PIN\|CTLn [idle high\|low] [sample_edge rising\|falling];` | up to 4 outputs. `idle`: level when a state doesn't mention it (default low). `sample_edge`: the receiver takes the data on this pin edge (checked) |
| `input NAME = PIN\|CTLn [pull_up\|pull_down];` | control input; optional internal pull-up/down (pin mode IPU/IPD), else floating |
| `counter_data\|counter_addr\|counter_ctrl NAME [step N] [down];` | a hardware counter (one each); step 1–255 (ctrl: 1), direction |
| `param NAME = VALUE;` | value set by the firmware: `uhsif_param_set(&p, UHSIF_PARAM_NAME, value)` before starting `p` (one driver function; IDs generated) |
| `watermark N;` / `start STATE;` | thread watermark / first state |
| `dma_line [N] out\|in;` | DMA direction of line N (default 0), when it can't be derived from send/receive (escape hatch) |

**In a state**
| Statement | Meaning |
|---|---|
| `NAME high\|low;` | output pin level (not mentioned = its idle level) |
| `send_dma_word [line N];` / `receive_dma_word [line N];` | drive the next word from the DMA buffer **for this clock** / sample the data pins into it; on DMA line N (0–3, default 0) |
| `line N;` | DMA line 0–3 of this state, for its `send/receive_dma_word`, `commit` and its `buffer_ready` / `buffer_empty` (default 0). A state that waits for a line's `buffer_ready` must name that line too |
| `step C;` / `clear C;` | counter + one step (− with `down`) / back to 0 |
| `commit;` | hand the current DMA buffer to the CPU now, even if not full (variable-length packets) |
| `interrupt;` | CPU interrupt: the driver calls the `uhsif_state_intr_set()` callback with this state's index (`UHSIF_STATE_<NAME>`); the compiler enables the interrupt (INTR_MASK bit 1). Keep `interrupt;` states at least about 150 ns apart: closer, the earlier one is lost or reported as the later one (`docs/UHSIF_manual.md` §7) |
| `data_pins in\|out;` | with `data bidir`: `out` drives the data pins in this state (states with `send_dma_word` drive anyway), `in` doesn't |
| `raw_beta N;` / `raw_alpha N;` | escape hatches: action bit N / early output N |
| `pulse;` | actions only on the first clock. Measured: `send_dma_word` then still takes a word on every clock, pins show it only on the first: **no way to hold a word** |
| `wait N;` | the state lasts N clocks (1…256, default 1) |
| `goto S;` · `if (COND) goto S;` · `else goto S;` · `else if (COND) goto S;` | at most 2 exits; no exit true = stay |

**Conditions:** `INPUT == high|low` (or just `INPUT` = high), `buffer_ready`, `buffer_empty`, `cpu_flag`,
`C == VALUE|PARAM`, `!`, `&&`, `||`, `( )` (at most 4 different inputs per state).

**What the compiler handles or checks**
- Allocates control lines / user outputs, sets the polarity register from `idle`, converts `wait` → repeat.
- `C == N` means "the counter has reached N". It works the same whether the step happens in this state or an
  earlier one; the compiler sets the limit register accordingly.
  - N must be a value the counter actually passes: with `step 3`, 0, 3, 6, 9, … (`C == 10` is an error).
  - A counter can be compared with one N only: `words == 5` in one state and `words == 9` in another is an
    error (use a second counter).
  - Why the compiler adjusts the limit: the hardware compares the value from the start of the clock, before
    this clock's step, so for a state that steps and checks it writes N − step.
- Warns when a `sample_edge` happens in a state without `send_dma_word` (the data pins read 0 there).
- Warns if `send_dma_word`/`receive_dma_word` can run before an `if (buffer_ready)`.
- Warns when a state tests `buffer_ready`/`buffer_empty` and goes to a state that sends or receives on another
  line (the flags belong to the testing state's line).
- DMA lines: each of the 4 lines has one direction, from the `send_dma_word` / `receive_dma_word` on it; a line
  used both ways is an error. A state selects its line with action bits β4/β5 (`docs/UHSIF_manual.md` §7).
- `data bidir`: a state that sends gets output α0 (data drivers on); a `data_pins in` state gets α2, as WCH's
  programs do.
- Writes into the generated `uhsif_prog_t`:
  - the direction of each DMA line (`line_dir`, for `uhsif_prog_start_lines()`; `line0_out` for line 0)
  - pin remap, pin modes, clock output pin
  - The firmware only sets the run-time values: clock divider, buffers, params.

## Simulator (`uhsif_sim.py`)

Runs the compiled tables clock by clock with the measured hardware behaviour. It shows:
- a text timing diagram
- a VCD file (`--vcd`, for GTKWave/PulseView)
- an HTML diagram (`--html`)
- SPI/UART decodes of the simulated pins

```
python3 tools/uhsif_sim.py examples/bus8080/bus8080.uhs --param WORDS=3 \
        --hex 2C2C010102020303 --bits 0-7 --html out.html
python3 tools/uhsif_sim.py examples/logic16/logic16.uhs --rx 0102030405 --rx-size 8 --clocks 30   # receiving: --rx = the pin values
```

Stimulus options:
- `--text`/`--hex` with `--format bytes|bits|uart` and `--copies N` (words per byte/bit, as the firmware stores them);
  they go to the first line that sends
- `--line N=HEX`: the data of another sending line
- `--rx HEX`: what the device puts on the undriven data pins, one word per `receive_dma_word`;
  `--rx-size N`: words per receive buffer (default 4096)
- `--param`/`--reg` as the firmware sets them
- `--in CTLn=0|1` for inputs

Validated against the board:
- a 3-wire test protocol (from development, not in this repo) decodes "Hello UHSIF"; its first version (no send
  in the clock-high state) decodes all zeros, as on the analyzer
- counter limit 2 → 2 words; self-loop limit 8 → 9 bits, 7 → 8 bits (rates match the hardware)
- UART decode

DMA lines and `data bidir`:
- each line has its own data and its own `buffer_ready`/`buffer_empty`; a state uses the line of its β4/β5
- with `data bidir` the data pins are driven only while α0 is set; undriven pins show as `-` (VCD: `z`)
- a state that receives while driving reads back the driven word (as measured)
- α1 with UHSIF_CONFIG.DOUT_POP_EN takes a word every clock (WCH's MASTER writes this way)
- the summary lists the words sent and received per line, when the program uses more than line 0

**Not modelled:**
- banked states, comparators, external clock timing
- the CLK-pin phase relative to data; the timing of α0 against the data, clock by clock
- assumed, not measured: `buffer_ready` of a receive line = space left in its buffer

## Decompiler (`uhsif_dis.py --uhs`)

Turns tables back into `.uhs`:
```
python3 tools/uhsif_dis.py --header build/<name>/gen/uhsif_state_machine.c --uhs   # ours: original names come back
python3 tools/uhsif_dis.py --lib ch32h417/EVT/EXAM/UHSIF/UHSIF_SLAVE/Common/libUHSIF.a --prog MASTER --uhs   # WCH's
```
- Reconstructs:
  - outputs (control line, idle level, and names/sample edges from our headers), inputs
  - counters (step, direction, comparison value incl. the one-step offset), params
  - states: levels, actions, `wait`, `data_pins`, `line N` / `send_dma_word line N`, conditions as expressions
    (with `data bidir`, α0 becomes `data_pins out`, or nothing in a state that sends)
- Everything else becomes escape hatches (`raw_beta`, `raw_alpha`, `lambda[n]`, `reg`).
- **Verified automatically** by recompiling. The first lines say either:
  - "identical tables", or
  - "same behaviour": every state's actions, wait, outputs and next state for all input combinations match, and
    the registers are identical; only the LUT numbering differs.
- Results:
  - all examples and a test that uses all 4 lines: identical round trip
  - WCH MASTER: same behaviour (its write state: `line 1; data_pins out; raw_alpha 1; raw_alpha 6;`)
- Not yet: banked states (WCH's slave FIFO modes).
