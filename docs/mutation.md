# Do the tests notice a broken chip? Mutation testing

A test suite that has never failed proves little. `tools/mutate.py` breaks the RTL one small way at a time and
counts how many broken versions the suite catches.

```
SIGROK_PREFIX=... tools/mutate.py --count 60 --seed 3 --jobs 1 --out docs/mutation_data/campaign3.json
tools/mutate.py --retest docs/mutation_data/campaign3.json   # run the survivors again after adding tests
tools/mutate.py --selftest                                   # checks of the harness itself, with a fake simulator
```

A mutant is one changed token (or one removed statement) on one line of `src/pw_core.v`, `src/pw_host.v` or `src/pw_mem.v`. The
operators are the 15 token swaps of the first version (`==` and `!=`, `&&` and `||`, `&` and `|`, `+` and `-`, `<` and `>=`,
an inversion dropped, a ternary condition negated, a constant bit flipped) and 12 more, added for the third campaign:

| Operator | What it does |
|---|---|
| `delete-nba` | removes a nonblocking assignment `reg <= value;` (an `if` in front of it keeps an empty body) |
| `stuck-at-0`, `stuck-at-1` | the value a register is given is replaced by all zeros or all ones |
| `case-label` | a case item is changed: a named constant (`CSR_`, `OP_`, `H_`) to the next one of its family, a number by one |
| `const-ref` | `== CSR_X` or `!= OP_X` compares with the next constant of the family |
| `slice-msb-1` | `x[7:0]` becomes `x[6:0]` |
| `bitsel+1` | `x[3]` becomes `x[4]` |
| `cmpconst+1`, `cmpconst-1` | the number a comparison uses changes by one (modulo its width) |
| `lt-le`, `gt-ge`, `ge-gt` | the boundary of a comparison moves: `<` to `<=`, `>` to `>=`, `>=` to `>` |

Lines of the form `wire [n:0] x = expr;` are logic and are mutated too (the first version skipped them). `--ops basic` draws only from
the first 15 operators and the first version's line filter. The mutants are drawn at random (a seed fixes the draw) from the
synthesisable lines, not from comments, declarations or simulation-only code. Each must compile; the tool first runs the unmodified design,
under the same 3 GB memory cap as every mutant, to be sure the first stage passes (without that check, a broken harness kills every
mutant and looks like a perfect score, which is what the first version of this tool did). The mutant then goes through five stages,
fastest first, and the first failing test kills it: the core tests, memory, serial unit, the full core suite, the protocol suite.

There are three outcomes. A mutant is **killed** when a test fails, or when a stage runs into its time limit (the mutant loops). It
**survived** when all five stages ran to the end and passed. It **did not finish** when a stage ended without a usable result file and
without hitting its time limit (simulator crash, the memory cap, make failing, a result file with no test in it): that says nothing about
the tests and is never counted as a kill. Until the third campaign such a mutant was recorded as killed, the control run did not have the
memory cap, and the result file of the previous stage was not removed, so a stage that crashed could even have counted as passed. The
`--selftest` option drives the stage logic with a fake `make` (crash, crash in the second stage, empty result file, failing test, hang,
passing) and checks that each is classified as above and that a control run with a broken `make` is reported as FAIL.

## First and second campaign: what can and cannot be checked

The raw results of these two campaigns were not kept: the repository's `mutation.json` is a four-entry retest of survivors, not
either campaign. The RTL and the tool have changed since (the candidate pool is not the same, so the seeds no longer draw the same
mutants), so the numbers below are the maintainer's record, not something a reader can audit or regenerate. In both, survivors were
called equivalent or dead by reading the line; none was proved. The control run of that version of the tool had no memory cap, and a
mutant whose simulation did not finish was counted as killed (one in the second campaign is known to be of that kind, see below).
Read the two sections as history. The third campaign is the one with archived data (`docs/mutation_data/`), run after all the changes.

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

Across the first two campaigns: 70 mutants, 59 caught at first, six real test gaps found and closed, and the rest equivalent or dead logic.

## Third campaign (fresh seed, current RTL, nothing adapted afterwards)

