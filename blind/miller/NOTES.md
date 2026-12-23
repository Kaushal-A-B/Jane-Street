# miller (sigrok `miller`, Miller / modified Miller coding, ISO 14443-2 type A reader-to-card)

Verdict: **works** (baseband line on P0; no 13.56 MHz carrier, the pause is a low pulse on the data pin).

- Firmware: new `firmware.pws`, **61 words** of 160, thread 0, output P0 (idles high). It is a real line coder: the host writes the bit string into data
  memory (16 bits per word, first bit sent in the LSB of word 0) and sends the bit count as one mailbox word; the firmware produces start of communication
  (Z), the data bits as X / Y / Z by the Miller rule (1 = pause in the middle, 0 after 0 = pause at the start, 0 after 1 = no pause), and the end of
  communication (a logic 0 followed by Y). It knows no frame format (parity, CRC-A, byte order are built in check.py). Replies 0 when the frame is out.
- Timing: one tick = a quarter bit, 141.51 clocks, so a bit is 566.04 clocks = exactly 106 kbit/s on the 60 MHz clock; the pause is one tick (141 or 142 clocks, 2.36 us).
- **`pwasm --check` certifies it**: `python3 tools/pwasm.py blind/miller/firmware.pws -D STEP_LO=53023 -D STEP_HI=1 --check --tick 141` -> CERTIFIED (late flag
  PROVEN, timed writes PROVEN). Certified for ticks of 100 clocks and up (99 rejected: the longest path between two syncs, between two symbols, is 25 slots = 100 clocks),
  i.e. up to about 150 kbit/s on a 60 MHz clock with this firmware.
- Tool calls: about 14. Attempts: firmware worked first run; check.py needed two fixes (sigrok-cli prints both annotation rows with the same label `miller-1`, so bits and
  bitstrings are told apart by length; the waveform test must ignore the reset-to-idle edge).

## What check.py does
`cd /srv/asic-comp/blind/miller && SIGROK_PREFIX=/tmp/sigrok/root python3 check.py` prints PASS (about 1 minute).
- Run 1: seven frames: REQA 0x26 and WUPA 0x52 as 7-bit short frames, a SELECT (93 70 uid BCC CRC_A) with odd parity after each byte, HLTA (50 00 57 CD, CRC computed and
  asserted against the known value), 00 FF 00 FF 80 01, and single-bit frames 1 and 0. Run 2: five other frames (7F short frame, RATS-like E0 80 + CRC, FF x4, 00 x4,
  a 27-byte frame spanning many data-memory words). All 12 frames go through data memory and one mailbox word each.
- Asserted: sigrok's per-bit annotations and its per-frame bitstrings equal the expected ones exactly, no ERROR; its binary output (`-B miller=raw`) equals the bytes packed
  from the expected bits; late flag 0.
- Independent of sigrok: every pause is exactly one tick wide (141 or 142 clocks) and falling-edge spacings are only 4, 6 or 8 ticks (1.0, 1.5, 2.0 bits).
- Negative controls: one bit flipped in the data memory is caught; a wrong expected bit is different from the decode; decoding at 212 kbaud gives different bits.
- Expected values are computed in check.py from the payload bytes, never in the firmware.

## Decoder behaviour (read from pd.py, it is the spec here)
- It treats the first falling edge as the start of the first symbol and reports it as a data `0`, and closes a message with a final `0` (the timeout after 3 bit periods
  without an edge). So a frame of bits d is reported as `0 d 0`: the start-of-communication Z and the end-of-communication 0 appear as bits, and the packed bytes are shifted by
  one bit against the payload. check.py expects exactly that.
- Default is falling edge (modified Miller, the pause pulse) at 106000 baud; timing is rounded to half bit periods, so the 0.25 T tolerance is generous. I used only these defaults;
  `edge=rising/either` was not exercised.
- The line must idle high and the capture must begin before a falling edge (the idle level before the first pause is not a symbol).

## Hardware limits / honesty
- No carrier or load modulation: the 100% ASK pause is a low pulse on a pin, and the 106 kbit/s rate only. Higher ISO rates (212/424/848) use the same coding with a shorter
  bit but the same pause rule; the firmware certifies down to a 100-clock tick (a bit of 400 clocks, 150 kbit/s at 60 MHz), so 212 kbit/s and above would need tighter code.
- The sigrok model is bit-level; it does not check parity or CRC (check.py builds them, the decoder does not read them).
- Only the reader-to-card direction (Miller) is made; the card-to-reader direction (Manchester on a subcarrier) is a different decoder.
- Tested on the Python model (cycle-exact to the RTL) only; not replayed on the RTL by me.
