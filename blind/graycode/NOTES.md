# graycode: quadrature / Gray-code rotary encoder simulator

**Verdict: works, with one limit that is the decoder's, not the chip's: sigrok's `graycode` has no index input, so the index pulse
is generated on the pins and checked on the pins, but sigrok cannot report it.**

Run: `cd /srv/asic-comp/blind/graycode && SIGROK_PREFIX=/tmp/sigrok/root python3 check.py` (about 45 s, prints PASS).

## What it does

`firmware.pws` (new, **49 words**, thread 0) plays an incremental encoder: A = P0, B = P1, index Z = P2. Mailbox, three words per
move: ticks per edge (the speed), number of edges, flags (bit 0 = backward). The firmware keeps a 16-bit position; A/B are
`gray(pos & 3)` and Z is high in the states where `pos` is a multiple of 32 (ZMASK+1, a power of two; one revolution = 32 edges =
8 cycles). Timing uses the tick (64 clocks); every output change is a timed `TOUT` write, so edge spacing is exactly
`ticks x 64` clocks.

The check runs five moves in one run at two speeds on the 60 MHz demo clock: +50 and -20 edges at 600 ticks per edge (0.64 ms per edge,
2.93 krpm), +45 and -70 at 150 ticks (0.16 ms, 11.7 krpm), -18 at 600 again, then one flush edge. Net position -13 edges (-0.406 turn),
range -13..+75, seven index pulses on the way. Expected positions, Gray codes, index levels, directions, turns and speeds are
computed in `check.py`.

sigrok (`graycode`, A -> d0, B -> d1, option `edges=32`, `avg_period=4`) must give, and does:
- phase row: every Gray-decoded phase (0..3) in order (204 of them);
- count row: 0, 1, ..., 75, ..., -13: every edge's count, ending at the net -13;
- increment row: direction runs +1, -1, +1, -1 (the decoder merges equal neighbours, so moves 4 and 5, both backward, are one run);
- turns row (count // 32): +0, +1, +0, +1, +2, +1, +0;
- interval, rpm and average rows against the intended speed (198 in-move intervals within 1.1 %, which is the decoder's 3-digit
  rounding) and against the pin edge times; slow and fast move read 2.93 and 11.70 krpm.
On the pins (trace) the check asserts: A/B change one at a time in Gray order, 204 edges, Z at the intended states, in-move spacing
exactly ticks x 64 clocks, `late` flag 0. Two mutations of the firmware (Gray shift, index mask) make the check fail.

## Findings about the decoder (read from pd.py and observed)

1. **No index/Z input.** The channels are `d0..d7`, all optional, and together they are ONE Gray code of `n` bits (`ENCODER_STEPS = 1 << n`).
   A third wire would be the high Gray bit: the check wires Z to d2 and shows the count goes wrong (final count 0, not -13). So the task's
   "A, B and optionally an index pulse" does not exist in this decoder; Z is checked on the pins only, and sigrok is not claimed
   to report it.
2. **Channel auto-mapping bites.** With `-P graycode` and no `dN=` mapping, sigrok-cli also mapped a third (always low) input, the decoder
   counted in 3-bit Gray and every wrap from phase 3 to 0 was counted as -3. The check maps `d0=0:d1=1` explicitly. (A real analyser
   capture would need the same.)
3. **Every annotation is emitted one change late** (`Value.set` writes the old value when the new one arrives), and equal values are not
   emitted again. So the last count/phase is never shown, and the increment row is run-length compressed. The check therefore sends one
   extra "flush" edge after the intended last position; the count row then ends exactly at the net position (-13), and the check also
   shows that without the flush edge the row ends at -12. The flush edge is a real edge on A/B (forward), so the chip's own final position is -12; the intended net position (-13) is what sigrok reports.
4. A move of two states at once (A and B together) is "±π": the decoder counts it as 0. Not used here.
5. The `interval`/`rpm` outputs use 3 significant digits, hence the 1.1 % tolerance; the first interval of a capture starts at the capture's start, not at an edge, and is not checked.

## Hardware, timing

- Program size: **49 words** of 160. One thread; pins P0..P2 owned by thread 0.
- Timing: `python3 tools/pwasm.py blind/graycode/firmware.pws -D STEP_LO=0 -D STEP_HI=4 -D ZMASK=31 --check --tick 64` **certifies** (late flag
  PROVEN, timed writes PROVEN, tightest stretch 56 of 64 clocks, the TOUT write has 2 clocks to spare). Tick 62 and below are rejected
  (the edge step needs 14 instructions between syncs); 64 is the smallest I tried that certifies (63 not tried). So the fastest edge is one per 64 clocks
  (938 kHz edges at 60 MHz); real encoders are far slower. At the other end the speed word allows 65535 ticks per edge.
- The firmware polls with `sync` once per tick even when idle, which keeps `late` clear and the certifier happy; setup is split over
  two syncs to fit the 64-clock budget.
- Index: Z is high for one state per revolution at position 0 mod 32, in either direction, and starts high. Real encoders gate Z to a
  fixed A/B combination; here it is simply the state with that position (A = B = 0 at multiples of 32, so Z coincides with 00).
- Limits: ZMASK must be a power of two minus one and at most 255 (`andi`); the count of edges per move is 16 bits; speed is ticks per
  edge (integer), so speeds are multiples of 1.067 us; no acceleration profile in firmware (the host sends moves); it runs on the model, not replayed on the RTL here.

## Process

About 17 tool calls. Attempts: first firmware was rejected by `--check` (setup too long between two syncs); fixed by splitting the setup
with two extra `sync`s. A first check run failed on the increment row, which showed the decoder's run-length behaviour; a second
exposed the auto-mapping surprise above (phases were right, increments -3). A skip-two-states flag was written and then removed because
it would not have been decoded as an intended position.
