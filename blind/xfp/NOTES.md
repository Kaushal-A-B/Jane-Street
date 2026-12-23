# xfp (XFP transceiver management registers over I2C, sigrok `xfp` on `i2c`) on Rotor/Pinwheel: notes

Verdict: **works** (host-sequenced, one mailbox word per I2C bus event; no real XFP module, a Python module model answers).
No new firmware: the unchanged `programs/i2c_master.pws` (136 words, thread 3, SCL = P8, SDA = P9 open drain) is the I2C master, as in the
rtc8564 / tca6408a tests. There is no `firmware.pws`.

## What the decoder understands (read from pd.py)
`xfp` counts every `DATA READ` byte of the whole capture as byte number 0, 1, 2 ... (it ignores addresses, ACKs, STOP and repeated starts, and
never resets the count) and maps those numbers to fields:
- 0..127 (lower memory): module id; signal conditioner control; 4 temperature, 4 bias, 4 TX power and 4 RX power alarm/warning thresholds (zero
  values are skipped; the AUX threshold branch has a bug, `"%d" % name, value`, and would raise on a non-zero AUX threshold, so the check leaves them 0);
  VPS, BER, wavelength/FEC clock-recovery words (only if non-zero), 16 interrupt-flag bytes (always printed), six A/D readouts (non-zero only),
  general control/status bits, and byte 127 = page select.
- 128..255 are decoded only if byte 127 read back as 0x01 (table 01, the serial ID): module id, extended id, connector, transceiver
  compliance codes, serial encoding, bit rates, five link lengths, device technology, vendor, CDR, OUI, part number, revision, wavelength and tolerance,
  max case temperature, power supply currents, serial number, manufacturing date and lot, diagnostic monitoring, enhanced options, AUX types, and
  one "Vendor ID: c" per printable byte of 224..255.
Each field is printed in two annotation rows: "Name: value" (`fieldnames-and-values`) and "value" (`fields`).

## What check.py does
- Host: START, 0xA0, 0x7F, 0x01, STOP (page select), then two reads with pointer set and repeated START: 128 bytes from 0x00 (ACK all but the last)
  and 128 bytes from 0x80. 270 i2c annotations per run, all asserted equal to the intended sequence.
- Module model (I2C 0x50, 8-bit auto-increment pointer, page select in byte 127, wired AND, no clock stretching) in a per-clock hook.
- The memory image and the expected annotations are generated together from a dictionary of intended field values (temperatures in 1/256 degC, powers in 0.1 uW,
  strings, bit flags, ...). The name tables (transceiver codes, CDR rates, enhanced options, AUX types, general-status bits) are retyped in check.py, not imported from the decoder.
  Bytes read back from the chip's pins are asserted equal to the intended image (so the payload demonstrably reached the pins), and sigrok must print exactly the expected list, in both annotation rows.
- Run A: 10GBASE-SR, 850 nm module (64 annotations per row). Run B: 10GBASE-LR, 1310 nm, 10GBASE-LR plus I-64.1, serial encoding 64B/66B + 8B/10B, APD, aux
  monitors, VPS/BER/WCR/FEC words, AUX1/AUX2 readouts, negative temperatures (67 per row). Run C: byte 127 = 3 (module id 0x08, XFP-E): sigrok must decode the 21 lower-memory fields and nothing from table 01 (the decoder only knows table 01).
  The three runs have different module images, so the decode cannot be satisfied by accident.
- Mutations shown: one bit of the wavelength byte (0x98) flipped on the bus fails the check at the read-back assertion; with the read-back assertions removed it fails at the sigrok comparison (the decoded wavelength differs).

## Decoder deviations from the XFP standard (my reading; the standard text was not available here, so treat the bias point as "I believe")
- TX bias current: the decoder computes `value / 500000` mA, with a comment "0.2 uA per increment". I recall INF-8077i giving 2 uA per count (value/500 mA). With the decoder's scale
  any realistic bias prints as 0.0 or 0.1 mA. The check uses the decoder's scale for the expected text, and the raw values are independently checked at the i2c layer.
- Serial encoding: `value <<= 1` is inside the `if`, so only a leading run of set bits from bit 7 is listed (0xA0 would list only 64B/66B). The check uses 0x80 and 0xC0.
- The device-technology list has missing commas, so transmitter types 6+ ('1310 nm EML', '1550 nm EML', 'copper') do not exist as separate strings; the DEVICE_TECH text has a typo ("sctive wavelength control").
  The check avoids those values.
- Thresholds: the annotation range of each threshold starts one byte early (`cnt_idx = cnt - len(data)` instead of `+ 1`); read from the source, not measured (sigrok-cli prints no sample ranges here).
- Maximum case temperature, power etc. use the decoder's conversions as written; they match what I recall of the standard.
- "Vendor ID" in 224..255 labels printable bytes with the same sample range for every character.
- The cnt is global: only the first 256 data-read bytes of a capture are ever decoded, so a second module read in the same capture is not decoded (hence three captures).

## Effort
About 14 tool calls for this folder (brief, decoders, examples; one check.py that passed first time; mutations; timing sweep; a run at the slowest/fastest certified tick).

## Timing certificate
`python3 tools/pwasm.py programs/i2c_master.pws -D STEP_LO=3146 -D STEP_HI=2 --check --tick 125 --thread 3` -> CERTIFIED (via `pwsim.step_defs(125)`, spacing 124). Swept: certified for tick 71 and above
(spacing 70), rejected at 70 and below. The check runs at tick 125 (SCL about 120 kHz at 60 MHz); `TICK=71` (about 214 kHz) also passes the whole check (all three runs).
The program is already in the repo: 136 words, not new.

## Limits
- 400 kHz I2C (quarter period 37 clocks at 60 MHz) is out of reach of this generic master (certified down to a 70-clock tick spacing, about 214 kHz).
- Each bus event is one mailbox word from the host, so bytes inside a 128-byte read are far apart (SCL idles low between bytes, which is legal I2C). Reading all 256 bytes takes about 1.9 M clocks (31 ms at 60 MHz).
- No real XFP module, no MOD_DESEL, TX_DIS, MOD_NR, P_DOWN, INTERRUPT, RX_LOS pins, no checksum bytes (the decoder does not check them). Write protection and the password-protected areas are not modelled.
- The module does not stretch the clock and the model memory is static (no live A/D updates).
