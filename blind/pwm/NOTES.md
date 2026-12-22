# pwm (sigrok `pwm`, pulse-width modulation: duty cycle and period of one channel)

Verdict: **works** (one limit: the PWM resolution is one tick, and a tick cannot be shorter than 42 clocks, see below).

- Firmware: `firmware.pws`, new, thread 0, **48 words** of 160. Output on P0 (`uo[0]`), idles low.
- Check: `cd /srv/asic-comp/blind/pwm && SIGROK_PREFIX=/tmp/sigrok/root python3 check.py` prints PASS (a few seconds). `--realtime` runs the same
  tables at a real 60 MHz clock (tick = 600 clocks = 10 us). `PWM_TICK=N` sets another tick; `PWM_FW=file` runs another firmware (for mutations).
- Tool calls used: about 20. Attempts: the first assembly failed because a label named `hi` clashes with the assembler's `hi()` helper; the certifier
  rejected the first version at tick 44 for a mailbox-overwrite hazard (fixed by waiting for MBXS bit 1 before replying); the first run-4 table broke the
  firmware's own contract (duty = period) and the run hung, so check.py now asserts the contract; the realtime run needed a 1 ppm tolerance on the tick grid.

## What the firmware does
The payload is a table in data memory (2 words per PWM period: length in ticks, ticks high), written by the host with `ram_write`, plus one mailbox
word, the number of entries (1..128). The firmware plays the entries back to back, every edge made by timed `TOUT` writes on the tick grid, so the
duty cycle and the period can change from period to period (servo sweep, DAC ramp, frequency sweep). It then makes one extra rising edge held for one
tick (a closing edge), drops the line, stops the tick clock and replies 0 in the mailbox. Contract: period >= 2, 1 <= high <= period-1, counts up to 65535
ticks. Nothing outside the table and the entry count comes from the host, and the firmware computes no expected values.

## Why the closing pulse
sigrok's `pwm` decoder works edge to edge: it starts at the first active edge and reports a period only when it sees the *next* active edge (it reads two
more edges per report). So the last PWM period of any capture is only reported if one more rising edge follows it. A real PWM line is continuous, so
this is the capture's problem, not the signal's; the firmware makes the edge explicitly and check.py's expectations include it.

## What the check asserts (151 periods in four runs, each decoded twice)
- Run 1: 1 kHz (100 ticks of 10 us) with duty 50, 25, 75, 10, 90, 1 and 99 %. Run 2: a 50 Hz servo sweep (20 ms, 1.0 to 2.0 ms pulse and back). Run 3: a frequency sweep,
  periods 2, 3, 6, 12, 30, 60, 300, 999 and 7 ticks (50 kHz down to 100 Hz), duty 1/2, 1/3 and 3/7. Run 4: the longest table that fits, 128 entries (a ramp, 1.56 to 98.4 %).
- Independent of sigrok: every edge on P0 sits on the tick grid (whole number of ticks, +-1 clock, +-1 ppm for the rounded step) and the pulse widths
  equal the table's, in ticks.
- sigrok `pwm` with `polarity=active-high` must give, for every entry, the duty cycle (`'%f%%'`, compared to 0.01 %) and the period (compared at the decoder's
  one-decimal resolution) of the table (duty = high/period, period = ticks * 10 us). With `polarity=active-low` the same pins must decode as the model of the
  decoder's definition (fall to fall; duty = the low time): expected values are worked out in check.py from the table, not read back from the firmware.
- The bench's late flag is clear. A negative control (one duty tick different in the expectation) is rejected. Mutations of the firmware (high count
  off by two: the firmware never finishes, caught by the missing reply; low count computed with `add` instead of `sub`: the pin-width check fails) are caught.

## Timing
`python3 tools/pwasm.py blind/pwm/firmware.pws -D STEP_LO=0 -D STEP_HI=2 --check --tick N` (the STEP defs only make it assemble; the tick is declared):
**certified for N >= 42** (late flag and timed writes proven, both mailbox hazards proven); rejected at 41 (a timed write after a one-tick low phase is
not proven to land in time), rejected at 36 and below (the 10-slot path from the falling edge to the next period's rising edge needs 40 clocks).
The model run passes at tick 40 too (the certifier is conservative there) and fails at 36; the claim made here is only the certified range, N >= 42.
Check runs at tick 48 (fast) and 600 (real 60 MHz, 10 us per tick).

## Hardware limits and honest remarks
- Resolution is one tick, so with a tick of 42 clocks at 60 MHz (0.7 us) a period of N ticks has N levels of duty; a 1 kHz PWM gets about 1400 levels,
  a 20 kHz PWM about 70, a 100 kHz PWM about 14. A true hardware PWM would have a counter and compare at the system clock; here the minimum pulse or gap is 42 clocks.
- One output pin per table (P0 here); other pins/threads could run their own copies (each thread has its own tick).
- Table: 128 entries at most (256 data words), periods at most 65535 ticks (16-bit registers); a longer or repeating pattern needs the host to refill the memory.
- The PWM is exact on the tick grid, but the tick itself is 2^24/STEP with STEP rounded: a drift of about 1 ppm (1 clock in 1.1 million) is visible in the realtime run.

## Decoder (sigrok `pwm`) observations
- It never reports the last period unless one more same-polarity edge follows; the first edge of the capture is taken as the start of a period, so any
  idle time before the first edge is ignored but any idle time between two bursts is reported as one very long, bogus period.
- 0 % and 100 % duty (no edges) cannot be seen at all, so the firmware's contract excludes them.
- Active-low polarity measures the low time as the "duty cycle" but still reports it as a percentage of a fall-to-fall period; with changing duty the period of an
  entry is low(i)+high(i+1), not the table's period, which check.py models explicitly.
- Binary output (`raw`: the ratio as one byte) and the "Average" meta output exist; they are not used in the check. Annotation output is unusable for
  frequency (only a period string with one decimal, in s / ms / us / ns).
- No crash found; no patched copy needed.
