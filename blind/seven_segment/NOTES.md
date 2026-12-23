# seven_segment (sigrok `seven_segment`, multiplexed 7-segment display) on Rotor/Pinwheel: notes

Verdict: **works** (the display waveform is exact; the limits are in the decoder and in what a "protocol" means here, see below).

## What the decoder is
`seven_segment` is a plain logic decoder: channels a..g (required) and dp (optional), option `polarity` (common-cathode default,
common-anode). It waits for any change on the 8 lines and prints one annotation per stable state, the character from a fixed table
of 17 patterns (' ', 0-9, A-F; B and D are printed upper case), plus "." when dp is high. Anything not in the table prints nothing.
**It has no digit-select input**, so multiplexing is seen as a stream of characters, one per digit period, and equal neighbouring
characters merge (no change, no annotation). The last state before the end of a capture is not printed (annotations close at a change).

## Firmware: `firmware.pws`, new, 104 words, thread 0
Pins: a..g = P0..P6, dp = P8, digit select 0..3 = P9..P12. One timed write (`TOUT`) per digit changes segments, dp and select in the
same clock on a tick, so the digit period is exactly HOLD ticks and there is no ghosting or glitch. Digit select is active low
(common cathode, default) or active high (common anode). The host sends mailbox words: set a digit (position, hex value, dp, blank) or
configure polarity (bit 15). Polarity inverts all segments and dp and the select lines in one `xor`. The font (16 patterns) is built
into data memory by the firmware at start (32 of the 104 words), the 4-word display buffer is in data memory; one mailbox word is
taken per digit step.
The payload reaches the pins only through mailbox -> data memory buffer -> scan -> `TOUT`.

## check.py
Run: `cd /srv/asic-comp/blind/seven_segment && SIGROK_PREFIX=/tmp/sigrok/root python3 check.py` -> PASS (about 45 s: the model runs
about 80k clocks/s here and the real-time scan needs 60k clocks per digit).
- Cathode, real time (1 ms per digit, 250 Hz refresh at 60 MHz): `08.5C`.
- Cathode, 0.25 ms per digit, the string changed while the display runs: `B1.9E`, ` 7. 3` (blank digits), `2A.4F`, `5522` (equal
  neighbours merge, so sigrok must print only 5,2,5,2).
- Common anode (config word, decoder option `polarity=common-anode`), 3 cycles each: `9.A7B`, `6.0D.1`, ` .C1.A` (a blank digit with
  its dp lit decodes as " .").
- Fast scan at the certified limit: tick 168 clocks, one tick per digit (2.8 us per digit), `4.E19`, 6 cycles.
Nine strings in all, all hex digits 0-F appear, dp on and off, blank with and without dp.
What is asserted: sigrok's annotation list equals the list computed in check.py from the strings (with merging of equal neighbours and
the open last run dropped); and, independently from the recorded pins, over the same window every digit period has exactly one select
line active, in order 0,1,2,3, of length P or P+1 clocks (the tick is 2^24/STEP, not an integer), nothing changes inside a period,
dp matches what was sent, a blank digit lights no segment. The expected characters never come from the firmware; the font in the firmware
is my own, and sigrok's table is the judge (a wrong font entry makes no or a wrong annotation: tried with `5` = 0x6C, the check fails;
a wrong digit position in the mailbox word also fails: tried).

## Timing certification
`python3 tools/pwasm.py blind/seven_segment/firmware.pws -D STEP_LO=<..> -D STEP_HI=1 -D HOLD=<..> --check --tick N`: **CERTIFIED**
(late PROVEN, timed writes PROVEN) with the real STEP of the tick, at 192 (used by the main runs) and at 168 (used by the fast run,
margin 0 on the 42-slot path). 164 is rejected. The tightest path is the mailbox "store" path between two syncs (42 slots = 168 clocks).
(With the dummy STEP of 1 the certifier derives a wrong spacing and says UNPROVEN at 128; use the real STEP defs.)

## Effort, hardware limits
About 22 tool calls, 3 edits of the check after first runs (window must follow the select lines, not t0+i*P, because the tick is not an
integer number of clocks; one wrongly typed string with 3 digits). No chip limit was hit: 7 segment lines + dp + 4 digit selects fit in
the pins (P0..P6, P8..P12; P7 is not an output), the PINOWN default (thread 0) is enough. Program memory is 104 of 160 words.
Limits and honest remarks:
- The decoder has no digit-select channel, so what is proven is the sequence of characters the multiplexed segment lines show; the
  digit select is verified by the check itself, not by sigrok.
- Only 4 digits (could be 5 with P13). Current drive of real LED segments is outside the chip (pins are logic level).
- The mailbox updates one digit per digit period; no brightness/PWM; the display is not blanked between digits (select and segments
  change in the same clock, which is how a ghost-free scan is done anyway).
- Ran on the Python model only, not replayed on the RTL.
