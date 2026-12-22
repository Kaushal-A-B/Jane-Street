# ook_vis (sigrok `ook_vis`, OOK visualisation, stacked on `ook`)

Verdict: **works, with limits.** No new firmware: the existing generic `programs/stream_tx.pws` is reused unchanged (46 words).

## What ook_vis needs from the stack
Read from pd.py: `inputs = ['ook']`, so it must sit on the `ook` decoder and consumes only ook's PYTHON output, one list of
`[ss, es, bit]` per packet (bit `'0'`, `'1'` or `'E'`). It decodes nothing from the pin itself. A packet is only delivered when `ook`
closes it (5 pulse lengths without an edge), so every frame is followed by idle ticks. ook_vis then draws, per packet, annotation classes
`field` (the whole bit string in nibbles/bytes from bit 0), `level2` (Preamble, Sync, then the rest in nibbles/bytes) and, with the
`refsample` option, `ref` (trace number, or the bits of trace N drawn over every trace). It also forwards the bits upward unchanged.
Options exercised: `displayas` (all 8: Nibble/Byte x Hex/BCD x normal/rev), `synclen` (4, 8), `syncoffset` (0, +1, -1), `refsample`
(show numbers, 1, 2, 3). Preamble heuristic: 1111 (run of the first bit value) under Manchester, 1010 (alternating, ends at the first
repeated bit) under NRZ.

## What is shared with blind/ook and blind/ook_oregon
- Shared: the firmware (`programs/stream_tx.pws`, unchanged: data-memory chunks + two mailbox words), the bench, the host-built level
  stream, and the sigrok `ook` decoder underneath (ook_oregon stacks ook_oregon on it, blind/ook uses it alone).
- Not shared: nothing here goes through ook_oregon or reads ook's own annotation rows as the result. The checked output is ook_vis's: its
  texts and sample positions for every option above. The `ook` layer is run on the same capture only to (a) assert it decoded exactly the bits
  that were sent (plus one known trailing idle bit per packet) and to get the bit spans. Frame layouts (preamble / sync byte / payload /
  trailer) and every expected value are new, in check.py.

## What check.py does
`cd /srv/asic-comp/blind/ook_vis && SIGROK_PREFIX=/tmp/sigrok/root python3 check.py` prints PASS (about 15 s, 1768 annotations).
- Manchester capture (decoder `invert=yes`, 1111 preamble): 3 frames, payloads "Pinwheel", 00 FF 5A C3 01 80, and 20 26 12 22 23 59 (valid BCD),
  preamble lengths 16 / 24 / 16 bits, sync byte 0x2D. Decoded with 14 option sets (the 8 display modes, sync 4 and 8, offsets +1/-1,
  compare "show numbers", compare against trace 2 and 3).
- NRZ capture (invert=no, alternating 1010 preamble, sync D4): 3 frames, byte payloads chosen with runs of at most 4 equal bits; Byte-Hex,
  Nibble-BCD and compare against trace 1.
- The Manchester frames again at **6 clocks per tick on the 60 MHz clock** (5 Mbit/s): Byte-Hex with payload recovery.
- Asserts, per option set, the exact list of (start sample, end sample, text) of the `field`/`level2` (or `ref`) annotations of every frame,
  against a model of the display rules written from pd.py and applied to the bits the host SENT; bit spans are also checked to be uniform
  and contiguous (one bit time). Independently of the model: in the Byte-Hex modes the bytes read back from the level-2 row (also un-reversed
  for `rev`) must equal the payload the host meant to send. The `late` flag must be 0.
- `python3 check.py --selftest` (about 8 s) shows it failing: one bit wrong in the data memory, the model told a different display mode than the
  decoder ran with, a different payload expected than the one sent.
- The Manchester level stream is the same mapping as ook_oregon (bit b = levels [1-b, b], line idles high).

## Findings about the decoder (it is the spec here; none is a chip limit)
- ook delivers one extra bit per packet, the idle level that closes it (`1` here); ook_vis counts it, so an incomplete trailing nibble is dropped
  and a complete one would be shown. The frame trailers make the groups fall out predictably. The model includes that bit.
- Under NRZ `ook` ends a packet after 5 equal pulse lengths, so payloads must not contain runs of 5 or more equal bits (asserted in the builder;
  my first NRZ payloads hit this). Under Manchester there is no such limit.
- `synclen=0` makes ook_vis emit a zero-length "Sync" and shift by one; not exercised.
- The Compare rows only use the `ref` class (not `ref_field`/`ref_level2`, which this version never writes).
- sigrok option syntax: `-P ook:invert=yes:decodeas=Manchester,ook_vis:displayas=Byte - Hex:synclen=8`.
- `--protocol-decoder-samplenum` of sigrok-cli prints `start-end` sample numbers, used for the position checks.

## Effort
About 22 tool calls. Attempts: (1) a probe of one frame to see ook_vis's output; (2) full check, Manchester passed first time, the NRZ frame
builder asserted on a 5-bit run in my own payload (fixed by changing payload bytes); (3) added the two BCD-rev modes, selftest, notes.

## Timing and limits
- **`pwasm --check` does not certify** (same program as ook and ook_oregon): `late flag: UNBOUNDED ... loop without sync after 0x21 full+8` at
  tick 6 and tick 400, plus one unproven mailbox-overwrite hazard (the tool notes `late` is suppressed in hardware while the transmitter is busy,
  and that the rejection may be conservative). Timing is shown only by running: late = 0 and sigrok decodes exact spans at 6 clocks per tick.
- No RF carrier: the chip makes the demodulated data line the `ook` decoder reads (as ook_oregon).
- The whole frame lives in the data memory as a level stream (check.py asserts fewer than 150 chunks); a frame of more than 4096 levels is
  impossible with this player. Frames here are 100 to 200 levels.
- Real-time (1 kbit/s) was not re-run here; blind/ook did it with the same firmware.

## Verdict
Works with limits: ook_vis decodes 9 frames in 3 captures (Manchester 1111, NRZ 1010, Manchester at 6 clocks per tick) with every display
option, sync option and compare mode matching the model exactly, and the payloads read back correctly; no new firmware, timing not certified
by `--check`, no carrier.
