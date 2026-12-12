# ENC28J60 on Pinwheel: notes

Verdict: **works with limits** (works; the limit is that the ENC28J60 sequencing lives on the host side, one mailbox word per SPI byte).

## What was done
- Firmware: `programs/spi_host.pws` is reused **unchanged** (no `firmware.pws`). Mode 0, 8 bits, SCK = P1, MOSI = P2, CS = P3,
  MISO = input P1, half SCK period = 80 clocks (SCK about 375 kHz at 60 MHz). Program size: **130 words** of 160 (assembled with
  `MISOPIN=1`).
- `check.py` holds the ENC28J60 command layer (host side): SRC (0xFF), RCR (with the dummy byte for M* registers, none for E*),
  WCR, BFS, BFC, WBM (0x7A), RBM (0x3A), bank switching through ECON1 (BFC 0x03 then BFS bank), 16-bit register pairs, MII/PHY
  read and write with MISTAT.BUSY polling.
- `check.py` also holds a small ENC28J60 device model (banked register file with common registers 0x1B..0x1F, EREVID = 0x06,
  ESTAT.CLKRDY after reset, 8 KB buffer with EWRPT/ERDPT auto-increment, TXRTS that stays set for two ECON1 polls and then sets
  EIR.TXIF and records the frame, MII read/write with BUSY, PHID1 = 0x0083, PHID2 = 0x1400). It drives MISO, so reads return real data.
- Scenario: reset; ESTAT; ERXST/ERXND/ERXRDPT/ETXST/EWRPT; ERXFCON (bank 1); MACON1/MACON3/MABBIPG/MAIPGL/MAMXFL (bank 2); MAADR1..6
  written and read back, EREVID (bank 3); a 42-byte Ethernet frame (plus the 0x00 control byte) written with WBM; ETXND; BFS
  ECON1.TXRTS; poll ECON1 until clear; EIR.TXIF; BFC EIR; ERDPT and RBM read-back of the whole frame; PHY ID read, PHLCON write
  and read-back.
- Checks: (1) values the host read through the firmware equal what was meant (MAC read-back, EREVID, frame read-back, PHY IDs);
  (2) the model's transmitted frame equals the packet; (3) sigrok `spi` stacked with `enc28j60` decodes the pins (SCK, MOSI, MISO,
  CS) into exactly the expected list of 410 annotations (command names, `Reg <NAME>` with bank tracking, `Dummy Byte`, `Data 0x..`,
  `Data 0b..` for BFS/BFC, `Write/Read Buffer Memory: Length N` and the packet bytes), with no warnings; (4) no late flag.
  The expected list is built from the host driver's own operations, not from the decoder output.

## Effort
- About 14 tool calls, 3 runs of check.py before PASS (about 27 s each in the Python model).
- Failures on the way: (a) the device model only ran during `Bench.run()`, but the host-link frames (stat/recv) also advance the
  clock and the model was blind there, so MISO was wrong; fixed by registering the model as a chip hook (`b.chip.hooks.append`),
  which sees every clock; (b) a wrong index in my own spot-check (EREVID is an E register, so no dummy byte).

## Hard parts / limits
- Nothing in the ENC28J60 protocol was beyond the hardware: it is plain SPI mode 0 with CS held across a command.
- The chip does not run the sequence by itself: every SPI byte costs a mailbox write and read (CS assert, byte, CS release are
  separate mailbox commands), so the host sequences the register writes. Bytes inside a frame are therefore spaced about 1000+
  clocks apart (CS stays low; the ENC28J60 has no inter-byte timeout, and the decoder does not care). A self-contained firmware
  that stores a command script in data memory would be possible but was not written; spi_host.pws already uses 130 of 160 words.
- 1 ms power-on / reset wait and the real TX duration are not modelled in time (the model answers immediately; TXRTS clears after
  two polls).
- Only the Python model was run (cycle-exact to the RTL by claim); the RTL cocotb run was not done.
- Single-CS, no INT/RESET pin handling (the ENC28J60 INT and RESET pins are not exercised).
