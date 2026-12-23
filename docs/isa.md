# Rotor instruction set

## Machine

- 4 threads, round robin. Each thread issues one instruction every 4 clocks.
- 16-bit instructions, 160 words of program memory (latches) shared by all threads, and 256 words
  of data memory (an SRAM macro, see Data memory).
- Per thread: 8 registers `r0`..`r7` (16 bits), 8-bit PC, 8-bit link register,
  one flag `F`.
- A thread that executes `sync` or `wpin` and is not ready retries on its next
  slot. Other threads are not affected.

## Encoding

```
15..11  opcode
10..8   rd    (register, or source for csrw and tests)
 7..5   rs
 7..0   imm8 / branch target
 4..0   csr number
```

| Op | Mnemonic | Meaning |
|---|---|---|
| 0 | `nop` | |
| 1 | `halt` | stop this thread (the PC moves on, `RUN` resumes it) |
| 2 | `ret` | PC = link register |
| 3 | `sync` | wait until the thread's tick, then consume it |
| 4 | `ldi rd, imm8` | rd = imm8 |
| 5 | `ldh rd, imm8` | rd = {imm8, rd[7:0]} |
| 6 | `addi rd, imm` | rd += sign-extended imm8 |
| 7 | `andi rd, imm8` | rd &= imm8 (upper byte cleared) |
| 8 | `ori rd, imm8` | rd \|= imm8 |
| 9 | `xori rd, imm8` | rd ^= imm8 |
| 10 | `mov rd, rs` | rd = rs |
| 11 | `add rd, rs` | rd += rs |
| 12 | `sub rd, rs` | rd -= rs |
| 13 | `and rd, rs` | rd &= rs |
| 14 | `or rd, rs` | rd \|= rs |
| 15 | `xor rd, rs` | rd ^= rs |
| 16 | `shli rd, n` | rd <<= n, n = 0..15 |
| 17 | `shri rd, n` | rd >>= n, logical |
| 18 | `tz rd` | F = (rd == 0) |
| 19 | `tbit rd, n` | F = rd[n] |
| 20 | `teq rd, rs` | F = (rd == rs) |
| 21 | `tltu rd, rs` | F = (rd < rs), unsigned |
| 22 | `teqi rd, imm8` | F = (rd == imm8) |
| 23 | `tpin pin, lvl` | F = (synchronised input pin == lvl) |
| 24 | `jmp addr` | |
| 25 | `bt addr` | branch if F |
| 26 | `bf addr` | branch if not F |
| 27 | `call addr` | link = PC + 1, one level only |
| 28 | `djnz rd, addr` | rd -= 1, branch if the result is not 0 |
| 29 | `wpin pin, lvl` | wait until the pin has this level |
| 30 | `csrr rd, csr` | rd = csr |
| 31 | `csrw rs, csr` | csr = rs |

`li rd, imm16` is an assembler shortcut for `ldi` plus `ldh`.

## System registers

