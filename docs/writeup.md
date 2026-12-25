# Rotor: a protocol processor where software chooses what and hardware chooses when

Entry for the Jane Street protocol emulator ASIC competition.
Kaushal Aditya Bhooshan, IIT Dharwad.

## Summary

Rotor is a four-thread processor for emulating serial protocols on its pins.
It is built around one rule: software decides what a pin does, hardware decides
when. A thread queues a pin value and the value appears on the next tick of that
thread's own bit clock, to the clock, no matter how long the surrounding
instructions took or what the other threads are doing. Inputs are sampled on the
same ticks. A pin edge can reload the bit clock, so a receiver follows the
sender's clock.

On top of that sits a per-thread serial unit (NRZI, bit stuffing, Manchester,
differential pin pairs, end-of-packet detection) and a shared CRC unit, for the
protocols that are too fast or too fiddly to bit-bang. Thirty-five pieces of firmware
run on the same silicon, and every protocol decoder that sigrok has (104 of its 112; the other eight measure or filter) has a test that drives the chip's pins into it (4 of them on a patched copy of the decoder, one at the I2C layer only, some reading only part of the wire; see below):
sigrok is an independent open-source logic-analyser toolkit (`docs/decoders.md`, `docs/sigrok_accounting.md`). Some programs drive a bus: UART (send and receive), SPI master,
I2C master with clock stretching, USB low-speed packets (send and receive, CRC-5
and CRC-16), 10BASE-T frame transmit, WS2812 LEDs, a JTAG master, a PS/2
receiver, Modbus RTU requests (CRC-16, even parity), DShot motor commands, a
1-Wire master (Dallas CRC-8), RC5 and NEC infrared remotes, a DMX512 stage
lighting controller, MIDI output with running status and a LIN master, a SPI host that does all four
modes with chip select under host control (an SD card, a MAX7219, LED strips, a flash chip), a
clocked two-wire engine that speaks ARM SWD and Ethernet MDIO, I2S audio, a Wiegand card reader, DALI,
a UART with any frame format (5 to 9 data bits, parity, one or two stop bits), and a waveform recorder and
player that records a real device's pin activity and plays it back, for protocols nobody wrote firmware for. Three run the other side
and emulate a device that a host talks to: an SPI flash that answers its JEDEC
ID and reads, an I2C temperature sensor (sigrok recognises it as an LM75) with a pointer register, a writable
config register and a temperature that moves, and a PS/2 keyboard that sends scan codes.

### The evidence at a glance

| Layer | What was checked | Where |
|---|---|---|
| Protocols | every sigrok decoder that can be driven (104 of 112) decodes the chip's pins; 62 of them were run blind by separate agents and replayed on the RTL at every clock | `docs/sigrok_accounting.md`, `blind/RESULTS.md`, CI jobs `test` and `blind` |
| Held-out agents | 8 protocols drawn from sigrok's list were programmed by agents given only the manual, assembler, model and sigrok source (their tool calls audited: no repository access); all 8 pass, 6 new firmwares certified, all runs agree with the RTL at every clock | `blind/HELDOUT.md`, CI job `heldout` |
| Real devices' signals | 16 public captures of real remotes, a lighting controller, 1-Wire parts, an Ethernet PHY bus, I2C and a keyboard are played into the chip, recorded and replayed; sigrok decodes the replay exactly as it decodes the capture | `docs/real-recordings.md`, CI job `real` |
| RTL tests | 141 cocotb tests, including random programs run in lockstep against a Python model | `test/`, CI job `test` |
| Instruction set | all 32 instructions proved equal to a specification written from the manual, for every instruction word and state; 38 wrong cores each make the proof fail | `docs/isa-proof.md`, CI job `isa` |
| Isolation and pin timing | threads cannot affect each other, a pin changes only on its owner's tick, reset values; 10 wrong cores caught | `docs/formal.md`, CI job `formal` |
| Firmware timing | a static certifier proves a program meets its tick, with the host-memory assumption stated | `docs/timing-check.md` |
| Gate level | netlist proved equal to the RTL (register by register, six planted faults are caught); gate-level tests pass; firmware of 34 blind protocols replayed on the netlist agrees with the model at every one of 6.4 million clocks (no cell delays) | `docs/equivalence.md`, `docs/gatelevel-replay.md`, CI job `gds` |
| Strength of the tests | mutation testing: 50 of 60 random RTL mutants caught before any test was adapted; the gaps found are closed | `docs/mutation.md` |
| Not done | no FPGA run, no real device on the pins (only recordings of real devices), no tapeout result | limits below |

