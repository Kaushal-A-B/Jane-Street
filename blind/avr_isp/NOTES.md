# AVR ISP (Atmel In-System Programming) on Pinwheel: notes

Verdict: **works with limits.** The chip acts as an AVR ISP programmer. sigrok's `spi` decoder stacked with `avr_isp`, run on the pins,
decodes exactly what the host meant to send: 298 annotations (ATmega88 session) and 350 (ATmega168 session), and the SPI layer alone
shows every byte on MOSI and MISO equal to what the check expects (1188 and 1396 bytes each way). The limits: no new firmware (the
generic SPI program is reused), so every byte is one mailbox word from the host; and the decoder itself is weak (see below).

## What was done
- Firmware: `programs/spi_host.pws` reused **unchanged** (no `firmware.pws`), mode 0, 8 bits. SCK = P1, MOSI = P2, **RESET = P3** (the
  program's chip select, active low, held low for the whole programming session as on a real AVR), MISO = input P1 (`MISOPIN=1`).
  Size: **130 words** of 160.
- `check.py` holds the ISP layer (host side): programming enable, signature bytes 0..2, read fuse low/high/extended, read lock bits, read
  calibration byte, chip erase with RDY/BSY polling (F0 00 00 00), page-buffer load (40/48), page write (4C), flash read (20/28), EEPROM
  read/write (A0/C0), write fuse (AC A0/A4/A8), write lock bits (AC E0).
- A target model on the pins (sees every clock): AVR serial-programming slave. Echo of command bytes 0 and 1 in reply bytes 1 and 2, reply
  byte 3 = data (or the echoed byte 2 for write-type commands), flash with page buffer (programming only clears bits, so an unerased page
  would give wrong data), chip erase, busy times, fuses, lock bits, EEPROM. It answers the signatures of ATmega88, ATmega168, ATtiny85.
  The 20 ms wait after RESET low and the busy times (4.5 ms page, 9 ms erase) are modelled and the host waits for them (polling RDY/BSY),
  divided by 10 (`TSCALE`) to keep the run short.
- Payloads (two different sessions in one run):
  1. ATmega88 (32-word pages): signature, fuses, program a 16-word scratch image, chip erase (the check asserts the flash is blank
     afterwards), program a 64-byte image (a `jmp` vector table then pseudo-random words), read it back by 64 read-program-memory
     commands, EEPROM writes and reads, calibration byte, write lock bits and read them back.
  2. ATmega168 (64-word pages): signature, fuses, chip erase, program a 160-byte image (crosses a page boundary: 2 pages), read back, write
     all three fuse bytes (0xE2, 0xD7, 0xFD) and read them back.
  3. Extra windows: ATtiny85 signature (sigrok crashes, see below); no target at all (MISO high, reply FF FF FF FF: the decoder must
     print "Programming enable" with its own "Warning: Unexpected bytes in reply!").
- Checks (all in `check.py`; expected values come from the host operations and the datasheet, never from the firmware or the decoder):
  1. host-side: every reply has the AVR echo, the signature equals the part's, read-back flash equals the image, the target model's flash
     equals the image after the session and is 0xFF everywhere else, fuses and lock bits equal what was written;
  2. sigrok `spi:...,avr_isp` annotation list == the expected list (298 / 350 entries), no warnings;
  3. sigrok `spi` alone: MOSI and MISO byte streams == the expected streams (the programmed image is checked in the load-page commands too);
  4. hand-written named facts ("Device: Atmel ATmega88", "Vendor code: 0x1e (Atmel)", "Read fuse bits: 0xe2", ...);
  5. late flag clear.
- Negative controls: `MUTATE=ann` (one expected annotation altered) and `MUTATE=byte` (one expected MOSI byte altered) both fail.

## Decoder bugs / quirks found (asserted in check.py or reproduced)
1. **Unknown part crashes the decoder.** The part table is tiny: any signature not in it (ATtiny85, 1E 93 0B, and also nearly every real
   AVR) raises `KeyError: (147, 11)` in `handle_cmd_read_signature_byte_0x02`. sigrok-cli still exits 0 and prints what came before, so a
   caller that only looks at the return code sees a short, silent output. The harness's `decode()` hides stderr, so check.py runs
   sigrok-cli itself for this window and asserts the KeyError and the four annotations before it. No patched copy was needed for the
   other decodes (the decoder works for the table's parts).
2. **Vendor code 0xFF crashes it too** (a locked/erased part or a missing target answering FF): `vendor_code[0xff]` KeyError, although the
   part table has an entry for "Device code erased, or target missing". Reproduced with a probe (not part of check.py).
3. **Write fuse bits and write lock bits are annotated "Chip erase"** (`AC A0/A4/A8/E0 ..` match the decoder's test `cmd[0]==0xAC and
   cmd[1] bit 7`, which only chip erase (AC 80) should match). check.py asserts the wrong text so the check shows it plainly.
4. Everything else (load/write page, read program memory, EEPROM, lock-bit read, calibration, RDY/BSY poll) prints as `Unknown command: xx xx
   xx xx (reply: ...)`; the decoder knows only 8 commands. The check asserts those lines (with the reply bytes) and the SPI layer.
5. The reply-byte-0 test of signature bytes 1 and 2 (`ret[0] == previous cmd[3]`) assumes the target sends back the previous command's last
   byte; with a model that sends 0x00 (and commands whose byte 3 is 0x00) it is silent, so it is not tested in a meaningful way here.
6. The decoder never looks at RESET; the spi `cs` input is used for the session, so a session in which RESET stays low for several
   commands works (that is the real protocol), but RESET pulses and the 20 ms wait are not checked by any decoder.

## Hardware limits / honest points
- **No firmware of its own.** The chip does not run an ISP sequence by itself; each byte (and RESET assert/release) is one mailbox word.
  A 4-byte command takes about 4 x 16 x 160 = 10,000 clocks at the default SCK (187 kHz at 60 MHz); the commands are spaced further by the
  host. ISP has no byte timeout, so this is legal. Programming 160 bytes of flash plus read-back takes about 14 M clocks in this run.
- SCK speed: the AVR rule is SCK < f_clock/4 (2 clocks minimum high and low). The check runs at 160 clocks per half period (187 kHz,
  fine for the 1 MHz default clock of ATmega88/168); the faster the better only up to 58 clocks per half period that the certifier proves
  for spi_host (about 517 kHz), which would need a target at 4 MHz or more.
- Real device timing is only partly kept: the 20 ms after RESET and the 4.5/9 ms flash and erase times are scaled by 10 in the model (the
  host polls RDY/BSY anyway). The flash and the target are a Python model, not a real AVR. HV programming, debugWIRE, JTAG and the
  new UPDI/PDI interfaces are not covered (PDI is a different decoder).
- Only the Python model ran; no RTL replay done by me.

## Timing certification
`python3 tools/pwasm.py programs/spi_host.pws -D STEP_LO=.. -D STEP_HI=.. -D MISOPIN=1 --check --tick N` (STEP from `pwsim.step_defs(N)`):
**CERTIFIED** (late flag PROVEN, timed writes PROVEN) at N = 160 (default of check.py; the tool says STEP gives a spacing of 159), 120, 80
and 58; **not proven at 57**. Two mailbox-out-overwrite hazards are reported as UNPROVEN (informational; the host reads each reply before
the next command, and the check does).

## Effort
- About 25 tool calls. check.py was run 4 times (first full run already passed the two sessions; the only fix was that sigrok-cli
  exits 0 after the decoder's KeyError, which I had expected to see as an error). Run time about 1.5 minutes (14 M clocks in the Python
  model plus several sigrok passes).
