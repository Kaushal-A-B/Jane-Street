# gpib (IEEE-488 / HPIB) on Pinwheel: notes

Verdict: **works, with limits** (talker/controller only; no listener role, no timeout, host-paced). Pins at the 16 decoder
channels all map onto real chip pads: nothing had to be dropped or shared.

## What was built
- `firmware.pws`, new, **61 words** of 160 (thread 0). A controller/talker with the full three-wire source handshake.
  Mailbox, one word per bus byte: `[7:0]` byte, `[9]` EOI with this byte, `[10]` ATN asserted (command byte). A word with bit 15 set
  is a control word (no handshake) that sets the levels of ATN (`[2]`), IFC (`[3]`) and REN (`[4]`). ATN keeps the level of the last
  word, so a controller ends its commands with a control word.
  Per byte: wait NRFD high, put the inverted byte on DIO1..8 (uio output enable on) with ATN/EOI, wait one tick (the T1 settling
  time), DAV low, wait NDAC high, hold one tick, DAV high, one more tick, data off the bus.
  The tick is only used for these three fixed delays, the clock is stopped while waiting on NRFD/NDAC (open-ended waits).
- `check.py`: two sessions through the mailbox (39 and 24 bus bytes) with different payloads: REN/IFC lines, UNL, listen/talk
  addresses, DCL SDC GET LLO GTL SPE SPD UNT, ASCII messages (`*IDN?\n`, `VOLT 1.5\r\n`, `VOLT:DC 12.5;*TRG\n`) with EOI on the last byte,
  binary bytes 00 FF 80 01 7F AA 55, a data word that drops ATN by itself. The expected sigrok annotations (hex, command mnemonic or
  ASCII text, EOI mark) are computed in the check from the GPIB command table, never in the firmware.
  A Python listener model runs on `chip.hooks` (every clock, also during host frames), drives NRFD and NDAC with random delays
  (30..700 clocks to accept, 10..1500 to be ready again), resolves the DIO lines as a pulled-up wired bus, and asserts: DAV only
  falls while NRFD is high, the data/ATN/EOI are settled at least 1.1 us (T1, 3-state) before DAV, they do not change while DAV is low,
  DAV is not released before NDAC, the bytes it accepted (with ATN and EOI as it saw them) equal what was sent. It also checks the
  IFC pulse and REN level from the pins (the decoder has these channels but never looks at them) and that the `late` flag is clear.
  Runs in about 2 s. `GPIB_TICK=N` runs it at another tick (tried 120, 66, 40).

## Pins: what the decoder needs against what the chip offers
sigrok `gpib` has 16 mandatory channels: DIO1..8, EOI, DAV, NRFD, NDAC, IFC, SRQ, ATN, REN. The chip has 8 bidirectional pads
(P8..P15), 7 push-pull outputs (P0..P6), 5 inputs (P0..P4) and the host link; the inputs and outputs are separate pads
(`ui_in[n]` and `uo_out[n]`), so P0..P2 below are used once as output and once as input.

| Channel | Chip pin | Direction |
|---|---|---|
| DIO1..DIO8 | P8..P15 (uio[0..7]) | output, enable only while a byte is on the bus (released high otherwise) |
| DAV, EOI, ATN, IFC, REN | P0, P1, P2, P3, P4 (uo[0..4]) | outputs, idle high |
| NRFD, NDAC, SRQ | P0, P1, P2 (ui[0..2]) | inputs |

That is 16 channels on 8 + 5 + 3 pads; 2 output pads (P5, P6) and 2 input pads (P3, P4) stay free. A controller that listens as well
would need DAV, EOI and ATN as inputs (P3, P4 are free, ui[2:0] would serve) and NRFD/NDAC as outputs; that is not written. Honest
caveats: all lines are active low 3.3 V logic; real GPIB is open collector / 3-state at 5 V and needs a transceiver pair (SN75160/161
class). DAV/EOI/ATN here are push-pull outputs, DIO is tri-statable. SRQ is wired to a pad but the firmware never reads it
(no serial poll). The chip only works as talker/controller.

## Hardware limits and firmware limits hit
- **Host link per byte.** Every bus byte is one mailbox word. At the host SPI rate the model uses (SCK about clock/10) the host needs
  about 1240 clocks per byte (20 us at 60 MHz, 48 kB/s) when it polls STAT; that was the limit in the check, not the chip.
  The chip's own cost per byte is about 440 clocks with the data on the bus (7 us) plus about 100 clocks to fetch the next word
  (roughly 110 kB/s at tick 120). Real GPIB 488.1 reaches up to about 1 MB/s; 250 to 500 kB/s is typical, so this is slower.
- No timeout on `wpin 0,1` / `wpin 1,1`: with no listener the firmware waits forever (a real controller times out). Host recovery
  is `PCRST`. Timeout is not possible without a running tick, which would put the wait under the timing check.
- Not done: listener role, serial/parallel poll, SRQ handling, `IFC` timing (>100 us), `REN` sequences. The host sequences everything.
- Timing is not tuned to a real 488.2 device; T1 is one tick (120 clocks = 2 us at 60 MHz, standard minimum with open collector).

## Decoder facts found (sigrok, not the chip)
- The decoder holds one item back: a byte is printed only when the next DAV falling edge comes, so the last byte of a capture is never
  printed. `sample_total` is meant to flush this but made sigrok-cli hang (no output within 100 s). The check appends a synthetic
  flush to the decoder input (10 idle samples and one DAV fall, all lines high, 2 samples), not to the chip pins. The item it saves is
  never printed, so the result has exactly the sent bytes.
- It reads all 16 pins at the falling DAV edge, data inverted (line low = 1), ATN low = command. It never reads NRFD, NDAC, IFC, SRQ,
  REN, so the handshake itself is verified by my listener model and not by sigrok.
- Address mnemonics are `L` or `T` plus the character 0x30 + n, so addresses of 10 or more print as punctuation. The check uses
  addresses below 10 and asserts it.

## Mutations (the check does fail)
Seven firmware mutations were run: data not inverted, ATN never asserted, EOI never asserted, no NRFD wait, no NDAC wait, no T1 settle
tick, DIO bits shifted: all caught (by the listener or the sigrok comparison, first one that trips). With the listener's byte
comparison bypassed, sigrok alone still fails on ATN never asserted (15 of 39 bytes differ), EOI never asserted (3 differ) and a
stuck data bit (39 differ); the unmutated firmware gives 0 differences.

## Process
- About 38 tool calls. Attempts: (1) the check had the listener only inside `b.run`, so it was blind during host frames (stat polling
  steps the chip): fixed by registering it on `chip.hooks`; (2) the listener reacted to the chip's power-on pin state (DAV low before
  the firmware had set it): fixed with an `active` flag after init; (3) `sample_total` hang: replaced with the synthetic flush.
- Hard part: finding why the handshake looked wrong (point 1). The firmware worked at the first try after assembling.

## Timing certification
`python3 tools/pwasm.py blind/gpib/firmware.pws -DSTEP_LO=8738 -DSTEP_HI=2 --check --tick 120 -o x.hex`: **CERTIFIED**,
61 words, `late` PROVEN, no timed-write checks (no TOUT used). Also certified at ticks 16 to 120 (tried 40, 32, 28, 24, 20, 16); rejected at 12 and below (3 slots between a `sync` and the next TCFG write). The open-ended waits are under a stopped clock, so
the certifier accepts them (unlike `swim`). At 120 clocks per tick the late flag stays clear in the run.
