# CH32H417 UHSIF: Programming Reference

Reference, a product of agentic reverse engineering (an AI agent working from WCH's library, examples and
board tests), for the CH32H417 Universal High-Speed Interface. WCH documents the pins, the transfer lines and
the API of its closed library (`libUHSIF.a`) in the SDK's UHSIF Development Reference Manual, but not the
registers or the state machine.

**Evidence marks:**
- **✓** verified on hardware (CH32H417QEU6 eval board, Dec 2026)
- **L** from WCH's library or WeAct's firmware
- **?** inferred, not verified on this chip
- **no mark** (register and field names in §4): not verified on this chip. The names fit the measured writable
  masks; the meaning of an unmarked field is not confirmed.

Results marked ✓ came from test firmware that is not part of this repo; the examples in `examples/` show the
confirmed behaviour.

---

## 1. Overview

The UHSIF moves data between pins and RAM under the control of a small programmable state machine. The CPU sets
it up and then only exchanges buffers with it; the timing on the pins comes entirely from the state program,
one state per clock (up to 125 MHz).

| Part | What it does | § |
|---|---|---|
| Pins | a data bus of 8, 16, 24 or 32 pins; 16 control lines CTL0–15, each an input or an output; a clock pin | 2 |
| Clock | internal (SYSCLK or a PLL, divided) or external from the CLK pin; can be output on the CLK pin | 2 |
| State machine | up to 256 states. Each state has actions, a duration (repeat count) and up to two exits; an exit is a logic function of 4 inputs. No exit true = stay in the state | 5 |
| Inputs (λ) | what exits can test: control pins, counter hits, comparators, DMA buffer state, a CPU flag | 6 |
| Actions (β) and outputs (α) | drive or sample the data bus, step or reload counters, raise an interrupt, end a buffer; drive control lines | 7 |
| Counters, comparators | 3 counters (control, address, data), one limit each; comparators on control, data and address values | 4, 6 |
| DMA | 4 lines, each a ring of 8 RAM buffers; each buffer has a socket that counts its bytes. A full or committed buffer raises an interrupt and goes to the CPU, which hands it back | 8 |

