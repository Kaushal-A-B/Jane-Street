# mcs48 (sigrok decoder `mcs48`) on the chip

Verdict: **works** (with the modelling limits below). The chip is the CPU side of an 8048 system fetching from external program memory; sigrok's `mcs48` decoder
reads back exactly the `address:data` of every program memory read, in order, for two different programs.
Run: `cd /srv/asic-comp/blind/mcs48 && SIGROK_PREFIX=/tmp/sigrok/root python3 check.py` prints PASS.

## What the decoder needs (read from pd.py)
- Channels: ALE, /PSEN, D0..D7, A8..A11 (13 required) and an optional A12.
- It waits for a falling edge of ALE (then takes the address: D0..D7 = A0..A7 and A8..A11) and a rising edge of /PSEN (then takes the data from D0..D7);
  it prints `AAAA:DD` from the address edge to the data edge. Nothing is decoded before the first ALE pulse.
- Only program-memory reads matter to it; /RD, /WR and external data memory (MOVX) are not in its channel list.

## Fit to the 16 pins
It fits with no tricks: P0 ALE, P1 /PSEN, P2..P5 A8..A11 (the 8048's port 2 low nibble), P8..P15 the multiplexed bus (port 0), 6 outputs + the bus;
P6 is free (the optional A12 is not wired). The address latch an 8048 system needs (8212/74HC373) is inside the ROM model (it closes on the falling ALE),
not on the capture: the decoder does its own latching. The memory model has to hold its data a couple of clocks after /PSEN rises (`Rom.HOLD`, like a ROM's output
hold time), because the decoder takes the data in the sample where /PSEN rises; with a hold of 0 sigrok decodes 0xFF for every byte (tested), while the chip itself
still reads the right byte, since it samples earlier.

## The firmware (`firmware.pws`, new, 138 words of 160, thread 0)
`cyc` (one program-memory read, 20 words) plus an 8048 subset interpreter: NOP, INC A, CLR A, MOV A,#n, ADD A,#n, MOVP A,@A, MOV Rr,A, MOV A,Rr, MOV Rr,#n,
DJNZ Rr,addr, JMP addr11. R0..R7 are in data memory. The mailbox carries the start PC and the number of instructions; the chip returns A at the end.
Not modelled: SEL MB0/MB1 (A11 is always 0 after a JMP), CALL/RET, conditional jumps other than DJNZ, the wrap of the PC inside a 2K bank, MOVP in the
last byte of a page (the reference asserts the programs avoid it), MOVX / port instructions, A12.
Other opcodes are treated as 2-byte NOPs and are not meaningful.

## check.py
Two runs (start 0x000 with 15 instructions, start 0x37C with 18) in one capture: 55 program-memory reads. The programs use ADD then `MOVP A,@A` (the table
address is computed by the chip: page 0 entry 0x14, page 3 entry 0x90), a DJNZ loop (3 trips, and 4 trips across a page boundary 0x37F/0x380), JMP to page 5 and
page 4 (A8..A10 pins change). Expected values are from an independent reference model (`run_reference`); asserted equal: the sigrok annotation list
(`0000:23`, `0001:05` ...), the ROM model's own list of reads at /PSEN rising, and A at the end of each run through the mailbox. Mutations of the firmware (A8..A11
shifted wrong, DJNZ decode wrong, MOVP page dropped, ADD turned into SUB) each make the check fail.

## Hardware limits hit
- One program-memory read takes 130 to 180 clocks (3 us at 60 MHz); a real 8048 at 6 MHz does one per 2.5 us, so the speed is in the same range. Nothing in
  the decoder depends on it.
- Program memory is 138 of 160 words, so there is room for only a few more opcodes.
- First version: the bench's `device=` callback is not called while a host frame is clocked (the chip starts running during the frame), so the ROM is a hook on
  `b.chip.hooks`; and it ignores the first 150 clocks (the chip's pins are all 0 until the firmware sets the idle levels).
- About 36 tool calls in total for both protocols (z80 and mcs48).

## Timing certification
`python3 tools/pwasm.py blind/mcs48/firmware.pws --check --tick 24 -o /tmp/m.hex` prints CERTIFIED, vacuously: the bit clock is never started, pins are written
with POUT, so there is no deadline ("late flag: VACUOUS, timed writes: NONE"). Bus timing is the instruction count; the decoder needs only the order of edges and
the hold of the data at /PSEN rising.
