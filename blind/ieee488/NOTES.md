# ieee488 (sigrok decoder `ieee488`, IEEE-488 / GPIB / HPIB / Commodore IEC) on Pinwheel: notes

Verdict: **works, with limits.** No new firmware was needed: both bus variants the decoder understands are driven by two existing
programs, reused unchanged. The new work is `check.py`, which holds the decoder to a much finer standard than the earlier tests, plus
a private stacked-decoder probe. Limits are the ones of the reused firmware (talker/controller only, host-paced, no timeouts).

## What the decoder is (read from pd.py)
`ieee488` merges the older `gpib` and `iec` decoders. The `clk` channel picks the variant:
- **parallel** (no CLK): DIO1..8, DAV, ATN mandatory; EOI, IFC optional (NRFD, NDAC, SRQ, REN are declared but never read).
  Lines are active low, data is inverted. A byte is captured at the falling edge of DAV and reported at the **rising** edge
  (so, unlike `gpib`, nothing is held back and the last byte of a capture comes out; no flush trick, no `sample_total`).
- **serial / IEC** (CLK present): DATA (= dio1), CLK, ATN. A small state machine follows the Commodore handshake: ready to send
  (CLK high, DATA low), ready for data (DATA high), EOI (DATA falls while CLK is still high), then 8 bits on CLK rising edges, LSB
  first, raw level = bit value, byte done at the 8th CLK fall.
- Above the bytes it tracks talker/listeners (UNL, UNT, MLA, MTA, IFC clears them), splits talker data into text runs (flush at EOI
  release, at ATN assertion, at IFC, or on the first byte after an LF/CR), and with `iec_periph=yes` names disk 0/1 and
  Open/Close/Reopen channel bytes. It hands GPIB_RAW, COMMAND/LISTEN/TALK/SECONDARY/MSB_SET, DATA_BYTE, TALK_LISTEN, TALKER_BYTES and
  TALKER_TEXT packets to stacked decoders (none is installed, so the check ships `probe/ieee488_probe`, a 25-line stacked decoder that
  prints them; `check.py` builds a private decoder directory of symlinks to the stock decoders plus the probe).

