# Formal checks

`formal/` holds SymbiYosys (sby) properties for `pw_core`, the whole core without the host
SPI front end. They are written in `formal/props.vh`, driven by `formal/run.sh`, and
configured in `formal/core.sby`.

```
formal/run.sh prove cover cover_prog   # k-induction proof, and reachability of the premises
formal/run.sh bmc              # bounded model check (deeper than the base case of prove)
formal/mutants.sh              # do the properties catch deliberately wrong RTL?
```

`run.sh` needs `sby`, `yosys` and `z3` on the path (override with `SBY=...`). Every run writes
`formal/<task>.log` (and `formal/mutants.log`). Each log starts with a header that names the
git commit, lists any uncommitted difference in `src/` and in the formal inputs, gives the sha256
of `src/*.v`, `props.vh`, `core.sby` and `run.sh`, the tool versions, the command, and the
diff between `src/pw_core.v` and the text that was checked. A log is evidence for a commit only
if the hashes in its header match the files.

The instruction set has its own proof, against a specification written from the manual: [isa-proof.md](isa-proof.md) (`formal/isa.sh`, `formal/isa_mutants.sh`).

CI (`.github/workflows/formal.yaml`) runs `prove`, `cover` and `mutants.sh` in one job and `cover_prog` in another, on every push.

## What is checked: the exact transformations

The checked text is `src/pw_core.v` with exactly these changes, made by `run.sh`
(and printed as a diff at the top of each log). `run.sh` stops if one of the first two
did not apply:

1. `localparam IMEM_WORDS = 160;` becomes `= 16;` (program memory shrunk to 16 words).
2. `localparam RAM_WORDS = 256;` becomes `= 16;` (data memory shrunk to 16 words).
3. The line `` `include "props.vh" `` (inside `` `ifdef FORMAL ``) is added before the one and
   only `endmodule`. `run.sh` refuses to run if `pw_core.v` has more than one module.

These are not text changes but change what is built:

4. The memories come from `src/pw_mem.v` (unchanged) compiled with `-DPW_BEHAV`: plain
   register arrays with the same one-clock read, instead of the latch array and the SRAM macro.
   The macro and the latch array are therefore not part of the proof.
5. The sby script is `read_verilog -formal -DFORMAL -DPW_BEHAV`, `prep -top pw_core`,
   `async2sync`, `dffunmap`. `async2sync` turns the asynchronous reset of the register file
   (the only asynchronous reset in the core) into a reset that acts in the same clock; this is
   a model of the flop, not an RTL change.
6. The task `cover_prog` only is compiled with `-DCOVER_STEER` (see below).

An earlier version of `run.sh` also replaced `always @(negedge clk)` by `posedge`. The
current RTL has no `negedge clk` logic, so that replacement was a no-op and has been removed;
`run.sh` now stops if `negedge clk` ever appears in `pw_core.v`.

Not part of what is checked: `pw_host.v` (the SPI front end, so the host command bus
`cmd_pulse, cmd, cmd_addr, cmd_wdata` is a free input, constrained only by nothing), `project.v`,
the SRAM macro and latch array, any gate-level netlist, and timing. Equivalence of the
netlist with the RTL is `docs/equivalence.md`.

## Assumed

- Reset is low in the first clock (`assume(!rst_n)`), so the proofs start from reset. After that
  `rst_n` is free: it may fall again at any time.
- The host command bus and the pins `pins_raw` are completely free, every clock.
- The contents of program and data memory are free (any program, any data), at every
  clock, because the 16-word memories are not initialised. A host `WRI` can also write
  them. Results therefore hold for every program, but only with 16 words of each memory:
  the properties do not depend on the size, but the proof does not show this.
- Only the task `cover_prog` adds more assumptions (below).

## Proved (task `prove`, k-induction, depth 3, Z3)

All of these are `assert`s, checked in the base case from reset (3 clocks) and in the
induction step (4 consecutive clocks, any starting state). "Changes" always means: the
state now differs from the state one clock earlier, and the cause is read from the signals of
the earlier clock. The `f_ok` gate leaves out clocks in which `rst_n` is or was low.

| # | property | where |
|---|----------|-------|
| 1 | the four pipeline stages hold four different threads in rotation: `t1 = t0-1`, `t2 = t0-2`, `t3 = t0-3`; the four extra copies of the stage-1 counter that select the CSR read mux (`t1q, t1a, t1b, t1c`) all equal `t1` | barrel |
| 2 | `pc[u]` changes only when thread u commits an instruction, or by host `PCRST` with bit u set, or by host `SETPC` addressed to u | isolation |
| 3 | `lr[u]` and `flag[u]` change only when thread u commits, or by host `PCRST` bit u | isolation |
| 4 | a register `regs[u*8+r]` changes only when thread u's own instruction writes register r | isolation |
| 5 | a bit of `pout[u]` or `poe[u]` changes only at a tick of thread u (without a resync edge), or when thread u itself writes `POUT` / `POE`. A timed write (`TOUT`/`TOE`) never moves a pin by itself, and no other thread or the host can move it | hardware timing |
| 6 | while the bit clock runs and no resync edge arrives, `phase[u]` moves by exactly `step[u]` (mod 2^24) every clock, whatever the program does | hardware timing |
| 7 | a tick happens in a clock exactly when the registered phase wrapped (new phase < old phase) | hardware timing (new, see below) |
| 8 | `tickp[u]` rises only in a clock with a tick and no resync edge | hardware timing (new) |
| 9 | the serial unit counters `txones, rxones <= 6`, `rxc <= 15` | ranges |
| 10 | `late[u]` is set only at a tick, when a tick was already pending and no resync edge | hardware timing |
| 11 | pin ownership registers `own_lo`, `own_hi` change only by host `PINOWN` (so no thread can take a pin) | pin ownership (new) |
| 12 | a chip pin (`pin_out[b]`, `pin_oe[b]`) whose owner is the same thread u in two consecutive clocks changes only for the reasons in (5) for thread u | pin ownership (new) |
| 13 | reset: in the clock after one with `rst_n` low, every register that has a reset branch holds its reset value, and `pin_out = pin_oe = 0`. Registers without a reset branch are listed in `props.vh` with the reason they do not matter. `iw_d` is a delayed copy of `iw_go` and is 0 only after two reset clocks (checked that way) | reset (new) |

