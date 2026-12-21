# ADE77xx (Analog Devices energy metering, ADE7758 register map) on Pinwheel: notes

Verdict: **works with limits**. The chip speaks the ADE77xx SPI protocol (command byte = register address, bit 7 set for a write, then
1 to 3 data bytes as wide as the register). sigrok `spi` + `ade77xx` decodes all 178 transactions exactly as sent.
The limit: the command/data sequence is sequenced by the host (one mailbox word per byte), and the metering IC is a Python model.

## What was done
- Firmware: `programs/spi_host.pws` **reused unchanged** (no `firmware.pws`). Mode 3 (CPOL=1, CPHA=1, the ADE7758 mode), 8 bits, MSB first,
  SCLK = P1, DIN/MOSI = P2, CS = P3 (active low), DOUT/MISO = input P1 (assembled with `MISOPIN=1`). Program size 130 words of 160.
- `check.py` has the access layer and an ADE7758 model on the pins (register file with the datasheet widths, read-only measurement
  registers with fixed values, Status/RSTATUS cleared by a read, writes ignored on read-only registers).
- Scenario: VERSION and CHKSUM reads; configuration writes of every width (8, 7, 12, 16, 24 bit) followed by read-backs through the pins;
  measurement reads (16, 24, 12, 8 bit); STATUS read (flags, then 0 after the clear-on-read), RSTATUS; a full sweep of the register map
  (every writable register written with a distinct value of its width, then all registers read back); one deliberately short transfer
  (24-bit register, one data byte, CS released) which the decoder reports as SHORT with a warning; a normal read afterwards.
- Checks: read-backs through the pins equal what was written / what the model holds; the model received exactly one frame per host
  operation; `sigrok spi:cpol=1:cpha=1,ade77xx` yields exactly the expected list of annotations (names, values, widths) and no warning other
  than the deliberate "Short transfer!"; late flag clear. Expected values come from the host operations and the register table in
  check.py, never from firmware or decoder. Mutation: changing a payload byte on the wire (LINECYC) makes the check fail.
- Also passes with `HALF=58` (smallest half period the certifier proves).

## Honest points
- The register table in check.py was typed to match the ADE7758 datasheet map (addresses, widths) and cross-checked against the decoder's
  `lists.py`, so the sweep agreeing with sigrok says the decoder's table and mine agree (I looked at lists.py while writing; it is not an
  independent source for the names).
- Decoder quirks: it names registers 0x7F `Version`, 0x18 `Mask`, 0x19 `Status`, 0x23 `Gain` (mixed case); it prints the value as
  `%#x` with no width. Register reads and writes are told apart only by bit 7 of the command; the decoder shows no ADE7758 vs ADE7878 difference
  (it only knows the ADE7758 map, the ADE7878 uses a 16-bit address and is not supported by this decoder). The SHORT annotation is
  produced only when at least one data byte was seen.
- No decoder crash, no patched copy.
- The chip does not run an ADE sequence by itself: CS low, each byte, CS high are separate mailbox commands; bytes in a frame are 1000+ clocks
  apart (about 3.3 million clocks for the whole 178-transaction run). The ADE7758 has no byte timeout and its DOUT/DIN timing needs only a
  slow clock; SCLK is 375 kHz at HALF=80, 517 kHz at 58 (60 MHz clock); the ADE7758 allows up to 5 MHz, so a fast ADE link is out of reach
  but not required. The datasheet's minimum gap between command byte and data (a few microseconds) is met by far.
- The energy metering (analog front end, ADCs, accumulation, zero-crossing, IRQ pin) is not generated; the values are fixed in the model.
  IRQ is not wired.
- Only the Python model was run; no RTL replay by me.

## Timing certification
`python3 tools/pwasm.py programs/spi_host.pws -D STEP_LO=.. -D STEP_HI=.. -D MISOPIN=1 --check --tick N` (STEP from `pwsim.step_defs(N)`):
all timed writes PROVEN at tick 80 and 58; at 57 one TOUT is unproven (needs 54 clocks, has 53), so the output is refused. Two informational
mailbox-out-overwrite hazards are unproven (as for other SPI users); check.py reads each reply before sending the next command.

## Effort
About 12 tool calls. check.py ran 4 times; failures were mine (a wrong expected-value lookup in the sweep, and the decoder's `Version`
capitalisation).
