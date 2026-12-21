# pca9571 (NXP PCA9571 8-bit I2C output expander) on Pinwheel: notes

Verdict: **works.** No new firmware: the unchanged `programs/i2c_master.pws` (136 words, thread 3, SCL = P8, SDA = P9, open drain,
tick 125 clocks = 120 kHz SCL at 60 MHz) is the I2C master. The PCA9571 has no register pointer (write: address 0x25 + W, then N output
bytes; read: address 0x25 + R, then N input bytes), so every transaction is a plain sequence of mailbox words (START / WRITE /
READ+ACK / READ+NACK / STOP) sequenced from `check.py`. Nothing in the chip is specific to this part.

Decoder: the id is `pca9571` (not `pca959x`), stacked on `i2c`. It accepts only address 0x25 (warns "not a PCA9571 compatible chip"
otherwise), prints "Outputs set: XX" for each data byte written and "Outputs read: XX" for each byte read, and warns when a read byte
differs from the last written one (it starts from 0xFF, the power-up state). It ignores ACK/NACK content.

## Effort
About 8 tool calls, one check.py draft that passed first time; no hardware limit was hit.

## What check.py does
- A Python PCA9571 model (address 0x25, output latch power-up 0xFF, read returns latch AND external pull-downs) sits on the bus in a
  per-clock hook, wired AND resolved, no clock stretching.
- Operations through the mailbox: single writes 0xA5 and 0x3C each read back; a 3-byte write (01, 80, F0, the last wins); a 3-byte
  read; an external device holding pins 0..3 low so the read (F0) differs from the last write (FF) and sigrok must warn (twice,
  for a 2-byte read); a write to address 0x24 that nobody acknowledges (asserted NACK, sigrok must flag it); writes of 00 and FF.
- The values the firmware read are asserted equal to what the model held; the model's latched write list is asserted too.
- sigrok decodes twice: the `i2c` layer (40 annotations: all addresses, directions, data bytes) and the `pca9571` layer (19 annotations
  incl. 3 warnings), both compared with expected lists built in check.py from the intended operations, never from the firmware.
- Mutation: changing the expected "Outputs set" value makes the check fail (shown).

## Timing certificate
`python3 tools/pwasm.py programs/i2c_master.pws -D STEP_LO=3146 -D STEP_HI=2 --check --tick 125 --thread 3`: all deadlines OK. Same
as for the existing program: one informational hazard (mailbox-out-overwrite) unproven, and the tool notes that tick 125 is above the
124-clock spacing the STEP constant gives and uses 124.

## Limits
Each bus event is one mailbox word from the host, so bytes within a transaction are far apart (SCL idles low between them, which is legal
I2C). Sustained 400 kHz bursts are not what this setup does. Only the model's PCA9571 was used, no real part. Not covered: the decoder's
TODO items (general call, device ID); the quasi-bidirectional pin electrics are not modelled beyond a read returning pins = latch AND
external pull-downs.
