# Rotor in five minutes

Entry for the Jane Street protocol emulator ASIC competition, by Kaushal Aditya Bhooshan and Divyaansh
Dhingra (IIT Dharwad). This page follows the order in which the competition says entries are judged:
flexibility, protocols shown, what is unique, how it was built and verified, and the write-up.
The long version is [writeup.md](writeup.md).

## 1. Flexibility: can it speak a protocol it was not designed for?

Rotor has no UART block, no SPI block and no I2C block. It is a four-thread processor whose pins are
driven by hardware timers: software decides **what** a pin does, a per-thread bit clock decides **when**.
Every protocol below is firmware loaded into the same silicon, and none of it is known to the hardware.

The evidence is not our own models agreeing with our own firmware. The pin waveforms of **forty-one protocols and
devices** (and, with the blind test below, every protocol decoder sigrok has: 104 of its 112, the other eight measure or filter) are decoded by **sigrok**, the open-source logic-analyser decoders other people wrote, and must
read back exactly what was sent ([decoders.md](decoders.md)):

UART in seven frame formats (5 to 9 data bits, parity, 1 or 2 stop bits), SPI in all four modes, I2C,
JTAG, ARM SWD, Ethernet MDIO, CAN, LIN, 1-Wire, MIDI, Modbus RTU, DMX512, NEC and RC5 infrared, WS2812 and
WS2801 LEDs, USB low-speed, I2S, Wiegand, DALI, and, with the chip on the other side of the wire, an SPI flash,
an LM75 temperature sensor and a PS/2 keyboard. Two generic firmware programs, an SPI host and an I2C master,
also drive an SD card, a MAX7219 display, an APA102 strip, a 24C02 EEPROM and a DS1307 clock. A new device is a
new sequence of bytes. And for a protocol nobody wrote firmware for, `capture` records a real device's pins into the
data memory and `replay` plays them back to the tick; an NEC remote, a UART string and an RC5 frame were replayed that way
and decoded by sigrok. To avoid showing only what we chose, a public random draw of sigrok decoders (fixed seed, drawn once,
`tools/draw_protocols.py`) gave twelve protocols; all twelve work: Nunchuk, DS2408, DS2433, ST7735, 93C46 Microwire, parallel bus,
DCF77, stepper motor, HDMI-CEC, FlexRay at 10 Mbit/s (header and frame CRC checked by the decoder), the Commodore IEC bus, and the
MLX90614 at the I2C layer (sigrok's decoder for that chip is unfinished; see [decoders.md](decoders.md)). 10BASE-T Ethernet and HDLC are checked against zlib's CRC-32 and the CRC-16/X.25 check value.

**Blind test.** To avoid showing only what we chose, 43 more protocols were drawn at random (three draws, seeds fixed and committed
before anything was written; the five left over from the third were run afterwards) and handed to 43 separate agents with a fresh context, who had only the instruction set, the assembler
and a bench. First six: Qi wireless charging, TDM audio, RC-6 infrared, STM8 SWIM, S/PDIF and the ENC28J60 Ethernet controller.
Then twenty: ATSHA204A, DS28EA00, MXC6225XU, MRF24J40, nRF24L01, Oregon Scientific OOK, Amulet ASCII, DSI, CC1101, AC'97, OOK,
Maple Bus, PCA9571, GPIB, IEEE-488, RTC-8564, NES gamepad, ADE77xx, EM4100 and T55xx. Then twelve: SDA2506, ADNS-5020, EM4305, X2444M,
SD card, TCA6408A, RFM12, AM230x, AVR PDI, TLC5620, OOK visualisation and the PT2262 remote-control encoder; the last five were ADF435x, AUD, AVR ISP, PAN1321 and PWM. All 43 decode exactly as
sent in sigrok, and the firmware replays on the RTL with every output pin equal to the model's at every clock. Eighteen of the thirty-seven
after the first six needed new firmware; the others ran on programs we already had (`spi_host`, `i2c_master`, `stream_tx` and so on).
Thirty-two of those thirty-seven are proven on time by the certifier; five are not (the four that reuse `stream_tx`, and AC'97), and are
shown only by running. The limits they hit
(BCLK about 1.2 MHz, S/PDIF at 19.5 kHz frames, SWIM filling program memory, no carrier for infrared or radio, AC'97's receiver
above 2.5 MHz, Maple Bus at half speed, no timeout on GPIB handshakes, an SD card at 385 kHz on one data line) are listed with the results in
[blind/RESULTS.md](../blind/RESULTS.md). The agents are language models of the same family as our own assistant, not human
strangers; that file says so.

**Every sigrok decoder.** After those draws the random pool was empty. Our own list had set aside 28 decoders as "not protocols" before the first draw; nineteen of
them read a pin or a bus, so they were run the same way: LPC, USB Power Delivery, Miller coding, Morse, Gray-code encoders, seven-segment displays, a Z80 and an 8048 bus,
CFP and XFP module registers, EDID and HDCP over DDC, MIPS EJTAG, STM32 JTAG, SSI32, USB control requests, and ARM TPIU, ITM and ETM trace. This batch is **not a random draw**
(there was nothing left to draw from; nothing was chosen or dropped), and it needed nine new firmware programs for ten protocols (the two JTAG ones share one) against nine
that reused programs we already had. The remaining eight of sigrok's 112 decoders (`counter`, `jitter`, `timing`, `guess_bitrate`, `signature`, `common`, `i2cdemux`,
`i2cfilter`) measure or filter and read no wire. So every protocol decoder sigrok has, 104 of 112, has run on the chip; a script
(`tools/sigrok_accounting.py`, output in [sigrok_accounting.md](sigrok_accounting.md)) fails if one has no entry. Honest limits: the Z80 bus needs two external
latches (modelled in the check), five of the nineteen are shown on time only by running, and the four ARM and USB-PD ones only play bits that the host built.

## 2. Protocols shown

The three required ones (UART, SPI, I2C) run **together, one per thread**, with the UART edges staying on their bit
grid to the clock while the other threads run. Both stretch goals are covered: **USB low-speed** in both directions
(SYNC, NRZI, bit stuffing, CRC-5, CRC-16, SE0) and **10BASE-T** frame transmit (Manchester, preamble, SFD,
FCS; transmit only). Thirty-five programs in all, with an assembler and a browser playground
(https://kaushal-a-b.github.io/Rotor/).

## 3. What is unique

- **A barrel pipeline with hardware-timed pins.** Four threads share one pipeline, one instruction each in turn,
  so a thread's timing never depends on the others. A pin write is queued and takes effect on the thread's next tick,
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
| Formal | SymbiYosys proofs of thread isolation and pin timing |
| Timing proof for firmware | `tools/pwcheck.py` |
| Gate level | simulation of the placed netlist in CI (`gl_test`), and a SAT proof that the routed netlist is the same circuit as the RTL, registers matched one to one, with a planted-fault control ([equivalence.md](equivalence.md)) |
| Mutation testing | `tools/mutate.py` breaks the RTL one token at a time: 33 of 40 random mutants were caught, the 7 survivors exposed four real test gaps (fixed) and three equivalent or dead changes ([mutation.md](mutation.md)) |
| Flow | Tiny Tapeout GDS, precheck, gate-level test and viewer all pass in CI; 8x4 tiles at 66.7 MHz |

## 5. Physical result, stated plainly

Passing the Tiny Tapeout flow at a 15 ns clock: 34,528 standard cells and one SRAM macro, 45% of the core,
0 DRC, LVS and antenna violations. The worst setup slack in the slowest corner is **+0.11 ns**, which is thin.
OpenROAD's IR-drop report is switched off because it flags the SRAM macro's LEF obstruction band (a known
failure of this flow version that other entries and the unmodified Tiny Tapeout SRAM example reach too; the GDS has no metal there and
LVS matches). The LEF is not edited. Details in [writeup.md](writeup.md#third-version-an-sram-data-memory).

## 6. Limits

- No silicon and no FPGA run. SWD acknowledge timing follows sigrok's decoder, not a real
  debug port.
- Hardware timing guarantees hold while a thread's work fits in its tick. The certifier proves that for a program or says no.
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
