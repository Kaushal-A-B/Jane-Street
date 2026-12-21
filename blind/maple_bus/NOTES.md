# Maple bus (Sega Dreamcast) on Pinwheel: notes

Verdict: **works, with a speed limit** (about half the real bit rate; see Limits).

Four frames (4, 12, 8 and 24 bytes, plus a checksum byte each, 52 bytes in all, sizes 0, 2, 1 and 5 words) go in through data
memory (one byte per word) and the mailbox (byte count). sigrok's `maple_bus` decoder returns exactly those bytes, field by
field (Size, SrcAP, DstAP, Cmd, Data..., Cksum), with a Start pattern and an End pattern around every frame, no frame error,
no checksum error and no size error. The expected values, including the XOR checksum, are computed in check.py; the firmware
computes the checksum itself, independently, from the bytes in memory.

## Files
- `firmware.pws`: new firmware, 110 words of the 160 (thread 0; SDCKA = P0, SDCKB = P1).
- `check.py`: `cd /srv/asic-comp/blind/maple_bus && SIGROK_PREFIX=/tmp/sigrok/root python3 check.py` prints PASS (a few seconds).
  `MAPLE_SHOW=1` also prints the first 60 sigrok lines.

## What the decoder wants (read from pd.py)
- Start: SDCKA low with SDCKB high, then exactly 4 falling edges of SDCKB while A stays low, then A rises with B high
  (6 edges = start with CRC, 8 = occupancy, 14 or more = reset; the firmware only makes the plain start).
- A byte is 4 falling edges of A and 4 of B, alternating A, B, A, B...: at an A fall the bit is the level of B, at a B fall it is
  the level of A. A must be high again after the fourth B fall for the byte to complete. Bits go MSB first.
- End: B low (B rises and falls with A high), then A falls (bit 0), rises, falls again with B still low, then A and B both high.
- Byte order, as the decoder numbers it: byte 0 = size in 32-bit words, 1 = source, 2 = destination, 3 = command, then 4 * size
  data bytes, then the XOR of all bytes before it. The decoder checks `len == 4 * (size + 1) + 1`.
  (The real wire order of the header word may differ from what the decoder calls "size, source, destination, command"; the
  check follows the decoder, which is the judge here.)

## How it works
A pair of bits (hi on B, lo on A) is four wire states, one per timer tick:
`A=1,B=hi` / `A=0,B=hi` (A falls, B sampled) / `A=lo,B=1` / `A=lo,B=0` (B falls, A sampled). At start-up the firmware builds a
16-word table in data memory (4 states for each of the 4 pair values). Per pair the loop reads four states with `DATA`
(auto-increment) and writes them to `TOUT`, one per tick, and meanwhile works out the table offset of the next pair from the top
two bits of the byte (`shri 12`, `andi 12`, `shli 2` to the next). Between bytes there are 3 ticks that hold the level while the
next byte is fetched with the pointer that the table reads also use. Before any tick runs, a pre-pass XORs the N bytes and writes
the checksum right after them. The start pattern, the end pattern and the frame loop are straight tick sequences. The
mailbox word is N (bytes before the checksum); the reply is 0 when the frame is out. The clock is stopped between frames; the
lines idle high (`POUT = 3`).

## Process
- Tool calls: about 16. The firmware decoded correctly the first time it assembled; the work was in making `--check` pass
  (the first version had 7 instruction slots between two `sync`s at the byte boundary and one segment with 6 at the loop exit;
  removing the redundant hold `csrw TOUT` writes and keeping the end-pattern constants in registers brought every segment to 6 or fewer).
- Mutations: sending a frame with one data byte changed (expected side unchanged) fails with the frame printed; running the same
  firmware at a 16-clock tick fails (sigrok reports frame errors), so the check is sensitive to both content and timing.
- Not sigrok bugs: none found; the decoder works as read. A note: it has no timing rules at all, so it cannot tell a real Maple
  speed from a slow one, and the check also asserts that the `late` flag of thread 0 is clear.

## Limits hit
- **Speed.** Real Maple is 2 Mbit/s (a pair of bits every 1 us; at 60 MHz that is 4 steps of 15 clocks). The firmware needs about
  6 instruction slots in some tick segments (the pair loop with the lookahead of the next table offset), so the smallest certified
  tick is 24 clocks (`--tick 25` is the value used, because the certifier rounds the STEP down by one). A bit pair is then 100
  clocks and a byte 19 ticks (the 16 steps plus the 3 hold ticks that fetch the next byte), 475 clocks = 7.9 us at 60 MHz: about
  1.0 Mbit/s of payload, 0.5x the real rate, and the A/B edges are 417 ns apart instead of about 250 ns. At a lower clock
  rate (a real Dreamcast needs 2 Mbit/s, so a board clock of 120 MHz or more) it would be right; at 60 MHz it is half speed.
  The decoder accepts it, a real Dreamcast would not.
- The serial unit cannot help: it drives one data pin (plus a complement), not two lines with independent edges.
- No SDCKB occupancy/reset/start-with-CRC patterns are generated; no device answers (only the host-to-device direction is sent).
  Receiving would need a second program (the A and B lines swap roles per byte) and was not attempted.
- The frame is limited by the data memory: bytes start at word 32, so at most 223 bytes plus the checksum; a Maple frame can be up to
  1024 bytes (255 words), which does not fit in the 256-word data memory.

## Timing certification
`python3 tools/pwasm.py blind/maple_bus/firmware.pws -DSTEP_LO=15729 -DSTEP_HI=10 --check --tick 25 -o out.hex`
-> CERTIFIED (late flag PROVEN, timed writes PROVEN), 110 words; also certified at `--tick 26` and `--tick 28`, rejected at 24
(spacing 23). One informational hazard stays "UNPROVEN": the reply to the mailbox (`MBXO`) might overwrite a word the host has
not read, which the host side avoids by reading the reply (check.py does).
