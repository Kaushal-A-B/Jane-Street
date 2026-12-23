# Static timing check

`tools/pwcheck.py` reads a firmware source, assembles it with `pwasm`, and tries to prove from the
instructions alone that the thread cannot miss a deadline. It never prints "ok" for something it
could not prove: a program is either **certified**, or rejected with the reason and, where there is
one, a witness path.

```
python tools/pwcheck.py programs/uart_tx.pws -DSTEP_LO=0 -DSTEP_HI=4            # tick every 64 clocks
python tools/pwcheck.py prog.pws -D... --tick 100 --thread 1 --json cert.json   # declare the tick, keep a certificate
python tools/pwcheck.py --config threads.json                                   # several threads
python tools/pwasm.py prog.pws -D... --check -o prog.hex                        # refuse to emit a hex file unless certified
python tools/pwasm.py prog.pws -D... --check --host-traffic -o prog.hex         # also with one host slot stolen per interval
```

Exit status is 0 when every thread is certified, 1 when one is rejected, 2 for a usage or assembly
error. `pwasm --check` prints the report on stderr and does not write the output if the check fails;
without `--check` the assembler behaves as before.

Inputs, per thread:

- the program, as assembled (the `-D` definitions are part of the input, so a STEP given there is
  known to the checker);
- the **tick spacing** `S`: the least number of clocks between two ticks. It is derived as
  `floor(2^24 / STEP)` when the program writes a constant `STEP`, or declared with `--tick N` or a
  comment `; pwcheck: tick=N` in the source (other keys: `thread=T`, `entry=label`). If both exist the
  smaller one is used and a disagreement is reported. Note that `round(2^24/N)`, the usual way to
  set a tick of N clocks, can give a step slightly too large, so that the ticks are sometimes N-1
  apart: the checker sees that and asks for N-1. `floor(2^24/N)` (or `ceil` of the period you want
  plus one) is the safe choice for firmware that runs back to back at its limit;
- `--config` takes `{"threads": [{"source": "a.pws", "thread": 0, "tick": 64, "defs": {...},
  "entry": "main", "base": 0}]}`.

## What is modelled (from `src/pw_core.v`)

- A thread issues one instruction every 4 clocks. The only instructions that stay on the same PC
  are `sync` (when no tick is pending) and `wpin` (when the pin does not have the level). A taken
  branch, `call`, `ret`, `djnz` and everything else take exactly one slot. So the time between two
  instructions of a thread is always 4 clocks, and a thread can never be delayed by another.
  The one exception is the host: a `RAMW` or `RAMR` takes the data memory's single port for a clock,
  and a thread whose `csrr`/`csrw` of `DATA` or `DATAN` is in that clock repeats it in its next slot;
  a `WRI` takes the program memory's port and the fetch of that clock is repeated. In both cases the
  thread loses exactly one slot (4 clocks), nothing is lost, and no other thread is affected (see
  *Host memory traffic* below; the default check assumes the host does neither while the clock runs).
- The tick is the carry of a 24-bit accumulator that adds `STEP` every clock. Between two ticks
  there are `floor(2^24/STEP)` or `ceil(2^24/STEP)` clocks. `sync` in the execute stage consumes a
  pending tick, otherwise it retries four clocks later.
- `late` is set at a tick that finds another tick still pending and not consumed in that same
  clock. A write to `TCFG` (and a write of 1 to bit 0 of `TSTAT`) clears the pending tick, and
  takes effect in the commit stage, the clock after the instruction executes. A write that turns
  `T_RUN` on loads the phase from `INIT`, so the first tick comes `1 + ceil((2^24 - 256*INIT)/STEP)`
  clocks after the instruction executes at the earliest.
- A timed write (`csrw ..., TOUT` or `TOE`) lands on a tick if it is committed before that tick:
  a tick at least 2 clocks after the instruction executes.

## What is checked

