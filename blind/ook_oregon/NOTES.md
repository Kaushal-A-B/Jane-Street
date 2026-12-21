# ook_oregon (Oregon Scientific 433 MHz weather sensors, sigrok `ook` + `ook_oregon`)

Verdict: **works, with limits** (no new firmware; the existing generic `programs/stream_tx.pws` is reused unchanged).

## What runs
- Firmware: `programs/stream_tx.pws`, unchanged, 46 words. It plays a host-built bit stream out of P0, one level per tick.
- The host (check.py) builds the Oregon waveform: 24 preamble bits, sync nibble, nibbles LSB first, Manchester coded
  at two levels per bit (one tick = one half bit), writes it to the data memory as 16-bit chunks and starts the player with two mailbox
  words. The chip knows nothing about Oregon Scientific.
- Frames sent in one run (5): v3 THGN800 Temp_Hum (-12.3 C, 45 %, battery low, ch 1), v3 THWR800 Temp (+23.7 C, ch 3), **v2.1** THGR328N
  Temp_Hum (every bit doubled, channel mask, checksum minus 10; +5 C, 99 %), v3 THGN800 (0.0 C, 7 %), and a v3 frame with a deliberately
  wrong checksum that sigrok must call BAD.
- check.py asserts the exact full list of sigrok annotations (preamble version, sync, SensorID, channel nibble, rolling code, flags, every
  data nibble, sensor model and type, channel, battery, temperature with sign, humidity, checksum OK/BAD with calc and rx values) and the
  decoder's own hex dump (binary output) of every nibble sent. Expected strings are written from the physical values in check.py.
  Mutation tried: flipping one bit of one chunk written to the data memory makes the check fail. Also asserts the `late` flag is 0.
- Run: `cd /srv/asic-comp/blind/ook_oregon && SIGROK_PREFIX=/tmp/sigrok/root python3 check.py` prints PASS (about 10 s).
  `python3 check.py --realtime` runs one frame at the true 488.28 us half bit on the 60 MHz clock (tick = 29297 clocks): PASS, about 65 s.
  The default run is scaled (tick 400 clocks, decoder rate 819200 Hz); the waveform in ticks is identical.

## Effort
About 25 tool calls, three real attempts at the waveform:
1. First stream: decoded as garbage. Found by looking at the `ook` layer bits: the Manchester polarity and the decoder's `invert=yes`
   option have to agree (a "1" bit on the wire is low-then-high and the decoder is told the line is active low-inverted).
2. Rolling code is printed high nibble first (transmitted in that order), unlike all other fields: fixed in the builder.
3. Second and later frames failed ("Not Oregon or wrong preamble"): the `ook` decoder starts a packet at the edge that ends a long idle.
   With the line left low after a frame, that edge was half a bit late. Fix: the quiet time after a frame is HIGH (the same level as the
   player's idle), so the next frame's first edge is the first edge of its preamble. The first frame has the same start condition.

## Limits and honest remarks
- **No 433 MHz carrier.** The chip can only make the demodulated data line (the line the `ook` decoder reads), not RF. Fine for the
  stated scope; there is no OOK carrier gating (same as the IR carrier in rc5/nec/rc6).
- **Polarity** is a convention the decoder fixes with `invert=yes`; the waveform here is "high idle, a 1 is low then high". The opposite
  polarity would need the decoder's option flipped, not different firmware.
- Oregon v1 is not sent: its preamble contains deliberately invalid Manchester pulses (the decoder expects `E1100`), which the player
  could produce but I did not build. v2.1 and v3 only.
- The player is the generic one, so the whole frame has to fit in the data memory as a bit stream: a v2.1 frame is ~200 half bits, so
  about 14 chunks of 16; a long frame is no problem.
- **Timing certificate: not obtained.** `pwasm.py programs/stream_tx.pws -D STEP_LO=.. -D STEP_HI=0 --check --tick N` rejects the
  program at every tick tried (400, 29297, 12, 6): "loop without sync while the clock runs" through the chunk loop (the player keeps the
  clock running and refills the holding slot with polling, so a static bound is not given), plus an unproven mailbox-overwrite hazard.
  So the timing is shown only by running (the `late` flag stays 0 and sigrok reads every frame), not proven. The program itself is an
  existing file and was not changed. At 1024 bit/s the real tick is 29297 clocks, so the margin is enormous in practice.
- Program size: 46 words (reused). The Oregon rate is about 4 orders of magnitude below the chip's limit for this player (6 clocks per tick).

## Verdict
Works with limits: five frames of two protocol versions are decoded exactly by sigrok (ook + ook_oregon), including a checksum
the decoder rejects when I corrupt it; real-time and scaled runs both pass. Not certified by `--check`; no carrier; no v1.
