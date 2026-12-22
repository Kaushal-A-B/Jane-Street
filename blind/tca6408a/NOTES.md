# tca6408a (TI TCA6408A 8-bit I2C GPIO expander) on Pinwheel: notes

Verdict: **works.** No new firmware: the unchanged `programs/i2c_master.pws` (136 words, thread 3, SCL = P8, SDA = P9 open drain,
tick 125 clocks = 120 kHz SCL at 60 MHz) is the I2C master, as for `pca9571`. The TCA6408A transactions (write: addr+W, pointer byte,
data bytes; read: addr+W, pointer, repeated START, addr+R, data bytes) are sequenced from `check.py`, one mailbox word per bus event
(START / WRITE / READ+ACK / READ+NACK / STOP). Nothing in the chip is specific to this part.

## Decoder (read from pd.py)
`tca6408a` is stacked on `i2c`. Its state machine takes the first packet after START (a raw bit packet) as the "slave address" and
checks the following ADDRESS packet: only 0x20 and 0x21 are accepted, anything else prints "Warning: I2C slave 0x.. not a TCA6408A
compatible chip" and returns to idle (so a NACKed write to 0x48 gives a warning by itself). The pointer byte is named (Input port, Output
port, Polarity inversion register, Configuration register); every following data byte (write) or data byte read after a repeated START
is printed as "State of inputs / Outputs set / Polarity inverted / Configuration: XX". A pointer value above 3 would crash the decoder
(`getattr` on a missing handler), so it is not sent. It ignores ACK/NACK content and does not interpret the values (no input/output check).
A read without a preceding pointer write (current-pointer read) is not decoded at all, so it is not used.

## What check.py does
- A Python TCA6408A model (registers 0 input, 1 output reset FF, 2 polarity reset 00, 3 configuration reset FF; no auto-increment; address
  0x20, later strapped to 0x21; external pin levels) sits on the bus in a per-clock hook, wired-AND resolved.
- Operations through the mailbox: read all four registers at reset; configure pins 0..3 as outputs; write output 0xA5 and read back; read the
  input port with external levels (high nibble external, low nibble the driven outputs); polarity inversion FF and 0F and the inverted input
  reads; multi-byte write (3C, C3, 5A; the last lands in the one register) and a 3-byte read; a pointer-only write; a write to the read-only
  input register (acknowledged, ignored); all-outputs-low; an unacknowledged address 0x48 (asserted NACK); a good write address followed by a
  repeated START and a foreign read address 0x48; the second address 0x21 with new configuration/output/input values.
- Values read by the firmware are asserted equal to what the model computes independently in check.py (hand-computed constants), and
  the model's accepted-write log is asserted.
- sigrok decodes twice: `i2c` (139 annotations) and `tca6408a` (57 annotations incl. 2 warnings), both compared with lists built in check.py from
  the intended operations, never from the firmware.
- Mutation: changing one expected "Outputs set" value makes the check fail (shown).

## Timing certificate
`python3 tools/pwasm.py programs/i2c_master.pws -D STEP_LO=3146 -D STEP_HI=2 --check --tick 125 --thread 3`: late flag PROVEN, timed
writes PROVEN, CERTIFIED (it uses 124 clocks, the STEP-derived spacing).

## Effort and limits
About 14 tool calls. The first draft decoded the i2c layer exactly; the tca layer differed only in my expectation of when the decoder
warns (it warns at the first address of any transaction that is not 0x20/0x21, not only after a repeated START). I traced the decoder's
packet stream with a private instrumented copy (not kept) to confirm, then fixed the expectation. sigrok's decoder works unpatched.
No hardware limit was hit. Limits of the approach: one mailbox word per bus event, so bytes within a transaction are far apart (SCL idles low
between them, legal I2C); no 400 kHz bursts; INT and RESET pins of the part are not generated or modelled; only a Python model of the part was
used, no real device. Program size: 136 words (existing program).
