# usb_power_delivery (sigrok `usb_power_delivery`, BMC on the CC line)

Verdict: **works, with limits.** No new firmware: the existing generic `programs/stream_tx.pws` is reused unchanged (46 words). There is no
`firmware.pws` in this directory. The host does all the protocol work; the chip plays a half-cell stream out of P0.

## What the chip does and what the host does (stated plainly)
- Host (check.py): builds each PD message from fields (header, data objects), computes the **CRC-32 with Python's zlib** (not the chip's CRC
  unit; the chip's unit could do it, EDB88320 / FFFFFFFF, but this run does not use it), 4b5b-encodes (preamble 64 bits, SOP = Sync-1 x3 + Sync-2,
  header, objects, CRC, EOP K-code), expands to biphase-mark half-cells, writes them to data memory as 16-bit chunks and sends two mailbox words.
- Chip: `stream_tx` plays the levels, one half-cell per tick, no gaps. Tick = 100 clocks = 1.667 us at 60 MHz, so the line runs at a real,
  in-spec **300 kbit/s**. The firmware knows nothing about PD, 4b5b, CRC or BMC. So the chip does not "speak" PD by itself; it replays a
  host-built waveform. A message of 2 objects is about 230 bits; at most about 430 bits = 860 half-cells = 54 chunks; a full 7-object Source_Capabilities fits.

## check.py (`cd /srv/asic-comp/blind/usb_power_delivery && SIGROK_PREFIX=/tmp/sigrok/root python3 check.py`, about 15 s, prints PASS)
Seven messages in one run: Source_Capabilities (PD 3.0 header, three PDOs: 5 V 3 A fixed with flags, 9 V 3 A fixed, a 3.3-11 V 3 A PPS APDO),
GoodCRC from the sink, Request (object 2, 1.5 A operating / 3 A max, comm_cap), GoodCRC from the source, Accept, PS_RDY, and a second
Source_Capabilities with a PD 2.0 header and two PDOs. 40 us between messages.
Asserts, from sigrok output only (one sigrok run per annotation class): no warnings (so the decoder's own CRC check passed and every EOP was found),
exactly 7 preambles / SOPs (all plain `SOP`) / headers / CRCs / EOPs; header words, every data object word and every CRC equal the values the
host computed (CRC from zlib); the "type" text ((rN) SRC/SNK[id]: name) equals what the fields say; the decoder's PDO and RDO interpretation
(voltages, currents, flags, PPS range, "PDO #2: Fixed 9V") equals the expected text. Expected values are computed in check.py, never in the firmware.
`python3 check.py --selftest` flips one half-cell in the data memory of message 2: sigrok reports "Bad CRC" and "No EOP" and the check fails.
`late` flag read from the chip status is 0 after the run.

## Things learned about the decoder (it is the spec here)
- The decoder takes its threshold from `UI_US` = 1/600 kHz and calls that a "UI", but the thresholds it derives (half-1 below 2.5 us, 0 above)
  only fit the real 300 kbit/s link (half-cell 1.667 us). 600 kbit/s would not decode. The comment in the source is misleading; the chip ran
  at the real PD rate.
- The decoder sees a bit's end only as the next edge. EOP's K-code ends in a 0 bit, so a final transition has to follow it or the last bit is
  lost ("No EOP"). The host appends one extra half-cell of toggled level; the player then returns the line to its idle level (high), which can
  add one more short edge; the decoder ignores it. Polarity does not matter to the decoder (edges only).
- A packet is only emitted when the next edge comes after more than 5 us or after 1 ms of silence, so the run ends with about 1 ms (70000
  clocks) of idle so that the last packet is flushed.
- Unpatched decoder; no crash.

## Hardware limits hit
- Nothing in the chip limited this protocol: 300 kbit/s needs one half-cell per 100 clocks, far below the 6-clock minimum tick of the player.
- The player takes whole messages from data memory: bits per message are bounded by the data memory (150 chunks tried by the check; a message of
  7 objects is 54 chunks).
- Not done: the CC line is real bidirectional (a sink answers with GoodCRC within 195 us; no receive, no timeouts, no retries); the chip is
  transmitting both roles in a scripted exchange. The two CC pins are not modelled (CC2 not used). Hard Reset and Cable Reset ordered sets
  were not sent (they would need only a different K-code sequence in the host's stream). No BIST carrier mode, no VDMs.
- The line is driven push-pull on a normal output (P0). Real CC is a 1.0-1.2 V swing driver with a pull-down/pull-up; analogue, out of scope.

## Program size and timing certification
- Program: `programs/stream_tx.pws`, 46 words (unchanged).
- `python3 tools/pwasm.py programs/stream_tx.pws -D STEP_LO=36700 -D STEP_HI=2 --check --tick 100` **rejects** it ("loop without sync after full+8,
  late flag UNBOUNDED"); the same for tick 1000. So the timing is **not certified** by the static checker; this is the known reason for the
  other `stream_tx` reuses (ook, flexray). Evidence instead: the `late` flag stays 0 in the cycle-exact model for the whole run, and the
  half-cell is 100 clocks, 16 times the 6-clock design limit of the player.
- Tool calls used: about 16. Attempts: the first run failed only on my own annotation parsing (sigrok-cli prints a class index, not the class name),
  fixed by one sigrok run per class; the decode itself was right the first time.