Run on the RTL of git commit `9ed6333` (sha256 of the sources in `docs/mutation_data/README.md`), with the tests as they stood, seed 3,
60 mutants, all 27 operators, the memory cap on every simulation including the control run (which passed all five stages, 53 tests).
Nothing was added to the tests or the RTL because of these results: this is the unadapted score. The draw
(`tools/mutate.py --list --count 60 --seed 3`) has 14 `delete-nba`, 11 `stuck-at-0/1`, 5 `case-label`, 3 `const-ref`, 2 `slice-msb-1`,
1 `bitsel+1`, 1 `lt-le` and 23 of the old token swaps. `cmpconst+1`, `cmpconst-1`, `gt-ge` and `ge-gt` (38 of the 1310 candidates)
were not drawn, so they are not measured. Raw data, command lines and checksums: `docs/mutation_data/`.

**Unadapted score: 50 of 60 mutants killed (83.3%; 95% interval about 72% to 91%), 10 survived, 0 did not finish.** This is lower than
the 92 to 93% of the first two campaigns, which was measured after tests were added for the survivors. One survivor is proved equivalent,
so the score of the tests on mutants that change behaviour is 50 of 59 (84.7%); the other nine are not proved equivalent.

| Operators | Killed |
|---|---|
| the 15 old token swaps (23 mutants) | 22 of 23 (96%) |
| the 12 new operators (37 mutants) | 28 of 37 (76%) |
| of these `delete-nba` / `stuck-at-1` / `stuck-at-0` | 10 of 14 / 6 of 9 / 2 of 2 |
| `case-label`, `const-ref`, `slice-msb-1` | 5 of 5, 3 of 3, 2 of 2 |
| `bitsel+1`, `lt-le` | 0 of 1, 0 of 1 |

The new operators find more: seven of the ten survivors come from them. Deleted assignments and stuck-at values on reset and flag logic
are what the tests miss; the per-operator table for every operator is in `python3 docs/mutation_data/summarize.py docs/mutation_data/campaign3.json`.

### The survivors

Each was checked with `docs/mutation_data/prove_equiv.sh` (one SAT call over the register-cut miter of original and mutant; see the
README there). `EQUIVALENT` is a proof. `NOT-PROVEN` means the logic differs for some register values, and the "reachable?" column is then
my reading of the RTL, not a proof.