## What is new and what is not

None of the individual ideas is new, and we want to say so plainly.

- Barrel threading, where threads take strict turns in one pipeline, is how the
  XMOS xCORE and the Parallax Propeller get predictable timing.
- Hardware-timed pin writes are XMOS timed ports.
- Small programmable engines next to the pins are the Raspberry Pi RP2040's
  programmable I/O (PIO) and the TI PRU. PIO is the closest relative, and the
  demo board's host microcontroller has it.

What we think is worth looking at is the combination and the details:

- Each thread's bit clock is a 24-bit phase accumulator, so the tick period can
  be any ratio of the system clock, to a few parts per million. A tick every
  433.33 clocks is as natural as one every 64.
- A pin edge hard-resyncs that clock. Receiving a UART needs one `sync`
  instruction to land in the middle of the start bit, and the same mechanism, on
  every edge, is the clock recovery for USB.
- A sticky missed-deadline flag per thread, so a program that cannot keep up
  with its protocol says so instead of silently corrupting the stream.
- The serial unit hands the hardware a chunk of bits at a time with a queue slot
  that makes streaming gapless, and the end-of-packet pattern can be queued for
  the very next tick because "busy" clears exactly at the last bit.
- A CRC unit whose width follows the polynomial, shared by all threads, that
  serves CRC-5, CRC-16 and CRC-32 with one datapath.
- It is still a small general processor with a 16-bit instruction set, not a
  fixed-function block, which is why a new protocol is a short program.

## Architecture

![Rotor architecture: one four-stage pipeline shared by four threads, per-thread timing and serial units, shared CRC unit and data memory, 16 pins](architecture.svg)

- Four threads share one four-stage pipeline (fetch, register read, execute,
  commit) in strict rotation. Each thread issues one instruction every four
  clocks and has one instruction in flight, so there are no hazards and no
  interlocks.
- 16-bit instructions, 160 words of program memory (latches) and 256 words of data memory (one SRAM macro) shared by all threads, eight
  16-bit registers and one condition flag per thread. 32 opcodes. The full
  reference is `docs/isa.md`.
- Timing unit per thread: phase accumulator, step, reload value, and the tick
  flag. `TOUT` and `TOE` queue pin values and output enables for the next tick,
  `SMP` holds the pins as they were at the last tick, `sync` waits for a tick.
- Serial unit per thread: a transmitter with a one-chunk queue and a receiver
  that assembles 16-bit words. Modes are plain, NRZI and Manchester, with
  optional bit stuffing and a complementary pin.
- CRC unit: reflected, up to 32 bits wide, feed up to 16 bits per instruction.
- Pins: 5 inputs, 7 outputs and 8 bidirectional pins for the threads. Three
  inputs and one output are the host link. A per-pin table says which thread
  owns each pin.
- Host link: an SPI slave, used to load the program, start the threads, and move
  data through per-thread mailboxes. The demo board's microcontroller is the
  natural host.

## Protocols demonstrated

All numbers are from the simulation tests. "Words" is the program size.

