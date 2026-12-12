# tdm_audio blind test notes

**Verdict: works (with a speed limit, see below).** sigrok's `tdm_audio` decoder returns exactly the samples that the host put
in data memory, slot by slot and frame by frame, for 4-slot and 8-slot frames, over two bursts with different data each.

## Effort
- About 17 tool calls in total (reading the docs and decoder, 5 firmware revisions to tighten the timing, check.py, notes).
- Attempts: the first firmware passed sigrok on the first run of check.py. The revisions were all about timing: the first
  version was certified at a 28-clock tick, the final one at 24 clocks (nominal tick used: 25, see below).

## What the firmware does (blind/tdm_audio/firmware.pws)
- P1 = BCLK, P2 = FSYNC, P3 = SD; 16-bit slots, MSB first, NCH slots per frame (`-D NCH=..`), early frame sync (FSYNC is
  high for one BCLK, during the last bit of the previous frame), SD changes while BCLK is low, valid on the rising edge.
- Data memory holds the samples (frame-major from word 0); the mailbox word is the number of frames. A burst is a lead-in BCLK
  with FSYNC high, N back-to-back frames (BCLK never gaps), one idle BCLK with FSYNC low, then BCLK stays low.
- Bit-banged by one thread: two `TOUT` writes and two `sync` per bit. Program size: 86 words of the 160 (same for NCH=4 and 8).

## Timing certification
The program needs at least 24 clocks between ticks (the worst window between two `sync`s is 6 instruction slots; 22 or less is rejected).
`step_defs(24)` gives a STEP whose guaranteed minimum spacing is 23, so the nominal tick used in check.py is 25 clocks
(STEP_LO=15729, STEP_HI=10, guaranteed spacing 24):

    python3 tools/pwasm.py blind/tdm_audio/firmware.pws -D STEP_LO=15729 -D STEP_HI=10 -D NCH=8 --check
    -> late flag: PROVEN   timed writes: PROVEN   => CERTIFIED       (same for NCH=4; also with --tick 24 and a STEP that gives 24)

check.py also reads the late flags back after each case: clear.

## Speed limit (the honest part)
One tick is half a BCLK, 25 clocks, so BCLK = 50 clocks per bit: 1.2 MHz at 60 MHz (1.0 MHz at 50 MHz). With 16-bit slots
that is an 18.75 kHz frame rate for 4 slots, 9.4 kHz for 8 slots (60 MHz). A real 48 kHz x 8 x 16 bit link (6.1 MHz BCLK) is not
reachable by bit-banging, and neither is 48 kHz x 2 x 16 bit (1.5 MHz) at 60 MHz. The serial unit cannot help directly: it shifts
one bit per tick on one pin, and BCLK needs a toggle every tick plus the data and FSYNC pins, so the clock has to come from
software. (A two-thread design, one thread's serial unit sending the data and another sending a 0101 pattern for BCLK with
aligned ticks, could go faster; I did not try it.) The decoder does not care about the rate, so the check decodes at rate=60 MHz.

## What was hard
- The decoder only looks at FSYNC on BCLK edges and throws away the data bit sampled on the edge where FSYNC first reads high,
  so the frame sync must be early (as in I2S) and FSYNC has to be seen low again before the next burst: hence the idle BCLK at the end.
- The per-slot bookkeeping (next sample from memory, reload counters, FSYNC) did not fit between two ticks at the tightest rate, so
  it is spread over spare slots in the bit loop. The decoder's `channels` option is unused in its source; slot numbers are counted from 1 and
  the annotation row wraps at 8, so the check parses "Channel N: value" and compares N too.
- No hardware limit other than speed: pins, memory (256 words = up to 64 frames of 4 slots, 32 of 8) and instructions were enough.
- No RTL run was done, only the Python model (as the task states).
