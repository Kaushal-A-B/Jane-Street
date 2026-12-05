# Pinwheel instruction set

## Machine

- 4 threads, round robin. Each thread issues one instruction every 4 clocks.
- 16-bit instructions, 256 words of program memory shared by all threads.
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

The bit clock is a 24-bit phase accumulator. Each system clock it adds `STEP`.
The carry out is the tick. A tick period of N clocks is `STEP = round(2^24 / N)`.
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
