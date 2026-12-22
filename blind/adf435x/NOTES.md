# ADF4350/ADF4351 (sigrok `adf435x`, stacked on `spi`) on Pinwheel: notes

Verdict: **works** (with the usual limit of the generic SPI host: one mailbox word per SPI byte, so a 32-bit register write takes six mailbox
exchanges and the bytes inside a word are about 1000 clocks apart; the ADF435x has no inter-byte timeout, it only latches on LE rising).

## What was done
- Firmware: `programs/spi_host.pws` reused **unchanged** (no firmware.pws), 130 of 160 words. Mode 0, MSB first, 8-bit transfers.
  SCK = P1, MOSI (DATA) = P2, chip select (LE) = P3, active low while shifting, rising edge = latch. Half SCK period 60 clocks (500 kHz at 60 MHz).
- A 32-bit register write = mailbox cmd 1 (LE low), four cmd 2 byte transfers (MSB first), cmd 3 (LE high).
- `check.py` builds register words R0..R5 from synthesizer parameters (fref, doubler, R, RDIV2, INT, FRAC, MOD, phase, prescaler, charge pump,
  MUXOUT, low noise/spur, band select, RF divider, aux/main output, LD pin ...) with my own bit packing from the datasheet. Four scenarios:
  2437.1 MHz fractional-N (25 MHz ref, MOD 250); a retune to 2462.0 MHz that rewrites only R1 and R0; 433.92 MHz with VCO 3471.36 MHz and /8 divider
  (MOD 1250, low spur mode, fast-lock clock divider, phase adjust); 2400 MHz integer-N with a doubled 20 MHz reference, prescaler 4/5, INT-N
  lock-detect, 3 ns ABP. 20 words, 134 annotations.
- Checks (all must pass): (1) the intended frequency equals the datasheet formula applied to the parameters; (2) a pin-level model of the input
  shift register (data at SCK rising while LE low, latch at LE rising, errors if LE rises with a wrong bit count or CLK moves while LE high) latches
  exactly the words sent, and the frequency recomputed from the latched words alone equals the intended one; (3) sigrok `spi` -> `adf435x` annotation
  list equals the list built from the parameters (register number and every field text, in order), not taken from the decoder; (4) no late flag.
  Expected values never come from the firmware.
- Mutation: flipping one bit of one word on the wire fails the check. Dropping the trailer (below) loses the last register's annotations.
- `python3 tools/pwasm.py programs/spi_host.pws -D STEP_LO=60 -D STEP_HI=0 -D MISOPIN=4 --check --tick 60`: **CERTIFIED** (late flag PROVEN, timed
  writes PROVEN; two informational mailbox-out-overwrite hazards UNPROVEN, as for the program itself). Certified down to tick 58, rejected at 56
  and below (SCK about 517 kHz at best; the part allows 20 MHz).
- Run time about 1 s. About 18 tool calls; two check bugs of my own (a wrong PFD in config C; a retune scenario placed after a config with a different
  reference), no chip or firmware problems.

## Limits (hardware / program)
- SCK at most about 517 kHz, far below the part's 20 MHz limit; irrelevant for correctness, the part is static between words.
- The sequence is driven by the host, one mailbox word per byte; there is no self-running register script (would need new firmware).
- No RF, no LD/MUXOUT/CE pins modelled; CE and the lock-detect output are not wired. The VCO autocalibration time after R0 is not modelled.
- LE pulses with no clocks re-latch the old contents on the real part (see the trailer below), which for a real R0 rewrite restarts calibration.

## sigrok decoder bugs / quirks found
- **The last register of a capture is never decoded.** `decode()` tests `ptype == 'CS-CHANGE'` and `data1 == 1`; but `data1` is the OLD chip
  select level (spi decoder doc: `CS-CHANGE: data1 is the old CS# pin value`), so the 32 collected bits are processed when CS FALLS at the start of the
  next write, not when LE rises. With data1 == 1 on a falling edge and the bits only cleared there, the final word needs one more CS assertion. The check adds a
  trailing empty LE pulse (cmd 1, cmd 3) so the last word is annotated; the pin model counts it (exactly one) and notes that a real part would just
  re-latch R0. Without the trailer sigrok gives 131 of the 134 annotations (the last R0 is missing).
- The decoder only decodes a word if exactly 32 bits were seen; anything else is dropped silently (no error annotation), e.g. a 24-bit write.
- Register 5 is annotated with the LD pin mode only (the reserved bits 20:19 = 11 are not shown), and register values above 5 are ignored without comment.
- Names and number formats in `check.py` are re-typed from the datasheet and match the decoder's own table by design (same limit as other
  decoder-name checks: they are not an independent source of the strings, but the bit positions and values are, via the pin model and the formula).
- The decoder itself never crashed; no patched copy needed.
