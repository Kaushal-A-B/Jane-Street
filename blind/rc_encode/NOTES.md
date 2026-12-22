# rc_encode (PT2262 / HX2262 / SC5262 remote-control encoder, sigrok `rc_encode`) on Pinwheel

Verdict: **works** (baseband data line; no 433 MHz / IR carrier).

- Firmware: new `firmware.pws`, **57 words** of 160, thread 0, data pin P0 (idles low). A small bit-banged encoder: one tick = one oscillator period T.
  The host sends 3 mailbox words (trits 0..5, trits 6..11 at two bits per trit, repeat count). The firmware turns each trit into its four-pulse
  pattern (`0` = 1000 1000, `1` = 1110 1110, `f` = 1000 1110, in ticks) and ends every frame with the sync gap (1 T high, 31 T low). It repeats
  the frame as asked (a real encoder repeats while the key is held) and replies 0 when done. The frame is built in the firmware, not by the host.
- Tool calls: about 14. Attempts: firmware 1 (worked at first run); the check needed two fixes (edge-grid test across the idle gap between
  transmissions; sigrok's CLI output has no sample range in front of the annotation).
- Run: `cd /srv/asic-comp/blind/rc_encode && SIGROK_PREFIX=/tmp/sigrok/root python3 check.py` prints PASS (a few seconds). `check.py --realtime` runs one
  frame at the true T = 350 us at 60 MHz (T = 21000 clocks, decoder rate 60 MHz) and passes too (about 1 minute).

## What is checked
- Run 1: five words (`01f1f0ff0101`, all `f`, all `0`, all `1`, `1f0f1f0f1f0f`), each sent 4 times (20 frames). Run 2: three other words, once each. In both,
  sigrok's bit annotations (`0`/`1`/`f`, and `Sync` after each frame) must equal exactly the trits sent plus one `Sync` per frame, no `U`.
- Run 3: the decoder's own `remote=maplin_l95ar` option. Five words with different six-switch addresses and buttons A, B, C, D and none, twice each. The
  "Addr 1:on 2:off ..." and "Button A ON/OFF" annotations must equal what the check derives from the trits following the decoder's source (pd.py `decode_model`).
  This is the same source the decoder uses, so the model check is a check of the bit stream through the decoder's own interpretation, not an independent reading of the Maplin remote.
- Hardware timing facts also asserted: the `late` flag stays 0; every edge on P0 is a whole number of ticks from the previous one; the only pulse widths are 1, 3 and
  31 ticks (data pulses, sync gap).
- Negative controls: the comparison rejects a word with one trit different; and a mutation of the firmware (the `f` pattern 0x71 changed to 0x73) makes the check
  fail (the pulse-width assertion trips; it would also change the decode). The firmware was restored afterwards.
- All expected values come from the trit strings in `check.py`; the firmware knows no payload.

## What was hard / decoder quirks (read from pd.py)
- The decoder measures each bit as four pulses from edge to edge and takes the first edge it sees as the start of the first bit: **the line must idle low and
  the capture must begin before a rising edge.** The chip's existing `stream_tx` idles high (it sets POUT=1 itself), which would put a falling edge first and
  shift the measurement, so I wrote a small bit-banged encoder instead of reusing it. (A capture trimmed to start in a low gap would also have worked.)
- Timing windows (from pd.py): a "long" pulse must be 2x to 5x the first (short) pulse of the bit, the "equal" pulses 0.5x to 1.5x; the real part is 3x, the encoder here
  sends exactly 3:1. The `f` (float) bit is short-long-long-short, a pattern that a naive reading of the PT2262 datasheet also gives.
- The decoder reads the sync gap as the high pulse plus `skip 8 x` that pulse, then restarts at the next edge, so it works with repeated frames and also with a single one
  (the falling edge of the sync pulse is enough; no following frame is needed).
- The `maplin_l95ar` model only labels address pins `on` when the trit is `0` (`f` and `1` both show `off`) and button labels need trits 6..9 and 11 to be `0`.
  Nothing crashed in the decoder.

## Hardware limits hit
- None for the protocol. The speed needed is trivial: real T is about 100 us to a few ms; the firmware runs down to a 80-clock tick (1.3 us at 60 MHz).
- Per-trit set-up between two ticks takes 80 clocks (20 instruction slots), so the tick cannot go below 80 clocks; a faster encoder would need a different structure.
- The 433 MHz / IR carrier modulation (ASK) is analogue and not generated; the pin carries the data line the decoder expects.
- The encoder's oscillator tolerance and the PT2262's trit address pins are not modelled; the host chooses the 12 trits.

## Timing certification
`python3 tools/pwasm.py blind/rc_encode/firmware.pws -DSTEP_LO=.. -DSTEP_HI=.. --check --tick N` (steps from `pwsim.step_defs(N)`): **CERTIFIED** (late flag proven
absent, timed writes proven) at ticks 80, 84, 96 and 128; REJECTED at 76 (the loop from the last pulse through the next trit's set-up needs 80 clocks, 75 available).
The simulation at tick 76 still passes (`late` stays 0), the certifier is conservative there. Both ticks the check uses are certified: 96 (default) and 21000 (`--realtime`).
