# arm_itm (sigrok `arm_itm`, ITM packets, stacked on `arm_tpiu` on `uart`)

Verdict: **works with limits.** Same setup as blind/arm_tpiu: the generic `programs/stream_tx.pws` is reused unchanged (46 words), the host builds
the ITM packets and the TPIU frames (`../arm_tpiu/swo_common.py`, imported) and the chip plays them as UART on P0 through the data memory.
Honest framing: the chip is a byte player here; ITM and TPIU are produced by the host.

## What the decoder needs (read from pd.py)
`inputs = ['uart']`, but it needs TPIU's PYTHON output (bytes of one trace source), so the chain is `uart:rx=0:baudrate=B,arm_tpiu,arm_itm` (source 1 is the
default). Packet classes by first byte: sync (0x00/0x80), overflow 0x70, local timestamps (1 byte 0xN0 with N=1..6 or 0b11TT0000 + 7-bit groups), software
(stimulus port = byte >> 3, size 1/2/4), hardware (DWT: event counters, exception trace, PC sample, data-trace values). The decoder prints software 1-byte
printable values joined into one string per port.

## What check.py does
`cd /srv/asic-comp/blind/arm_itm && SIGROK_PREFIX=/tmp/sigrok/root python3 check.py` prints PASS (about 11 s).
Scenario (four plays; a frame cut after 9 bytes in the second must change nothing): ITM sync packet; port 0 text "Hello Rotor" split by source-2 bytes;
timestamps (1-byte 5; extended 300 with tc 0; extended with tc 1 and tc 2); a 32-bit value on port 1; overflow; a 16-bit value on port 3;
DWT event counter (all six flags); exception trace enter/exit for SVCall and IRQ 5; a PC sample; a data-trace watchpoint write value; port 0 text "ok!"
and port 4 text "dbg"; a non-printable 1-byte value on port 2. 27 annotations in all.
- Expected values come from `model()` in check.py, written from the packet definitions and the host's own message list: text, class, and the exact
  start/end sample of every annotation (computed from the first start-bit edge on the pins). Compared once with all classes together (order) and once
  per annotation class (10 runs), so each text must also be filed in the right class.
- Same at 5, 10 and 1 Mbaud (12, 6, 60 clocks per bit); the late flag is read and must be 0.
- `python3 check.py --selftest`: a bit flipped in the data memory and a model missing one message are both caught.

## Decoder behaviour found (the decoder is the spec here)
- Sync packets are not decoded: `get_packet_type` calls 0x00 and 0x80 "sync", there is no `handle_sync`, so each of the five 0x00 bytes prints
  "Unhandled sync: 00" and the 0x80 prints "Unhandled sync: 00 00 00 00 00 80" with the span of that last byte only. The check expects exactly this.
- Text join: printed only when a later software packet that is not a single printable byte ends and the last text byte is more than 16 byte durations back
  (a byte duration = the 8 data bits), or when the next ITM byte follows a pause, measured from the previous ITM byte (so after text the next byte does not
  flush it by that rule). Text still pending at the end of a capture is never printed; the scenario ends with a non-printable value for that reason.
  Because only source-1 bytes count, frames of source-2 bytes make such a pause easy to reach inside one play; the model includes it (part of `Hello Rotor`'s
  print time).
- Timestamps are summed over the capture ("Timestamp: 305" after 5 and 300); the local-timestamp relation tc and the DWT event text are formatted as in the check.
- Exception enter/exit also produce a "Current mode" annotation (class `mode_exc` or `mode_irq`) spanning enter to exit, emitted just before the exit packet.
- Not exercised: sw_extension/hw_extension, reserved, DWT PC-match and address watchpoints, 5-byte timestamps, objdump lookup (`elffile`).

## Limits, honest
- UART-mode SWO only; the host builds ITM/TPIU; one data memory (256 words) holds at most 409 UART bytes per play; plays are separated by idle time.
- Everything shown is what the decoder understands, not a full ITM implementation.

## Timing certification
Not certified: `pwasm --check` rejects the stock `stream_tx.pws` ("loop without sync after 0x21 full+8", unproven mailbox-overwrite hazard), exactly as for ook /
ook_vis / ook_oregon. Bench `late` flag 0 at 6, 12 and 60 clocks per bit; sigrok decodes exact spans.

## Effort
About 18 tool calls in total with arm_tpiu (the probe, the shared builder, both checks, selftests, notes). The ITM model passed on first run once the
TPIU padding bug was fixed (that bug put stray 0x00 bytes into source 1, which the ITM decoder reads as sync).
