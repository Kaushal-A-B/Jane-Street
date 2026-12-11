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

## Second campaign

A second campaign with another seed (`--seed 2`, 40 mutants) is still running at the time of writing; its numbers
are added here when it finishes. Until then the figure above is the only one.

## What this does not show

Mutation testing measures the tests against small edits of the RTL, not against every possible bug, and it ran
on the RTL simulation, not on the netlist. Equivalent mutants are judged by reading the line. The formal proofs
(`formal/`) cover thread isolation and pin timing separately.