| Protocol | Words | What the test checks |
|---|---|---|
| UART transmit | 27 | every edge on the bit grid to the clock, including a 433.33-clock bit |
| UART receive | 34 | +-3% baud error, glitch rejection, bad stop bit dropped |
| SPI master, mode 0 | 38 | against a behavioural slave, SCK period exact |
| I2C master | 136 | repeated START, NACK from a missing device, clock stretching, SCL period exact |
| USB low-speed transmit | 99 | SETUP token and DATA0 with stuffing decoded by an independent model, CRC-5 and CRC-16 match, SE0 lasts two bit times |
| USB low-speed receive | 139 | token, data, short and empty data, handshake, +-1.5% bit time, corrupt CRC and bad PID rejected |
| 10BASE-T frame transmit | 82 | preamble, SFD, 60-byte frame and FCS decoded from the Manchester waveform, FCS equals zlib's CRC-32 |
| WS2812 LEDs | 56 | pulse widths 0.4 us and 0.8 us, bit period exact, reset gap |
| JTAG master, IDCODE | 71 | against an IEEE 1149.1 state machine model, from an unknown TAP state |
| PS/2 receive | 41 | bytes, parity error and missing stop bit flagged |
| Modbus RTU request | 93 | the standard's own example frame (01 03 00 00 00 0A) with CRC C5 CD, 8E1 parity, characters back to back, 3.5 characters of silence |
| DShot | 49 | three frames: pulse widths 3 and 6 ticks, bit period exact, 4-bit checksum |
| 1-Wire master | 103 | against a device model: reset and presence, Read ROM, all 64 bits read, Dallas CRC-8 of the ROM code comes out 0, every slot time exact |
| RC5 infrared remote | 33 | Manchester transition in the middle of all 14 bits of three frames |
| DMX512 controller | 59 | break 24 bit times, mark after break, start code and channel bytes as 8N2 slots, two packets of different length |
| MIDI output | 63 | running status leaves out repeated status bytes, program change has one data byte, status 0 resets, characters back to back |
| LIN master | 107 | protected identifier parity against the standard's vectors, enhanced and classic checksums with carry, break 13 bit times, header-only frames |
| NEC infrared remote | 80 | 9 ms burst, 4.5 ms space, all 32 bits with the inverted bytes, closing burst, repeat code |
| CAN 2.0A transmit | 95 | six frames (data, remote, all-ones and all-zeros payloads) against an independent CRC-15 and stuffing model, the unstuffed 14-bit tail, bit grid exact |
| HDLC transmit | 84 | seven payloads up to 32 bytes from data memory, FCS equals the CRC-16/X.25 check value for "123456789", flags are not stuffed |
| SPI flash (device) | 77 | JEDEC ID, status, sequential read, unknown command ignored, command cut short by CS, MISO released while CS is high |
| SPI host, modes 0 to 3 | 130 | CS held by the host; sigrok decodes all four modes, an SD card initialisation (CMD0, CMD8, ACMD41, CMD58), a MAX7219, WS2801 and APA102 strips, an SPI flash read |
| Clocked two-wire engine | 86 | ARM SWD (line reset, JTAG to SWD switch, IDCODE, CTRL/STAT write and read) and Ethernet MDIO (PHY register reads and a write), decoded by sigrok |
| UART, any frame | 87 | 8N1, 7E1, 8O2, 5N1, 9N1, 8M1 and 6E2 decoded by sigrok without parity or framing errors |
| Waveform recorder and player | 37 + 27 | record any pin activity into the data memory and play it back with the recorded timing to the tick: an NEC remote, a UART string and an RC5 frame, none of which the programs know, replayed and decoded by sigrok |
| Bit-stream player | 46 | a bit stream the host built (a FlexRay frame with byte start sequences, CRC-11 and CRC-24) played from the data memory at one bit per 6 clocks, 10 Mbit/s at 60 MHz; sigrok reports both CRCs OK |
| Commodore IEC bus | 69 | ATN, CLK and an open-drain DATA with the listener's handshake and EOI: LISTEN 8, open channel 0, five characters, UNLISTEN, decoded by sigrok |
| I2S audio | 53 | left and right 16-bit words decoded by sigrok |
| Wiegand card reader | 52 | a 26-bit card, every bit decoded by sigrok |
| PS/2 keyboard (device) | 51 | eight scan codes, parity OK, decoded by sigrok |
| DALI | 47 | forward frames (address, command, broadcast) with Manchester coding by the serial unit, decoded by sigrok |
| I2C temperature sensor (device) | 142 | pointer and registers, config write and read back, read-only registers, repeated START, wrong address not acknowledged, temperature moves after each read |

UART transmit, UART receive, SPI and I2C run together in one test, one per thread, and the UART edges
stay on the grid.

## Waveforms

These diagrams are drawn from the pin values of the RTL simulation (`tools/waves.py` renders
the dumps the tests write when `WAVES=dir` is set), not from a drawing tool.

**UART transmit**

![UART transmit](waves/uart_tx.svg)

**SPI master**

![SPI master](waves/spi_master.svg)

**I2C master**

![I2C master](waves/i2c_master.svg)

**USB low speed**

