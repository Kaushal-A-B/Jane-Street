# The cycle model: tools/pwsim.py

`tools/pwsim.py` is a model of the whole chip in plain Python (standard library only, so
it also runs in a browser under Pyodide). One call of `Chip.step()` is one clock, and at
the pins it is exact: for every clock the model gives the same `uo_out`, `uio_out` and
`uio_oe` as the RTL. It exists for two reasons: to show a protocol waveform of a
program without an HDL simulator, and as an independent second description of the
chip that the RTL is checked against.

## Using it

```python
from pwsim import Chip, Host, assemble_file, step_defs

chip = Chip()                        # defaults are the RTL's memory sizes
host = Host(chip, link=False)        # command level; link=True drives the SPI pins
words, _ = assemble_file("programs/uart_tx.pws", step_defs(64))
host.write_prog(words)               # WRI per word
host.setpc(0, 0)
host.run(0b0001)
chip.step(300)
host.mbx_send(0, 0x55)               # the UART sends 0x55
chip.step(1000)
open("uart.json", "w").write(chip.trace.to_json())
```

From the shell, `python tools/pwsim.py programs/uart_tx.pws --period 64 --mbx 0:0x55 -n 1000
--trace uart.json` does the same.

The trace is `{"clock_hz": 66666667, "changes": [[cycle, uo_out, uio_out, uio_oe], ...]}`,
one entry for each clock at which any of the three values changes, the first clock being
cycle 1. That is the format of `Pw.log` in `test/pwtb.py`, so the waveform tools that read
the testbench's log read the model's trace too. `PinTrace.edges(bit, which)` gives the
edges of one pin.

`chip.trace.wave(title, [(label, "uo"|"uio"|"oe", bit)...])` gives the dictionary that
`tools/waves.py` draws as an SVG timing diagram, the same as `Pw.wave` writes from the RTL
tests.

Input pins are `chip.ui_in` and `chip.uio_in` (or `set_pin(n, level)` with the pin number
P0..P15) and are sampled at every clock. A device model can be a function in `chip.hooks`,
which runs before every clock and may read the outputs of the previous clock
(`chip.uo_out`, `uio_out`, `uio_oe`, `pin(n)`) and set inputs, which is exactly what a
cocotb coroutine that waits for a clock edge does.

`Host` is the microcontroller on the other side of the link: `write_prog`, `run`,
`setpc`, `pcrst`, `clrlate`, `stat`, `wait_halt`, `reg`, `pc`, `mbx_send`, `mbx_recv`,
`ram_write`, `ram_read`, `own_pins`, `load_asm`. With `link=True` every frame is 400 clocks
of SCK, MOSI and CS_N exactly as the testbench drives them, MISO included. With
`link=False` the command is handed to the chip at the clock where the link would have
produced it and the clocks in which nothing can happen (no thread running, no bit clock,
synchronisers settled) are skipped, so loading a program takes a few milliseconds. The two
modes give the same chip state and the same pin trace apart from the MISO wiggle
(`test/test_pwsim.py` checks that).

### Parameters

`Chip(imem_words=160, ram_words=256, daddr_bits=8, clock_hz=66666667)`. They follow the RTL
memories (160 latch words of program memory and one 256 x 16 SRAM macro of data memory): `ram_words` must be a power of two,
`daddr_bits` is the width of the per-thread data pointer register (the pointer is masked to
`ram_words` when it is used and wraps at `2**daddr_bits` in the register), and
`host_ram_addr()` is the one place that maps a `RAMW`/`RAMR` frame to a word: the page
register set by `RAMP` gives address bits 9:8 and the frame's address field bits 7:0.
Memories start undefined, as in the RTL; reading or fetching a word that was never written
returns 0 and is counted in `undefined_ram_reads` and `undefined_fetches`. (The macros'
simulation models start with zeros, so the RTL simulation gives 0 too for a word never
written; the synthesised macro would not.)

## Structure

| Class | Holds |
|---|---|
| `Chip` | the shared parts: program and data memory, pin synchroniser (three flops), pin ownership table, barrel counter, the clock loop, host command effects, inspection |
| `Thread` | `r0..r7`, PC, link register, flag, run bit, and the one instruction of this thread that is in the pipeline |
| `Lane` | everything else a thread owns: the 24-bit phase accumulator and `late`, tick pending, timed and immediate pin outputs, mailbox, transmitter, receiver, CRC state, `SCFG`, data pointer |
| `HostLink` | the SPI slave: synchronisers, shift registers, the result shifted out on MISO, the decoded command |
| `Host` | the host's side: frames and the helper commands above |
| `PinTrace` | the recorder |

