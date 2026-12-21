# nes_gamepad (NES/SNES-style controller) on Pinwheel: notes

Verdict: **works** (the chip is the gamepad; the standard 8-button NES pad as sigrok decodes it).

## What the decoder is
`nes_gamepad` is stacked on `spi`: it takes the MISO byte of each SPI DATA packet, prints "No button is pressed" for 0xFF,
"Gamepad is not connected" for 0x00, otherwise the pressed buttons ("A + Select ..."), bit 7 first = A, B, Select, Start,
North, South, West, East, a 0 bit = pressed. Only the standard pad is supported (no SNES 16-bit, no Zapper). So the wire is:
LATCH (as SPI CS, active low in the decode: the decoder sees the clock burst while LATCH is low), CLOCK (SPI mode 0, idle low),
DATA (MISO). The chip is the pad: LATCH = P2 and CLOCK = P3 are inputs driven by the bench, DATA = P8 (uio[0]) is the output.

## Firmware
`firmware.pws`, new, 35 words, thread 0, polling (no bit clock). Mailbox word = mask of pressed buttons (bit 7 = A). At each LATCH
high the firmware takes the newest mailbox word (or keeps the last one), inverts it into a shift register, and puts bit 7 (A) on
DATA at once like a 4021 loading in parallel; each rising CLOCK edge shifts left and fills with ones, so after eight clocks DATA
stays high; a new LATCH pulse at any position reloads (also after an aborted poll).

## check.py
The bench plays the console with real NES timing at 60 clocks per microsecond (12 us latch, 12 us clock period, 6 us high), 11 polls:
masks 00, 80, 30, (no new word: 30 again), 5A, FF (decoder: "not connected"), 01, A5 with 16 clocks (second byte must be FF),
00, then an aborted 3-clock poll followed by a poll of 42. The pressed mask is only ever sent through the mailbox. Two independent
checks: the console model samples DATA itself before every rising edge and compares with the inverse of the mask; sigrok
`spi` + `nes_gamepad` annotations are compared with strings built in check.py from the masks (names table in the check, not the
firmware). A mutated expectation (North vs South) makes it fail (tried). Output: PASS, 11 annotations.

## Effort
About 9 tool calls, check passed on the first run; no sigrok patch was needed (decoder works unmodified).

## Timing / limits
- `python3 tools/pwasm.py blind/nes_gamepad/firmware.pws --check --tick 24`: reports CERTIFIED, but only vacuously (no sync/tick
  deadlines: the program polls the pins and never uses the bit clock, so there is nothing for the certifier to prove). The timing
  is therefore measured, not proved: with the model, the check still passes with a clock half period of 36 system clocks
  (0.6 us at 60 MHz) and fails at 30 (the longest path, a clock edge to the new DATA level, is nine instructions of 4 clocks).
  A real pad has a 6 us half period, i.e. a factor of 10 margin. The latch pulse and the first clock only have to wait for the
  first A bit, which is on DATA about 6 instructions (24 clocks) after LATCH rises.
- DATA changes about 10 instructions after the rising CLOCK edge (<= 1 us at 60 MHz) instead of nanoseconds like a real 4021; a
  console that samples DATA right at the edge (all do, and the decoder does) sees the old bit, which is the right one.
- Not done: SNES (16-bit) or NES-variant pads, the Zapper, a console-side (master) program, 3-state DATA (the line is driven
  all the time like the real open-collector-less pad output). Ran on the Python model only, not replayed on the RTL.