![USB low speed](waves/usb_ls_tx.svg)

**10BASE-T**

![10BASE-T](waves/eth_10baset.svg)

**Modbus RTU**

![Modbus RTU](waves/modbus_rtu.svg)

**DShot**

![DShot](waves/dshot.svg)

**RC5 infrared**

![RC5 infrared](waves/rc5_ir.svg)

**NEC infrared**

![NEC infrared](waves/nec_ir.svg)

**DMX512**

![DMX512](waves/dmx512.svg)

**MIDI**

![MIDI](waves/midi_out.svg)

**LIN**

![LIN](waves/lin_master.svg)

**CAN**

![CAN](waves/can_tx.svg)

**HDLC**

![HDLC](waves/hdlc_tx.svg)

**Four protocols at once**

![Four protocols at once](waves/four_at_once.svg)

## Timing guarantees and their limits

- A queued pin value appears exactly on the tick. The bit clock is a phase accumulator, so the tick spacing is
  exactly N clocks only when N divides 2^24 (a power of two, or the few other cases where the rounding happens to cancel). For any other N the spacing is N-1, N or N+1
  clocks, the average rate is right to a few parts per million and the error does not accumulate (N = 24 gives spacings of 23 and 24; N = 100 gives 100 and 101).
  The static timing check uses `floor(2^24/N)`, which never makes a tick closer than N clocks.
- Thread independence is tested: the UART edge times are identical, cycle for
  cycle, with and without three other threads running busy loops.
- Software has one tick to produce the next value. The six-instruction UART
  transmit loop keeps up with a tick every 24 clocks and reports a missed
  deadline at 20. Faster protocols use the serial unit, which needs no
  instructions per bit.
- Ticks are exact to the system clock. At the 66.7 MHz clock one clock is 15 ns, so a
  fractional period has up to that much jitter on a single edge.

## Verification

- 141 cocotb tests run on the RTL (28 minutes in CI): the protocol tests, the sigrok checks, the
  cycle-model matching of every program, memory, CRC and serial-unit tests.
- A lockstep test runs 24 random programs, six on each of the four threads
  at once, and compares every register, the flag and the PC with a Python model
  of the instruction set.
- Every protocol is checked against a model of the other end written
  independently of the firmware: bit-level encoders and decoders for USB and
  Ethernet, device models for UART, SPI, I2C, PS/2, and a JTAG state machine.
  The CRC unit is checked against the published CRC-32 and CRC-16/USB check
  values.
- Independent decoders: the pin waveforms of forty-one protocols and devices are decoded by sigrok's
  protocol decoders, which other people wrote, and compared with what was sent (`docs/decoders.md`,
  `test/sigrok_util.py`). That catches a misreading of a standard that a model written by us would share.
- Blind test (`blind/RESULTS.md`): 43 protocols drawn at random (seeds committed before any agent started; the pools were filtered by us), each given to a fresh language-model agent that wrote firmware (or
  host-side sequences on an existing program) and a sigrok check; all 43 decode exactly as sent. When the random pool was empty, the 19
  decoders that our own list had set aside as "not protocols" but that read a pin or a bus were run the same way (not a random draw; nothing chosen or dropped). That makes 62 protocols
  written by agents. The agents could read the whole repository (documentation, the cycle model, 35 example programs, sigrok's decoder source, earlier agents' work) and are of the
  same model family as the assistant that helped build the project; 29 of the 62 reused our programs unchanged and wrote only host-side byte sequences. The test shows that the chip can be
  programmed for a new protocol from its documentation, not that outside engineers can. sigrok decodes the pins of the cycle-accurate model; each run is then replayed on the RTL and every RTL output pin except
  the host link's MISO equals the model's at every clock (`test/test_blind_replay.py`, `blind/replay_all.sh`; not part of CI). Limits, patched decoders and decoder bugs are listed in the results file.
  `tools/sigrok_accounting.py` fails if any sigrok decoder has no entry.
