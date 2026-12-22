# Xicor X2444M/P serial NOVRAM on Pinwheel: notes

Verdict: **works with limits**. The chip speaks the X2444 serial protocol (8-bit instruction, 16 data bits, CE active high, MSB first)
and sigrok's `spi` + `x2444m` decoders decode every transaction exactly as sent (62 annotations, no warnings or errors). The limits: the
host sequences every byte through the mailbox (bytes inside one CE pulse are about 1000+ clocks apart), and the device is a Python model.

## What was done
- Firmware: `programs/spi_host.pws` reused **unchanged** (no `firmware.pws`), assembled with `MISOPIN=1`. **130 words** of 160. Mode word
  `0x0004` = SPI mode 0 with chip select active high (the X2444's CE). Pins: SK = P1, DI = P2, CE = P3, DO = input P1.
- Decoder read as a spec (`x2444m/pd.py`): it expects the spi decoder with `cs_polarity=active-high` (it sets "asserted" when CS goes
  to 1), a first byte whose low three bits and top bit are the opcode (`byte & 0x87`: 0x80 WRDS, 0x81 STO, 0x82 SLEEP, 0x83 WRITE,
  0x84 WREN, 0x85 RCL, 0x86/0x87 READ), a 4-bit address in bits 6:3, and two more bytes for a data access. A one-byte frame is a bare
  command; WRITE shows MOSI bytes, READ shows MISO bytes. Annotation text: `WRITE: 0x3 => 0xa55a`, `READ: ...`, `WREN` etc.
- `check.py` contains the host-side instruction layer and an X2444 model on the pins (chip hook, sees every clock): 16 x 16 bit RAM,
  16 x 16 bit EEPROM shadow, power-up recall, write-enable latch (clear at power-up), WRITE and STO refused while the latch is clear, RCL,
  SLEEP (any later READ wakes it), DO changes after the falling edge of SK.
- Scenario (62 transactions): power-up reads of the recalled EEPROM, a WRITE refused with the latch clear, WREN then four writes
  (0xA55A, 0x0001, 0x8000, 0xFFFF at addresses 3, 0, 15, 7) and read-back, WRDS then a refused write, WREN + WRITE 0x1234 + STO, scribble,
  RCL and read-back, a sweep of all 16 words (16 distinct values, written ascending, read descending), SLEEP then READ, WRDS.
- Checks: (1) every read the host got back through the pins (mailbox reply = byte seen on DO) equals what was written; (2) the model's
  list of operations received on SK/DI equals what the host meant to send, instruction by instruction with data, and its RAM/EEPROM end state
  matches; (3) sigrok `spi:...:cs_polarity=active-high,x2444m` yields exactly the expected list of 62 annotations, no warnings, plus named
  facts; (4) no late flag. Expected values come from the host operations and the datasheet's behaviour as I know it, not from the firmware.
- `MUTATE=1` puts one wrong bit on the wire for one WRITE; the check then fails (read-back mismatch). `HALF=58` also passes.
- Run: `cd /srv/asic-comp/blind/x2444m && SIGROK_PREFIX=/tmp/sigrok/root python3 check.py` prints PASS (firmware runs 1,187,140 clocks).

## Decoder quirks (sigrok x2444m)
- Needs `cs_polarity=active-high` and nothing else special. No crash, no patched copy.
- It does not look at write-enable state: a WRITE issued while the latch is clear (and ignored by the device) is still annotated as a WRITE.
  The check therefore proves the refusal with the model, not the decoder.
- It decodes 0x87 as READ too (not used here); it never validates the number of data bytes (any frame of more than one byte is a read or
  write with a 16-bit-wide shift, longer frames would overflow the value).
- Data and address are printed lower-case hex: `0x%x` for address and `0x%4.4x` for value.

## Hardware limits / honest points
- The chip does not run an X2444 sequence by itself: CE high, each byte, CE low are separate mailbox commands. A 3-byte data access takes
  about 15,000 clocks. The X2444 is a fully static serial part with no bytes timeout, so this is legal; SK is 375 kHz at HALF=80 (60 MHz
  clock), 517 kHz at HALF=58, below the part's rated SK rate.
- Pin-level facts not modelled: the 10 ms STORE and the RECALL times (instant in the model), the part's DO tri-state when CE is low, the
  power-fail auto-store of the X2444 variants, the real X2444's exact DO timing relative to SK. The model is mine (from memory of the datasheet,
  not an independent source); sigrok's decoder only fixes the instruction encoding.
- Only the Python model was run; I did not replay on the RTL.

## Timing certification
`python3 tools/pwasm.py programs/spi_host.pws -D STEP_LO=.. -D STEP_HI=.. -D MISOPIN=1 --check --tick N` (STEP from `pwsim.step_defs(N)`):
CERTIFIED (late flag proven, all timed writes proven) at tick 80 and tick 58; not proven at tick 57 (one TOUT needs 54, has 53), output not
written. Informational: two mailbox-out-overwrite hazards are unproven (the host reads each reply before sending the next command; check.py does).

## Effort
About 14 tool calls. One failed run, my own error: after STO the EEPROM holds the whole RAM array, so my end-state assertion on EEPROM word 0
was wrong (it must be the 0x0001 written earlier). No hardware surprises.
