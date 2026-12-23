# morse (sigrok `morse`, ITU-R M.1677 Morse code on one pin)

Verdict: **works, with limits** (the limits are in the host link and in the decoder, not in the keyer).

- Firmware: `firmware.pws`, new, **43 words** (of 160), thread 0, pin P0, key down = high. One bit-clock tick is one Morse unit.
- Check: `cd /srv/asic-comp/blind/morse && SIGROK_PREFIX=/tmp/sigrok/root python3 check.py` prints PASS.
- Tool calls used: about 26. Attempts: 3 firmware/host-scheme versions (see below).

## What it does

The firmware knows no letters. The host (check.py) holds the Morse table (typed from ITU-R M.1677, not copied from the decoder), turns the
message into one mailbox word per character: elements in bits 0.. (1 = dah), an end-marker 1 above the last element, bit 7 = "a word gap
comes first". The firmware keys dit = 1 unit, dah = 3, 1 unit low between elements, 2 more at the end of a character (letter gap 3), and 4
extra when bit 7 is set (word gap 7). The expected text is the message string in check.py; sigrok's decoder (alone, no stacked decoder)
must return exactly its letters and words.

Runs in check.py (each computed from the text, nothing in the firmware):
`sos 73` (200 clocks/unit), `cq cq de rotor 2027` (200), `hello world 0123456789` (128), `quick brown fox jumps 8 lazy dogs` (96),
`pinwheel 4 thread barrel cpu` (400, decoder started with a unit 10 percent wrong). All letters, digits, and word gaps decode exactly.
Besides sigrok, check.py compares every pulse and gap on the pin with the ITU spacing (expected run list, within 0.02 unit), and asserts
the thread's `late` flag stays 0. A mutation line shows the decode of `sos 73` is not `sos 37`, so a wrong expectation would fail.

## Timing certification

`python3 tools/pwasm.py blind/morse/firmware.pws -DSTEP_LO=0 -DSTEP_HI=0 --check --tick N` certifies (late flag and timed TOUT writes
proven) for every tick N >= **82 clocks**; N = 81 and below is rejected (timed-write path unproven) and the late flag is violated from 76
down. The tightest path is idle-poll -> first TOUT of a character (about 18 instruction slots). The check runs use 96 to 400.

## Hard parts and limits found

1. **The host link is the speed limit, not the chip.** A mailbox frame costs 400 clocks and a status read 800 clocks. My first scheme (a
   separate word for the word gap, polling the status until the word is taken) put 16 units of silence into a 7-unit gap at 128 clocks per
   unit: the decoder then (correctly) showed a stray word-level error. Fix: the word-gap flag rides in the character's own word (one frame
   per character, no polling), and the host sends each word by time, in the middle of the previous character (the mailbox is one word deep).
   The shortest character is `e` (4 units), so with one 400-clock frame inside it the unit must be about 128 clocks or more. A text without
   `e` works down to 96 clocks (check.py), where the next-shortest characters are 6 units. Faster keying would need the data memory and a
   program that walks it (not written; Morse speeds are far slower than this anyway).
2. **No real-time speed in the check.** Real Morse (12 to 20 wpm) is 3 to 6 million clocks per unit at 60 MHz. That is within the chip's
   tick range (STEP is 24 bits; 3 to 5 gives about 5.6M to 3.4M clocks per unit, coarse steps), but simulating tens of millions of clocks per
   message in the Python model was not done. The check scales time (rate = 10 x clocks per unit, so a unit is 0.1 s for the decoder).
3. **Decoder behaviour (not chip)**: sigrok's `morse` decoder needs its time-unit guess within roughly 10-20 percent. With a guess 30 percent
   too long it lost the first letter (`p` came out as `ii`); with 10 percent off it adapts. It also only flushes a word after 5 units of
   silence, so the check leaves a quiet tail after the message. Nothing in the decoder crashed; no patch.
4. A late host does not break the code, it widens the gap (the idle loop adds whole units). It is an exact keyer only while the next
   word is in the mailbox before the previous character ends.
5. Only on the Python model (cycle-exact to the RTL); I did not replay on the RTL.

## Files
`firmware.pws`, `check.py`, `NOTES.md`. Nothing outside this directory was changed.
