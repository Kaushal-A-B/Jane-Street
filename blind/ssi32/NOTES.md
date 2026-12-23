# ssi32 (sigrok `ssi32` on `spi`) on Rotor (Pinwheel): notes

Verdict: **works with limits**. sigrok's `spi` + `ssi32` decode every frame exactly as sent (22 annotations, 11 frames, no errors).

## What was done
- Firmware: `programs/spi_host.pws` reused **unchanged** (no new firmware). Mode 0, 8 bits, SCK = P1, MOSI = P2, CS = P3 (active low), MISO = input P1
  (`MISOPIN=1`). Size **130 words** of 160. Every frame byte is one mailbox word from the host, CS is held between the words.
- `check.py` builds the SSI32 frames on the host side: CTRL frames (ctrl, LUN, SIZE, CRC, data, zero padding to the decoder's default `msgsize` = 64 bytes)
  and 4-byte ACK frames (first byte bit 7 set). A device model on MISO (SPI mode 0 slave, per clock) answers in full duplex, one frame later.
- Scenario: write LUN 2 ("Hello", 5 bytes), write LUN 5 (8 bytes), read request, poll frame with the device's CTRL answer on MISO carrying data
  (8 bytes and 5 bytes), a 60-byte bulk write (the largest a 64-byte frame can carry), ACK frames with different codes (0x81, 0x82, 0xC3, 0x80)
  in which the device's ACK byte comes back on MISO. 11 frames in all: 7 CTRL frames (4 with data on MOSI, 2 with data on MISO) and 4 ACK frames.
- Checks: the bytes the chip read back on MISO equal what the device shifted out; the device saw exactly the MOSI frames meant; sigrok output equals
  the annotation list computed in `check.py` from the frames (`> CTRL:0x01, LUN:0x02, SIZE:0x05, CRC:0xd1, DATA:0x48656c6c6f`, `< ...`, `> ACK:0x81`, `< ACK:0x81`);
  late flag clear. A deliberate change of one expected data byte makes the check fail at that annotation. Also passes with `HALF=58`.

## Limits and honest points
- The frame format is only what `pd.py` implements; I had no Bosch specification. The decoder never looks at the CRC byte, so the CRC algorithm
  (CRC-8, poly 0x07, over CTRL, LUN, SIZE, DATA) is **my assumption**; it is an opaque byte to sigrok. The device behaviour (a made-up sensor hub) and
  the "response comes one frame later" convention are also mine; the decoder only sees one frame at a time.
- Chip limits: one mailbox word per SPI byte, so a 64-byte frame takes ~64 host exchanges and SCK is slow (half period 58 to 80 clocks, ~375 to 500 kHz at
  60 MHz); bytes inside a frame are not back to back at the SPI clock. Real SSI32 devices may need a faster, gap-free clock; that is not reached with this program.
- No new firmware, so no new program-size or timing claim: `python3 tools/pwasm.py programs/spi_host.pws -D STEP_LO=.. -D STEP_HI=.. -D MISOPIN=1 --check --tick 58`
  (and 80, 200) says CERTIFIED (late flag and timed writes proven); 2 informational hazards unproven (mailbox-out-overwrite).
- Decoder: no crash, no patch needed. `ssi32` only reports ACK as byte 0 of an ACK frame and does not check frame length against SIZE.

## Effort
About 14 tool calls for this protocol (shared session). check.py passed on its first run; one mutation run.
