# T55xx (Atmel/Temic T5557 / ATA5577 reader-to-tag write commands) on Pinwheel

Verdict: **works** (with the limits below). New firmware `firmware.pws`, 45 words of the 160.

- Effort: about 20 tool calls (reading brief, README/RESULTS, decoder, docs; firmware v1 certified on the first try; check.py needed
  three fixes, all in the check, none in the firmware). Run: `cd /srv/asic-comp/blind/t55xx && SIGROK_PREFIX=/tmp/sigrok/root python3 check.py`
  prints PASS (about 18 s); `check.py --realtime` does one 38-bit command at the true 125 kHz on the 60 MHz clock (tick 240 clocks) and passes too.
- What the decoder expects (read from its source): one channel, the *coil/field signal itself*. A gap is any silence between two edges
  longer than 20 field clocks (fc = 1/125 kHz); a bit is the time from the first carrier edge after a gap to the last carrier edge before the next
  gap (0: 16..31 fc, 1: 48..63 fc, measured excluding the gap); 64 fc of uninterrupted carrier ends the command. Command lengths it understands:
  2 bits (opcode), 38 (opcode, lock, 32 data, 3 address) and 70 (opcode, 32 password, lock, data, address). The decoder only decodes the
  reader's side; the tag's read-out (load modulation of the field) is not decoded by it and is not generated here (see limits).
- Design: one tick = half a carrier period (240 clocks at 60 MHz, 4 us); P0 toggles on every tick while the field is on, so the line really is
  a 125 kHz square wave with silent gaps. The host writes the command ONE BIT PER WORD into data memory and sends the bit count as a mailbox word;
  the firmware sends start gap, then per bit a carrier burst (ZB or OB ticks) and a gap (G silent ticks), then TRAIL ticks of carrier (the tag
  would answer here), replies 0 on the mailbox and returns to an idle loop that keeps the field running. Burst/gap lengths are assemble-time
  constants; the firmware knows nothing about opcodes, passwords or blocks. Per-bit bookkeeping is hidden inside the first two silent ticks of each gap.
- What is checked (`check.py`): 8 commands in two runs: six in the default profile (write block 3, write the config block 0, page-1 write to block 7,
  a 70-bit password write, a 2-bit opcode-only command, all-ones data) and two in a "datasheet" profile (below). sigrok's bit values, opcode,
  password, lock, data and address are compared with what the check built; sigrok must see exactly as many commands as sent, with no extra
  or missing bits. Also: the data-rate field of the config word (RF/64) is predicted from the word and must match sigrok's "Data Bit Rate",
  a block-7 write must be reported as a password, every edge on P0 must be on the tick grid (+-1 clock), the `late` flag must be clear,
  and a negative control (zero bursts of 63 ticks, outside the decoder's window) must NOT decode as sent. Expected values are computed in check.py only.
- Timing certification: `python3 tools/pwasm.py blind/t55xx/firmware.pws -DSTEP_LO=.. -DSTEP_HI=.. -DG=47 -DZB=49 -DOB=113 -DTRAIL=150 --check --tick N`
  (STEP from `pwsim.step_defs(N)`) says CERTIFIED (late proven impossible, timed writes proven) at N = 28 and at N = 240 (real time), for both
  profiles. N = 24 is rejected (late flag violated), so the minimum certified tick is 28 clocks; the slowest instruction path is the idle loop
  (6 slots). One hazard is reported as unproven but informational: the mailbox reply could overwrite an unread one (the host reads it every time).
  The scaled check uses tick 28.

## Timing: decoder vs datasheet (honest note)
The decoder measures a 0/1 *excluding the gap* (and wants a gap above 20 fc), while the T5557/ATA5577 datasheet gives the 0/1 as gap-start to
gap-start (about 24 fc / 56 fc) with a write gap of roughly 8..30 fc. These cannot both hold with the decoder's default options. The
"default" profile follows the decoder (gap 24 fc, carrier 24/56 fc, so 48/80 fc per bit); the "datasheet" profile has gap 14 fc and
carrier 10/42 fc so bits are 24/56 fc gap to gap, and runs the decoder with retuned options (start_gap=8, w_gap=8, w_zero 6..14, w_one 36..48).
Changing profile is a change of four assemble-time constants, not of the program. I did not check against a real tag.

## Limits and quirks hit
- The decoder starts measuring from sample 0, so it can report a spurious first bit if the first start gap comes within its 1/0 window of the
  capture start (the realtime run did exactly that until the pre-roll of carrier was made 200 fc). Command spacing in a run must also exceed 64 fc
  (the trail does that).
- The decoder reads a block-7 write as the password and decodes block 1/2 data as EM4100 nibbles in the same annotation row as the config fields
  (texts like "1", "F"), so check.py decodes that row separately from the bit values.
- Not done: the tag's read-out phase (the tag modulates the field; the reader would sample an input pin with the serial receiver or `SMP`). The
  decoder does not look at it, the carrier is simply left on for TRAIL ticks as in a real read. Modulation of the field (coil driver, tuning)
  is analogue and out of scope: the pin is the logic-level gate of the driver. No hardware limit blocked the protocol; at 125 kHz the chip
  has 60 instruction slots per tick at 60 MHz, so the 4-6 slot loops have a large margin.
