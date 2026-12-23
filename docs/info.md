<!---
This file is used to generate the project datasheet.
-->

## How it works

Rotor is a small processor built to emulate serial protocols on its pins. It
has four hardware threads that share one pipeline in strict rotation, so every
thread runs one instruction every four clocks no matter what the other three
are doing. A thread's timing never depends on its neighbours.

The idea that makes protocols easy is that software decides **what** a pin does
and hardware decides **when**. Each thread has its own bit clock, a 24-bit phase
accumulator whose carry is the thread's tick. Three things are tied to the tick
instead of to instruction timing:

- **Timed writes.** `csrw rN, TOUT` queues a pin value. It appears on the pins
  exactly on the next tick. The program only has to finish before that tick.
- **Timed samples.** On every tick the input pins are latched into `SMP`. The
  program reads the value after `sync`, and it is the value at the tick edge.
- **Hard resync.** A chosen pin edge can reload the phase, so a receiver aligns
  its bit clock to the incoming data. A UART receiver needs one `sync` to land in
  the middle of the start bit.

Because the accumulator is 24 bits wide, bit rates are set to a few parts per
million of any ratio of the system clock. A tick every 433.33 clocks works as
well as one every 64. When a program is too slow for its tick rate, the thread
sets a `late` flag that the host can read.

Four threads can run four different protocols at the same time. Pins are
assigned to threads through a per-pin ownership table, set by the host.

### Pins

| Pins | Use |
|---|---|
| `ui[4:0]` | input pins P0 to P4 |
| `ui[5]`, `ui[6]`, `ui[7]` | host link: SCK, MOSI, CS_N |
| `uo[6:0]` | output pins P0 to P6 |
| `uo[7]` | host link MISO |
| `uio[7:0]` | bidirectional pins P8 to P15, output enable is per pin, so open drain works |

### Host link

An SPI slave, mode 0, MSB first, 32-bit frames: `cmd[31:24] addr[23:16] wdata[15:0]`.
The command runs when CS_N rises after exactly 32 clocks. The first 16 bits shifted
out on MISO during a frame are the result of the previous read command.
SCK must be slower than the system clock divided by 10.

| Command | Meaning |
|---|---|
| `01` WRI | write program word: addr = address, wdata = instruction |
| `03` RUN | wdata[3:0] = which threads run |
| `04` PCRST | wdata[3:0] = reset these threads' PC, flag and timing state |
| `05` PINOWN | addr 0: pins 0 to 7, addr 1: pins 8 to 15. Two bits per pin pick the owning thread |
| `06` MBXW | write a 16-bit word to thread addr[1:0]'s mailbox input |
| `07` MBXR | read thread addr[1:0]'s mailbox output (result in the next frame) |
| `08` STAT | read `{mailbox out valid[3:0], in valid[3:0], late[3:0], running[3:0]}` |
| `09` RDREG | read register: addr = thread * 8 + register |
| `0A` RDPC | read `{flag, pc}` of thread addr[1:0] |
| `0B` CLRLATE | wdata[3:0] = clear the late flags of these threads |
| `0C` SETPC | set the PC of thread addr[1:0] to wdata[7:0] |
| `0D` RAMW | write data memory word addr[7:0] = wdata |
| `0E` RAMR | read data memory word addr[7:0] (result in the next frame) |

### Instruction set

16-bit instructions, 160 words of program memory (latches) and 256 words of data memory (SRAM macro) shared by all threads, eight
16-bit registers per thread, one condition flag per thread. The full reference
with encodings is in `docs/isa.md`. Branch targets are absolute 8-bit addresses.

