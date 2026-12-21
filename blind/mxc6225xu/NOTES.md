# mxc6225xu (MEMSIC MXC6225XU 2-axis accelerometer, I2C) on Pinwheel: notes

Verdict: **works.** No new firmware: the unchanged `programs/i2c_master.pws` (136 words, thread 3, SCL = P8, SDA = P9, open drain) is
the I2C master; the sensor's register transactions are sequenced from the host, one mailbox word per bus event (START / WRITE /
READ+ACK / READ+NACK / STOP). Nothing in the chip is specific to this sensor; the protocol is plain I2C and the decoder is a stacked
register layer on sigrok's `i2c` decoder, so there was nothing hard.

## Effort
About 12 tool calls, one check.py draft plus two small fixes to the expected text (see "decoder quirks"). No hardware limit was hit.

## What check.py does
- A Python model of the sensor (address 0x15) sits on the bus in a per-clock hook (wired AND of chip pull-down and sensor
  pull-down, clock stretching not used). Registers: 0 XOUT, 1 YOUT, 2 STATUS (read only), 3 DETECTION (write only).
- Operations run through the mailbox: write DETECTION twice (0x5A, 0xA7), read XOUT/YOUT/STATUS (3 bytes, repeated start) for two
  different sensor states (X=-37, Y=100, STATUS=0xB6; X=127, Y=-128, STATUS=0x00), and a single-byte YOUT read with NACK.
- The values read by the firmware through the mailbox are asserted equal to what the sensor held.
- sigrok decodes twice: the `i2c` layer (all 30 annotations incl. addresses, direction, each data byte) and the `mxc6225xu` layer
  stacked on it (9 annotations). Expected text is computed in check.py from the register fields, never in the firmware.
- Mutation: changing one expected field (SHC) makes the check fail.
- Timing real-rate: tick 125 clocks = SCL 120 kHz at 60 MHz, `rate=60_000_000`.

## Timing certificate
`python3 tools/pwasm.py programs/i2c_master.pws -D STEP_LO=.. -D STEP_HI=.. --check --tick 125 --thread 3` : CERTIFIED (late flag and
timed writes proven; the tool warns that tick 125 is above the 124-clock spacing that the STEP constant gives, and uses 124).
One informational hazard (mailbox-out-overwrite) is unproven, as for the existing program.

## sigrok decoder quirks found (the decoder is not the chip's fault)
- It prints XOUT/YOUT as the raw byte 0..255 although its comment says two's complement; check.py expects the unsigned byte and asserts
  that it reads back as the intended signed value.
- In DETECTION (reg 3) it reassigns `ann` after the PD line instead of appending, so the PD (power down) bit never appears in its text.
  check.py therefore expects text starting at SHM and verifies the raw value (including PD) at the i2c layer (bytes 5A and A7; A7 has PD=1).
- It crashes (AttributeError) if a register above 3 is addressed, and only handles read sequences that begin with a write of the register
  address and a repeated START; the host sequences here follow that. Bytes after register 3 are never read here.
- It does not check the slave address or ACK/NACK.

## Limits (general to the I2C program, not to this protocol)
Each bus event is one mailbox word from the host, so bytes within a transaction are well apart (the bus idles low on SCL between them,
which is legal I2C). 120 kHz SCL at 60 MHz is within standard mode. A real device was not tried.