The program is explored by a small abstract interpreter. It tracks the eight registers and the flag
as known constants or "unknown" (so `ldi r5, 8` ... `djnz r5` is a loop of known length, and a
branch on a flag it has computed from constants is taken the way the constants say), the link
register, and the timer registers `TCFG`, `INIT`, `STEP` as far as the program wrote constants into
them. `ret` follows the link register; if it is not known, it may go to any instruction after a
`call`. A first pass computes, for every instruction, a joined state over all the ways to get there.
A second pass starts from every **boundary** and enumerates the paths up to the next one, with the
state kept exactly (and if that gets beyond 20000 states, coarsely, which can only make the answer
more pessimistic).

A **boundary** is an instruction that consumes or drops a tick: `sync`, a write to `TCFG`, or a
write to `TSTAT` that may have bit 0 set. While the bit clock is stopped (`TCFG` known with `T_RUN`
and `T_RSRUN` clear) nothing is timed, so the idle polling loops of the firmware are fine.

### 1. The `late` flag cannot be set

For every boundary `O` that leaves the clock possibly running, and every path from `O` to the next
boundary `B`, with `n` slots counted up to and including `B`:

| `B` | condition |
|---|---|
| `sync` | `4n <= d + S` |
| `TCFG` or `TSTAT` write | `4n + 2 <= d + S` |
| `halt`, `wpin`, unresolved control, or a cycle without boundary | rejected (violated, unbounded or unknown) |

and `S >= 4`. Here `d` is 0 after a `sync`; 2 after a `TCFG` or `TSTAT` write when the clock was
running or may have been; and `1 + ceil((2^24 - 256*INIT)/STEP)` after a `TCFG` write that starts a
stopped clock (when `INIT` or `STEP` are not known, a lower bound from `S` is used).

Proof. Suppose `late` is set at tick `T`. Let `T_p` be the tick before it. It set the pending flag,
and nothing cleared it before `T`, so between `T_p` and `T` the thread executed no `sync` (it would
have consumed the tick) and no `TCFG` or `TSTAT` write (it would have cleared it) that took effect
before `T`; and there was no resync edge in between (it would have cleared it too), so `T >= T_p + S`.
Let `U` be the last boundary the thread executed, at clock `e`. Then `e <= T_p`, because a boundary
executed after `T_p` would have consumed the tick, and for a boundary that is a `TCFG` or `TSTAT`
write `T_p >= e + d`, since the ticks before that write are dropped by it and the first tick after a
restart cannot be earlier than the phase allows. So `T >= e + d + S`. The thread's instructions
after `U` are at `e + 4, e + 8, ...` and, up to clock `T`, none of them is a boundary. That is a
boundary-free path of at least `floor((T - e)/4)` instructions, which the conditions above forbid:
every path reaches a boundary after `n` instructions with `4n <= d + S`. (For a `TCFG` write as `B`,
its effect lands one clock after it executes, so a tick two clocks later finds the flag clear; that is
the `+2`.) A `sync` that retries consumes at the first slot after the tick, within `4 <= S` clocks.
Hard resync edges only clear pending ticks, so they cannot make a program later than the
no-resync case. The `late` suppression of the serial unit is not used. QED.

The check is a **sufficient** condition and is conservative in three ways: it needs `4n <= S` for
every segment, even one that runs once (a short tick preceded by a lot of slack would also do); it
assumes the worst alignment of ticks against the slots; and it treats every path in the abstract
graph as feasible where the interpreter cannot decide a branch. The first one is exact for loops,
which is what firmware is.

### 2. Timed writes land on the tick of the next sync

For every `csrw TOUT` or `TOE` followed on some path by a `sync` while the clock runs, at slot `j`
after the boundary `O` (the write itself counted), the value is on the pins at the tick that the
`sync` consumes if `4j + 2 <= g`, where `g` is a lower bound of the clocks between `O` and the
following tick: for a `sync` `O`, `S - L` with `L` the consumption lateness bound (at most 4 clocks
for a program that passes check 1, more if the first sync after a clock start comes late; the report
prints it), for a `TCFG` restart `d`. With hard resync enabled (`T_FALL`, `T_RISE`, `T_RSRUN`) `g`
is also limited by the time an edge can take to produce a tick, from `INIT` and `STEP`. This is
separate from check 1: a program can be free of `late` and still, at the tightest tick, write
its last `TOUT` before a `sync` so late that the level shows one tick after the one meant; the RTL test
`test_timed_write_deadline_is_tight` shows that this happens (a square wave that loses edges at the
tick the checker will not accept, regular at the tick it does). A write that no `sync` follows (while
the clock runs) is reported as `n/a`.