| Group | Instructions |
|---|---|
| Moves, ALU | `ldi ldh li mov add sub and or xor addi andi ori xori shli shri` |
| Tests (set the flag) | `tz tbit teq tltu teqi tpin` |
| Control | `jmp bt bf call ret djnz halt` |
| Waiting | `sync` (wait for the thread's tick), `wpin` (wait for a pin level) |
| System registers | `csrr csrw`: timer, mailbox, pins, timed outputs, serial unit, CRC |

### Serial unit and CRC

For protocols that are too fast to bit-bang, every thread also has a transmitter
and a receiver that run on the thread's ticks without instructions: NRZI,
bit stuffing, Manchester coding, differential pin pairs, and end-of-packet
detection. A shared CRC unit handles any reflected CRC up to 32 bits. This is
what carries USB low-speed (1.5 Mbit/s) and 10BASE-T frames. Details are in
`docs/isa.md`.

### Included programs

`programs/` holds thirty-five pieces of firmware, none of them known to the hardware. The pins of forty-one
protocols and devices are decoded correctly by sigrok, independent open-source decoders (`docs/decoders.md`):

- Buses: UART transmit and receive, an SPI master, an I2C master with clock
  stretching, a USB low-speed packet transmitter and receiver with CRC5 and CRC16,
  a 10BASE-T frame transmitter with Manchester coding and the CRC-32 frame check
  sequence, a JTAG master that reads an IDCODE (71 words), a PS/2 receiver (41 words),
  a WS2812 LED strip driver (56 words).
- Industrial and hobby: Modbus RTU requests with CRC-16 and even parity (93 words),
  DShot motor commands (49 words), a 1-Wire master with the Dallas CRC-8 (103 words),
  an RC5 infrared remote (33 words), a DMX512 stage lighting controller (59 words),
  MIDI output with running status (63 words), a LIN master with parity and
  checksums (107 words), an NEC infrared remote with repeat codes (80 words), a CAN 2.0A transmitter (95 words),
  an HDLC frame transmitter with FCS-16 (84 words).
- Generic hosts and engines: an SPI host with modes 0 to 3 and chip select under host
  control (96 words), which runs an SD card initialisation, a MAX7219, WS2801 and APA102 LED strips and flash chips
  without any new firmware; a clocked two-wire engine with a bidirectional data pin (86 words), which runs ARM SWD and
  Ethernet MDIO; a UART with 5 to 9 data bits, parity and one or two stop bits (87 words).
- Audio, access control, lighting: I2S (53 words), a Wiegand card reader (52 words), DALI (47 words).
- Record and replay: a waveform recorder (37 words) that stores every change of the input pins in the data
  memory, and a player (27 words) that plays it back with the recorded timing. A protocol with no firmware can be
  recorded from a real device and replayed.
- Device emulation, where the chip is the slave: an SPI flash that answers its
  JEDEC ID and sequential reads (77 words), an I2C temperature sensor with a
  pointer register, a writable config register and a temperature that changes
  (142 words), and a PS/2 keyboard that sends scan codes (51 words).

UART, SPI and I2C and one more run at the same time, one per thread, and the UART
output stays on its bit grid to the clock while the others run.

## How to test

The simulation tests need Icarus Verilog and cocotb:

```
cd test
make
```

They cover a lockstep comparison with a Python model on random programs, the
four protocols against behavioural device models, exact bit timing, independence
of the threads, the missed-deadline flag, the CRC unit against published check
values, USB low-speed packets in both directions against an independent Python
model of the wire format, and a decoded 10BASE-T frame whose FCS is checked with
zlib, and the WS2812, JTAG, PS/2, Modbus, DShot, 1-Wire, RC5, DMX512, MIDI, LIN, NEC, SPI flash and I2C
sensor firmware against behavioural models of the other end. The pin waveforms are also decoded by sigrok
(install `sigrok-cli`) and compared with what was sent. Gate-level runs a
short subset. The formal properties are in `formal/`:

```
formal/run.sh prove cover cover_prog      # needs SymbiYosys, Yosys and Z3; what is and is not proved: docs/formal.md
```

To use the chip, a host microcontroller:

1. assembles a program with `tools/pwasm.py program.pws -DSTEP_LO=... -DSTEP_HI=... -o program.hex`
2. writes every word with `WRI`
3. assigns pins with `PINOWN` and a start address with `SETPC`
4. starts it with `RUN`, then sends and receives data through the mailbox

The bit-clock step for a tick every N system clocks is `floor(2^24 / N)`. The spacing between ticks is exactly N clocks only when N divides 2^24; otherwise it is N or N+1 clocks and the average rate is right to a few parts per million.

## External hardware

A host microcontroller (the Tiny Tapeout demo board's RP2040 works) for the SPI
link. Protocol pins need whatever the protocol needs: a level shifter or
transceiver on a Pmod, and pull-up resistors on the I2C lines.
