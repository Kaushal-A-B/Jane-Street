# dsi on Pinwheel: notes

Verdict: **works** (for the protocol the sigrok `dsi` decoder actually decodes), with the limits listed below.

## The drawn protocol is not MIPI DSI
The task text described `dsi` as the MIPI Display Serial Interface. The decoder source (`decoders/dsi/pd.py`) says otherwise:
"Digital Serial Interface (DSI) lighting protocol", one channel, Manchester coded, `halfbit = samplerate * 0.0016667 / 2`
(a bit is 1666.7 us), tags Embedded/industrial, Lighting. It is the DALI predecessor used for dimmable ballasts: a start bit plus
8 data bits (backward frame, 9 bits) or 16 data bits (forward frame, 17 bits). Nothing in it is MIPI. `check.py` asserts those two
strings in `pd.py`, so the claim is checked and not only stated.

So the "beyond the chip" worry does not apply to this decoder. For the record, real MIPI DSI (D-PHY: 80 Mbit/s to
2.5 Gbit/s per lane, 1.2 V differential HS plus 1.2 V LP single-ended states, source-synchronous clock lane, SoT/EoT sequences,
ECC/CRC-16 packets) is far out of reach: the chip has 3.3 V single-ended push-pull pins, a 60 MHz clock (at most one bit per
clock, so at most about 30 to 60 Mbit/s even for plain NRZ), and no differential or LP/HS drivers. That would have been "does not
work" with those numbers. It is not what was built, and nothing here emulates it.

## What was built
- `firmware.pws`, new, 55 words of 160 (thread 0, pin P1, idle high). The serial unit does the Manchester coding (TXCFG = 0x12,
  IEEE 802.3: a 1 is low to high). Mailbox: two words per frame, the number of data bits (8 or 16) then the data right justified.
  The firmware reverses the bits (MSB goes first), builds the start bit (0) plus the first 7 data bits as chunk 1 (8 bits), then
  queues the remaining n-7 bits as chunk 2 without a gap, waits for the transmitter, drives idle high and keeps 4 bit times of idle.
  It is `dali_tx.pws` generalised (start bit 0, variable length), but the code is new; nothing existing is reused unchanged.
- `check.py`: 11 frames through the mailbox: backward 0xA5, 0x3C, 0xFF, 0x00, 0x01, 0x80, 0x7E and forward 0x1234, 0xFFFF, 0x8001,
  0xA55A. It asserts that sigrok returns every raw bit (start bit first), and for backward frames the Data byte and the Level text
  (`'%d%%' % (v/2.55)`). Expected values are computed in the check. It also reads the pin trace: every pulse is one half bit
  (or two) long, and the `late` flag is clear. `--realtime` runs one backward and one forward frame at the real rate
  (60 MHz clock, half bit 49932 clocks = 832 us, STEP 336): PASS, about 44 s. The default run (400 clocks per half bit, decoder
  rate chosen so its half bit is exactly 400 samples) takes about 3 s. Mutating the firmware (start bit 1 instead of 0) makes
  the check fail (sigrok decodes 2 of 11 frames).

## What the decoder needs (found by experiment, because the source is crude)
The decoder is sample-by-sample and its polarity logic is odd, so I tried the combinations with synthetic waveforms first:
- the line must idle high with either polarity setting (its initial state is hard coded that way);
- `polarity=active-high` (the default) never decoded anything with idle high; use **`polarity=active-low`**;
- with that, bits are read at their IEEE-Manchester value (1 = low to high), and the **start bit is a 0** (high to low, so the
  first edge comes in the middle of the start bit), the data MSB first. A start bit of 1 does not decode (a mutation I used).
  Data 0xA5 gives Data A5 / Level 64% (0xA5/2.55), correct direction.
- The decoder prints Data and Level only for 9-bit frames. For 17-bit frames it prints only the bits and "Startbit", so the
  forward-frame check is on the 17 raw bits.
- Whether a real DSI ballast agrees with the decoder on start-bit sense and idle level is not something I could check. The
  firmware follows the decoder (the independent reference here), not a ballast datasheet.

## Process
- Tool calls: about 22. Attempts: the firmware certified on the second try; a first version waited on `SUS` with the clock
  running and no `sync` (the same shape as `dali_tx.pws`, which pwasm rejects too), fixed by one `sync` per poll.
- Hard parts: (1) sigrok printed nothing until the decoder's idle and polarity conventions were found (above); (2) the end of a
  frame: `SUS` busy clears at the last tick of the last bit, so setting idle at once cut the second half of a final 0 bit to
  23 clocks. One `sync` before returning to idle fixes it. The last half bit of a frame ending in 0 is still stretched by up
  to 11 clocks (0.03 percent at the real rate, 2.7 percent in the scaled run); the check allows 16 clocks.
- Hardware limits hit: none. The protocol is slow (1.2 kbit/s class), so 60 MHz is plenty; the half bit is 49932 clocks (STEP is
  2^24/N rounded down to 336, so 0.14 percent off 50001, harmless at this bit rate).

## Timing certification
`python3 tools/pwasm.py blind/dsi/firmware.pws -DSTEP_LO=336 -DSTEP_HI=0 --check --tick 49932 -o out.hex` prints
`late flag: PROVEN ... CERTIFIED` (55 words). Certified for every tick tried from 28 clocks up (also 29, 30, 32, 40, 64, 400);
rejected at 27 and below (the longest segment between two `sync`s is 7 slots = 28 clocks). Two informational hazards remain
(`tx-slot-full` on the two TXD writes in the pre-clock part: the transmitter is idle there, because the previous frame was
waited out).

## Run
`cd /srv/asic-comp/blind/dsi && SIGROK_PREFIX=/tmp/sigrok/root python3 check.py` prints PASS.
No sigrok decoder bug needed a private copy: the decoder runs unmodified.
