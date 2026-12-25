# LM75 (sigrok `lm75`, stacked on `i2c`) on Rotor

Verdict: **works with limits** (reading the temperature register, any address, 9-bit resolution; see limits).

- Firmware: no new firmware. `programs/i2c_master.pws` is reused unchanged (136 words as assembled; thread 0, SCL=P8, SDA=P9,
  open drain). The host drives it with mailbox words (START / WRITE addr+R / READ ack / READ nack / STOP), so every address byte
  and the 5 mailbox transactions reach the pins through firmware.
- check.py: a Python LM75 slave model (wired-AND bus, ACKs 0x48..0x4F and 0x50, returns a 2-byte temperature register) is passed as
  `device` to `Bench.run`. Five reads: 25.5 C @0x48, 100.0 C @0x4A, 0.5 C @0x4F, 44.0 C @0x48, 85.5 C @0x50 (outside the LM75 address
  range, so the decoder must print its warning). Asserts: each address ACKed; the bytes the firmware read back through MBXO equal what the model
  sent; sigrok `i2c,lm75` output (celsius, kelvin, warnings) equals the expected list computed in check.py; the i2c layer shows the
  right address and data bytes; thread 0 never reports `late`. Prints PASS. SCL = 100 kHz at the 60 MHz-equivalent rate (tick = 150 clocks).
- Tool calls used: about 14. Attempts: one failure only, my own i2c-layer expectation forgot the extra "Read" annotation; fixed.
- Hard parts: writing the slave model (ACK timing, wired-AND resolution); nothing about the chip itself.
- Hardware limits hit: none for this protocol (I2C at 100 kHz is far inside the chip's range).
- Timing certification: NOT available. `pwasm.py --check --tick 150` fails with `ModuleNotFoundError: No module named 'pwcheck'`
  (the certifier is not in tools/). Timing is evidence-only: the cycle model reports no late flag, and sigrok decodes cleanly.
- Decoder limits (sigrok `lm75/pd.py`, not chip limits; no crash occurred, so no patched copy is used):
  * It never updates `self.reg`, so it assumes register 0 always. A pointer write (e.g. `0x90 0x00`) or a config write (`0x01 0x18`) is
    treated as temperature bytes: probe_ptr.py shows bogus "0.0 C / 128.0 C" and a "temperature register is read-only" warning. Hence
    check.py only exercises reads of the pointer-0 temperature register (which is what the device returns after power-up), not
    pointer/config/T_OS/T_HYST traffic. The chip does emit those transactions correctly (the slave model saw writes [0, 1, 24]).
  * Negative temperatures decode wrongly (byte 0xE7 is shown as 231, not -25), and only 9-bit resolution is supported.
  * The decoder ignores repeated START in its state machine.
- Not tested: the chip as an LM75 slave (no slave firmware in programs/ for this and none written).
