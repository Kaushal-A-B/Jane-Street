# MRF24J40 on Pinwheel: notes

Verdict: **works with limits** (works at the pins and sigrok decodes exactly what was sent; the limit is that the radio sequencing
lives on the host side, one mailbox word per SPI byte, and there is no RF: only the SPI control interface exists).

## What was done
- Firmware: `programs/spi_host.pws` is reused **unchanged** (no `firmware.pws`). Mode 0, 8 bits, SCK = P1, MOSI = P2, CS = P3, MISO =
  input P1, half SCK period 80 clocks (SCK about 375 kHz at 60 MHz). Program size: **130 words** of 160 (`MISOPIN=1`).
- `python3 tools/pwasm.py programs/spi_host.pws -D STEP_LO=80 -D STEP_HI=0 -D MISOPIN=1 --check --tick 80`: **CERTIFIED**
  (late flag PROVEN, timed writes PROVEN; 2 informational mailbox-out-overwrite hazards UNPROVEN, as for the program itself).
- `check.py` holds the MRF24J40 access layer on the host side: short registers (`addr<<1 | write`, data), long registers
  (`0x80 | addr[9:3]`, `addr[2:0]<<5 | write<<4`, data), the TX normal FIFO at 0x000 (header length, frame length, frame),
  TXNCON.TXNTRIG, INTSTAT / TXSTAT polling, the RX FIFO at 0x300 (length, frame, FCS, LQI, RSSI), RXDECINV and RXFLUSH.
- `check.py` also holds a small MRF24J40 model on MISO (short regs, 1 KB long space, INTSTAT clear-on-read with TXNIF / RXIF,
  TXSTAT per transmission, RFSTATE that reports RX (0xA0) after a second poll, SOFTRST clearing the registers, a received frame placed in
  the RX FIFO with a real 802.15.4 CRC-16 FCS). It records the frames it "transmitted".
- Scenario (169 decoder annotations): datasheet-style init (SOFTRST, PACON2, TXSTBL, RFCON0..8, SLPCON1, BBREG2, CCAEDTH, BBREG6,
  INTCON, channel in RFCON0, RFCTL reset toggle, poll RFSTATE), PAN id, short address, EADR0..7, read-backs; four different data frames
  (9-byte MHR + payload, different sequence numbers, payloads and TXSTAT results: clean, "TX retries: 2", "TX fail (>= 4 retries)",
  CCAFAIL); then one received frame read out of the RX FIFO (RXDECINV, 0x300.., RXFLUSH).
- Checks: (1) values read back through the firmware equal the device state; (2) the model's transmitted frames equal what the host meant;
  (3) sigrok `spi` stacked with `mrf24j40` (SCK, MOSI, MISO, CS) yields exactly the expected annotation list (register names, the long
  `TX:0x..` / `RX:0x..` areas, `TX frame:` / `RX frame:` lines, retry / fail / CCAFAIL annotations), no "Misplaced CS" or "illegal"
  warnings; the expected list is built from the host driver's operations, never from the decoder output or the firmware; (4) no late flag.
- Mutations tried: a changed expected register value (PANIDL) and a flipped bit of a TX FIFO byte on the wire: both fail the check.

## Effort
- About 12 tool calls. One edit pass after the first PASS (removed a stray line, added a 4th frame for the retries annotation).
  Run time about 12 s (2.97 M clocks in the Python model).
- Nothing failed on the way; the ENC28J60 check (same firmware, same device-model pattern) was the template.

## Hard parts / limits
- Nothing in the SPI protocol was beyond the hardware: mode 0, CS held across a 2- or 3-byte command. The decoder is simple (no state
  beyond bytes per CS); I did not need a patched copy and it did not crash.
- The chip does not run the sequence by itself: CS assert, every byte and CS release are separate mailbox words, so a 3-byte long
  transaction takes about 5 mailbox exchanges and bytes inside a command are about 1000 or more clocks apart (CS stays low; the MRF24J40
  has no inter-byte timeout). Loading a 127-byte TX FIFO therefore costs about 127 * 5 mailbox exchanges. A self-contained firmware
  that plays a command script from data memory is possible but was not written (spi_host.pws already uses 130 of 160 words).
- Not modelled: the radio itself (no RF, no ACK timing, no real PLL lock time), the INT pin, RESET and WAKE pins (INT would be an input
  pin the firmware could poll but this program does not), the 2 ms reset delay (the model answers at once), security engine.
- Only the Python model was run; no RTL replay was done by me.