The pipeline is not four sets of registers: a thread has one instruction in flight, and
the barrel makes it do one step per clock. In clock `n` thread `n % 4` fetches, thread
`(n-1) % 4` reads its registers and the CSR value, thread `(n-2) % 4` executes and
thread `(n-3) % 4` commits. `Chip._cycle` calls the four stage functions in the order
read, execute, fetch, commit, so each stage sees the state from before the clock edge,
and then clocks the four lanes, the pin synchroniser and the host link. This is what
makes the timing visible and exact:

- a CSR is read one clock before the instruction executes, and a CSR write lands one
  clock after it (at the end of the commit clock); a thread's own next instruction is
  fetched in the clock after that, so a thread always sees its own writes;
- the data memory is not a CSR in that sense: `csrr` or `csrw` of `DATA` / `DATAN` is issued
  in the read stage (a write stores the register, a read samples the word and is answered
  in the execute stage, and `DATA` adds one to the pointer there), not at the commit;
- the program memory has a registered address: the word a thread fetches is read in the
  clock before, with the PC the thread will have after its commit, so a host `SETPC` or
  `PCRST` that lands in that one clock takes effect one instruction later;
- `sync` looks at the tick pending flag in its execute clock and consumes it at the end
  of that clock, so a tick that arrives in the same clock stays pending;
- `tpin` and `wpin` look at the synchronised pin in the execute clock; `csrr PINS` and
  `SMP` read one clock earlier;
- the CRC state is read in the execute clock, three clocks after the commit of the
  `CRCIN` write of the same thread, when the hardware has stored its third piece. The
  model applies a `CRCIN` at once, since nothing can see the pieces in between;
- host commands land at the end of the clock in which the link's pulse is high, after
  the commit stage, so a host `RUN`, `SETPC` or `PCRST` wins over a simultaneous commit of
  that thread, and a read command returns the state from before that clock;
- each memory has one port. A host `RAMW` or `RAMR` takes the data port in the clock after
  its command takes effect; a thread `csrr` / `csrw` of `DATA` or `DATAN` that is in the read
  stage in that clock is dropped, with no pointer increment, and the thread fetches and issues
  it again in its next slot, so it is 4 clocks late. A host `WRI` takes the program port in
  the clock after it, and the fetch of that clock is dropped in the same way. Only the
  thread whose access collided is delayed; bit clocks and timed pin writes are not;
- the answer to `RAMR` reaches the host link three clocks after the command takes effect (a
  late strobe), the other read commands in the clock the command takes effect.

Where the documentation and the RTL leave a corner open the model does what the RTL does,
and the order of the statements in `Lane.clock` is the order that decides who wins when two
things write one register in the same clock: a tick, then the mailbox and host commands,
then the CSR write of the commit stage, then the host reset of the thread's timing state.
So, for instance, a write to `TSTAT` that clears tick pending at the clock of a tick
wins, `PCRST` clears the transmitter and receiver but not their data registers, the
CRC state, `SCFG`, the pointer or the phase, `RXCFG` resets the receiver but not its last-bit
memory, and `TXCFG` mode 3, which the documentation does not define, sends Manchester levels
at one bit per tick.

## How it is checked

`test/test_model_match.py` runs the RTL and the model on the same inputs and compares
them. It does not re-implement any stimulus. Each test calls one of the existing tests
of the suite unchanged (so the existing checks run too) while a recording monitor,
`RecPw`, logs the value of every input pin of the chip at every clock. After the test
the inputs are replayed into a fresh `Chip`, and then:

1. the pin traces must be identical: the list of `(clock, uo_out, uio_out, uio_oe)`
   changes, which includes MISO, so the host link, the host command timing, every timed
   edge and every output enable are compared at every clock;
2. the architectural state must be identical: all registers, PC, link register, flag and
   run bit of the four threads, every field of the four lanes (phase, step, tick flags,
   timed and immediate pin registers, mailboxes, transmitter and receiver registers, CRC,
   `SCFG`, data pointer) and the data memory. The RTL values are read by hierarchical
   reference at the end of the test, so a divergence that never reached a pin is found too.

The model never sees the RTL, only the pins; the inputs include the closed loop devices of
the existing tests (the I2C, 1-Wire, SPI, JTAG, USB and PS/2 models), so the
replayed run is the same run.

