# Rotor in five minutes

Entry for the Jane Street protocol emulator ASIC competition, by Kaushal Aditya Bhooshan
(IIT Dharwad). This page follows the order in which the competition says entries are judged:
flexibility, protocols shown, what is unique, how it was built and verified, and the write-up.
The long version is [writeup.md](writeup.md).

## 1. Flexibility: can it speak a protocol it was not designed for?

Rotor has no UART block, no SPI block and no I2C block. It is a four-thread processor whose pins are
driven by hardware timers: software decides **what** a pin does, a per-thread bit clock decides **when**.
Every protocol below is firmware loaded into the same silicon, and none of it is known to the hardware.

The evidence is not our own models agreeing with our own firmware. The pin waveforms are decoded by **sigrok**, the open-source
logic-analyser decoders other people wrote, and must read back exactly what was sent. Every protocol decoder sigrok has (104 of its 112; the other
eight measure or filter and read no wire) has a test that drives the chip's pins into it ([sigrok_accounting.md](sigrok_accounting.md), checked by a script in CI).
Where the 104 come from, and how much each group proves:

| Group | How the protocols were chosen | How many | Who wrote the firmware |
|---|---|---|---|
| Hand-written | by us (UART in 7 frame formats, SPI modes 0 to 3, I2C, JTAG, SWD, MDIO, CAN, LIN, 1-Wire, MIDI, Modbus, DMX512, NEC, RC5, WS2812, WS2801, USB low-speed, I2S, Wiegand, DALI, SPI flash and LM75 with the chip as the device, PS/2, and devices on the generic SPI and I2C programs) | 29 decoders | us |
| First public draw | 12 random draws from sigrok's decoder list (fixed seed; the draw was published with its first implementations, so it is not pre-registered) | 13 decoders (12 draws) | us |
| Blind, random | 43 drawn at random in four steps (6, 20, 12, then the 5 left over from the third pool), seeds committed before any agent started; the pools were filtered by us | 43 | a fresh language-model agent each, which could read the repository |
| Blind, not drawn | when the pool was empty, the 19 decoders our own list had set aside as "not protocols" but that read a pin or a bus; **not a random draw**, nothing chosen or dropped | 19 | the same kind of agent |

**What "blind" does and does not mean here.** Each agent got the instruction set, our documentation, the assembler, the cycle model, 35 example programs,
sigrok's decoder source and the earlier agents' work; it could read the whole repository. They are language models of the same family as the
assistant that helped build the project, not outside engineers. 33 of the 62 came with their own firmware (a few are small variants of ours); the other 29 reused our programs
unchanged and wrote only the host-side byte sequence, so the host, not the chip, runs the sequence step by step (one mailbox word per bus byte, bytes about 1000 clocks apart
on SPI and I2C). The test shows that the chip can be programmed for a new protocol from its documentation, not that outside people can. Details, limits and every decoder bug
found are in [blind/RESULTS.md](../blind/RESULTS.md).

**What was checked, on what.** sigrok decodes the pins of the cycle-accurate model. Each run is then replayed on the RTL, and every RTL output pin
except the host link's MISO equals the model's at every clock (45 runs, 34.8 million clocks for the last batch alone; `blind/replay_all.sh`, not part of CI).
Of the 37 protocols of batches 2 to 4, 32 are proven on time by the certifier, 5 only by running. Of the last 19, 12 are certified, two vacuously (no deadlines to prove), and 5 are shown only by running. "Certified" assumes the host does not read or write the data memory while the thread's clock runs; for programs that use data memory themselves a zero-margin certificate is not enough if the host does (`pwasm --check --host-traffic` asks for the margin, [timing-check.md](timing-check.md)).
The limits they hit (BCLK about 1.2 MHz, S/PDIF at 19.5 kHz frames, SWIM filling program memory, no carrier for infrared or radio, AC'97's receiver
above 2.5 MHz, Maple Bus at half speed, an SD card at 385 kHz on one data line, a Z80 bus that needs two external latches) are listed with the results.

