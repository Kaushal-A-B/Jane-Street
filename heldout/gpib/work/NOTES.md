# GPIB (IEEE-488) on Rotor: notes

Verdict: **works** (with the limits listed below). `cd work && SIGROK_PREFIX=/tmp/sigrok/root python3 check.py` prints PASS (about 1.5 s).

## What was built
- `firmware.pws`: new firmware, 58 words (of 160). A GPIB source (controller or talker) with the full three-wire handshake.
  Host writes a block into data memory (word i = byte | 0x100 ATN | 0x200 EOI), then sends the byte count in the mailbox.
  The firmware reads the block with `DATA`, drives DIO1..8 (negative logic) on P8..P15, EOI=P0, DAV=P1, ATN=P2 (active low, push-pull; uo and
  the uio pins), waits for NRFD high (input P0) before each byte, puts data/ATN/EOI, one tick of settle time, DAV falls on a tick (`TOUT`),
  waits for NDAC high (input P1), DAV rises on a tick, next byte. When done it releases the bus and answers 0x4B00|count in the mailbox output.
  One tick = 128 clocks (2.13 us at 60 MHz) is used for settle, DAV low and DAV hold times. The bit clock is stopped while the firmware
  waits for the listener (`wpin`), so there is no `late` flag from waiting (the check asserts `late` is clear).
- `check.py`: two messages in one run, 44 bytes in total. M1 = UNL, T5, L4, SDC, "*IDN?\n"+EOI. M2 = DCL LLO SPE SPD TCT GET PPC PPU UNT L7 T2,
  a secondary address, "HP,34401A,1.5\r\n", 00, 7F, 20, FF, 7E+EOI, UNL, UNT. Expected annotations (hex, command/ASCII text, EOI) are computed in
  check.py from the payload. A Python listener model (NRFD/NDAC handshake with varying response delays, 10 to 300 clocks) drives the
  input pins P0/P1 and also logs byte, ATN and EOI at each falling DAV, which is asserted equal to the payload. sigrok's gpib decoder then
  decodes the pins (16 channels: DIO1..8 from uio, EOI, DAV, NRFD, NDAC, ATN from the chip/bench, IFC/SRQ/REN tied high) and its three annotation
  rows must equal the expected lists.
- Mutation checks done: a firmware with EOI never asserted and one with a wrong data inversion both fail the check.

## Limits and findings
- **Last item is never decoded by sigrok.** The decoder emits an item only when the next DAV falling edge arrives, so the last byte of a capture
  stays pending. That is why the last byte on the bus is a UNT (the real end of a transaction), checked only through the listener log, and
  the decoder is asserted on the other 43 bytes. The decoder's `sample_total` option, meant to flush, does not terminate in this sigrok build:
  at the end of data `skip` becomes 0 and `wait` returns forever (I killed it by timeout). I did not patch the decoder; I avoided the option.
- Decoder text quirk: listener/talker addresses print as `L`/`T` + chr(0x30 + addr), so addresses 10..30 print as `:`, `;`, ... not as numbers
  (the check uses addresses 4, 5, 7, 2 and the same convention). Secondary addresses (0x60..0x7F) and non-printable data print as a blank.
- The decoder only looks at DIO, DAV, ATN and EOI; NRFD/NDAC/IFC/SRQ/REN are never used by it. The handshake is therefore verified by my
  listener model and by the firmware not hanging, not by sigrok. IFC, SRQ, REN are not driven (no firmware for them; they can be set high/low
  with `POUT` bits P3..P6 if wanted; no output pin was spent on them in the check).
- Pins: 11 output lines (8 data + EOI, DAV, ATN) fit (P8..P15, P0..P2); NRFD/NDAC use input pins P0/P1 (an input pin and an output pin
  can share a number: they are different physical pins ui[0]/uo[0]). Real GPIB lines are open collector with 3-state drivers and 5 V levels:
  the chip drives push-pull (data pins could be open drain through `POE`; not done). A real bus needs buffers/transceivers.
- With no listener the firmware waits forever for NRFD/NDAC (as a real controller without listeners; no timeout).
- Speed: 3 ticks per byte plus the listener's response, about 400 clocks per byte in the check, about 150 kbyte/s at 60 MHz, far below
  1 MB/s (real GPIB 1 us handshakes are possible only with tick below 64 clocks; not tried).
- Timing certifier: `pwasm.py firmware.pws ... --check --tick 128` **fails to run** here: `ModuleNotFoundError: No module named 'pwcheck'`
  (the module and docs/timing-check.md are not in this directory). So the timing is NOT statically certified. What was done instead: the
  cycle-accurate model run asserts the `late` flag stays clear, and the work between two `sync`s is 2 instructions (two `ldi`/`csrw`/`ret`
  worth, well below 32 instruction slots per 128-clock tick). The model is the chip's model, not the RTL.
- Not used: the serial unit, CRC (not needed by GPIB).

## Effort
About 22 tool calls. Attempts: 1 firmware version (assembled and worked first time); the check needed three tries: (1) I killed my own shell with
`pkill -f` by accident, (2) sigrok `sample_total` hang, found by bisecting with dbg scripts (deleted), (3) sigrok-cli prints all three
annotation rows with the same `gpib-1:` prefix, so rows are told apart by order (hex, text, EOI per item).
Hard part: understanding the decoder's inverted data lines, one-item delay and the host/hardware pin numbering. Hardware limits hit: none
(58 of 160 program words, 11 of the available outputs).