### 3. Hazards (informational, `--strict` makes them reject)

- `tx-slot-full`: `csrw TXD` or `TXN` while the holding slot may be full. Proven when every path to the
  write has a branch that follows a test of `SUS` bit 1 reading clear (and no `TXN` write since),
  or when the thread has not queued anything since reset or `PCRST`.
- `mailbox-in-empty`: `csrr MBXI` without a dominating `MBXS` bit 0 test that found data.
- `mailbox-out-overwrite`: `csrw MBXO` without a test of `MBXS` bit 1 that found it clear. Most firmware
  here leaves that to the host protocol, so this is usually "unproven".
- `crc-read-distance`: always proven when `CRCIN` is used. A thread's next instruction is 4 clocks
  after the `CRCIN` write, when the third step has just stored the state, so the CRC can never be read
  half updated, and one thread's CRC pipeline never collides with another's (one per clock, rotating).

"Unproven" means the checker found no guard on the path, not that there is a bug.

## Reading the report

```
pwcheck: programs/uart_tx.pws  thread 0  entry 0x00 (line 5)  27 words
  tick spacing used: 64 clocks (STEP-derived; STEP gives 64)
  late flag: PROVEN   timed writes: PROVEN   => CERTIFIED
    after sync 0x16 bit+4 (line 27) -> sync 0x16 bit+4 (line 27): 6 slots = 24 clk, budget 64, margin 40: OK
```

Verdicts of the `late` check: `proven`; `vacuous` (the bit clock is never started); `violated`
(a path is too long, witness printed; at the exact tick it may still be an infeasible path when a
branch depends on data); `unbounded` (a loop, or a `wpin` wait, without `sync` while the clock
runs); `unknown` (the state limit, control leaving the program, no tick period). Only `proven` and
`vacuous` are accepted.

The JSON certificate (`--json`) lists, for every thread, the tick spacing and where it came from,
every origin and terminal with the worst-case slot count, the required and available clocks, the
margin, the status and the witness path (addresses), every timed write with its position, the
hazards, the findings, the verdicts, the SHA-256 of the assembled words and the assumptions. A
certificate with `"certified": true` is only to be believed together with that hash, the `-D`
values it lists, and the assumptions below.

## Assumptions

1. The thread starts from chip reset or `PCRST` (bit clock stopped, `INIT` 0, link register 0,
   transmit slot empty) and runs from its entry; the host does not `RUN`, `halt` or `SETPC`
   a thread while its clock runs, and does not change program memory under it.
2. Between two ticks of a thread with no resync edge and no `TCFG` write there are at least `S`
   clocks, where `S` is the declared tick or `floor(2^24/STEP)` of the constant STEP the program
   writes. If `STEP` is not written as constants, `S` is a declaration that the checker cannot verify.
3. The program image is exactly the assembled words, at the base address given; code reached
   outside it makes the result `unknown`.
4. The RTL is the one in `src/pw_core.v` of this repository. A change to the pipeline, the sync
   or the late rule invalidates the model.
5. **The host performs no data-memory access (`RAMW`, `RAMR`) and no program-memory write (`WRI`)
   while the thread's bit clock runs.** The other host commands (`STAT`, `RDREG`, `RDPC`, `MBXW`,
   `MBXR`, `PINOWN`, `CLRLATE`, `RAMP`) take no slot. Without this assumption the 4-clock slot is not
   guaranteed (next section). It is the one that the certificates of firmware reading or writing
   the data memory in its tick loop (such as `stream_tx`) depend on, and `--host-traffic` replaces
   it by a bounded one.

## Host memory traffic

