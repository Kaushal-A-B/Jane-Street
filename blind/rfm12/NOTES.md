# rfm12 (HopeRF RFM12 / RFM12B, sigrok `rfm12` stacked on `spi`)

Verdict: **works** (with the limits below). `cd /srv/asic-comp/blind/rfm12 && SIGROK_PREFIX=/tmp/sigrok/root python3 check.py` prints PASS (about 90 s).

## What was done
- Firmware: **`programs/spi_host.pws` reused unchanged** (no new firmware, so no firmware.pws here). 159 source lines, 130 assembled words. Mailbox 1 = nSEL
  low, 2 = shift one byte, 3 = nSEL high. SCK = P1, SDI = P2, nSEL = P3, SDO = input P1; mode 0; half SCK period 80 clocks (375 kHz at 60 MHz;
  the RFM12 allows 2.5 MHz). nIRQ / FSK / CLK not wired.
- An RFM12 command is 16 SCK clocks inside one nSEL: the host sends 1, 2 (high byte), 2 (low byte), 3. The RFM12 command layer is in `check.py`.
- `check.py` has a pin-level RFM12 model (status word on SDO from nSEL falling, TX register with RGIT / under run, RX FIFO with sync pattern,
  trigger level and overflow, AFC offset, wake-up timer, low battery detector, POR and software reset) as a hook that sees every clock.
  240 commands in one run: status reads, configuration, power management, frequency setting (F = 1568, 2000, 1568), data rate (4.8 and 1.2 kbit/s),
  receiver control (two), data filter (two), FIFO and reset (several), sync pattern (two), AFC (two), transceiver control (two), PLL (two), TX register
  (two frames, 15 and 11 bytes, one with binary content 00 FF 5A 81 7E 10 A5), FIFO read (3 frames: 8, 4 and 16 bytes of 17), wake-up timer,
  low duty cycle, low battery detector (two), software reset.
- Checks (all expected values computed in check.py from what the host sent and what the model shifted out, never from firmware or decoder):
  1. the model received exactly the 16-bit word the host meant, and the firmware read back exactly what the model sent (every command);
  2. raw `spi` decoder: MOSI bytes == the words sent, MISO bytes == the model's status words (decoder independent of rfm12);
  3. `dev.air` (bytes accepted by the model's TX register) == both frames, and no write is accepted while the register is busy;
  4. rfm12 decoder output, compared **per annotation class** (cmd, params, disabled, return, disabled_return, interpretation), full lists, 240 commands.
     The expectation (class `Expect`) is written from the datasheet semantics and the decoder wording in pd.py, including its state machine for the
     "Changing" / "+" / "Changed" interpretation row;
  5. named facts (bytes of both TX frames as "Data: n", FIFO read data equal to the injected RX frames, "Time:  309.50", "Pattern: 0x2D2A", ...).
  A mutation (expected `Data:` off by one on one byte) makes the check fail at the right place.

## Decoder defects (sigrok rfm12 pd.py in /tmp/sigrok), not chip problems
1. `handle_frequency_setting_cmd` reads `cmd[2]`, but a command has only two bytes: IndexError on every frequency setting (0xAxxx), and the
   swallowed exception leaves the buffer uncleared, so the next command's first byte becomes `cmd[2]` and everything after is shifted
   (seen: "F = 198.0000", "Unknown command: 47 94"). Correct is ((cmd[0]&0xF)<<8)+cmd[1].
2. `handle_synchron_pattern_cmd` uses the undefined name `pattern` (NameError) on every 0xCExx.
check.py therefore (a) decodes the part of the run before the first frequency setting with the **pristine decoder** and requires the full match,
(b) shows the pristine decoder on the whole run does not give "F = 1568.0000" and prints "Unknown command", (c) decodes the whole run with a private
copy of pd.py in a throw-away prefix tree (as blind/swim does) with exactly those two one-line fixes, asserting the original text first. Everything
else in the decoder is untouched.
Other decoder quirks that check.py asserts as the decoder prints them: transmitter register data is printed in decimal ("Data: 170"); "Relative power: nB"
prints the raw field (the datasheet step is -2.5 dB per count); FSK deviation prints 15 kHz x field (datasheet: 15 kHz x (field+1)); AFC range uses the
band bits as if they were a table index. The status annotations use only the first 11 status bits plus one "AFC offset" blob.

## Hardware limits / observations
- None hit. SPI mode 0 at 375 kHz is well inside the RFM12's range; real chip's nIRQ/SDO behaviour (SDO shows RGIT/FFIT bit right at nSEL low)
  is reproduced by the model driving MISO at nSEL fall and at every SCK fall.
- A 16-bit command is two firmware byte transfers (the spi_host mailbox is 8 bits per transfer, per host frame); nSEL stays low, SCK idles in
  between (about 4000 clocks between the bytes because of the host link), which the RFM12 and the spi decoder accept. This is not a real-time rate
  limit of the chip; a firmware-side `5 bits per transfer` / 16-bit transfer is not needed.
- The model's byte time is stretched (50000 clocks) because each host-driven command takes about 14,700 clocks; real 4.8 kbit/s would be 100 000+ clocks
  per byte at 60 MHz, which this host-driven approach could not keep up with if the host were slower than the byte time (a firmware loop could).
  The decode is protocol-level (command interface), the on-air bit stream is not emulated.
- Timing certifier: `python3 tools/pwasm.py programs/spi_host.pws -D STEP_LO=13107 -D STEP_HI=3 -D MISOPIN=1 --check --tick 80` -> late flag PROVEN,
  timed writes PROVEN => **CERTIFIED**; also certified at tick 58 (STEP 27118/4); two mailbox-out-overwrite hazards are UNPROVEN (informational; the host
  reads each reply before the next command and check.py asserts it).

## Effort
About 22 tool calls, check.py run about 6 times. Failures were mine: first model TX byte time (7000 clocks) was shorter than one host command (about 14 700 clocks)
so the model raised an under run on every byte; and the model cleared WKUP on a status read that began before the flag was set (real parts clear only
what was read; fixed). The decoder defects above cost one probe to find (the "F = 198.0000" garbage).
