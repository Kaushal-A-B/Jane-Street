# mrf24j40 on Rotor: notes

Verdict: **works** (with the limits listed below).

## What was built
- `firmware.pws`: new firmware, an SPI master (mode 0, MSB first) in which CS stays low across bytes.
  Mailbox word = byte | (last << 8). CS falls before the first byte, rises after the byte with bit 8 set; every shifted-in
  MISO byte is returned through the mailbox output. SCK=P1, MOSI=P2, CS=P3, MISO=P0 (input).
  `programs/spi_master.pws` could not be reused: it toggles CS after every byte, so the mrf24j40 decoder (2- or 3-byte commands)
  would report "Misplaced CS". Size: 48 words (of 160).
- `check.py`: `cd work && SIGROK_PREFIX=/tmp/sigrok/root python3 check.py` prints `PASS`. It contains a Python MRF24J40 SPI slave (callback
  device(bench, cycle), drives MISO, stores register writes, serves reads, preloaded RX FIFO) and builds all SPI bytes
  and all expected sigrok annotations itself, from datasheet register numbers (not from the decoder's tables). The firmware
  holds no payload; each byte goes host -> mailbox -> pins. Decoder chain: spi (clk, miso, mosi, cs) -> mrf24j40, and the
  full annotation list must be exactly equal (39 annotations, 34 transactions).
- Operations covered: short write/read (PANIDL/PANIDH, readback of a written value through MISO), long write (RFCON0), 12-byte
  TX FIFO fill + TXNCON trigger (decoded as "TX frame: ..."), TXSTAT reads decoded as "TX retries: 2", "TX fail (>= 4 retries)",
  "CCAFAIL (channel busy)", 10-byte RX FIFO read via long reads of 0x300.. + RXFLUSH (decoded as "RX frame: ..."), RSSI long read, RXMCR write.
- Negative control: corrupting one RX FIFO byte in the device model makes the check fail (run once by hand).
- Also asserted: thread 0 `late` flag stays clear.

## Tool calls / attempts
About 22 tool calls. Attempts: (1) first firmware loop did 12 instructions in the half-tick after SCK rise: at a 48-clock tick it was
too slow (ticks skipped, waveform correct but half-periods of 2 ticks) so the device model missed data; fixed by computing the next
MOSI bit in the half-tick before SCK rises. (2) the end-of-byte tail (CS level selection) was too long for tick <= 40; moved the
CS level computation to the start of the byte. (3) the device model did not see clocks consumed by host frames until
`bench._device` was set around send/recv.

## Timing and hardware limits
- `pwasm.py --check --tick N` could NOT be run: `tools/pwcheck.py` is missing from the provided tools (`ModuleNotFoundError: pwcheck`).
  So timing is **not statically certified**. Evidence is dynamic only: no `late` flag and exact decode at tick = 48, 40 and 36 clocks;
  fails at 32 and below (longest half-tick path is ~8 instructions, 7 on the sample side). Default is 48 clocks per half SCK period
  (SCK = 625 kHz at 60 MHz; 36 clocks gives 833 kHz). The real chip's MRF24J40 allows 10 MHz SCK; Rotor cannot reach that
  (bit-banged, 4 clocks per instruction). It is only fast enough at a modest SCK; nothing in the decoder depends on SCK speed.
- Host must not run RAM/program writes while a byte is shifting (not done here); mailbox traffic is harmless.
- SCK idles low between bytes (the clock is stopped between mailbox words) and CS stays low; this is legal for the decoder.
- Only the SPI/register-level protocol is emulated; no 802.15.4 radio behaviour, interrupts (INT pin) or reset pin.
- Sigrok decoder did not crash; no patched copy was needed.
