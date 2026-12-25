# Timing proof: closed-form contracts of the bit clock, the timed pin writes and the input sampling

The static certifier ([timing-check.md](timing-check.md)) proves that a *program* meets its ticks, and it does so by trusting three facts about the chip:
the tick spacing, the way a timed write lands, and the way inputs are sampled. This page is the proof of those facts on the RTL, for every program, every
`STEP`, every host and pin behaviour, and every run length. `formal/timing_props.vh` states them, `formal/timing.sh` proves them (plain Yosys, the
k-induction of its `sat` pass, about a minute), and `formal/timing_mutants.sh` checks that the proof fails on deliberately wrong chips.

```
formal/timing.sh            # proves T1..T6, writes formal/timing.log          (induction length 2)
formal/timing_mutants.sh    # 16 wrong cores, each must make the proof fail    (formal/timing_mutants.log)
```

## The contracts

The ghost state the properties add (counters and copies that nothing in the core reads) only adds; there is no multiplier, so the solver has an easy problem
and the statements are exact integer facts.

| | Contract | Used by |
|---|---|---|
| T1 | **Tick spacing.** Two consecutive ticks of a thread, with its `STEP` unchanged between them, are `s` clocks apart where `(s+1)·STEP > 2^24` and `(s-1)·STEP < 2^24`: `floor(2^24/STEP) <= s <= ceil(2^24/STEP)`, for every `STEP`. | the certifier's "least tick spacing" |
| T2 | **Tick count, without limit.** From the clock the bit clock is loaded from `INIT` (a write that turns it on, or a resync edge), with `STEP` constant, `ticks·2^24 + phase = INIT·256 + (the sum of STEP over the clocks since)` holds at every later clock. After `n` clocks the thread has had exactly `floor((INIT·256 + n·STEP)/2^24)` ticks and its phase is the remainder; the first tick comes exactly `ceil((2^24 − 256·INIT)/STEP)` clocks after the start. | every timed protocol: the bit rate is exact on average, and the error of any one edge is less than one clock |
| T3 | **A timed write lands on the next tick.** A value queued with `csrw TOUT` or `TOE` (or left by `POUT`/`POE`) before a tick of its thread is in the thread's pin register one clock after that tick, whatever the other threads, the host and the program did meanwhile (provided no resync edge, no serial-transmitter traffic and no immediate `POUT`/`POE` write in the clock of the tick). The pending flag and the shadow registers equal the ghost's at every clock. | "software chooses what, hardware chooses when" |
| T4 | **Sampling.** The pins as a thread reads them at a tick (`SMP`) are the pins `PINS` shows in that clock, and `SMP` changes at no other time. | receivers |
| T5 | **Input latency.** `PINS` is the pin level two clocks earlier, exactly, in every clock. | receivers; the resync edge |
| T6 | **Resync.** A resync edge puts the phase at `INIT·256` in the next clock. | receivers following a sender's clock |

Together with the isolation properties of [formal.md](formal.md) (a pin changes only on its owner's tick, threads cannot touch each other's registers) these say
what a tick is, when it comes, what a timed write does at it and what a sampled input is. The certifier then adds the program: that the instructions between two
`sync`s fit in the spacing T1 gives.

### What changed the certifier's story

The certifier took "between two ticks there are `floor(2^24/STEP)` or `ceil(2^24/STEP)` clocks" from reading the accumulator. T1 is that statement proved on the
RTL, with the exact statement of the inequality, for all `STEP` at once.

## Wrong chips

`formal/timing_mutants.sh` replaces one exact text of `src/pw_core.v` in the built copy (the chip sources are untouched) and requires the proof to fail:

| Wrong core | What it breaks |
|---|---|
| the accumulator adds one more than `STEP` | T2 |
| a tick needs an overflow beyond a bare carry | T1, T2 |
| the resync edge loads `INIT·256 + 1`, or zero | T6, T2 |
| a `TCFG` write restarts a clock that is already running | T2 |
| `SMP` is taken from the wrong stage of the synchroniser (twice) | T4 |
| the synchroniser has one stage, not two | T5 |
| the timed write never reaches the pin, or the enable | T3 |
| `TOUT` or `TOE` does not queue | T3 |
| `POUT` or `POE` forgets the shadow register | T3 |
| a resync edge does not cancel the tick of its clock | T4 |
| the pending flag is never cleared | T3 |

The log is `formal/timing_mutants.log`.

## What it does not show

- The proof is on the RTL (a copy with 16-word memories, the same copy as [isa-proof.md](isa-proof.md)); the netlist is tied to the RTL by the equivalence check
  ([equivalence.md](equivalence.md)).
- T3 is stated where the serial transmitter is idle and no immediate write happens in the clock of the tick; the transmitter's own timing (a bit per tick, NRZI,
  stuffing, Manchester) is covered by the model comparison and the protocol tests, not by a closed-form statement here.
- T1 and T2 are about the bit clock's arithmetic. That a *program* reaches its `sync` in time is the certifier's job, and the certifier's own correctness is
  tested, not proved (`docs/timing-check.md`).
- Nothing is said about nanoseconds: that is static timing analysis of the layout (`docs/writeup.md`, the `gds` job).
