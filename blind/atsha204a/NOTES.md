# ATSHA204A (Microchip CryptoAuthentication) on Pinwheel: notes

Verdict: **works.** Thread 0 runs `firmware.pws` (146 of 160 words), the chip wakes a model of the ATSHA204A, sends
commands and reads the responses at 150 kHz SCL, and sigrok's `atsha204a` decoder (stacked on `i2c`) decodes exactly what the
mailbox payloads said: 110 annotations, 31 transactions, no warnings. The timing is certified by `pwasm --check` at tick 100.

## Effort
- About 15 tool calls. One firmware draft, two runs of check.py (the second after fixing a wrong guess of mine about the
  CRC of the error response inside the device model; the firmware did not change).

## What is reused and what is new
- `firmware.pws` is a copy of `programs/i2c_master.pws` with one added command, **6 = WAKE** (mailbox word `0x06NN`: SDA low, SCL
  released, for NN ticks, then SDA released; 10 words more). The generic master cannot make this pulse: its START always pulls
  SCL low right after SDA, and the ATSHA204A wake needs SDA low for at least 60 us with SCL idle high. Everything else (START, WRITE,
  READ+ACK, READ+NACK, STOP) is the unchanged program, so the I2C part of the check is also a test of the generic master.
- Pins: SCL = P8, SDA = P9, open drain. One tick = 100 clocks = one quarter SCL period: SCL = 150 kHz at the real 60 MHz clock
  (the device allows 1 MHz). Wake pulse 45 ticks = 75 us (tWLO >= 60 us), then the host waits 2.5 ms + 100 us (tWHI).

## The check (`check.py`)
- Every byte on the wire is one mailbox word (`op(S/W/RA/RN/P/WAKE, data)`). The ATSHA204A packets (word address 0x03, count,
  opcode, param1, param2, data, CRC-16) are built in check.py. The CRC (poly 0x8005, LSB first) is computed in Python and verified
  against two datasheet values (wake response `04 11 33 43`; the Read of config word 0, CRC `1E 2D`).
- A model of the device sits on the wired-AND bus (hook on `b.chip.hooks`, runs before every clock, also during host frames). It
  wakes only if SDA is held low >= 3600 clocks with SCL high and no SCL edge, accepts commands only 2.5 ms later, NACKs its address
  when asleep, checks length and CRC of every command (answers `04 ff 01 42` on error), executes Read (config, data, 4 and 32
  bytes), Write (4 and 32 bytes), DevRev, Random, Nonce (20 byte NumIn) and MAC (32 byte challenge), and answers reads from a response
  buffer (count, data, CRC). Word addresses Idle and Sleep are handled.
- Scenario: wake, read the wake response, Read config word 0, DevRev, Random, Nonce, Write 32 bytes to data slot 1, Read them back
  (compared with the written payload), Write 4 bytes, MAC, a command with a corrupted CRC (status response), Idle then a command
  without a wake, Sleep, a NACKed address, a too-short wake pulse (17 us, must not wake, NACK), a proper wake, wake response, Read.
- The expected decoder output (`expected()`) is built in check.py from the payload lists only and compared for equality with the
  decoder's output (word address, count, opcode, param1, param2, data, CRC, status, warning rows). A warning would fail the check.
- Mutations shown to fail: `MUTATE=wake` (wake pulse of 33 us: the device never wakes, the address is NACKed), `MUTATE=expect`
  (one expected value altered: assertion with both lists printed).
- Run time about 18 s (3.07 M clocks in the model, mostly the 2.5 ms waits, 3 of them, and the 40 byte packets).

## Timing certification
`python3 tools/pwasm.py blind/atsha204a/firmware.pws -D STEP_LO=.. -D STEP_HI=.. --check --tick N` (STEP from `pwsim.step_defs(N)`):
**CERTIFIED for N = 76 and above** (checked 76, 82, 88, 94, 100, 150); rejected at 70 and below (timed writes unproven; at 64 and lower the
late flag too, because one SCL clock takes 68 clocks of instructions). The generic `i2c_master.pws` has the same limit (its rejected
slots are the same ones). The check runs at tick 100, in the certified range. The WAKE command itself is certified at those ticks.
So the fastest certified SCL is 60 MHz / (4 x 76) = about 197 kHz.

## Limits and honest remarks
- Speed: SCL is limited to about 200 kHz by the certified tick (the device allows 1 MHz; I did not try a faster tick in the model).
- The host link is the other limit: each byte is one mailbox word, so the 1 ms-scale frame gaps are not an issue here (the device
  has a watchdog of about 1 s, which we are far inside), but a 100 byte exchange needs about 100 host frames.
- No CRC in firmware: the CRC of the ATSHA204A is computed by the host (the chip's CRC unit is not wired in because the master is
  generic). This is a host-side choice, not a limit; the CRC bytes are plain payload to the chip.
- The device is a functional model, not a real ATSHA204A: the SHA-256 results and random numbers are placeholders, the ATSHA204A has
  many more commands, lock states and key slots that the model does not have. The sigrok decoder does not check CRCs, so CRC
  correctness is checked by the model (and against two datasheet vectors). The decoder prints the wake response read (no command
  before it) as a count only; that is what it does, and the check expects it.
- sigrok's own decoder worked without a patch. The decoder ignores the wake pulse (a START followed by a STOP with no address).
