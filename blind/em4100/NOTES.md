# EM4100 (125 kHz RFID tag, sigrok `em4100`) on Pinwheel

Verdict: **works** (baseband data line, with no new firmware). The coil / load modulation (125 kHz carrier, ASK load switching) is analogue and not generated; the pin carries the demodulated Manchester stream the decoder expects.

- Firmware: **none written.** The existing `programs/stream_tx.pws` (46 words of the 160) is reused unchanged. The host builds the whole frame as a bit stream in data memory (as that program's header says) and the serial transmitter plays it, one level per tick, gapless.
- Tool calls: about 17. Attempts: 1 setup, then 2 fixes in the check (see below). No firmware iterations.
- Run: `cd /srv/asic-comp/blind/em4100 && SIGROK_PREFIX=/tmp/sigrok/root python3 check.py` prints PASS (about 3 s). `check.py --realtime` sends one frame at the true 125 kHz / RF/64 rate (tick = half bit = 15360 clocks at 60 MHz, decoder rate 60 MHz) and passes too (about 30 s).

## What is checked
- Frame: 9 header ones, ten 4-bit nibbles (8-bit version/customer + 32-bit data) each followed by even row parity, four even column parity bits, stop bit 0 = 64 bits; each bit becomes two half-bit levels, packed 16 per data word (`ram_write`), and the chunk count and the last-chunk bit count go through the mailbox. All of that, including parity, is computed in `check.py`.
- Run 1: four tags (`1D00A5C3F7`, `FFFFFFFFFF`, `0000000000`, `5A3C96E1B2`), each sent twice back to back (a tag repeats continuously, so the frame boundary is exercised). Run 2: four other tags, single frames (`0123456789`, `A5A5A5A5A5`, `80000000FF`, `7F13579BDF`). 12 frames. sigrok must output exactly those `Tag: %010X` annotations in order, with no row or column parity error.
- Negative control (in the PASS run): flipping one row-parity bit in one frame makes sigrok print "Row parity: ERROR" and drop that tag, and the neighbouring frame is still decoded. So the check can fail.
- Also asserted: the `late` flag is 0, the firmware replies 0 when the stream is done, and every edge on P0 is a whole number of ticks apart (hardware tick grid).

## What was hard / sigrok decoder quirks
- **Bit polarity.** The decoder (default `polarity=active-high`) reads bit 1 as high-then-low, 0 as low-then-high (the opposite of the chip's own IEEE 802.3 Manchester mode, 1 = low-then-high). My first stream used the 802.3 sense and the decoder lost bit alignment inside runs of zeros (garbage, a row parity error in nearly every nibble). The `active-low` option only complements the decoded bits and did not fix it; I emulated the decoder's edge logic in Python to confirm, then flipped the encoding. The check now uses 1 = high-low, 0 = low-high. The firmware is unaffected (it only plays levels).
- **The decoder reports a bit only on the next edge**, so the stop bit of the last frame is never seen if the line goes quiet. Real tags never stop (the next frame follows), so the check appends the first two header ones of a next frame (an incomplete frame, no tag). Without it the last tag is missing; this is a decoder property, not a chip fault.
- The decoder emits one spurious leading `0` bit while the line goes from idle to the first frame; harmless (it comes before the header).
- Decoder timing: bit width = rate / coilfreq * datarate samples. Scaled run: tick = 64 clocks, decoder rate = 250 kHz (bit = 128 samples = 64 coil clocks at 125 kHz). Realtime run: rate 60 MHz, tick 15360.

## Hardware limits hit
- None for the protocol. Timing is by the serial unit and ticks, so a half bit of 256 us (15360 clocks) needs STEP = 1092 (24-bit accumulator, rounding gives a 15363-clock tick, 0.02 %, far inside the tolerance of a 125 kHz RFID reader).
- Maximum stream per run: data memory holds 256 words x 16 levels = 4096 half bits = 32 frames (minus a little); the check uses 16 and 9 frames' worth.
- The carrier and load modulation are not produced (analogue); the pin is the demodulated data line only. EM4100's FSK/PSK variants (other coilfreq/data rates 32, 16) would need only a different tick; not run (decoder `datarate` 32/16 untested).
- Host-built stream: the chip does not compute parity or the frame itself in this solution (the firmware knows nothing about EM4100). A firmware that built the frame from a 40-bit mailbox payload would fit easily in the 160 words but was not written; I judged the generic program sufficient.

## Timing certification
`python3 tools/pwasm.py programs/stream_tx.pws -DSTEP_LO=1092 -DSTEP_HI=0 --check --tick 15360` (and tick 64 with STEP_LO=0, STEP_HI=4) **does not certify**: REJECTED, "loop without sync after full+8" (the refill poll loops of the existing program have no `sync`; the certifier says its rejection may be conservative for programs that use the serial unit, whose hardware consumes the ticks). One more mailbox-out-overwrite hazard is reported unproven (informational). So timing is shown only by simulation: `late` stays 0, edge spacings are exact multiples of the tick, and sigrok decodes at 15360 clocks per tick as well as 64. Static certification would need a variant of the program with a `sync` in the polling loops (not allowed to modify; not written).