- Mutation testing: `tools/mutate.py` breaks the RTL one token at a time and counts what the suite notices (`docs/mutation.md`).
  Of 40 random mutants 33 were caught at first; the seven survivors exposed four gaps in the tests (flags after reset, clearing
  the error flag, host reset of the serial unit, rewriting TCFG while the clock runs), now covered, and three equivalent or dead changes.
  A second campaign (30 mutants, another seed) caught 26 and exposed two more gaps (a host command clearing every thread's late flag;
  the serial transmitter's pin enable lost after a timed pin write), now covered; the other two survivors are equivalent.
  Both of those scores were measured after tests had been added for the survivors of the first. A third campaign on the current RTL, with
  nothing adapted beforehand (60 mutants, 27 operators, seed 3), killed 50 (83%); one of the 10 survivors is proved equivalent with Yosys, four were
  test gaps (the reset value of the branch flags, the NRZI idle level, the receiver overrun flag, the link register after a host reset;
  now covered by three tests), and five could not be proved or tested (documented one by one in `docs/mutation.md`).
- Negative tests: a program that is too slow must set the late flag; bad CRC,
  bad PID, bad parity and framing errors must be rejected.
- Cycle model: `tools/pwsim.py` is a second, independently written description of the
  whole chip in plain Python (threads and pipeline timing, bit clocks, timed writes,
  pin ownership, serial unit, CRC unit, mailboxes, data memory, host link), described in
  `docs/model.md`. `test/test_model_match.py` runs the tests of all 35 programs and the rest
  of the suite on the RTL while recording every input pin at every clock, feeds the same
  inputs to the model, and requires the pin traces (output values and output enables, MISO
  included) to be identical at every clock and the final register, timer, serial, CRC and
  memory state to be identical. A random test adds programs that use every CSR, with random
  input pins, pin ownership and host traffic. The model needs no HDL simulator, so it can
  also draw the waveform of a program in a browser.
- Netlist against RTL: a SAT proof, run in CI after every GDS build, that the routed netlist computes the same function as the RTL at every
  register, output and SRAM pin (5,079 registers matched one to one; `docs/equivalence.md`), with a planted fault that it must catch.
- Gate-level simulation: a short subset runs in the Tiny Tapeout flow. The
  first run found a real problem that RTL simulation had hidden: the register
  file had no reset and the RTL test bench started it at zero, so on the
  netlist it held unknown values and a host read returned them. The register
  file is now cleared by the flops' asynchronous reset and the RTL test bench
  no longer pre-loads any memory.
  Result: the gate-level test passes in the Tiny Tapeout flow (6 tests on the
  final netlist), and the same 6 tests pass when run locally on that netlist.
- Formal checks: `formal/` holds SymbiYosys properties for the core. They are proved
  by k-induction (depth 3, Z3) in about two minutes, re-run on the final RTL on 24 December (every log carries the commit and the sha256 of the files it checked), on
  `src/pw_core.v` with the property block added at the end, the program and data memories cut from 160 and 256 words to 16, and the latch array and the SRAM macro replaced by
  register arrays (`docs/formal.md` lists every change; the SPI host front end is not in the proof). The contents of those memories are unconstrained, so the
  result holds for every program that fits, and the host commands are free inputs. Proved:
  - the four pipeline stages always hold four different threads, in rotation;
  - a thread's PC, link register, flag and registers change only when that thread
    commits an instruction, or when the host sets them (isolation between threads);
  - an output pin or output enable of a thread changes only on a tick of that
    thread, or when that same thread writes `POUT` or `POE`. A timed write
    (`TOUT`) cannot move a pin early, and no other thread and not the host can
    move it;
  - while the bit clock runs and no resync edge arrives, the phase moves by
    exactly `STEP` every clock whatever the program does, and a tick happens exactly when the phase wraps;
  - the serial unit's counters stay in range, the missed-deadline flag is set
    only at a tick with another tick already waiting, and pin ownership changes only on a
    host `PINOWN` command; after reset every register that has a reset branch holds its reset value.

  The cover points (a tick with a pin change, the late flag being set; the last two on one fixed program of thread 0) are reachable, so the properties are not vacuous, and
  `formal/mutants.sh` puts ten wrong versions into a copy of the RTL (wrong host `SETPC` target, a skipping barrel counter, five reset bugs and others) that the properties must catch (all ten are caught, within 3 or 4 clocks of a free host command;
  bugs that need a program first are not tested this way). The bounded check reaches only depth 6. These are properties of the timing
  and isolation machinery. They do not prove that a protocol is right, or the CRC
  and serial unit arithmetic, which the simulation tests check.
- Instruction-set proof (`docs/isa-proof.md`): an executable specification of all 32 instructions, `formal/isa_spec.v`, was written from the
  manual and shares no text with the RTL. Yosys proves by k-induction (a quarter of a minute, Yosys 0.33, 0.55 and 0.72) that for every instruction
  word and every state the core's execute stage agrees with it (register result, flag, link register, halt, next PC, consumption of the tick,
  the mailbox word and the received word), that the operands read are the thread's own registers, that the commit changes the thread's state exactly
  so, and that each plain-storage system register reads back the field the manual names. Thirty-eight deliberately wrong copies of the core (a swapped `sub`,
  an inverted branch, a link register of PC+2, a register written into the wrong thread and others) each make it fail. The same author read the manual, so it
  does not show that the manual was understood correctly, and the effect of system-register writes is not in it.