**Programming flow:**
1. clock and pins: RCC, AFIO remap, GPIO modes (§2)
2. config registers: bus width, control-line roles, polarity, counters (§4)
3. state program: descriptors and transition LUTs (§3, §5)
4. DMA buffers and sockets (§8)
5. start the engine (§9 shows the order WCH's library uses; `libs/uhsif/` does the same)

---

## 2. Pins, clock, power

| Item | Value |
|---|---|
| Clock enable | RCC_HBPCENR (0x40021018) bit 18 UHSIFEN ✓. While off, all UHSIF addresses read 0x20000000 |
| Kernel clock | RCC_CFGR2 (0x40021030) [7:6] UHSIFSRC: 0 SYSCLK, 1 PLL, 2 USBHS PLL 480 MHz, 3 ETH PLL 500 MHz; [5:0] UHSIFDIV = div − 1 ✓ |
| Pin remap | AFIO_PCFR1 [9:8] UHSIF_PORT_RM, [7:6] UHSIF_CLK_RM |
| CLK pin (CLK_RM 0/1/2/3) | PF11 / PC0 / PF14 / PD9 |
| Max clock | spec 125 MHz, setup 0.5 ns, hold 1.5 ns (L). Runs at 25 MHz on the board ✓ (bus8080). WeAct runs 200 MHz on a 16-bit bus (L) |
| I/O banks | **VIO18** (1.8 V by default on the eval board, see "I/O voltage" below): PA13–PA15, PB0–PB1, PB10–PB14, PC0–PC3, PC6–PC12, PD0–PD7, PD9–PD15, PE0–PE1, PE7–PE15, PF0–PF5, PF11–PF14 (datasheet 1.4.45, "high-speed pins"). VDD33 (3.3 V): PA9–PA12, PC13–PC15, PE3–PE6. Everything else on VDDIO |

**UHSIF_PORT → pin (PORT_RM = 0)**

| PORT | 0 | 1 | 2 | 3 | 4 | 5 | 6 | 7 | 8 | 9 | 10 | 11 | 12 | 13 | 14 | 15 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| pin | PF12 | PF13 | PE7 | PE8 | PE9 | PE10 | PE11 | PE12 | PE13 | PE14 | PE15 | PB10 | PB11 | PB12 | PB13 | PB14 |
| CTL | 15 | 14 | 13 | 12 | 11 | 10 | 9 | 8 | 7 | 6 | 5 | 4 | 3 | 2 | 1 | 0 |

- **DATA0–15 = PORT16–31** = PD10–PD15, PF0–PF2, PC6–PC9, PA13–PA15.
- **DATA16–31 = PORT32–47** = PC10–PC12, PD0–PD7, PF3–PF5, PE0, PE1.
- PORT_RM = 1/2 only move PORT0–7: RM Table 9-33.
- **CTLn = PORT(15−n)** ✓. WCH's default roles: CS# = PORT15, WR# = 14, OE# = 13, RD# = 12, EOP# = 8,
  SEL0/1 = 3/4; status outputs AF# = 5, AE# = 7, WRNF = 9, RDNE = 11 (L).

---

## 3. Memory map

| Address | Content |
|---|---|
| 0x40038000–0x4003812F | 76 config registers (§4) |
| 0x40038180–0x400381FC | LUT[0..31], 16-bit transition functions ✓ |
| 0x4003A000 + 16·n | **left** descriptor of state n (3 words; word 3 absent) ✓ |
| 0x4003B000 + 16·n | **right** descriptor of state n ✓ |
| 0x40039000 + 0x40·s | DMA socket s (§8) ✓ |
| n = 0…255 states | ✓ |
| 0x40038000–0x400381FF | repeats every 0x200 bytes ✓ |

---

## 4. Config registers (offset from 0x40038000)

The writable masks were measured ✓. WCH publishes no register names; unmarked names and fields are not
verified (see the evidence marks); ✓ and L mark what was measured or found in WCH's library.
Writable bits of unknown meaning: UHSIF_CONFIG bit 29 (reset = 1) and WAVEFORM_CTRL_STAT bit 12.
THREAD_CONFIG bit 30 is the line direction (L). UHSIF_CONFIG bit 9 always reads 0.

| Off | Name | Writable | Key fields |
|---|---|---|---|
| 000 | UHSIF_CONFIG | E008BDFF | 31 ENABLE, 30 PP_MODE, 19 A7OVERRIDE, 15 THREAD_IN_STATE, 13/12/11 DATA/CTRL/ADDR_COMP_TOGGLE, 10 ENDIAN, 8 SYNC, 7 DOUT_POP_EN, 6 DDR_MODE (**no effect** ✓), 5 CLK_OUT, **4 CLK_SOURCE (1 internal ✓, 0 CLK pin ✓)**, **3 CLK_INVERT (falling edge ✓)**, 2/1/0 DATA/ADDR/CTRL_COMP_ENABLE; 29 ? (reset 1, meaning unknown) |
| 004 | BUS_CONFIG | FFFFFFFF | 3:2 BUS_WIDTH 8/16/24/32 ✓, 1:0 PIN_COUNT, 8:5 ADR_CTRL (CTL15… become address), presence bits 9–17 |
| 008 | BUS_CONFIG2 | 1F1F1F07 | 2:0 STATE_FROM_CTRL, 28:24/20:16/12:8 λ for state bits 7/6/5 (§5.4) |
| 00C | AD_CONFIG | 000F03FF | 1:0 DQ_OEN_CFG 0 out / 1 in / 2 per state: α0 drives ✓ (§7); 3:2 A_OEN_CFG; 5:4 AIN_SELECT; 7:6 AOUT_SELECT; 8 DOUT_SELECT (1 = data counter drives DQ ✓); 9 AIN_DATA; 17:16 ADDRESS_THREAD; 19:18 DATA_THREAD |
| 010 | STATUS | RO | 0 DONE, 1 INTR (β18 ✓), 2 SWITCH_TIMEOUT, 4 ADDR_CNT_HIT ✓, 5 DATA_CNT_HIT ✓, 6 CTRL_CNT_HIT ✓, 7–9 ADDR/DATA/CTRL_COMP_HIT, 31:24 INTERRUPT_STATE ✓ |
| 014 | INTR | W1C | same bits as STATUS; 11–14 line 0–3 buffer event (L, ✓) |
| 018 | INTR_MASK | 00FF7FFF | |
| 024 | CTRL_BUS_DIRECTION | FFFFFFFF | 2 bits per CTL; 0 = input ✓, 1 = output ✓ |
| 028/02C/030 | CTRL_BUS_DEFAULT / POLARITY / TOGGLE | 0000FFFF | per CTL |
| 034–070 | CTRL_BUS_SELECT[0..15] | 1F | source of CTL n output: 0–3 α0–3 ✓, 8–11 β0–3 ✓, 16–19 thread 0–3 empty/full ✓, 20–23 thread 0–3 partial ✓, 24/25 current thread, 27–31 logic 0 |
| 074 | CTRL_COUNT_CONFIG | FF | 0 ENABLE, 1 UP, 2 RELOAD, 3 SW_RESET, 7:4 CONNECT |
| 078/07C | CTRL_COUNT_RESET / LIMIT | FFFF | |
| 080 | ADDR_COUNT_CONFIG | FF0F | 0 ENABLE, 1 RELOAD, 2 SW_RESET, 3 UP, 15:8 INCREMENT |
| 084/088 | ADDR_COUNT_RESET / LIMIT | FFFFFFFF | |
| 08C/090 | STATE_COUNT_CONFIG (3) / LIMIT (FFFF) | | 0 ENABLE, 1 SW_RESET |
| 094 | DATA_COUNT_CONFIG | FF0F | as ADDR (verified as 0x109 = enable, up, +1) ✓ |
| 098/09C | DATA_COUNT_RESET / LIMIT | FFFFFFFF | |
| 0A0/0A4 | CTRL_COMP_VALUE / MASK | FFFF | → λ21 ✓ |
| 0A8/0AC | DATA_COMP_VALUE / MASK | FFFFFFFF | → λ23 ✓ |
| 0B0/0B4 | ADDR_COMP_VALUE / MASK | FFFFFFFF | → λ22 ? |
| 0B8 | DATA_CTRL | | |
| 0BC–0C8 | INGRESS_DATA[0..3] | RO | |
| 0CC–0D8 | EGRESS_DATA[0..3] | FFFFFFFF | not the DR_DATA source with DOUT_SELECT=0 ✓ |
| 0DC–0E8 / 0EC–0F8 | INGRESS / EGRESS_ADDRESS[0..3] | RO / FFFFFFFF | |
| 0FC–108 | THREAD_CONFIG[0..3] | FFFF0F9F | 31 ENABLE, 29:16 WATERMARK, 11:8 BURST (log2), 7 WM_CFG, 4:0 THREAD_SOCK; 30 DIRECTION (L) |
| 10C/110/114 | LAMBDA / ALPHA / BETA_STAT | RO | live values (λ only update while clocked) ✓ |
| 118 | WAVEFORM_CTRL_STAT | 00FF1803 | 31:24 CURRENT_STATE, 23:16 ALPHA_INIT, 11 CPU_LAMBDA (= λ30 ✓), 10:8 ENGINE_STAT (3 = running), 1 PAUSE, 0 WAVEFORM_VALID; 12 ? (meaning unknown) |
| 11C | WAVEFORM_SWITCH | FFFFFF3F | 31:24 DONE_STATE, 23:16 DESTINATION_STATE, 15:8 TERMINAL_STATE, 5:3 TIMEOUT_MODE, 2 SWITCH_NOW, 1 DONE_ENABLE, 0 go; 7/6 status |
| 120 | WAVEFORM_SWITCH_TIMEOUT | FFFFFFFF | |
| 12C | BETA_DEASSERT | FFFFFFFF | per β: honour the descriptor's BETA_DEASSERT |

---

## 5. State machine

### 5.1 Descriptor (96 bits = 3 words, left and right per state)
| Bits | Field |
|---|---|
| 7:0 | NEXT_STATE |
| 12:8, 17:13, 22:18, 27:23 | inputs A–D (λ numbers; 28 = constant 1 = "unused") |
| 32:28 | f0: LUT index, left-edge condition |
| 37:33 | f1: LUT index, right-edge condition |
| 45:38 / 53:46 | α outputs, left / right |
| 85:54 | β[31:0] actions |
| 93:86 | REPEAT_COUNT |
| 94 | BETA_DEASSERT (assert β for 1 clock only) |
| 95 | VALID |

Word view: w0 = bits 31:0, w1 = 63:32 (β0–9 at w1[31:22]), w2 = 95:64 (β10–31 at w2[21:0]).

### 5.2 Semantics ✓
- The descriptor stored at state S is the **edge leaving S**. NEXT_STATE is the target. **β, REPEAT_COUNT,
  inputs and f0/f1 describe the state being entered** (its actions and its own exit conditions).
- **α timing:** the α values in the edge entering T are applied **when T is left** (αL via its left edge,
  αR via its right edge), so they are visible in the *following* state.
- Exit order: the left edge if f0(A,B,C,D), else the right edge if f1(A,B,C,D), else stay.
- LUT: bit X = result for (D,C,B,A) = X. Examples: 0xAAAA = A, 0x5555 = ¬A, 0x8888 = A·B, 0x8080 = A·B·C,
  0xFFFF = true, 0x0000 = false.
- **Transitions cost no clock.** A state lasts **REPEAT_COUNT + 1** clocks. IN_DATA samples once per clock.
- The start state is entered via WAVEFORM_SWITCH / the library, so nothing in the tables enters it.

### 5.3 Library program storage (L)
`UHSIF_Cfg` writes 256 slots from `Wavedata[Position[slot]]` (24-byte entry = left 12 B + right 12 B).
The Position table de-duplicates identical states.

### 5.4 Banked states (BUS_CONFIG2.STATE_FROM_CTRL = 1/2/3)
State bits 7 (6, 5) come live from the λ chosen in STATE7 (6, 5). NEXT_STATE then only sets the low bits.
WCH's slave program uses bit 7 ← λ1, bit 6 ← λ7, which gives 4 banks of 64 states.

---

## 6. Inputs (λ) ✓

| λ | Signal |
|---|---|
| 0–15 | CTL0–15 = UHSIF_PORT(15−n), same polarity (CTRL_BUS_POLARITY = 0); pins set as outputs in CTRL_BUS_DIRECTION read back the UHSIF's own output |
| 16, 17 | not observed (state counter ?) |
| 18 / 19 / 20 | CTRL / ADDR / DATA counter at limit |
| 21 / 22 / 23 | CTRL / ADDR (?) / DATA comparator match |
| 24 | DMA watermark (thread 0); with watermark 1 and WM_CFG 1 it is practically always 1 |
| 25, 26 | DMA ready (buffer available) |
| 27 | DMA not ready (all buffers full) |
| 28 | constant 1 |
| 29 | set by β30 |
| 30 | CPU_LAMBDA (WAVEFORM_CTRL_STAT bit 11) |
| 31 | constant 1 (meaning unknown) |

## 7. Actions (β) and outputs (α)

| β | Action | |
|---|---|---|
| 0–3 | user outputs (route via CTRL_BUS_SELECT 8–11) | ✓ |
| 4, 5 | **line select**: with UHSIF_CONFIG.THREAD_IN_STATE (set in all our programs), the state's DMA line = β4 + 2·β5, for DR_DATA, IN_DATA and the line's flags (λ24–27). An earlier observation, "β4/5 suppress IN_DATA and switch the DMA flags", is IN_DATA going to another line | ✓ |
| 6 | **DR_DATA**: drive data from the DMA socket | ✓ |
| 7 | **IN_DATA**: sample the data bus into the socket | ✓ |
| 12 / 14 / 16 | COUNT_CTRL / COUNT_ADDR / COUNT_DATA | ✓ |
| 13 / 15 / 17 | LD_CTRL / LD_ADDR / LD_DATA_COUNT (reset to the RESET value) | ✓ |
| 18 | **INTR_CPU** (STATUS.INTERRUPT_STATE = current state) | ✓ |
| 29 | **COMMIT**: hand the (partial) buffer to the consumer | ✓ |
| 30 | packet-end event (sets λ29, INTR bit 11, socket interrupt); every clock it throttles the stream | ✓ effect, ? name |
| 8–11, 19–28, 31 | no visible effect in capture, packet or output tests | open |

- **Two β18 states close together** ✓: there is one interrupt bit (STATUS/INTR bit 1) and one
  INTERRUPT_STATE, so a second β18 state overwrites the first until the CPU has handled it. Measured with
  states A and B, each with β18, once per buffer, and the driver's handler (clears the bit, then reads
  INTERRUPT_STATE); CPU otherwise idle, SYSCLK 400 MHz:

  | A→B | 100 MHz clock (10–160 ns tested) | 50 MHz clock (100–180 ns tested) |
  |---|---|---|
  | one interrupt, reports B (A lost) | ≤ 110 ns | not tested below 100 ns |
  | two interrupts, both report B | 120–130 ns | 100 ns |
  | A and B, correct | ≥ 140 ns | ≥ 120 ns |

  The limit is a time (the CPU's interrupt response), not a number of UHSIF clocks; it grows when the CPU is
  busy. Keep β18 states at least about 150 ns apart.
- **α0–7:** all appear in ALPHA_STAT ✓. α0–3 can be routed to CTL pins ✓.
- **α0 = data drivers on** when AD_CONFIG.DQ_OEN_CFG = 2 (`data bidir`) ✓: without α0 a DR_DATA word never
  reaches the pins; with α0 it does, also with α2 high; a state that receives with α0 set reads back the driven
  word. **α2:** no effect on the direction seen (measured 2026-12-25 with receive and send states; an earlier
  entry here said α2 = dq_oen, which was not reproduced).
- **α1 = update_dout** (§10 notes): loads the next word of the state's line; **α6:** no visible effect.
- WCH's MASTER program writes with β4 (line 1) + α0 + α1 (+ α6) and UHSIF_CONFIG.DOUT_POP_EN, and reads with
  IN_DATA on line 0.

---

## 8. DMA (sockets)

**Socket registers** (0x40039000 + 0x40·s) ✓:

| +Off | Register | Writable |
|---|---|---|
| 00 | SCK_DSCR | full |
| 04 | SCK_SIZE | full |
| 08 | SCK_COUNT | full |
| 0C | SCK_STATUS | EF2007FF |
| 10 | SCK_INTR | W1C |
| 14 | SCK_INTR_MASK | 3FF |
| 20–2C | DSCR_BUFFER / SYNC / CHAIN / SIZE | RO, active descriptor |

- **Descriptors in RAM (L):** 16-byte layout (BUFFER, SYNC, CHAIN, SIZE), 32-byte aligned. The library
  uses 8 buffers per line in a ring; the "next" pointer is stored as address ≫ 5.
- **SCK_STATUS:** 0x0C100000 = enabled and idle; 0x0C080000 = buffer complete; **0x8C000000 = enable requested
  but never reached** (happens when no UHSIF clock runs during start-up) ✓.
- **Behaviour ✓:**
  - full buffers advance automatically
  - λ25/26 drop and λ27 rises when all buffers are full
  - with COUNT_DATA + λ20 → COMMIT + LD_DATA_COUNT, packets are **limit − 6 bytes** (occasionally limit + 2)
    and the stream is gap-free
- **Watermark:** `UHSIF_Line_Cfg(..., water_mark_value)` writes THREAD_CONFIG.WATERMARK. With 0, λ24 never
  fires. WeAct uses 1.

---

## 9. WCH library (`libUHSIF.a`) behaviour

**Not needed any more:** the open driver `uhsif_prog.c` (firmware ≥ 3.0) implements everything below from
these facts ✓. This section documents the library for reference and for reading WCH/WeAct code.

**What the library does internally (disassembled, L; reimplemented and verified ✓):**
- `UHSIF_Line_Cfg`: line L, buffer i → **socket 4·i + L**; one 32-byte descriptor per socket, chained to
  itself `{buffer, sync = dir, chain = own address ≫ 5, size = size<<16 | size}`; SCK_DSCR = index | 0x06010000,
  SCK_SIZE = size, SCK_COUNT = 0; IN: SCK_STATUS |= 0x8C000000, SCK_INTR_MASK = 0xC1; OUT: |= 0x05000000,
  mask 0x180; THREAD_CONFIG[L] = (old & 0xFF7F) | wm<<16 | (IN ? bit 7 : 0) | dir<<30 | bit 31
  (**bit 30 = thread direction**); then SCK0_STATUS |= bit 31.
- `UHSIF_Start(ENABLE)`: WAVEFORM_CTRL_STAT |= VALID, WAVEFORM_SWITCH |= go; slave modes: clear ENABLE,
  **clear CLK_SOURCE**, set ENABLE; SCK0_INTR |= 0x1C1; enable IRQ 145. `DISABLE`: IRQ off, RCC reset of the
  block, clock off.
- **Interrupt:** UHSIF_INTR bit 11+L = line L buffer event (the "β30/bit 11" observation in §7 is this). The
  handler moves THREAD_CONFIG[L].THREAD_SOCK to the next buffer's socket (cur + 4, mod 32), clears
  SCK_INTR (0x80 / 0x40(+1) / 0x100), calls the line callback with SCK_COUNT. **Buffer switching is done
  by the CPU**, hence the per-buffer overhead.
- `UHSIF_Trans_Cfg` (IN re-arm): SCK_COUNT = 0, pulse SCK_STATUS bit 30, set bit 31.
- `UHSIF_GPIO_Init`: pins from tables, AFIO PCFR1, RCC clocks; buffer size fixed 16 KB.

**Output side, learned from the demo samples (✓ on hardware, logic analyzer):**
- **DR_DATA (β6) shows a word on the data pins only in the clock of a state that asserts it.** In a following state
  without DR_DATA the pins read low (a strobe raised in such a state latches zeros). Each DR_DATA clock pops exactly
  one word from the socket (buffer rates match). → Drive DR_DATA in every clock where the data must be valid and
  store the word once per such clock (e.g. twice per word for strobe low + strobe high).
- **DDR_MODE re-checked (probe firmware, internal 25 MHz clock, words per clock from the DMA buffer rate):**
  - DDR_MODE (UHSIF_CONFIG bit 6) reads back set but moves exactly 1 word per clock, output and capture, also with
    CLK_INVERT or WAVEFORM_CTRL bit 12
  - **external clock capture** (TIM1 on PA8 → PD9, 1 and 4.17 MHz, open driver, register read back):
    1.004–1.006 words per clock period with and without DDR_MODE / CLK_INVERT
  - **every writable bit** of the 76 config registers (1101) flipped with a clean restart on the external clock: none
    doubles the words per clock
  - → **no DDR on this chip**, internal or external clock, under any configuration bit
  - side result: bus width 24 (BUS_CONFIG[3:2] = 2) captured only 0.34× the bytes of 8-bit: 24-bit mode unclear
  - **UHSIF_CONFIG bit 29 (WCH, reset value 1) halts the engine** (ENGINE_STAT 0, nothing moves): keep it 0
  - WAVEFORM_CTRL bit 12: no visible effect
- **No way to hold a data word over several clocks** (measured by buffer rate + pin sampling):
  - DR_DATA with BETA_DEASSERT (`pulse`): a word is still taken on every clock of the state, the pins show it only on
    the first clock
  - no α bit keeps the word on the pins
  - **α1 = update_dout:** with UHSIF_CONFIG.DOUT_POP_EN (bit 7) it takes a word every clock; the words appear on
    the pins only with α0 (§7), and the socket counter does not count them; without DOUT_POP_EN, α1 alone
    neither pops nor drives
  - → a value that must last K clocks needs K words in RAM.
- **Data counter:** `DATA_CNT_HIT` appears **one clock after** the count reaches the limit. Checked in the state after
  the COUNT_DATA state, limit L gives exactly L words; checked in the same self-looping state, L + 1 (use L − 1).
- **User outputs β0–3 on CTL pins:** CTRL_BUS_POLARITY bit 1 = asserted low, CTRL_BUS_DEFAULT bit 1 =
  deasserted at reset; usable as strobes / chip selects in the same clock as DR_DATA.
- Line 0 can be an OUT line (driver `line0_out`); queue buffers with `UHSIF_Trans_Cfg(0, b, len)`.
- **Several lines in one program** ✓: line 0 IN and lines 1–3 OUT ran together; each state picks its line with
  β4/β5 (§7), and each line's own data appeared on the pins. SCK_COUNT of an OUT socket counts DR_DATA words
  and shows the total when the buffer is done; an IN socket's count shows after COMMIT or when the buffer is full.
- UHSIF clock from the ETH PLL (RCC UHSIFSRC = 3, 500 MHz) gives exactly 125 MHz with ÷4.
- Examples: `examples/bus8080` (parallel bus write), `examples/logic16` (16-channel sampler).

**Learned while running WCH's three modes on the open driver (✓ on hardware):**
- **State memory is not readable by the CPU**: every slot returns the descriptor of the engine's current state
  (WAVEFORM_CTRL_STAT bits 31:24 = current state). Check a loaded program through that, not by reading back.
- **Debug pins are PB8/PB9**, shared with USB high-speed D+/D−. Firmware that enables USB HS (WCH's USB code does
  when no USB 3 host answers) makes SWD unreachable; PA13/PA14 (UHSIF data 13/14) are not debug pins.
- **Socket setup clock:** WCH loads UHSIF_CONFIG with CLK_SOURCE = 1 (internal) while setting up the sockets and
  switches to the external clock in `UHSIF_Start`. The open driver (fw ≥ 3.01) does the same: a slave's external
  clock need not run during start-up.
- Only the thread's current socket shows ENABLED (SCK_STATUS bit 20); the others stay armed (bit 31) until used.
- Master CLK output toggles on the CLK pin (checked at 6.25 MHz; the GPIO input register cannot follow 100 MHz).
- WCH's three modes were exported from `libUHSIF.a` as open data; pin modes of `UHSIF_GPIO_Init` obtained by
  running it in qemu.

| Function | Behaviour (L / ✓) |
|---|---|
| `UHSIF_GPIO_Init(mode, port_rm, clk_rm, clk_div, width)` | pins, AFIO remap; **writes RCC UHSIFDIV only in master mode** (slave: set it yourself ✓); in slave modes the CLK pin is set to input with pull-down |
| `UHSIF_Cfg()` | copies the global `UhsifRegValue[76]` (slave) or `UhsifRegValue_MASTER` into the registers, OR-ing in CLK_INVERT (`UHSIF_Para.Slave_Clk_Polarity`) and BUS_WIDTH; loads the mode's program and LUTs. **Edit `UhsifRegValue` before calling it** (as WeAct does) |
| `UHSIF_Line_Cfg(line, dir, nbuf, buf, watermark)` | builds the descriptor ring and writes THREAD_CONFIG (**overwrites WATERMARK**) |
| `UHSIF_Start(ENABLE)` | starts the engine and **rewrites UHSIF_CONFIG, forcing CLK_SOURCE = external in slave mode**. Set CLK_SOURCE / DDR afterwards |
| `UHSIF_Start(DISABLE)` | stops the engine and **gates the UHSIF clock** |
| `UHSIF_Trans_Cfg(line, buf, len)` | re-arms one buffer (receive: len = 0) |
| `UHSIF_IRQHandler` | callbacks `UHSIF_LineX_IN/OUT_Callback(count)` |

- **Built-in programs:**
  - Slave_FPGA = a synchronous slave FIFO with 2-bit address
  - Slave_SOC = a variant of it
  - MASTER = 11-state master read/write
- **WCH USB example:** the endpoint state doesn't survive a UHSIF restart; reset the chip between runs.

---

## 10. Recipes ✓

**A. Free-running capture on an external clock** (no handshake, one sample per rising edge):
1. `UHSIF_GPIO_Init(SLAVE_FPGA, 0, clk_rm, 0, width)`; set `UHSIF_Para.Slave_Clk_Polarity` (1 = falling edge).
2. Before `UHSIF_Cfg`, edit `UhsifRegValue`:
   - [0] = 0x80008100
   - [1] = 0x63
   - [2] = 0
   - [3] = 0x46
   - [10] = 0xFFFF
   - [11] = 0
   - [17], [19], [21], [23] = 0
   - [63+i] = 0x80010400 | i
   - [70] = 0
3. `UHSIF_Cfg()`, then replace the program: LUT[0] = 0, LUT[1] = 0xAAAA, clear all 256 slots, then write:
   - slot 0: `{0x1E739A01, 0x00000100, 0x80000000}`: enter state 1, wait for λ26 (DMA ready). **Required.**
   - slot 1: `{0x0E739802, 0x20000100, 0x80000000}`: enter state 2 = IN_DATA, never leave.
4. `UHSIF_Line_Cfg(0, IN, 8, buf, 1)`, then `UHSIF_Start(ENABLE)` **with the clock already running**.

**B. Internal clock (no external clock needed) ✓:** recipe A, plus write RCC_CFGR2 UHSIFDIV yourself, plus
**UHSIF_CONFIG |= 0x10 both before `UHSIF_Line_Cfg` (or the DMA sockets never enable) and after `UHSIF_Start`**
(which rewrites it).
Sample rate = UHSIF kernel clock (e.g. 400 MHz / 64 = 6.25 MHz).

**C. Fixed-size packets:** DATA_COUNT_CONFIG = 0x109 (pulse SW_RESET 0x4), LIMIT = L, then two states:
- (IN_DATA + COUNT_DATA, exit on λ20)
- (IN_DATA + COMMIT + LD_DATA_COUNT, always exit)

Result: packets of L − 6 bytes.

**D. Drive data:** AD_CONFIG DQ_OEN_CFG = 0 (or 2 with α0 set in the state), then
- DOUT_SELECT = 1: the data counter drives the pins (β16 counts)
- DOUT_SELECT = 0 + β6: data comes from the DMA socket

**Descriptor encoder (C):**

```c
w0 = next | A<<8 | B<<13 | C<<18 | D<<23 | (f0&15)<<28;
w1 = (f0>>4&1) | f1<<1 | aL<<6 | aR<<14 | (beta&0x3FF)<<22;
w2 = beta>>10 | repeat<<22 | deassert<<30 | 1u<<31;
```

---

## 11. Limits and open points

- **No both-edge capture:** DDR_MODE does nothing with an internal or external clock ✓. Workaround: an
  external latch, e.g. a 74LVC574 clocked on the falling edge feeding DATA4–7 (1.8 V I/O: all UHSIF pins are VIO18).
- Not verified: DR_ADDR on β10 or β20 (?).
- Address output (DR_ADDR) not found. β8–11, 19–28, 31, λ16/17 and λ31 unknown.
- Speed above 12.5 MHz untested (limit of the on-chip test generator).
- Socket field semantics beyond the observed values are unknown.

## 12. Tools (`tools/`) and driver (`libs/uhsif/`)

| Tool | Purpose |
|---|---|
| `uhsif_lang.py` + `UHSIF_LANGUAGE.md` | **readable language** (`.uhs`): named pins with idle level and sample edge, `send_dma_word`, `wait N`, counters and params; handles CTL/β allocation, polarity, repeat, counter offset; warns on data not driven at a sample edge. The build runs it automatically. |
| `uhsif_sim.py` | **simulator**: runs compiled tables per clock with the measured behaviour; text/VCD/HTML waveforms, SPI/UART decode, `--param`, `--in`; DMA lines 0–3 and α0 drive (`--line`, `--rx`) |
| `uhsif_dis.py --uhs` / `uhsif_decomp.py` | **decompiler**: tables → `.uhs`, verified by recompiling (identical tables or same behaviour), also for WCH's programs in `libUHSIF.a` |
| `uhsif_dis.py` | disassemble programs from `libUHSIF.a`, headers or raw images (`--dot`, `--json`); decodes registers incl. WCH bits and warns about the pitfalls in §8–11 |
| `uhsif_asm.py` | back end of the language (tables, descriptors, register image, header) |
| `libs/uhsif/uhsif_prog.c/.h` | **open driver, no WCH library**: `uhsif_prog_start_lines()` / `uhsif_prog_start()` (block reset, pins, registers, program, DMA sockets of lines 0–3, start), `UHSIF_IRQHandler`, `UHSIF_Trans_Cfg` (WCH-compatible re-arm), `uhsif_clock_find/set`, `uhsif_param_set`, `uhsif_out_loop_start`, `UhsifStatus`; includes the generated `uhsif_state_machine.h` (API: `libs/uhsif/README.md`) |

## I/O voltage (measured/read 2026-12-24)
- All UHSIF pins (PA13-15, PB0-1, PB10-14, PC0-3, PC6-12, PD0-7, PD9-15, PE0-1, PE7-15, PF0-5, PF11-14) are in the **VIO18** bank (datasheet 1.4.45).
- PB0 / PB1 are UHSIF_PORT3 / PORT4 with remap 2 or 3, PORT6 / PORT7 with remap 1 (datasheet pin table; the suffix is the AFIO_PCFR1 value).
- VIO18 = **1.8 V by default** on the eval board: PWR_CTLR = 0 (VIO_SW_CR = 0, XO strap floating = 1.8 V); schematic rail "VIO_1.8".
- Logic analyzer threshold: ~0.7 V gave the cleanest capture on the DSLogic Basic (0.9 V = half swing also works).