| # | Mutant | Yosys | Verdict |
|---|---|---|---|
| 21 | `pw_core.v:380` reset loop `i < 4` becomes `i <= 4` | `EQUIVALENT` | **equivalent**: the extra pass writes `pc[4]` and `lr[4]`, which do not exist |
| 8 | `pw_core.v:379` reset value of `flag` is 1111 | `NOT-PROVEN`, 4 flag bits differ | **test gap**: a host RDPC after reset returns the flag, and a `BT`/`BF` before any test branches on it. Smallest test: after reset RDPC of each thread has flag 0 |
| 16 | `pw_core.v:713` `rx_prev <= res3[13]` instead of `res3[12]` (the idle level written with RXCFG) | `NOT-PROVEN` | **test gap**: reachable with RXCFG bits 12 and 13 different. Smallest test: receive an NRZI frame after an RXCFG whose bit 12 is 1 and bit 13 is 0 (and the reverse); the first decoded bit depends on the idle level |
| 35 | `pw_core.v:662` the receive-overrun error is never set (`if (rx_full[g])` has no body) | `NOT-PROVEN`, `rx_err` differs | **test gap**: a word arrives while the previous one is unread. Smallest test: receive two words without reading RXD or clearing the flag; SUS bit 4 must be set |
| 42 | `pw_core.v:395` host PCRST no longer clears `lr` | `NOT-PROVEN`, `lr` differs | **test gap**: Smallest test: a thread does CALL, the host PCRSTs it and starts it at a RET; it must return to address 0 |
| 30 | `pw_core.v:204` `v2` has no reset | `NOT-PROVEN` | not provable equivalent without reachability: `v2 <= v1 & ~d_repl1` every cycle and `v1` is reset in the same reset, so `v2` is 0 after the second reset clock. It differs only for a reset pulse of one clock. Equivalent for any reset of two or more clocks (not proved; the chip's reset is not constrained in the proof) |
| 29 | `pw_core.v:446` reset value of `hr_rd1` is 1 | `NOT-PROVEN`, `hr_rd1` differs | not provable equivalent without reachability: it makes `cmd_rdl` pulse two clocks after reset, a read-data strobe the host link is not waiting for (as in the second campaign; still not proved). A test would need to watch `cmd_rdl` right after reset |
| 19 | `pw_core.v:583` reset value of `txlast` is 1 | `NOT-PROVEN`, 4 bits differ | not provable equivalent without reachability: `txlast` is read only under `tx_act` or after a stuffing run (`pw_core.v:532,635`) and is written whenever a bit is sent, so the reset value looks unreachable to the program; a SAT check without reachability cannot show that |
| 18 | `pw_core.v:357` `crc_v5` is not reset | `NOT-PROVEN`, `crc_v5` differs | not provable equivalent: in simulation the unset flop is X and `if (crc_v5 ...)` takes the false branch, so no RTL test can see it; in silicon `crc_v5` powers up with an unknown value for the first clock after reset and may write `crcs` (`pw_core.v:739`). Needs a gate-level or X-aware check, not a test idea |
| 47 | `pw_mem.v:97` the SRAM macro's `A_BIST_MEN` is tied to 1 | `NOT-PROVEN` (the macro is a black box, its pin differs) | not provable in this tool: BIST is off (`A_BIST_EN` is 0), so the pin should have no effect; that is a property of the macro, not of this RTL |

Four real test gaps (8, 16, 35, 42), all in the serial unit and host-command reset paths; the first two campaigns' six gaps were in the same
area (flags and resets of the serial unit). After the campaign was archived (commit `c84dc0e`) three tests were added to `test/test_serial.py`; gaps 8 and 42 share the first (`test_reset_values_and_host_reset_of_flag_and_link_register`, `test_receiver_overrun_flag`,
`test_receiver_idle_level_is_bit_12_of_rxcfg`). They pass on the unmodified RTL and each fails on the mutants it was written for:
I built mutants 8, 16, 35 and 42 with `docs/mutation_data/mutant_src.py` and ran the new tests on each (8 and 42 fail the first,
16 the third, 35 the second). The score of 50 of 60 above is the score before these tests and is the one to quote; the tests were
not run against the other five unproved survivors, which no test idea reaches.

### How much to trust the equivalence check

The check was tested on killed mutants: each must be `NOT-PROVEN`. All of those run (ids 0 to 3, 10 to 12, 20, 40 and any of 13 to 15
that finished, logs in `docs/mutation_data/equiv/`) are. The first version of the check had `-ignore_gold_x` on the miter. With Yosys 0.33's
`sat` that skips every output bit whose original value is 0 (an undefined bit is modelled as 0), and the check called a killed mutant
(`if (rcons) rx_full <= 1'b1`, killed by `test_usb_low_speed_receive`) `EQUIVALENT`, although the unmodified design compared with itself
passed. The comparison with the campaign's kill exposed it. With the option removed all killed mutants tried are `NOT-PROVEN`. Dead
branches of the synthesised logic contain undefined constants; they are identical in original and mutant and are treated as 0 in both.
A mutant that removes a register altogether cannot be matched by name and is reported `NOT-PROVEN`.

## What this does not show

Mutation testing measures the tests against small edits of the RTL, not against every possible bug, and it ran
on the RTL simulation, not on the netlist. The operators change one token or one statement; a bug that needs two coordinated changes,
a missing feature or a wrong specification is not a mutant. The score depends on the operators: the same tests score lower on the
12 operators added for the third campaign than on the 15 old ones (see the per-operator table there). Survivors of the first two
campaigns were judged by reading; in the third they are checked with Yosys, and a mutant is called equivalent only when that check
proves it. The formal proofs (`formal/`) cover thread isolation and pin timing separately.