- Static timing certification: `tools/pwcheck.py` (`docs/timing-check.md`) reads a firmware source
  and proves, from the instructions and the declared or programmed tick spacing alone, that a thread
  cannot set `late` (every path between two `sync`s fits in the tick at four clocks an instruction),
  and that each `TOUT`/`TOE` write lands on the tick of the `sync` that follows it. It refuses what it
  cannot prove, and says which of three things it is: a path too long, a loop or an external wait
  without `sync` while the clock runs, or something it cannot decide. The output is a report and a JSON
  certificate with every checked path and its bound, and `pwasm.py --check` will not write a hex
  file for a program that is rejected. The model comes from `src/pw_core.v`. It was validated three
  ways: fast unit tests with mutations of the bundled firmware (an added instruction, a removed
  `sync`, a clock left running); a randomised test in which 220 random programs run on an
  independent cycle model, and every certified one must stay free of `late`; and RTL simulation,
  where loops of 3 and 6 slots are accepted at exactly 4 clocks per slot and raise `late` just
  below, and `uart_tx`, `spi_master` and `uart_rx` run at the smallest certified tick without `late`
  while slower ticks are rejected and raise it. The check is sufficient, not exact: firmware that
  leans on the hardware's silence of `late` while the serial transmitter is busy is rejected
  or needs a longer tick than it really does. It also assumes the host does not use the data-memory port under a running thread
  (a host RAMW, RAMR or WRI takes one four-clock slot; `--host-traffic` leaves room for that, `test/test_pwcheck_host.py` shows
  both cases on the RTL). `docs/timing-check.md` lists what is not covered.
- FPGA prototype: not done yet.

## Area and timing

**The current result (third version, the one in this repository):** 15 ns clock (66.7 MHz); 34,528 standard cells (5,081 sequential) and one SRAM macro, 45% of the core;
worst setup slack **+0.11 ns** in the slowest corner (1.08 V, 125 C), +5.4 ns typical, +8.5 ns fastest; worst hold slack +0.06 ns; 0 routing DRC, LVS and antenna violations in the flow's
reports; about 15 mW estimated at the typical corner; the Tiny Tapeout precheck and the gate-level test pass. The slow-corner margin is thin, and several flow checks are switched off (listed at the end of this section).
The rest of this section is the history of how the design got there, in order, with the numbers of each earlier version (28 ns, 20 ns, 32 ns builds with different memories): those numbers
describe earlier versions and are kept to show what each change cost.

Program memory is 160 words of 16 bits, 2560 bits, held in latches and not
flip-flops. A word is written by the host with one registered row strobe and one
registered column strobe, so a latch enable is the AND of two flip-flop outputs
that are high for a single clock and cannot glitch. The write data is the
command register, which does not change for hundreds of clocks after the
strobe. This takes the memory from about 74 um2 per bit (flip-flop, enable
mux, tie cell) to 31 um2 per bit, and the design from 4904 flip-flops to about
1900.

How we got here, because the first versions did not build. A first build with
256 words in flip-flops came out of synthesis 63% full, grew to about 73% after
clock tree synthesis and 6480 hold-fix delay cells, and failed detailed
placement on two overlapping cells. Cutting to 160 words fixed the area but the
flow then had three more problems, none of them about size: a synthesis hang on
that netlist, I/O pad cells that the Yosys buffering step used as buffers and
that cannot be placed in the core (fixed by excluding them in
`src/config.json`), and global routing congestion (Metal3 91% used) that ended
in a detailed routing failure. The latch memory removes most of the congestion.