| # | Name | Access | Meaning |
|---|---|---|---|
| 0 | `STEPL` | rw | bit-clock step, bits 15:0 |
| 1 | `STEPH` | rw | bit-clock step, bits 23:16 |
| 2 | `INIT` | rw | phase loaded by a resync edge or by starting the clock, upper 16 bits of the 24-bit phase |
| 3 | `TCFG` | rw | `[3:0]` resync pin, `[4]` resync on rising edge (`T_RISE`), `[5]` on falling edge (`T_FALL`), `[6]` clock runs (`T_RUN`), `[7]` an edge also starts the clock (`T_RSRUN`) |
| 4 | `TSTAT` | r / w | read `{timed write pending, late, tick pending}`. Write bit 0 clears tick pending, bit 1 clears late |
| 5 | `TID` | r | thread number |
| 6 | `MBXI` | r | mailbox from the host, reading consumes it |
| 7 | `MBXO` | w | mailbox to the host |
| 8 | `MBXS` | r | bit 0 = input waiting, bit 1 = output not yet read |
| 9 | `PINS` | r | all 16 input pins, synchronised |
| 10 | `SMP` | r | the pins as they were at the last tick |
| 11 | `POUT` | rw | output pin values, effective immediately |
| 12 | `POE` | rw | output enables, effective immediately (only P8..P15 can tri-state) |
| 13 | `TOUT` | rw | output values that take effect on the next tick |
| 14 | `TOE` | rw | output enables that take effect on the next tick |
| 15 | `TXD` | rw | next transmit chunk, up to 16 data bits (see Serial unit) |
| 16 | `TXN` | rw | bit count of the next chunk, 1 to 16. Writing a nonzero value queues the chunk |
| 17 | `TXCFG` | rw | transmitter configuration |
| 18 | `RXCFG` | rw | receiver configuration. Writing it resets the receiver |
| 19 | `RXD` | r | received 16-bit word, reading clears `rx_full` |
| 20 | `SUS` | r / w | serial unit status. Writing 1s to bits 2, 3, 4 clears those flags |
| 21 | `CRCPL` | rw | CRC polynomial, bits 15:0 (reflected form) |
| 22 | `CRCPH` | rw | CRC polynomial, bits 31:16 |
| 23 | `CRCSL` | rw | CRC state, bits 15:0 |
| 24 | `CRCSH` | rw | CRC state, bits 31:16 |
| 25 | `CRCN` | rw | number of bits fed per `CRCIN` write, 1 to 16 (reset value 8) |
| 26 | `CRCIN` | w | feed the low `CRCN` bits of the value into the CRC, LSB first |
| 27 | `SCFG` | rw | bit stuffing options: `[0]` transmit after 5 instead of 6, `[1]` transmit identical-bit stuffing (CAN), `[2]` receive after 5, `[3]` receive identical-bit stuffing |
| 28 | `DADDR` | rw | data pointer, 8 bits, one per thread |
| 29 | `DATA` | rw | data memory word at the pointer; the pointer goes up by one after each read or write |
| 30 | `DATAN` | rw | the same word, the pointer stays |

The bit clock is a 24-bit phase accumulator. Each system clock it adds `STEP`.
The carry out is the tick. A tick period of N clocks is `STEP = round(2^24 / N)`; the spacing is exactly N clocks only when N divides
2^24, otherwise the ticks are N-1, N or N+1 clocks apart (the least spacing for a given `STEP` is `floor(2^24 / STEP)`, which is what the timing certifier checks against, see
[timing-check.md](timing-check.md)).
Writing `TCFG` clears tick pending. When the write turns `T_RUN` on, the
phase is loaded from `INIT`, so the first tick comes after `(2^24 - INIT*256) / STEP`
clocks. Pending ticks are consumed by `sync`. A tick that arrives while the previous
one is still pending sets `late`. `late` stays set until a write to `TSTAT`
with bit 1, the host command `CLRLATE`, or `PCRST`.

A resync edge on the pin selected in `TCFG` loads the phase from `INIT`, clears
tick pending, and, with `T_RSRUN`, starts the clock.

## Timing of a typical loop

```
bit:    mov  r6, r3
        andi r6, 1
        csrw r6, TOUT      ; the new level shows up on the next tick
        shri r3, 1
        sync               ; that tick has happened
        djnz r5, bit
```

The work between two `sync`s must fit in one tick. The six-instruction loop above
is the UART transmit loop. It was measured to keep up with a tick every 24 clocks
and to report `late` at 20. Faster rates need fewer instructions per tick.

## Pin ownership

Every pin has an owner thread set by the host (`PINOWN`, two bits per pin, reset
value thread 0). The pin shows the owner's `POUT` bit, and for P8 to P15 the
owner's `POE` bit as the output enable. Every thread can read every input pin.

## Serial unit

Every thread has a transmitter and a receiver that work on the thread's ticks
without any instructions. They exist for protocols that are too fast to bit-bang
or need a lot of bookkeeping per bit.

### Transmitter

Data goes out LSB first, one bit per tick (two ticks per bit in Manchester mode).
`TXD` and `TXN` fill a holding slot. When the shifter is empty the slot moves into
it on the next tick, so a program that refills the slot while a chunk is being
sent produces a gapless stream. The first bit of a stream appears on the first
tick after the chunk is queued. Write `TXD` only when `SUS` bit 1 is clear.

`TXCFG`:

