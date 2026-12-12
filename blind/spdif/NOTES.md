# S/PDIF (spdif) on Pinwheel: blind test notes

Verdict: **works, with limits** (protocol-correct and decoded exactly by sigrok `spdif`; the data rate is below the
audio standard rates at 60 MHz, and the host has to pace the mailbox by timing). Checked on the Python model
(`tools/pwsim.py`) only, not re-run on the RTL.

## What was built
- `firmware.pws`: 141 of 160 words, one thread, output pin P0, single ended. 24-bit audio words (aux slots carry audio
  bits 3..0), V, U, C from the host, parity P computed in firmware, B/M/W preambles and the 192-frame block counter in
  firmware. Two mailbox words per subframe (lo 16 bits; hi = audio[23:16], V, U, C). When the mailbox is empty at the start
  of a frame, a frame of silence (audio 0, V=1) is sent, so the line never stops.
- `check.py`: feeds 10 stereo frames (20 different 24-bit values with V/U/C patterns) through the mailbox, runs 197 frames
  (two block starts), has sigrok decode P0 and asserts: the decoder returns exactly the sent samples, in order, with L = B/M
  and R = W preambles, the same V/U/C flags, even parity on every subframe, silence around them, B exactly every 384
  subframes and M elsewhere, no gap in the stream (subframe count), decoder frame rate = planned rate, `late` clear.
  Prints PASS (about 6 s). Four mutations of the firmware (no parity, wrong nibble shift, 191-frame block, M/W swapped) each
  make it fail.
- Run: `cd /srv/asic-comp/blind/spdif && SIGROK_PREFIX=/tmp/sigrok/root python3 check.py`

## How the coding is done (the useful trick)
Biphase-mark is NRZI of a doubled stream: per data bit b the line sees two cells, cell 1 always toggles, cell 2 toggles
when b = 1. The transmitter's NRZI mode (0 toggles, 1 holds) at one bit per tick therefore needs the two input bits
(0, not b). The preambles are written the same way as toggle/hold patterns (B 0xC6, M 0x36, W 0x96), which is
polarity independent, so they come out right (and are decoded as B/M/W) whatever level the line had. A subframe is four
16-cell chunks (preamble + 4 data bits, then 8 data bits three times); the serial unit sends them gaplessly while the
program builds the next one. Bits are expanded from nibbles with a 16-entry table in data memory that the firmware builds
at start (no tables supplied by the host). Sample data goes through the mailbox only.

## Timing and certification
- `python3 tools/pwasm.py blind/spdif/firmware.pws -D STEP_LO=43690 -D STEP_HI=10 --check --tick 24` (STEP = floor(2^24/24)
  = 699050 = 0x0AAAAA): **CERTIFIED** (late flag PROVEN, 141 words) at a tick of 24 clocks. I made the program certifiable by
  putting a `sync` at most every 5 instructions on every
  path (compute is split in segments, polling loops are sync paced), at the price of one tick per segment. At `--tick 20`
  it is rejected (a 6-slot segment needs 24 clocks). The model run at 20 clocks per tick also passes `check.py`
  (`SPDIF_T=20 SPDIF_LEAD=20`), uncertified; at 16 it does not (late flag).
- One tick = half a time slot (a cell). 24 clocks per cell = 3072 clocks per frame = **19.53 kHz frame rate at 60 MHz**.
  That is not an audio standard rate. 48 kHz would need 9.8 clocks per cell, 32 kHz about 14.6. The firmware as written
  needs about 20 clocks per cell (24 certified), and the host link would be the next wall: one mailbox word is one 32-bit
  SPI frame (400 clocks in the bench), four words per frame is 1600 clocks, so the cell time cannot go much below
  12.5 clocks with this mailbox format. To run this firmware at 48 kHz the chip clock would have to be about 147 MHz
  (79 MHz for 32 kHz). The sigrok `rate` in the check is 60 MHz = real time at the demo clock, so the decoder reports 19531 Hz.
- Host pacing: the mailbox is one word deep and the program reads a subframe's two words at one fixed point (about tick 39
  of the previous subframe). `check.py` therefore sends them by timing (lo ~28 ticks into the previous subframe, hi 400
  clocks later) rather than polling STAT, because a poll costs another 400 clocks. A real host needs a periodic timer or
  a firmware handshake; I did not add a "ready" signal on MBXO.

## What was hard / attempts
- About 35 tool calls in total, 3 firmware revisions, 4 check.py revisions.
- First firmware assembled and was certified at once. Bug 1: a silence frame was followed by a right subframe that
  blocked waiting for host data (line stalled); fixed by remembering the "silence frame" flag in data word 16.
- Bug 2 (bench, not firmware): sigrok's `spdif` decoder measures its first pulse from sample 0, so a capture that starts
  long before the first edge gives a garbage clock estimate and no decode. The check starts the capture at the first
  edge of the line (like a logic analyser triggering on it). The decoder then loses the first subframe or two while it
  recovers the clock, so the check lets the stream begin with silence frames before the host data and counts them.
- Bug 3 (bench): the host link frame takes 400 clocks; sending lo and hi back to back overwrote lo before the firmware
  read it. Fixed by timing (above).
- Decoder quirks: it prints "Mbit/s" for a slot rate and "kHz" for the frame rate; 'E' = V bit set (not valid); the
  "Audio" annotation is the 24-bit word including the aux slots; it does not verify parity (the check does).

## Hardware limits met
- 160 program words: fine (141 used). Data memory: 17 words. One output pin. No hardware biphase-mark mode; the NRZI
  mode on a doubled stream does it, but the bits have to be spread in software (table). `andi` clears the upper byte,
  so 16-bit masks need `li`, and `call` is one level deep (so no nested routines); both shaped the code.
- No instruction to compute parity; it is a 12-instruction fold.
- Channel status is passed bit by bit from the host (C per subframe); the 192-bit block is not generated in firmware.
