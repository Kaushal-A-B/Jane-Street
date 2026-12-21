# ook (sigrok `ook`, generic on-off keying, used on its own)

Verdict: **works, with limits.** No new firmware: the existing generic `programs/stream_tx.pws` is reused unchanged (46 words).

## What is shared with blind/ook_oregon (and what is not)
- Shared: the firmware (`programs/stream_tx.pws`, unchanged, same data-memory chunk + two-mailbox-word protocol), the bench, and the
  sigrok `ook` decoder itself (ook_oregon stacks `ook_oregon` on top of it). The chip knows nothing about the encoding in either test.
- Not shared: ook_oregon used only `decodeas=Manchester` with `invert=yes` and read the result through `ook_oregon`. Here nothing is stacked
  on `ook`; the decoder's own `nrz` and `diffman` annotation rows and its pulse-length binary output are checked, with the two encodings
  that test never touched: **NRZ** (`invert=no` and `invert=yes`) and **Differential Manchester** (`diffmanvar=1` and `diffmanvar=0`).
  The frame builders, framing (preamble, sync, length, CRC-8, trailer), bit stuffing and every expected value are new, in check.py.
  Manchester and the `preamble`/`preamlen` options were left to ook_oregon and are not exercised here.

## What check.py does
`cd /srv/asic-comp/blind/ook && SIGROK_PREFIX=/tmp/sigrok/root python3 check.py` prints PASS (about 20 s).
- 4 encodings x 3 frames each (payloads of 3 to 11 bytes incl. 00 00 00 00, FF FF FF, F0..FF, ASCII, mixed), each run twice: at 400 clocks
  per tick (decoder rate 400 kHz, 1 ms per tick) and at **6 clocks per tick on the 60 MHz clock** (10 Mbit/s NRZ, 5 Mbit/s diff. Manchester).
  Per frame the host writes the level stream into the data memory as 16-bit chunks and starts the player with two mailbox words.
- Asserts: (1) the exact list of bits that sigrok annotates (`ook=nrz` / `ook=diffman` rows, 'E' error marks would fail it) equals the bits
  sent; (2) the bits, read back and de-stuffed, parse to preamble + sync 2D D4 + length + payload + CRC-8 and the payload equals the one
  the host meant to send; (3) the decoder's own `pulse-length` binary output equals the run lengths of the sent levels in microseconds at
  the declared sample rate; (4) the `late` flag is 0 after each run.
- `python3 check.py --selftest` shows the check failing (9 s): a bit flipped in the data memory (NRZ and diff. Manchester), wrong `invert`,
  NRZ stream decoded as diff. Manchester, wrong `diffmanvar`.
- `python3 check.py --slow` adds one NRZ frame at a true 1 kbit/s (60000 clocks per tick on 60 MHz): PASS, 2.5 minutes in the model.

## Findings about the decoder (it is the spec here)
These shaped the waveform; none is a chip limit.
- **NRZ: runs of 5 or more equal bits are not possible.** The decoder times out after 5 pulse lengths without an edge and closes the
  packet; my first frame (a payload with a run of six zeros) decoded as garbage. The host therefore stuffs (opposite bit after 4 equal bits,
  HDLC-style); check.py de-stuffs.
- NRZ: the last pulse of a frame is only reported if it ends in a real edge, and the idle pulse the decoder times out on is reported as one
  extra bit (the idle level). So the frame ends in a trailer (idle level, then not idle); the expected list has the extra idle bit.
- **Differential Manchester: the decoder reads two long (double-width) pulses in a row as `E E`.** With `diffmanvar=1` that means two 0 bits
  in a row (no transition at the start of the bit) are an error (with `diffmanvar=0`, two 1 bits). A real differential Manchester stream
  allows them. The host stuffs a transition-type bit after every no-transition bit (`01` for each 0); check.py de-stuffs. This is a limit of
  the sigrok decoder, found by a first attempt that decoded `EE`; it is not a chip limit.
- Diff. Manchester: the last bit is lost unless it has a transition at its start and the line ends on the idle level (the final pulse
  merges with the idle); the trailer is `T` or `T N T`, chosen so the level ends high. The preamble has to be 7 pulses of the transition
  type, no transitions-free pulse.
- sigrok option syntax: `ook:decodeas=Diff Manchester:diffmanvar=1` (colon between options of one decoder; a comma starts the next decoder).
- Both encodings start decoding at the first edge after a long idle, so frames start with a level opposite to the idle (high).

## Effort
About 22 tool calls. Attempts: (1) NRZ and diff. Manchester probes of single frames; found the option syntax slip, the decoder's trailing
idle bit and the `EE` limit on repeated no-transition bits; (2) first full check: NRZ failed on a run of six zeros (the 5-pulse timeout),
fixed with bit stuffing; (3) pass. No change to anything outside blind/ook/.

## Timing and limits
- **`pwasm --check` does not certify** (same as ook_oregon, same unchanged program): `late flag: UNBOUNDED ... loop without sync after 0x21
  full+8` (the chunk refill loop runs with the clock on) and one unproven mailbox-overwrite hazard, at ticks 6 and 400. Timing is shown only by running:
  `late` stays 0 and sigrok decodes everything at 6 clocks per tick. Note the tool itself says `late` is suppressed in hardware while the
  transmitter is busy, so "late = 0" is weaker evidence than a certificate here; the decoded waveform at exact pulse lengths (check 3) is the stronger evidence.
- No carrier: the chip makes the demodulated data line that the `ook` decoder reads, not 433 MHz RF (same as ook_oregon, and as the IR carrier elsewhere).
- The whole frame is in the data memory (256 words per docs/info.md, 4096 levels) as a level stream; check.py asserts under 150 chunks; the longest frame here is about 190 levels. A longer frame would have to fit in 256 words, since this player does not refill from the host mid-frame.
- The decoder's `preamble`, `preamlen` options and Manchester decoding were not tested here (ook_oregon covers Manchester).

## Verdict
Works with limits: 24 frames in 8 runs (4 encodings/variants x 2 speeds) decode bit-exact in sigrok's `ook`, including at 6 clocks per tick, and
the payload and CRC parse back. No new firmware, timing not certified by `--check`, no carrier, and two frame-format workarounds that follow
from the sigrok decoder rather than from the chip.