| Bits | Meaning |
|---|---|
| 1:0 | 0 plain (level = bit), 1 NRZI (0 toggles, 1 holds), 2 Manchester (IEEE 802.3: 1 is low to high) |
| 2 | bit stuffing: a 0 is inserted after six 1s (five with `SCFG[0]`), including after the last data bit. With `SCFG[1]` the rule is CAN's: after five equal bits (`SCFG[0]` set) a bit of the opposite level is inserted, and it counts as the first bit of the next run |
| 3 | also drive the complement on a second pin |
| 7:4 | output pin |
| 11:8 | complementary output pin |
| 12 | line level before the first bit, for NRZI |
| 13 | invert the Manchester polarity |
| 14 | switch the output enables of the pins on while sending |

`SUS` bit 0 is "busy": data is still queued, or a stuffed bit is still owed. It
clears at the tick that sends the last bit, so a program that waits on it can
queue an end-of-packet pattern for the very next tick with `TOUT`.

### Receiver

`RXCFG`: bit 0 enable, bit 1 NRZI decode, bit 2 remove stuffed bits (a stuffed
bit that is not 0 sets `rx_err`; with `SCFG[3]` the rule is CAN's, and a stuffed bit
equal to the one before it sets `rx_err`; with `SCFG[2]` the run is 5 long), bit 3 differential (both pins low ends the
packet), bits 7:4 input pin, bits 11:8 second input pin, bit 12 line level before
the first bit. On every tick the pins are sampled and the bit is shifted into a
16-bit word. After 16 bits `rx_full` is set. A second full word before the first
was read sets `rx_err`. When both pins are low in differential mode `rx_eop` is set
and the receiver stops. The bits of a partial last word are in the top of `RXD`,
`SUS[12:8]` is how many there are.

`SUS`: bit 0 transmitter busy, bit 1 transmit slot full, bit 2 `rx_full`, bit 3
`rx_eop`, bit 4 `rx_err`, bits 12:8 received bit count.

A thread does not get a `late` flag for ticks while its transmitter is busy or its
receiver is enabled, since the hardware is consuming them.

## CRC unit

A `CRCIN` write is processed in three steps, one per clock (6, 5 and 5 bits), by logic
shared with the other threads. The thread's next instruction reads the state exactly
when the last step has stored it, so software never sees a half-updated CRC.

A 32-bit state, a 32-bit polynomial and a bit count per thread, with one shared
datapath. It is reflected (LSB first), and the width follows the polynomial, so
the same unit does CRC-5, CRC-16 and CRC-32. The state must hold only the bits of
the CRC width at the start.

| Protocol | `CRCP` | initial state | `CRCN` | result |
|---|---|---|---|---|
| Ethernet CRC-32 | `EDB88320` | `FFFFFFFF` | 16 | complement of the state |
| USB CRC-16 | `A001` | `FFFF` | 16 | complement of the state |
| USB CRC-5 | `14` | `1F` | 11 | complement of the state |

Both USB checks leave a fixed residue when the received CRC is fed in after the
data: `B001` for CRC-16 and `06` for CRC-5 in this reflected register.

## Data memory

256 words of 16 bits, shared by all threads, in one SRAM macro (IHP RM_IHPSG13_1P_256x16). Each thread has a pointer,
`DADDR` (8 bits, reset to 0). `csrr` or `csrw` of `DATA` reads or writes the word at the
pointer and then adds one to it (wrapping from 255 to 0). `DATAN` does the same without
moving the pointer. The word read by an instruction is the one the memory held when
the previous instruction of the thread finished, so a write can be read back by the next
instruction. The memory is not cleared by reset and starts with undefined contents.

The host reaches the same memory with `RAMW` (`0D`: addr, wdata) and `RAMR` (`0E`). The memory has one port: a host access takes it for one clock, and the thread whose own data access falls in that clock repeats the instruction in its next slot (4 clocks late). No access is lost, and the thread repeats, not the host: a host write is never overwritten by the thread's access in that clock. A program memory write from the host (`WRI`) likewise costs the thread that was fetching in that clock one slot. This moves the thread's later instructions and its timed pin edges by 4 clocks, so the static timing check (`docs/timing-check.md`) assumes that the host does neither while a bit clock runs, or budgets a slot for it with `--host-traffic`. The page register `RAMP` (`0F`) is accepted but has no effect, because the frame's 8-bit address field already reaches every word.