**What sigrok did not judge.** Four decoders crash or misbehave on correct input and ran on a private patched copy (SWIM, Amulet ASCII, AVR PDI, RFM12); `qi` avoids a header the decoder
crashes on; for LPC the decoder reads START one clock late, so its run uses a waveform that is not strict LPC and the strict one is checked by our own monitor; for EM4305 and T55xx the
firmware had to follow the decoder's timing windows, which disagree with the datasheets. Some decoders read only part of the wire (GPIB handshakes, the Z80 address latches, the Gray-code
index, the seven-segment digit selects, SD data blocks): the rest is checked by our own models. MLX90614 is checked at the I2C layer only because sigrok's decoder for it is unfinished.
The four ARM and USB-PD protocols are bits the host built and the chip plays. 10BASE-T and HDLC have no sigrok decoder and are checked against CRC check values.

## 2. Protocols shown

The three required ones (UART, SPI, I2C) run **together, one per thread**, with the UART edges staying on their bit
grid to the clock while the other threads run. Both stretch goals are covered: **USB low-speed** in both directions
(SYNC, NRZI, bit stuffing, CRC-5, CRC-16, SE0) and **10BASE-T** frame transmit (Manchester, preamble, SFD,
FCS; transmit only). Thirty-five programs in all, with an assembler and a browser playground
(https://kaushal-a-b.github.io/Rotor/).

### A new protocol, start to finish, and what it can and cannot do

1. Write the protocol as a `.pws` program (35 examples in `programs/`), in the [playground](https://kaushal-a-b.github.io/Rotor/playground.html) (the cycle-accurate model runs in the browser and draws the waveform) or with `tools/pwasm.py`.
2. `pwasm.py prog.pws --check --tick N` proves the program meets its tick deadlines or refuses to write the output.
3. Send it over the SPI host link ([info.md](info.md#host-link)): one `WRI` frame per instruction word, `PINOWN`, `RUN`, and the data as mailbox words. The program memory is latches and
   **the chip needs a host to load it at every power-up**. The Tiny Tapeout demo board's RP2040 can send these frames; we have not tried the board and ship no loader for it (the cocotb tests send exactly these frames to the RTL).
4. Read the pins with a logic analyser. In simulation, sigrok does this.

In the last batch the blind agents needed between about a dozen and thirty tool calls per protocol (they were capped at 60). Pins: 5 inputs (`ui[4:0]`), 7 outputs, 8 bidirectional with a per-pin output enable (open drain works), plus the host link.

| Limit | Value (66.7 MHz clock; the blind tests assume the 60 MHz demonstration clock) |
|---|---|
| Bit-banged protocol | a tick every 24 clocks or more, about 2.8 Mticks/s; the six-instruction UART loop reports a missed deadline at 20 clocks |
| Bit-stream player and serial unit | one bit per 6 clocks, 11.1 Mbit/s at 66.7 MHz (the FlexRay test: 10 Mbit/s at 60 MHz) |
| Protocols driven byte by byte by the host | one mailbox word costs about 400 clocks, so bytes are 400 to 1000 clocks apart (legal on I2C and on SPI with the select held, wrong for anything with a strict inter-byte timing) |
| Memory | 160 program words, 256 data words shared by the four threads |
| Cannot do | carriers (13.56 MHz, infrared at 38 kHz) without an external modulator, analogue levels, more than 15 pins, a protocol that needs a program larger than 160 words (SWIM, LPC and the Z80 bus filled it or needed two external latches) |

## 3. What is unique

- **A barrel pipeline with hardware-timed pins.** Four threads share one pipeline, one instruction each in turn,
  so a thread's timing does not depend on the other threads (the host's use of the one memory port can still delay it by 4 clocks, which the timing certifier does not model; see [timing-check.md](timing-check.md)). A pin write is queued and takes effect on the thread's next tick,
  so edges land on the grid however long the instructions around them took.
- **A serial unit and a CRC unit** for what is too fast or too fiddly to bit-bang: NRZI, bit stuffing (USB, HDLC, CAN),
  Manchester, differential pins, end-of-packet detection, CRC-5/16/32 in one shared datapath.
- **A static timing certifier** ([timing-check.md](timing-check.md)): `pwasm.py --check` proves that a program meets
  its tick deadlines, or refuses to write the output. It is checked against the RTL.
- **A cycle-exact model** of the whole chip in Python ([model.md](model.md)) that matches the RTL pin trace at every
  clock on every test program, and also draws waveforms in the browser.
- **Hybrid memory**: 160 words of program memory in latches (half the area of flip-flops) and 256 words of data in one
  IHP SRAM macro, with a single port that the host and the threads share and a replay rule the model reproduces.

## 4. How it was built and verified

| Layer | What |
|---|---|
| Independent decoders | sigrok decodes forty-one protocols and devices from the pins ([decoders.md](decoders.md)), and with the blind test every protocol decoder it has ([sigrok_accounting.md](sigrok_accounting.md)) |
| RTL tests | cocotb on Icarus: every protocol against a model of the other end; a lockstep test against a Python model of the ISA on random programs |
| Cycle model | `tools/pwsim.py` matches the RTL's pins at every clock on all programs and on random chips |
| Formal | SymbiYosys proofs of thread isolation, pin timing and reset values, by k-induction on a copy of the core with 16-word memories (not protocol correctness; [formal.md](formal.md)). A second proof checks every instruction against a specification written from the manual, with 31 wrong cores that must fail it ([isa-proof.md](isa-proof.md)) |
| Timing proof for firmware | `tools/pwcheck.py` |
| Gate level | simulation of the placed netlist in CI (`gl_test`), and a SAT proof that the routed netlist is the same circuit as the RTL, registers matched one to one, with a planted-fault control ([equivalence.md](equivalence.md)) |
| Mutation testing | `tools/mutate.py` breaks the RTL one token or statement at a time. The unadapted score on the current RTL is 50 of 60 random mutants caught (83%); the 10 survivors are one proved equivalent, four real test gaps (since covered by tests), five not provable ([mutation.md](mutation.md)). Earlier campaigns scored 33 of 40 and 26 of 30, measured after adapting tests |
| Flow | Tiny Tapeout GDS, precheck, gate-level test and viewer all pass in CI; 8x4 tiles at 66.7 MHz |

## 5. Physical result, stated plainly

Passing the Tiny Tapeout flow at a 15 ns clock (from the CI run of the final commit; the logs are CI artifacts, not in the repository): 34,528 standard cells and one SRAM macro, 45% of the core,
0 routing DRC, LVS and antenna violations in the flow's own reports. The worst setup slack in the slowest corner is **+0.11 ns**, which is thin.
The Tiny Tapeout precheck (KLayout DRC with the sg13cmos5l rule deck, pin, boundary and layer checks) and the gate-level test pass.
**Checks that are switched off in `src/config.json`:** OpenROAD's IR-drop report (it flags the SRAM macro's LEF obstruction band, a known
failure of this flow version that other entries and the unmodified Tiny Tapeout SRAM example reach too; the GDS has no metal there and
LVS matches), and, as part of the SRAM integration, the flow's own Magic DRC, KLayout DRC and XOR and the PDN-violation and illegal-overlap error exits.
The DRC that is evidence for the final GDS is therefore the precheck's. The LEF is not edited. Details in [writeup.md](writeup.md#third-version-an-sram-data-memory).

## 6. Limits

- No silicon and no FPGA run. SWD acknowledge timing follows sigrok's decoder, not a real
  debug port.
- Hardware timing guarantees hold while a thread's work fits in its tick and while the host does not read or write the data memory or write program memory under a running thread (the one memory port: such an access costs the thread that collides with it one 4-clock slot, and a loop certified with zero margin then goes late; shown in the RTL by `test/test_pwcheck_host.py`). The certifier proves the first for a program or says no; `--host-traffic` certifies a margin of one stolen slot. The "proven on time" counts above are under this assumption.
- Ethernet is transmit only; USB has packets but no device state machine; I2C is standard mode.
- The static certifier is conservative for programs that depend on the serial unit swallowing ticks.

## 7. Where to look

| | |
|---|---|
| Architecture and instruction set | [info.md](info.md), [isa.md](isa.md) |
| Everything, in order | [writeup.md](writeup.md) |
| Programs | `programs/`, assemble with `tools/pwasm.py` |
| Run the tests | `cd test && make` (needs Icarus Verilog, cocotb, and `sigrok-cli` for the decoder checks) |
| Waveforms and playground | https://kaushal-a-b.github.io/Rotor/ |