With the latch memory the full flow got through routing with no violations and
passed the antenna, layout-versus-schematic (Netgen) and design-rule (Magic)
checks. It then failed one check: setup timing in the slowest corner (1.08 V,
125 C) at a 20 ns clock, by 5.2 ns on 34 endpoints. The failing path is the
instruction fetch, where the program counter selects one of 160 words through a
long buffer chain. The clock period is therefore set to 28 ns (about 36 MHz),
and the typical corner has more than 4 ns of slack at 20 ns. Everything in this
document stated in system clocks is independent of that choice.
A later build at 28 ns, after the register file was given its reset, failed
setup timing again, by 2.8 ns in the slowest corner. The path was the same fetch
path, now made longer by the barrel phase counter, which fed the thread index of
all four pipeline stages and so had a very large fanout. Each stage now has its
own small thread counter, started at the right offset, which removes that
fanout.

Result of the first version's build at 28 ns (commit 3a002e4): the GDS job, the gate-level
test and the precheck all pass. There are no setup or hold violations in any of
the three corners; the worst setup slack is 5.1 ns in the slowest corner and the
worst hold slack is 0.10 ns in the fastest. Routing finishes with 0 DRC errors,
Magic DRC and Netgen LVS report no differences, and there are no antenna
violations. The design has 31,625 standard cells, of which 4,933 are sequential
(2,560 of them are the program-memory latches), and the standard cells fill
41% of the core. A build at 32 ns also passes all three checks, so the clock
has margin; this was the clock until the second version below.

### Second version: faster clock, data memory, CAN and HDLC

The worst setup path of the first version was the CRC step: sixteen shift-and-xor steps
chained in one clock. A probe at 20 ns failed by 3.1 ns in the slowest corner, and every
failing endpoint was a CRC state bit. The CRC step is now done in three pieces of at most
6, 5 and 5 bits, one per clock, by the same shared logic; the next instruction of the same
thread reads the state exactly when the last piece has been stored. The reset pin goes
through two flops before it reaches the design. The CSR read multiplexer (27 sources) is
read one pipeline stage earlier and registered, with its own copy of the thread counter, and
the CRC state is the one value still read in the later stage. After these changes the worst
path is that multiplexer, and 14 ns misses by 0.06 ns on one endpoint.

The version adds a 32-word data memory (latches, reached through CSRs with an
auto-incrementing pointer per thread, written through a falling-edge register so that the
latch data never changes at the instant its enable closes) and CAN and HDLC bit-stuffing
modes. Memory is what limits the design: with 256 program words and 128 data words the placer
reached 57% utilisation, Metal3 was 90% full, and detailed routing failed; 256 and 64 failed
the same way. With 160 program words and 64 data words the design routes and closes at 20 ns
(+1.3 ns) and 23 ns (+3.8 ns), but at 16 ns it misses by 2.2 ns, which is why the final design
has 32 data words.

Result of the 15 ns build of this version (the clock of this repository): the GDS job, the
gate-level test, the precheck, the viewer, the docs build and the 40 RTL tests all pass. Worst
setup slack is +1.63 ns in the slowest corner (1.08 V, 125 C) and worst hold slack +0.10 ns in
the fastest. There are 36,251 standard cells, 5,591 of them sequential, filling 47% of the
core, with 0 DRC, LVS or antenna violations. The same design passes at 16 ns with +2.56 ns
of slack and misses 14 ns by 0.06 ns on one endpoint.

### Third version: an SRAM data memory

The data memory grew from 32 latch words to 256 words of 16 bits in one IHP SRAM macro
(`RM_IHPSG13_1P_256x16_c2_bm_bist`, 28,127 um2). Program memory stays in latches.
The memory has one port. Thread data accesses and the host's RAM commands share it: a host access
takes the port for a cycle and a thread slot that collides with it replays, which the cycle model
(`tools/pwsim.py`) reproduces exactly (`docs/model.md`).

