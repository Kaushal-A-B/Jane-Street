# t55xx on Rotor: notes

Verdict: WORKS (with the limits listed below). `cd work && SIGROK_PREFIX=/tmp/sigrok/root python3 check.py` prints PASS (about 2 minutes, the Python model is slow).

## What it does
- New firmware `firmware.pws`, 50 words (of 160), thread 0, output pin P0. It emits what a T55xx reader sends to a tag: the 125 kHz field
  itself. One tick = 4 us (240 clocks at 60 MHz) = half a field cycle, so the pin toggles on every tick while the field is on and stays low in a gap.
  Start gap 24 field clocks; a 0 = field on for 47 ticks first-to-last edge (23.5 field clocks), a 1 = 111 ticks (55.5), write gap 24 field clocks;
  after the last gap the field stays on 75 field clocks (this is what triggers the decoder's "write mode exit" and field decode).
- Why the carrier is on the pin: reading pd.py, a "gap" is any interval between edges longer than 20 field clocks, and a bit is the span from the end
  of one gap to the start of the next, so the decoder only works on a capture that contains the carrier edges (a bare envelope has 24-fc
  "1" intervals that the decoder would itself flag as gaps). The decoder is used with its default options (coilfreq 125000, etc.), rate = 60 MHz real time.
- Payload path: the host writes the bit stream into data memory (RAMW, 16 bits per word, first bit in bit 15) and the bit count into the mailbox;
  the firmware reads data memory through DATA and answers 1 on the mailbox when done. Expected values are computed in check.py from integers.
- check.py sends 5 commands in one run: 2-bit reset (opcode 11), 38-bit write addr 3, 38-bit config-word write addr 0 (decoded fields Safer key, bit rate,
  modulation, PSK-CF, AOR, max-block, PWD, ST, POR), 70-bit password write addr 7 with lock=1, 38-bit write addr 1 (EM4100 half decode). It asserts
  the exact list of 225 annotations (every bit value, write mode exit, opcode, password, lock, data, address, decode lines) in order, that the
  late flag stays clear, and that every carrier edge is 239..241 clocks apart.

## Effort
- Tool calls: about 10 (reading the brief and sources, 1 assemble, 1 probe run, 2 runs of check.py; the first run hit my own 120 s tool timeout).
  Attempts: the firmware and check passed on the first full run.
- Hard part: working out from pd.py that the decoder wants the carrier edges (above). The timing is easy for the chip: 5 instructions (20 clocks) between syncs
  against a 240-clock tick.

## Limits and honest remarks
- `pwasm.py --check --tick 240` does NOT run: tools/pwcheck.py (and docs/timing-check.md) are not in this directory (ModuleNotFoundError: pwcheck).
  So the timing is NOT certified by the tool. Evidence instead: longest path between two syncs is 5 instructions = 20 clocks (the doc says a 6-instruction loop keeps up
  at 24); the model's late flag stays clear over the whole run; the measured carrier half period is 239..241 clocks (STEP=0x11111 is not exact for 240, spacing 239..241).
- The tag's answer (the T55xx's own load-modulated reply) and the real field amplitude/phase are not modelled: only the reader-to-tag write stream.
  Real T55xx gap and bit widths are not what the decoder defaults accept in every case (default write-one 48..63 and write-gap > 20 are used as the decoder defines them).
- Bit patterns are limited to 2, 38 or 70 bits only because that is all the decoder annotates (it ignores other lengths); the firmware itself sends any count 1..255.
- Real-time capture at 60 MHz (4 us tick = 240 clocks); the Python model needs about 2 minutes. No patched copy of the decoder was needed.
- Program memory use: 50 of 160 words. Thread 0 only.