Assertions removed or replaced in this revision, because they restated the RTL:

- `tick_ev == (tcfg[6] && carry out of phase+step)` is the text of `assign tick_ev` in
  `pw_core.v`. Deleted. Replaced by 7 (and 8), which relate the tick to the observed registered
  phase, not to the expression the RTL uses.
- `pin_out[b] == pout[own[b]][b]` (and `pin_oe`) is the text of the `assign`s in
  the pin-ownership block of `pw_core.v`. Deleted. Replaced by 11 and 12, which say what the
  pin mux is for. 12 follows from 5 and the assigns, in the sense that it is a consequence of them, so it adds
  less than 5 does; it is an end-to-end statement at the chip pin.

## Cover (tasks `cover` and `cover_prog`)

Cover points show that the premises of the assertions can happen, so a pass is not vacuous.
sby also enforces the asserts in a cover run, so a trace found is one on which every
assertion holds. A cover task fails if any point is unreached.

Task `cover` (free host, free program memory, depth 8):
- a thread executes and moves on (`pc[0] > 1`); a thread writes a pin (thread 1 writes `POUT`);
- for each thread u, host `SETPC` moves `pc[u]` (premise of the pc assertion).

Task `cover_prog` (directed program, depth 26) for thread 0:
- `tickp[0]` becomes set (premise of the `tickp` assertion);
- `late[0]` becomes set (premise of the `late` assertion);
- `pout[0]` changes at a tick, not by a `POUT` write (premise of the pin-timing assertion, first alternative);
- the same, seen on a chip pin that thread 0 owns (premise of the chip-pin assertion).

These need a program (load a value, set STEP, start the bit clock, queue a timed write: four
instructions at four clocks each). With free memory and free host commands the search does not
finish, so `cover_prog` is compiled with `-DCOVER_STEER`, which assumes: `rst_n` stays high
after the first clock; the input pins are low; the host sends one command, `RUN` of thread 0, in
the second clock and nothing after; and the program memory is a ROM holding
`LDI r0,0xC0 / CSRW STEPH,r0 / CSRW TCFG,r0 / CSRW TOUT,r0` followed by zero words. These
assumptions exist only in `cover_prog`, so no proof is weakened. They mean the points show
reachability from reset by that program only, and for thread 0 (the four timing units are four
instances of one generate block). An earlier run with all four threads started and depth 24
reached the pin-change point of threads 1, 2 and 3 (clocks 21 to 23); thread 0 starts last and
needs depth 25, and that run, which took 23 minutes, was dropped for the cheaper one-thread run.

## Mutant check (`formal/mutants.sh`)

Each mutant is `run.sh` with one exact text replaced (`FORMAL_MUTANT_FROM/TO`), checked by
`bmc` at a small depth; the property set must fail. The set covers: host `SETPC` hitting the
wrong thread (two ways), the barrel counter skipping, a stage-1 counter copy counting backwards,
`PINOWN` triggered by another command, and five reset bugs. The mutants are limited to what is
reachable within a few clocks of a free host command, because the bounded depth is small.
Bugs that need a program to run first (for instance a wrong pin mux, or `late` set without a pending tick) are
not tested by it. The result of the last run is in `formal/mutants.log`.

## Not covered

- Protocol correctness, the CRC and serial-unit arithmetic, the mailbox, the data and
  program memory behaviour, the host front end `pw_host.v`: the simulation tests check those.
- Anything about time in nanoseconds (clock period, the SRAM macro, the latch array).
- Liveness: nothing is proved to *happen* (only that bad things do not).
- k-induction at depth 3 is complete only because the properties are strengthened by one
  another; a property that is true but not inductive at that depth would show as an induction
  failure, not as a wrong proof. No property was weakened to make induction pass.
- Memory sizes: 16 words of each memory, not 160 and 256. An address bug that only shows
  for addresses 16 and above is not seen.
- The BMC task is shallow: depth 6 (34 s). Its step 6 (a seventh clock) did not finish in more than 8 minutes with the current property set, so deeper bounded checks are not part of the shipped flow. It adds three clocks to the base case of `prove` and is mainly a quicker way to get a counterexample trace when a property is broken.

## Status (last run, src/*.v sha256 in each log header: pw_core.v 91ff8e6a..., pw_mem.v 910b6db1...)

| task | result | depth | time |
|------|--------|-------|------|
| `prove` | PASS, k-induction, all assertions above | induction length 3 | 106 s |
| `cover` | PASS, all points reached | 8 | 36 s |
| `cover_prog` | PASS, all 4 points reached (clocks 20, 21, 24, 24) | 26 | 241 s |
| `bmc` | PASS | 6 | 34 s |
| `mutants.sh` | 10 of 10 mutants caught | 3 or 4 | about 3 min |

Machine: one core, Z3 5.5.0, Yosys 0.33, sby from the YoWASP Python package, memory capped at 2 GB.