What did not work, because the next entrant will meet it too. A first version put the program in a
256x16 SRAM and the data in a 1024x16 SRAM. It never routed: wire demand was the same as the latch
design, but the two macros removed 9% of the Metal3 capacity (usage 78.7% against 70.6%) and detailed
routing did not converge (it ran into the six hour job limit), with Metal4 shorts over the large
macro. One 256x16 macro for data and latches for the program does route, with 0 DRC violations.

Three things were needed beyond that:

- The macro sits at the middle of the die instead of a corner, and a Metal4 routing obstruction covers it.
- Power: the single-layer tile grid cannot reach the macro's Metal4 power pins, so a LibreLane step
  (`odb_stripes.py`, from Ken Pettit's published SRAM walkthrough, Apache-2.0) draws the tile stripes across
  the macro's power columns. LVS matches.
- Timing. The routed design misses setup in the slowest corner by 3.2 ns on the CSR read select (a counter
  that selects the thread for a 27-way multiplexer, fanned out over a net 840 um long). The select is now
  kept in four copies of the counter in four different encodings, so that synthesis cannot merge them back
  into one, and the flow runs post-global-route design repair and resizer timing.

One check is off, and it should be said plainly. OpenROAD's IR-drop step (`OpenROAD.IRDropReport`, LibreLane
3.1.0.dev8) reports "shorted shape" (PSM-0043) between each VPWR stripe and the macro, then fails its
connectivity check. The macro's LEF carries a Metal4 obstruction band between its VDD! and VDDARRAY! columns;
its GDS has no metal there. This is the same failure that at least four other competition entries and the
unmodified Tiny Tapeout SRAM example reach on this flow version
(github.com/TinyTapeout/ttihp-cmos5l-sram-example, issue 1). The competition FAQ asks entrants not to edit only
the LEF to get past precheck, so the LEF is not edited. `RUN_IRDROP_REPORT` is false in `src/config.json`.
The same configuration also switches off the flow's own Magic DRC, KLayout DRC and XOR and the PDN-violation and illegal-overlap error exits (`RUN_MAGIC_DRC`, `RUN_KLAYOUT_DRC`, `RUN_KLAYOUT_XOR`,
`ERROR_ON_PDN_VIOLATIONS`, `ERROR_ON_ILLEGAL_OVERLAPS`), which were added with the SRAM integration. What was checked instead: LVS matches, the power-grid check in the flow passes, the Tiny Tapeout precheck passes
(it runs KLayout's DRC with the sg13cmos5l rule deck on the final GDS, and pin, boundary and layer checks), and the gate-level test passes. The numbers in this section come from the CI log of the final commit; the logs are CI artifacts and are not in the repository.

Result of the 15 ns build of this version (the clock of this repository, 66.7 MHz): the GDS job, the
gate-level test, the precheck, the viewer, the docs build and the RTL tests all pass. In the slowest
corner (1.08 V, 125 C) the worst setup slack is +0.11 ns, in the typical corner +5.4 ns, in the fastest
+8.5 ns, and the worst hold slack is +0.06 ns in the fastest corner. There are 34,528 standard cells
(5,081 of them sequential) and the macro; the standard cells fill 45% of the core. Routing has 0 DRC,
LVS and antenna violations. Estimated total power is 15 mW at the typical corner. The slow-corner setup
margin is thin. It is a pass of the flow, not a comfortable one.

## Limits

- The data memory is 256 words (512 bytes), so a frame longer than that has to be generated by
  the firmware.
- I2C runs in standard mode (100 kHz). Fast mode needs tighter firmware.
- Ethernet is transmit only, without link pulses or idle pulses, and with no
  analog front end. The pins are logic level.
- USB is packet send and receive. There is no device state machine that
  enumerates.
- The host link needs SCK slower than the system clock divided by ten.

## Use of AI tools

TODO: the competition rules ask for a description of how AI tools were used.
Write it here before submitting.

## Reproduce

```
tools/verify_all.sh            # a few minutes: sigrok accounting, certifier tests, instruction-set proof
tools/verify_all.sh --full     # about an hour: also the RTL tests, formal proofs and the blind checks
cd test && make                  # all RTL tests
python tools/pwasm.py programs/uart_tx.pws -DSTEP_LO=... -DSTEP_HI=... -o uart_tx.hex
```

The bit-clock step for a tick every N system clocks is `floor(2^24 / N)` (with `round`, the spacing can be one clock shorter than N; see the timing guarantees).