## What was reused (no firmware.pws written)
- parallel: `blind/gpib/firmware.pws` (61 words, the other agent's controller/talker). Mailbox word per bus byte
  (`[7:0]` byte, `[9]` EOI, `[10]` ATN; bit 15 = line control word for ATN/IFC/REN). Unchanged, loaded by path.
- serial: `programs/iec_tx.pws` (69 words, the team's IEC talker). Mailbox word `[7:0]` byte, `[8]` ATN, `[9]` EOI. Unchanged.
Pins: parallel as in `blind/gpib/NOTES.md` (DIO P8..P15, DAV/EOI/ATN/IFC/REN on P0..P4, NRFD/NDAC/SRQ on input pads P0..P2).
Serial: ATN = P1, CLK = P2 (push-pull), DATA = P8 (open drain, also read).

## What check.py does (one run, about 13 s)
Four sessions with different payloads, all through the mailbox; expected values are computed in `check.py` from the IEEE-488/IEC
command tables, never in firmware.
1. parallel 1 (44 bus bytes): REN, an IFC pulse, UNL, listen 4 / listen 12, talk 1, secondary 15, `*IDN?\n` with EOI, `A\nB\n`, `XYZ`
   (no EOI/EOL, flushed by an IFC pulse), binary 00 FF 7F 80 `[` `]` 55 with EOI, then DCL SDC GET LLO GTL SPE SPD PPC PPU TCT, two
   unknown commands (warning row), listen 30, talk 30, talk 2 / listen 2 (talker moves), UNT, UNL, a byte >= 0x80 under ATN.
2. parallel 2 (32 bytes, other listener speeds): `VOLT:DC 12.5;*TRG\n` with EOI, `A\r\nB\r\n` (CR LF line splitting), other addresses.
3. serial 1 (9 bytes): LISTEN 8, OPEN ch 0 (0xF0), `HELLO\r` with EOI on the last byte, UNLISTEN.
4. serial 2 (22 bytes): listen 12, open 2, text `DIR\n`, `$:*\r` with EOI, close 2, UNL, UNT, talk 9, 0x6F (reopen 15), listen 9, open 1,
   binary 00 FF with EOI.
For every session it compares, from separate sigrok runs: the raw-byte row (`/xx` under ATN), the command/address/data row
(`Unlisten`, `Listen 12`, `Selected Device Clear`, `[LF]`, ...), the EOI marks (which byte each belongs to), the text row, the warning
row, and (serial) the 8 bit annotations per byte and the IEC peripheral row (`Disk 0`, `Open 0`, `Close 2`, `Reopen 15`); and what a
stacked decoder gets: GPIB_RAW (with the 0x100 ATN flag), TALK_LISTEN, DATA_BYTE with the current talker, TALKER_BYTES, TALKER_TEXT.
Also a Python listener on the wires (three-wire handshake with random speeds / an IEC drive that holds DATA low, answers EOI and
acknowledges) asserts what the chip put on the bus (bytes, ATN, EOI as seen by the listener, DAV never early, data stable while DAV is
low, T1 >= 2.2 us for parallel; late flag clear). IFC pulses are counted from the pins (the decoder reads IFC only for flushing).
Serial runs at the real 20 us tick (1200 clocks at 60 MHz); parallel at the 2 us T1 tick (120 clocks).

## Shared with / different from the `gpib` test
Shared: the parallel firmware and its pin map, the handshake listener idea (my listener is my own code), the line control words.
Different: (a) decoder: `ieee488` decodes at DAV rising, so no synthetic flush is needed and the last byte is decoded; the address
text is `Listen 12` (decimal), not `L` + a character, so addresses above 9 are usable (the `gpib` check had to stay below 10);
(b) `ieee488` has a second, serial mode, which `gpib` does not, covered here with `iec_tx.pws`; (c) the decoder understands talkers,
listeners, EOI text runs and warnings, which the `gpib` decoder does not, and the check verifies all of that incl. the stacked packets;
(d) the old `gpib` check did not look at IFC at all; here IFC is observable (it flushes text and deselects peers).

## Decoder facts / quirks found (sigrok, not the chip)
- Bytes >= 0x80 under ATN print as `Secondary <the whole byte>` (an IEC compat branch; GPIB proper has 7 bits). Asserted as is.
- At an IFC assertion the decoder clears the talker first and flushes the text afterwards, so the TALKER_TEXT flushed by IFC carries
  talker `None`, not the talker that spoke. Asserted as is (the check says so in `expect`).
- `_get_data_text` tests `b not in ('[', ']')` on an int, so `[` and `]` print as themselves, unescaped.
- Mutually: the decoder never reads NRFD, NDAC, SRQ, REN; the handshake and REN are verified by my listener, not by sigrok.
- The 10-tick wait before the EOI pulse in `iec_tx.pws` is not observable: the firmware actually waits for the listener's DATA pulse, and a
  mutant with a 1-tick wait still passes (the listener decides when to pulse). The decoder has no 200 us rule either.
- sigrok-cli needs `--protocol-decoder-samplenum` to print sample ranges (used to attach EOI marks to bytes); annotations with a
  trailing space text (`' '`) must not be stripped.
- `ieee488` decoder 'decode' of a mixed capture is untouched: no patch of the decoder was needed (it ran as shipped).

## Mutation tests (the check can fail)
Firmware mutants (copies under the scratchpad, run with `PAR_FW=` / `SER_FW=`): parallel: data not inverted, ATN bit ignored, ATN
forced, EOI forced off, NDAC wait removed; serial: bit order broken (`shri 2`), EOI test on another bit, ATN test on another bit. All
failed. With `SKIP_LISTENER=1` (only sigrok judges) data not inverted, ATN missing, EOI missing, wrong bit order, EOI missing, ATN missing
in serial all still fail in sigrok (raw row or EOI row). Only the 1-tick-EOI-wait mutant passed (see above, not observable).

## Hardware limits hit
Same as the reused programs: the host pays one mailbox word per bus byte (about 1200 clocks per byte at the host SPI rate in the model),
talker/controller only (no listener role, no serial poll, no SRQ handling, no turn-around so the chip never sends a byte *as a
device talker* answering a controller's ATN sequence on the IEC bus), no timeouts on the open-ended waits (`wpin` on NRFD / NDAC / DATA;
a missing listener hangs the thread until PCRST). Lines are push-pull for DAV/EOI/ATN in parallel mode and need 5 V open-collector
transceivers on a real bus. No pin was short: the 16-channel parallel map uses 8 bidirectional + 5 output + 3 input pads.

## Process
About 30 tool calls. Attempts: (1) `-A` output lacks sample numbers without `--protocol-decoder-samplenum`; (2) EOI is released one tick
after DAV in the parallel firmware, and the serial EOI mark starts after the byte's "ready" mark: fixed the matching rule in the check;
(3) a stacked decoder needs `reset()` in this libsigrokdecode; (4) a text annotation that is a single space was lost by `rstrip`.
Hard part: nothing in the chip, only deciding what the decoder's stacked output means.

## Timing certification
`python3 tools/pwasm.py programs/iec_tx.pws -DSTEP_LO=13981 -DSTEP_HI=0 --check --tick 1200`: **CERTIFIED** (69 words, late PROVEN, timed
writes PROVEN; one informational hazard unproven: mailbox-out overwrite at `wack`). `blind/gpib/firmware.pws -DSTEP_LO=8738 -DSTEP_HI=2
--check --tick 120`: **CERTIFIED** (61 words, late PROVEN, no timed writes).
