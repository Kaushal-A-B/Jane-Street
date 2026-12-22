# Do the tests notice a broken chip? Mutation testing

A test suite that has never failed proves little. `tools/mutate.py` breaks the RTL one small way at a time and
counts how many broken versions the suite catches.

```
SIGROK_PREFIX=... tools/mutate.py --count 40 --seed 1 --jobs 3 --out mutation.json
tools/mutate.py --retest mutation.json        # run the survivors again after adding tests
```

A mutant is one changed token on one line of `src/pw_core.v`, `src/pw_host.v` or `src/pw_mem.v`: `==` and `!=` swapped, `&&`
and `||` swapped, `&` and `|` swapped, `+` and `-` swapped, `<` and `>=` swapped, an inversion dropped, a ternary condition
negated, a constant bit flipped. The mutants are drawn at random (a seed fixes the draw) from the synthesisable lines, not from
comments, declarations or simulation-only code. Each must compile; the tool first runs the unmodified design to be sure the
first stage passes (without that check, a broken harness kills every mutant and looks like a perfect score, which is what the first
version of this tool did). The mutant then goes through five stages, fastest first, and the first failing test kills it: the
core tests, memory, serial unit, the full core suite, the protocol suite.

## First campaign: 40 mutants, seed 1

33 were caught (82%). Seven survived. Reading them:

| Survivor | What it was | What was done |
|---|---|---|
| `pw_core.v` host reset sets `rx_eop` | nothing read the serial flags after a host reset of a thread | new test: SUS is 0 after `PCRST` |
| `pw_core.v` reset sets `rx_err` | nothing read the serial flags right after the chip reset | new test: SUS and TSTAT are 0 after reset |
| `pw_core.v` writing a 1 to SUS bit 4 sets the error flag instead of clearing it | nothing cleared the error flag | new test: the flag is set by a stuffing error and cleared by writing a 1 |
| `pw_core.v` TCFG write reloads the bit clock's phase when the clock is already running | nothing rewrote TCFG while the clock ran | new test: the tick grid stays exact across a TCFG rewrite |
| `pw_host.v` command strobe condition `&&` to `||` | equivalent: the count is 32 only in the cycle the chip select rises | none, no behaviour differs |
| `pw_core.v` host page register condition | dead logic: the page register (`RAMP`) has had no effect since the data memory became one 256-word SRAM | none |
| `pw_mem.v` tie of the SRAM macro's BIST clock | equivalent: BIST is disabled | none |

The four test gaps are the real result: before this, a wrong reset value or a wrong flag-clear in the serial unit would not
have failed any test. After the new tests those four mutants are caught: **37 of 40 (92%), and the other three are
equivalent or dead logic**.

## Second campaign: 30 mutants, seed 2

26 were caught (86%). Four survived. Reading them:

| Survivor | What it was | What was done |
|---|---|---|
| `pw_core.v` host command clears the late flag | `h_late = cmd_pulse \| (cmd == H_CLRLATE) & ...`: every host command cleared every thread's late flag. The old late-flag test hid it, because its thread kept running and set the flag again at once | new test: a thread that goes late once and stops its own bit clock keeps the flag through a STAT read, another host command and CLRLATE for other threads, and loses it only to its own CLRLATE |
| `pw_core.v` transmitter sets TOE's bit to 0 | the transmitter switches its pin's output enable on in `POE` and `TOE`; a later `TOUT` write copies `TOE` into `POE` at the next tick, which released the pin. No test wrote `TOUT` after sending | new test: the pin stays driven after a `TOUT` write that follows a transmission |
| `pw_core.v` reset value of the transmit level | equivalent: the level is read only while the transmitter is active, and it is written in the same cycle it becomes active | none |
| `pw_core.v` reset value of the host RAM read strobe | judged equivalent by reading: a one-clock level on a strobe that nothing is waiting for in the cycle after reset (not proven) | none |

After the two new tests those two are caught: **28 of 30 (93%)**, and the other two are equivalent. One of the 26 was caught only because the mutant did not finish: it turned `i = i + 1` in a loop into `i = i - 1`, the simulation never
ended, and its memory grew until the 3 GB cap the tool now gives each mutant stopped it. A runaway mutant of this kind, not proven to be
this one, is the likely cause of three out-of-memory kills of the machine we build on during the first runs of this tool, before it had
the cap (it now also writes no waveform file). It is counted as caught: a design whose tests never finish is a broken design.

Across both campaigns: 70 mutants, 59 caught at first, six real test gaps found and closed, and the rest equivalent or dead logic.

## What this does not show

Mutation testing measures the tests against small edits of the RTL, not against every possible bug, and it ran
on the RTL simulation, not on the netlist. Equivalent mutants are judged by reading the line. The formal proofs
(`formal/`) cover thread isolation and pin timing separately.