Both memories have one port. A host `RAMW`/`RAMR` takes the data port for one clock; the thread
whose own data access (`csrr`/`csrw` of `DATA` or `DATAN`) is in stage 1 in that clock is dropped
and issues it again in its next slot, 4 clocks late (`d_repl1` in `pw_core.v`; `docs/isa.md`, Data
memory). No access is lost, so the host's write does not lose against the thread's: the thread
is the one that repeats. A `WRI` takes the program port, the fetch of that clock is dropped, and the
thread that was fetching (any instruction, running or not a memory access) fetches the same word
again in its next slot. A thread that has no data access (or, for `WRI`, no fetch) in that clock is not
affected, and no other thread is. Edges that the hardware has already queued do not move, but every
later instruction of the thread, and so its next writes, is 4 clocks later.

The checker's zero-margin certificate is not worth anything under this traffic, because a loop with
no slack never gets the 4 clocks back: every lost slot makes the thread 4 clocks later behind its
ticks for good, and `late` is set once the lag reaches the tick spacing. A loop with margin of at
least one slot (`sync` waits, so the lag is gone at the next `sync`) is not hurt by one lost slot per
interval. `test/test_pwcheck_host.py` shows both, in the cycle model and in the RTL, on a loop
`sync; csrr r3, DATAN; csrr r3, DATAN; jmp` (3 slots) certified at a tick of 12 clocks with margin 0:
10 to 14 host `RAMW`, `RAMR` or `WRI` frames during the run set `late` in the cycle model, and 30 of each do in the RTL
(the test sends 30); 30 `STAT` frames do not; and the same loop certified at 16 clocks under `--host-traffic` stays clear
under 30 frames of each kind (and at the fastest rate the link allows, in the model).

`--host-traffic [K]` (also `pwasm --check --host-traffic [K]`, `"host_traffic": K` in a `--config`
thread, `check_source(..., host_traffic=K)`) gives every interval between two syncs, every timed
write and the lateness bound K extra slots (default 1, 4 clocks each). What a certificate made with it
proves: **if the host takes at most K slots from the thread between any two consecutive syncs** (and
before the first sync after the clock is started), `late` cannot be set and the timed writes still
land. It does not prove that the host takes so few. The link gives that for short intervals: a
command frame is 32 SCK periods and SCK must be slower than clk/4 (`pw_host.v`), so two commands are
at least 124 clocks apart, and an interval of at most `124*K` clocks (including the K lost slots) holds
at most K commands. The checker prints a warning for longer intervals, where the guarantee depends on
how often the host sends memory commands. Programs certified at zero margin (e.g. `uart_tx` at
24) are rejected under `--host-traffic` and need a larger tick (`uart_tx` is still rejected at 28 on its timed
writes, which also lose the slot).

## What is not covered

- **The serial unit.** In hardware `late` is not set while the transmitter is busy or the receiver
  is enabled, and firmware that uses the serial unit relies on that to spend many slots between
  syncs (`usb_rx` does not use `sync` at all). The checker does not use the suppression, because it
  cannot prove when the transmitter is busy, so such programs are rejected, or need a much larger
  tick than the hardware does: `dmx512` is certified from 72 clocks and the program says 24. A
  rejection of firmware that uses `TXN` or `RXCFG` is a conservative answer, and the report says so.
- External waits while the clock runs (`wpin`, polling a pin or the mailbox) are unbounded by
  nature. The firmware here stops the clock before waiting; the checker accepts exactly that.
- Anything about other threads, and shared resources across threads. Threads cannot delay one
  another, but the data memory is shared (a write by one thread and a read by another is a data
  race the checker does not look at), a host `RAMW` and a thread's write to the same word in the
  same clock are ordered by the port (the host takes it and the thread repeats, so the thread's write
  comes after), and pins have one owner each; none of that is checked. The slot a host memory command
  takes from a thread is covered by assumption 5 and `--host-traffic`.
- Pin levels, protocol correctness, CRC and serial unit arithmetic, the content of the data memory,
  mailbox protocols with the host, the clock frequency or the physical timing. Only the
  instruction schedule against the tick is analysed.
- Timing of edges relative to external signals (hard resync correctness: that the first tick after an
  edge lands mid-bit). Resync is only treated as something that clears the pending tick and starts
  ticks.
