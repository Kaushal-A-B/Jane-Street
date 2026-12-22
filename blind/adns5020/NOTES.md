# adns5020 (Avago ADNS-5020 optical mouse sensor, sigrok `adns5020` stacked on `spi`)

Verdict: **works** (register reads and writes, single byte; no burst mode). Checked at the pins by sigrok and against a pin-level sensor model.

## What was built
- `firmware.pws`: new, 84 words (of 160), one thread. One mailbox word = one complete register transaction: bits 15:8 are the address byte
  as it goes on the wire (bit 7 = write), bits 7:0 the data for a write. The reply is the byte read (0 for a write). The firmware does the
  NCS framing, the 16 (write) or 8 + 8 (read) SCLK pulses, switches SDIO's output enable off for the read data phase, and the datasheet waits
  (tSRAD between address and data, NCS held low after a write, NCS high between transactions). The generic `spi_host.pws` was not used: its MOSI
  is a push-pull output that cannot be released, but the ADNS-5020 has one bidirectional SDIO. Here SDIO is P8, which has an output enable.
- `check.py`: 27 register accesses (22 reads, 5 writes) in one run: ID/revision, Mouse_Control written with several values and read back,
  motion injected twice (+5/-3, then -100/+127) and read through Motion/Delta_X/Delta_Y, SQUAL, shutter, pixel registers, Chip_Reset 0x5A
  (the sensor model resets), a write to an unknown address (0x70) and a read of a reserved one (0x0C). The sensor model (SDIO wired line,
  SPI mode 3, register file, motion latching) is in check.py. The expected annotation list is built from what the host sent and what the
  model returned; it must equal sigrok's output exactly. Also asserted: each mailbox reply equals the model's value, the model's own log of
  what it saw on the pins equals what the host sent, and the model's timing rules were not violated (see below).
- Pins: SCLK = P1 (idle high), NCS = P3, SDIO = P8. SPI decoder options: cpol=1, cpha=1, SDIO wired to both MOSI and MISO channels
  (the decoder reads the second MOSI byte; on a read it only shows the data because MOSI = the shared SDIO line).

## Tool calls / attempts
About 21 tool calls in this run (a previous run was interrupted before it wrote anything). Attempts: firmware v1 (certified only at tick >= 120:
the post-transfer code was long), v2 (restart of the clock after the transfer), v3 (16-bit shift, next bit precomputed, constants kept in
registers), final. Check: one fix (the sensor model saw the pins' power-up low level as a NCS fall; it now starts when the firmware has set
idle) and one miscount in my own assertion (27, not 28 annotations).

## Timing
`python3 tools/pwasm.py blind/adns5020/firmware.pws -D STEP_LO=.. -D STEP_HI=.. -D TSRAD=8 -D TSCW=40 -D GAP=60 --check --tick N` certifies
(late flag proven, timed writes proven) for N = 34 and above; rejected at 33 and below (a long path after the last bit of a read). The check
runs at tick 40 (SCLK 750 kHz at 60 MHz) and also passes with `TICK=34`. Informational: the tool lists "mailbox-out-overwrite UNPROVEN"
(the reply is written without testing that the host has read the previous one; the host protocol here is strictly send, then receive).

The firmware relies on one thing the certifier cannot see: the flag F set by `tz r7` is still valid at `bt rd` after `outn` (nothing in between
sets F). That saved one instruction on the critical path.

## Mutation checks
- `MUTATE=1 python3 check.py` changes one expected annotation: fails at the comparison with sigrok's output.
- With TSRAD = 1 (wait too short) the sensor model reports "tSRAD needs 240" for every read and the check fails. With GAP = 5 it still passes:
  the host's own frames between mailbox words already take more than the minimum gap, so the GAP wait is not exercised by this check.

## Honest limits and caveats
- **Datasheet numbers are from memory** (no datasheet in the sandbox): tSRAD 4 us, NCS low 20 us after the last SCLK of a write, 30 us between
  a write and the next access, 4 us between reads; register map names are the decoder's; Product_ID 0x12 and Revision_ID 0x01 are what I
  remember, but the decoder does not check values. The sensor model enforces these numbers, sigrok does not (the decoder checks nothing about time).
  So the register names in the check are not an independent source from the decoder; the byte values and the framing are.
- Motion_Burst (0x63) is **not** supported by the firmware: a burst reads several bytes in one NCS-low frame, this firmware always reads one.
  The sigrok decoder does not decode bursts anyway (it pairs bytes in twos and warns on a misplaced NCS).
- SDIO is bidirectional only on P8..P15 (the output enable exists only there); the firmware uses P8. Hand-off between chip and sensor is a
  real turnaround (the chip releases SDIO on the same clock edge sequence that finishes the address byte); the sensor model asserts there is no contention.
- Everything runs on the Python model (cycle-exact to the RTL per the project); I did not replay on the RTL (not part of this brief).
- The delta registers are printed unsigned by the decoder (-3 shows as 253): decoder behaviour, not the chip's.
- sigrok decoder quirks noted: the decoder prints the read value from the second MOSI byte and ignores MISO, so on a real two-pin analyzer setup
  one must connect SDIO to both the MOSI and MISO inputs, as done here. Writes print hex, reads print decimal.
- The firmware has no timeout: it never waits on the sensor (the read is clocked out blind), so a missing sensor reads as 0xFF (pull-up),
  there is no hang.
- Clock: SCLK 750 kHz at tick 40 / 60 MHz; the ADNS-5020's maximum SCLK (about 1 MHz, from memory) would need tick 30, which the certifier rejects (floor 34 gives 882 kHz).
