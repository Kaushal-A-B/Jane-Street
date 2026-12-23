# z80 (sigrok decoder `z80`) on the chip

Verdict: **works with limits**. The chip is the CPU side of a Z80 bus: it fetches from a memory that is a Python model on the pins, follows PC,
and sigrok's `z80` decoder reads back exactly the address bus, the data bus per cycle type, the disassembly and the operands, with no warnings.
Run: `cd /srv/asic-comp/blind/z80 && SIGROK_PREFIX=/tmp/sigrok/root python3 check.py` prints PASS (about 20 s).

## What the decoder needs (read from pd.py)
- Required channels: D0..D7, /M1, /RD, /WR. Optional: /MREQ, /IORQ, A0..A15 (29 in all).
- It samples on every sample (no edge condition). A cycle exists when /MREQ is low with /RD or /WR low (/M1 low = opcode fetch), or /IORQ low with /RD
  (I/O read), /WR (I/O write), or /M1 (interrupt acknowledge). Address is taken from A0..A15 at the first sample of a cycle, data from the last sample of it.
- If any one address line is missing the whole address is dropped (a partial bus reads as "unassigned"), so the address is all 16 lines or none.
- Cycles must pass through "no cycle" between each other, else "Illegal transition between control states" (the check asserts there are no warnings).
- The decoder works one cycle behind: a cycle's data and an instruction's text appear when the next cycle ends. The check accounts for that
  (the last cycle's address and data and the final HALT are not printed); it is a property of the decoder, not of the chip.

## What does not fit, said plainly
A Z80 has 16 address + 8 data + /M1 /RD /WR /MREQ /IORQ = 29 lines. The chip has 7 outputs (P0..P6) and 8 bidirectional pins (P8..P15).
It cannot present a Z80 bus; the only way is an external-latch scheme:
- P8..P15 carry AD0..AD7: low address byte, high address byte, then the data byte (8085-style multiplexing).
- P0..P4 are /M1 /RD /WR /MREQ /IORQ; P5 (ALEL) and P6 (ALEH) clock two external 8-bit latches (74HC573 class), whose outputs are A0..A15.
- So a real board needs two latch chips and the chip's bus is not Z80-pin-compatible (a Z80 CPU socket cannot be driven directly); the latches
  are modelled in check.py (`Board`, closing on the falling edge of ALEL / ALEH), and the decoder's A0..A15 channels are the latch outputs,
  its D0..D7 channels the resolved P8..P15 (chip or memory, whoever drives). The recorded capture is therefore not "the chip's pins"
  alone but the chip's pins plus the modelled latches and memory; this is stated here because it is the honest boundary.
- Speed: one bus cycle takes 160 to 190 clocks (about 3 us at 60 MHz), i.e. an opcode fetch per 3 us. A real Z80 at 4 MHz does one in 1 us;
  the chip is roughly 1/3 of that for M1 cycles (an instruction with operands is 2 to 4 cycles). Nothing in the decoder depends on the speed.
- No /WAIT, /BUSRQ, /RFSH, /HALT, /INT, /NMI, /RESET lines. Interrupts: the interrupt-acknowledge cycle (M1 + IORQ low, vector byte read) is generated at the start of a
  run when the host sets bit 15 of the start word; the chip does not execute the vector (no RST push, no SP). HALT stops the chip instead of repeating NOP fetches.

## The firmware (`firmware.pws`, new, 135 words of 160, thread 0)
A bus-cycle engine (`cyc`, 35 words) plus a Z80 subset interpreter: NOP, LD A,n, INC A, LD (nn),A, LD A,(nn), OUT (n),A, IN A,(n), JP nn, HALT.
OUT/IN put A on A8..A15 like a real Z80. No other opcode is meaningful (it is treated as a 3-byte instruction; that is not checked).
The payload reaches the pins through the chip: the program is in the Python memory, the chip fetches it, so the next address, the operands and the
values written (INC A, IN A, LD A,(nn) results written back out by later stores) depend on what the chip read and computed. The mailbox carries
the start PC and the interrupt flag; the chip returns A at HALT, which the check compares with its own model.

## check.py
Three runs in one capture: P1 (LD/INC/store, OUT, IN, a store of the IN value, read-back of RAM the chip wrote), P2 (starts with an
interrupt-acknowledge cycle, NOP, JP, reads RAM written in run 1, OUT/IN with other ports), P3 (different constants, INC chain, read-back). 25 instructions, 67 bus
cycles (26 fetches, 30 memory reads, 5 writes, 2 I/O reads, 4 I/O writes, 1 interrupt acknowledge). Asserted equal to an independent reference
model (`run_reference`, not derived from the firmware): sigrok's address list, memory-read / memory-write / I/O-read / I/O-write data lists, the instruction list
(texts such as `LD (8000h),A`, `IN A,(0A0h)`, `JP 0110h`), the operand (rop/wop) lists, no warnings, A at HALT through the mailbox, and the writes the memory
model saw (/WR rising). The memory returns RAM written earlier, and the I/O device returns a function of the full 16-bit port address, so a wrong address changes the result.
Mutations of the firmware (INC by 2, a store done as a read, A8..A15 not output, ALEH level wrong) each make the check fail.

## Hard parts, hardware limits hit
- The first version decoded garbage addresses: the memory model had been told nothing while the host's frames advanced the clock, so the board is a hook on
  `b.chip.hooks` (not a `device=` of `run`) and ignores the first 150 clocks (the chip's reset pin state would look like a write).
- The interrupt cycle first used /MREQ low by mistake (pattern 0x06); the decoder then saw no cycle at all. It is /M1 low, /IORQ low, /MREQ high (0x0E).
- Instruction slot: 4 clocks, so a strobe is 4 instruction slots wide (about 16 clocks); data is read by `csrr PINS` three slots after /RD falls (the input synchroniser).
- Program memory is the limit for adding opcodes: 135 of 160 words.
- 3 to 4 tool calls were spent on the above; about 36 tool calls in total for both protocols.

## Timing certification
`python3 tools/pwasm.py blind/z80/firmware.pws --check --tick 24 -o /tmp/z.hex` prints CERTIFIED, but only vacuously: the firmware never starts the bit clock
(TCFG = 0, pins written with POUT), so there is no deadline to prove ("late flag: VACUOUS, timed writes: NONE"). The bus timing is whatever the instruction count gives;
the decoder only needs the ordering of edges.