- A program whose tick period is changed while the clock runs by writing `STEP` in the middle of a run
  is covered only if every constant written is visible to the analysis.

## How it was validated

- `test/test_pwcheck.py` (`cd test && make unit`): 49 pure Python tests (about 5 s): bounds and verdicts on small programs
  (loops, counted loops, branches, call/ret, `wpin`, `halt`, stop/start of the clock, `INIT`,
  declarations and the STEP rounding), hazards, the command line and `pwasm --check`, mutations of
  the bundled firmware that must change the verdict (an added instruction, a removed `sync`, a clock
  that is not stopped, a delayed timed write, a `wpin` with the clock running), and a randomised
  soundness test: 220 random programs with loops, calls, branches, timed writes and clock stops are
  run for 4000 clocks six times each on a cycle model of the thread schedule and the accumulator
  (written from `pw_core.v`, independent of the analyser, with the data semantics of
  `pwmodel.py`), and every program the checker certifies must stay free of `late`. The test
  also demands that a good share of the programs is certified and a good share rejected, so that it
  cannot pass vacuously. Weakening the analyser by one clock in the bound, by lengthening the first
  tick delay, or by dropping the `djnz` fall-through, makes the soundness test fail.
- `test/test_timing_check.py`, in the RTL simulation:
  - loops of 3 and 6 slots: certified at exactly `4m` clocks and no `late`; rejected at `4m - 1`
    and `4m - 4`, and `late` is raised in the RTL; a loop without `sync` is rejected as unbounded and
    raises `late`;
  - `uart_tx`, `spi_master` and `uart_rx` (which uses hard resync): run at the smallest tick the
    checker certifies, where `late` stays clear and the output is right (UART frames decoded, SPI
    clocks counted, bytes received); four clocks below, the checker rejects all three, and run
    too slow (20 and 28 clocks) `uart_tx` and `spi_master` are rejected and raise `late` in the RTL;
  - the timed write deadline above.
- `test/test_pwcheck_host.py` (RTL and cycle model): host memory traffic against a zero-margin loop that
  reads the data memory in every slot; see *Host memory traffic*. In the RTL `RAMW`, `RAMR` and `WRI`
  set `late`, `STAT` does not, and the loop certified with `--host-traffic` stays clear.

## Bundled firmware

The smallest tick spacing (clocks) at which the checker certifies each program in `programs/`, with
the `STEP` the tests use, `floor(2^24/N)` for a tick of `N`. Programs that use the serial unit are
conservative (see above): the figure is a safe tick, not the least tick the hardware can take. The
firmware documents its own limits where it has them (`dmx512` 24, `hdlc_tx` 24, `dshot` 8).

| Program | Certified from | Note |
|---|---|---|
| `uart_tx` | 24 | the 6-slot bit loop, as documented in `isa.md` |
| `uart_rx` | 38 | hard resync, one `sync` per bit |
| `spi_master` | 54 | conservative: a 13 and a 3 slot segment alternate, the bound is per segment |
| `jtag_master` | 54 | |
| `i2c_master` | 70 | clock stretching stops and restarts the clock |
| `onewire_master` | 40 | |
| `ws2812` | 64 | serial unit |
| `rc5_ir` | 18 | serial unit |
| `eth_tx` | 60 | serial unit |
| `dshot` | 60 | serial unit |
| `hdlc_tx` | 68 | serial unit |
| `nec_ir` | 72 | serial unit |
| `dmx512` | 72 | serial unit |
| `usb_tx` | 108 | serial unit |
| `lin_master` | 100 | serial unit |
| `midi_out` | 96 | serial unit |
| `modbus_rtu` | 120 | serial unit |
| `can_tx` | 272 | serial unit |
| `usb_rx` | not certified | polls the receiver without `sync` while the clock runs |
| `ps2_rx`, `spi_flash_slave`, `i2c_sensor_slave` | vacuous | never start the bit clock |

`python tools/pwcheck.py programs/xxx.pws -DSTEP_LO=... -DSTEP_HI=...` gives the full report, with
every path, for any of them.
