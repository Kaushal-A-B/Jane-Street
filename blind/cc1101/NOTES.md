# TI CC1101 on Pinwheel: notes

Verdict: **works with limits**. The chip speaks the CC1101 SPI interface (single and burst register access, command strobes, status
registers, TX/RX FIFO, PATABLE) and sigrok's `spi` + `cc1101` decoders decode every transaction exactly as sent (162 annotations, no
warnings). The limits: the access sequencing lives on the host (one mailbox word per SPI byte) and the radio is only a Python model.

## What was done
- Firmware: `programs/spi_host.pws` reused **unchanged** (no `firmware.pws`). Mode 0, 8 bits, SCLK = P1, SI = P2, CSn = P3, SO = input P1
  (assembled with `MISOPIN=1`). GDO0/GDO2 not wired. Size: **130 words** of 160.
- `check.py` holds the CC1101 access layer: single write/read (0x00|a, 0x80|a), burst write/read (0x40|a, 0xC0|a), strobes (SRES, SCAL, SRX,
  STX, SIDLE, SPWD, SFRX, SFTX, SNOP), status register reads (0xC0|a: PARTNUM, VERSION, RSSI, LQI, MARCSTATE, TXBYTES, RXBYTES),
  TX FIFO (0x3F single / 0x7F burst), RX FIFO (0xBF / 0xFF), PATABLE (0x3E / 0x7E / 0xBE / 0xFE).
- A CC1101 model on the pins (chip hook, sees every clock): datasheet reset values, status byte (CHIP_RDYn, STATE, FIFO_BYTES_AVAILABLE
  with R/W-dependent meaning), 64 byte FIFOs, PATABLE, state machine with latencies (CAL, TX), variable-length packet format, TX FIFO
  underflow, RX with appended RSSI/LQI, SO held high after SRES and after SPWD (crystal start) until the model is ready.
  The host waits for SO low after CSn low (it peeks at the pin through the bench, as a real MCU would).
- Scenario: SRES with SO wait, PARTNUM/VERSION, reset values (single and burst), one 47-byte burst write of a SmartRF-style config and a
  47-byte burst read back, single writes (CHANNR, ADDR), 2-byte burst (SYNC), 3-byte burst (FREQ for 868.3 MHz), PATABLE burst 8 / single,
  SCAL and polling CALIBRATE -> IDLE, TX of "Hello CC1101!" (length byte + payload in one FIFO burst), TX of a 20-byte binary payload (first
  4 bytes by single FIFO writes, the rest by burst), TX FIFO underflow and SFTX, RX of two packets (one read by a 12-byte FIFO burst, the other
  by 8 single FIFO reads), RSSI/LQI, SFRX, SIDLE, SPWD, wake-up by CSn low.
- Checks: (1) read-backs through the pins equal what was written / what the model holds (config block, FREQ, SYNC, PATABLE, FIFO data,
  status registers); (2) the model's "on air" packets equal the payloads, with sync word, channel, PA and frequency within one synthesizer step
  (400 Hz) of the 868.3 MHz the host asked for; (3) sigrok `spi:...,cc1101` yields exactly the expected list of 162 annotations
  (Strobe NAME, Status line, `Write/Read/Burst write/Burst read/Status read: NAME (addr) = bytes`), no warnings; (4) no late flag.
  Expected annotations are computed from the host operations and the datasheet, not from firmware or decoder. Mutations (a payload byte
  altered on the wire, or in the expectation) make the check fail at the right place.
- Also passes with `HALF=58` (the smallest half period the certifier proves).

## Decoder quirks (sigrok cc1101 pd.py), asserted explicitly in check.py
- State 7 is labelled `TXFIFO_OVERFLOW`; the datasheet calls it TXFIFO_UNDERFLOW.
- The FIFO_BYTES_AVAILABLE text tests `cmd in ('Single read', ...)` but the command is named 'Read', so a plain single read of a register or FIFO byte
  is described as "bytes free in TX FIFO" although the byte (R/W = 1) means RX bytes. Strobes and writes are correctly TX-free.
- Only the first register name is shown for a burst; the status line is only the first MISO byte. No decoder crash, no patched copy needed.

## Effort
- About 17 tool calls. check.py ran about 6 times. Failures were my own: the first model clock values were shorter than a host transaction
  (a host transaction takes thousands of clocks, so latencies are 30000-40000), and the model popped the RX FIFO once too often on single reads.

## Hardware limits / honest points
- The chip does not run a CC1101 sequence by itself: CSn low, each byte, CSn high are separate mailbox commands; bytes inside a frame are
  1000+ clocks apart (about 5000 clocks for a short transaction). CC1101 is a static interface with no byte timeout, so this is legal.
  Real hardware timing rules (t_sp, burst access up to 6.5 MHz, SCLK-to-SO delays) are met trivially because SCLK is slow: 375 kHz at 80,
  517 kHz at 58 (60 MHz clock). Fast CC1101 SPI (up to 10 MHz single) is out of reach of this firmware.
- SO is read by the firmware only as data bits; CHIP_RDYn polling is done by the host peeking at the pin, since the chip's program cannot
  wait on a pin during a mailbox frame.
- The radio (RF, modulation, CRC, whitening, FEC, auto-calibration, WOR, GDO pin functions, interrupts) is not generated; the model fakes state
  changes and packets. GDO0/GDO2 are not wired. Registers are retained over SPWD in the model (not claimed to match silicon).
- Only the Python model was run; no RTL replay by me.

## Timing certification
`python3 tools/pwasm.py programs/spi_host.pws -D STEP_LO=.. -D STEP_HI=.. -D MISOPIN=1 --check --tick N` (STEP from `pwsim.step_defs(N)`):
CERTIFIED (late flag PROVEN, timed writes PROVEN) at tick 80 and 58; not proven at 57 (as for the nrf24 and enc28j60 tests). Informational:
two mailbox-out-overwrite hazards are unproven (the host reads each reply before the next command; the check does).
