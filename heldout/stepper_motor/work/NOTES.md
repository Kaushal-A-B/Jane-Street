# stepper_motor on Rotor

Verdict: **works** (with the limits listed below).

- Firmware: new, `firmware.pws`, 43 words (`fw.hex` has 43 lines). STEP = P0, DIR = P1, both idle low.
- Mailbox, four words per move: step count, direction (1 = +, 0 = -), period in ticks (>= 2), period change per step (signed; gives
  ramps). One tick = 64 clocks (`step_defs(64)`). STEP is high for one tick; the period is rising edge to rising edge. DIR is placed
  one tick before the first rising edge of a move and stays put during it.
- `check.py` sends five moves (both directions, constant speed, an accelerating ramp, the minimum period of 2 ticks, a slow move) through the
  mailbox. Expected speeds and positions are computed in check.py from the payload only. sigrok `stepper_motor` is decoded twice
  (unit steps, and unit mm with steps_per_mm=80): 50 annotations each, all equal to the expected text (position goes negative on the
  reversal). Also asserts the late flag is clear and thread 0 still runs. Prints PASS.
- Mutation tests (done by hand, not kept): shifting DIR to the wrong pin and shortening the period by one tick both make check.py fail.
- Tool calls: about 10. Attempts: the firmware and check ran first time.
- What was hard: nothing in the chip; the decoder is trivial (rising edge on STEP, DIR sampled at that edge, speed = samplerate / samples
  between edges). Care needed with the decoder's output shape: the annotation over the interval after step k shows the position after step k,
  and the last step of the run has no annotation (it needs a following step). check.py models that.
- The speed between the last step of one move and the first of the next depends on how long the host waits, so check.py only
  asserts it is positive and no faster than the idle gap allows; the other 40+ annotations are exact.

## Limits
- Timing certification NOT done: `pwasm.py --check` imports `pwcheck`, which is not in tools/ (and docs/timing-check.md is absent), so it
  fails with ModuleNotFoundError. Timing was verified only by the cycle-exact simulator (`late` flag clear, edges exactly
  period*64 samples apart as decoded). By hand: the work between two `sync`s is at most 5 instructions in the step path (20 clocks),
  well inside a 64-clock tick; the wait loop is `sync; djnz`.
- Minimum period 2 ticks (STEP high one tick, low one tick); the shortest tick the 6-instruction budget allows is about 24 clocks, so the
  fastest step rate is about 1 per 48 clocks with a smaller tick (not tried; the test uses 64-clock ticks and 128 clocks per step).
- The clock is stopped between moves, so the gap between moves is set by the host, not the firmware. No limit switches, no enable pin.
- Hardware limits hit: none. Memory: 43 of 160 program words, data memory unused.