The tests are `test_match_<program>` for each of the 22 programs in `programs/` (one of the
existing tests that runs it; the I2C master also runs with clock stretching), `test_match_*`
for the other tests of the suite (the raw serial unit and stuffing modes, the CRC unit,
data memory with host traffic while threads run, the late flag, the fractional baud rate,
four protocols at once),
`test_late_flag_alignment_sweep` (a loop a little too slow for its tick, over many tick
periods, so that `sync` meets a new tick at every clock of the barrel),
`test_port_collisions_show_in_pin_timing` (four threads hammer the data memory and toggle a
pin each while the host mixes `RAMW`, `RAMR`, `RAMP` and `WRI`: every dropped access moves a
pin edge by 4 clocks, so the pins show each collision) and `test_random_chip_against_model`. The last one extends the random lockstep test: the
existing one compares registers of straight-line ALU programs with `pwmodel.py`; this one
generates programs that read and write all 31 CSRs (bit clock, timed writes, resync,
transmitter modes and stuffing, receiver, CRC, mailbox, data memory), sleep on `sync` and
`wpin`, call and loop, on all four threads, with random input pins, random pin ownership
and random host traffic (mailbox, `STAT`, `RDREG`, `RAMW`, `SETPC`, `PCRST`, `RUN`,
`RAMR`, `RAMP`, `PINOWN`, instruction rewrites) in the middle of the run. `PWSIM_SEED` and `PWSIM_ITERS`
choose another seed and more iterations.

```
cd test
make COCOTB_TEST_MODULES=test_model_match            # only the comparison
make "COCOTB_TEST_FILTER='match_ws2812|random_chip'"  # a few
pytest test_pwsim.py                                  # the model's own tests, no simulator
```

When a comparison fails the message names the test and the first pin change that differs
(clock number and both values), or the first register that differs. To go further, replay
the same inputs into a `Chip` and print its state around that clock; `replay(pw, n)` in
`test_model_match.py` does it for any `RecPw` object.

### Result

All 22 programs match cycle for cycle, and so do the 18 other tests of the suite that are
run through the comparison (including the memory tests with host traffic while threads run),
the alignment sweep, the port collision test and the random test: 43 tests in all, plus five
more random seeds run once (21 to 25) on the one-port SRAM version of the RTL. The same
comparison passed on the earlier latch memory version of the RTL.

| Program | Clocks | Pin changes | | Program | Clocks | Pin changes |
|---|---|---|---|---|---|---|
| uart_tx | 19136 | 28 | | midi_out | 89100 | 188 |
| uart_rx | 33084 | 115 | | lin_master | 85580 | 316 |
| spi_master | 32300 | 178 | | nec_ir | 51100 | 235 |
| i2c_master | 144600 | 689 | | can_tx | 106768 | 208 |
| usb_tx | 57900 | 77 | | hdlc_tx | 268560 | 1188 |
| usb_rx | 164580 | 765 | | jtag_master | 51900 | 351 |
| eth_tx | 41756 | 899 | | ps2_rx | 105500 | 163 |
| ws2812 | 33704 | 145 | | modbus_rtu | 71100 | 88 |
| dshot | 32564 | 99 | | onewire_master | 187800 | 977 |
| spi_flash_slave | 81200 | 47 | | i2c_sensor_slave | 257600 | 143 |
| rc5_ir | 21100 | 65 | | dmx512 | 53084 | 208 |

No mismatch between the model and the RTL was found, and no RTL bug. The RTL simulation dominates the run
time (a few thousand clocks per second with the pin monitor); replaying a run in the model
takes a few seconds.

The comparison is sensitive: a model with one bit of `SMP` flipped fails the UART test on the
state check, and a model that reloads the phase on every `TCFG` write instead of on the
start of the clock fails the random test. It is also only as good as the stimulus. A change
to the model in a rare corner can survive: dropping the exception that stops `sync` from
being counted late in the very clock where it consumes a tick and a new tick arrives is not
seen by any test, because the flag is set anyway a clock or two later in every run that
reaches that corner. It is not a proof: values that are undefined in the RTL (a data word
never written) are not compared, and the model has no notion of X, glitches or timing.

## Limits

- The model is two-valued. Memory that was never written reads as 0 and is counted, where
  the RTL would give X, and a program that fetches such a word does not behave like the
  RTL.
- Reset in the middle of a run is modelled (the two-flop synchroniser and the reset values),
  but the memories keep their contents, as in the RTL.
- Speed is about 50 to 100 thousand clocks per second with threads running, and a program
  load with `link=False` takes milliseconds, so the model is fast enough for a browser.
