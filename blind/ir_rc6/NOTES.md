# RC-6 (ir_rc6) on Pinwheel

Verdict: **works** (baseband, mode 0 and the mode-6 header; the 36 kHz carrier is not generated, as for the existing RC5 and NEC firmware).

- Effort: about 14 tool calls, 3 firmware versions (v1 assembled but the certifier rejected the SUS poll loops as "loop without sync"; v2 added a `sync` to each poll loop and was certified; the check script was fixed once, because the decoder prints its header annotations more than once per frame). The firmware itself decoded correctly on the first run.
- Program size: 96 words of the 160. Data memory words 0..3 are used as scratch.
- Run: `cd /srv/asic-comp/blind/ir_rc6 && SIGROK_PREFIX=/tmp/sigrok/root python3 check.py` prints PASS (7 frames, 3 s). `python3 check.py --realtime` sends one frame at the true 444 us half bit on the 60 MHz clock (26640 clocks per tick, ~20 s) and passes too.
- What is checked: 7 frames (address, command, field, toggle) are sent through the mailbox (two words per frame) and sigrok `ir_rc6` must report exactly those address, command, toggle and field values, with no extra or missing frames. Both toggle values, all-ones and all-zeros bytes, last bit 0 and 1, and field 0 and 6 are covered. Nothing about the expected output is in the firmware.
- Timing certification: `python3 tools/pwasm.py blind/ir_rc6/firmware.pws -DSTEP_LO=41943 -DSTEP_HI=0 --check --tick 400 -o x.hex` says CERTIFIED (late proven impossible, timed writes proven). Also certified at tick 26640 (real time, STEP_LO=630) and down to tick 36; rejected at 32 and below. In simulation, tick 48 decodes all 7 frames; tick 24 does not (not investigated further; the certifier rejects it too). Two "tx-slot-full" hazards are reported as informational (the first chunk is written to an empty slot before the clock runs, which is correct).

## Design
- RC-6 bit = 2 ticks of 444 us (1 = mark then space), toggle bit = 4 ticks, leader = 6 ticks mark + 2 ticks space; 52 ticks per frame. Mark = pin P0 high, the line idles low.
- The serial unit's Manchester mode cannot do this frame: the double-width toggle bit and the leader are not Manchester pairs, and the mode is global (TXCFG), not per chunk. So the serial unit runs in plain mode (one level per tick) and the firmware expands every RC-6 bit into ticks (subroutine `sym`: bit, width), packs 52 ticks into chunks of 16+16+16+4 in data memory, then queues chunk 0, starts the clock and queues the rest as the holding slot empties. The output is gapless and every edge is on the hardware tick grid.
- The idle level after the frame is forced with a timed `TOUT` write one tick after the last tick bit starts, so the last half bit is exactly one tick long (it matters when the last bit is 0, which ends in a mark).
- Mailbox: word 1 = address<<8 | command, word 2 = field<<13 | toggle<<12.

## What was hard / limits
- Only one level of `call`, so the symbol routine cannot call a flush routine; flush is inline in it. The 160-word program memory was not a problem.
- The decoder needs 6 half bits of quiet after the last edge to close a frame, so the check leaves a gap. It also prints the header (sync, start, field, toggle) more than once per frame at times; the check takes address/data as the frame and the latest header's field/toggle.
- Build latency per frame is about 1500 clocks (frame is packed before it is sent), so at very short ticks back-to-back frames need a gap. At real RC-6 speed this is 0.06 ticks.
- No hardware limit blocked the protocol. The carrier modulation (36 kHz) was not generated; a carrier would be a second thread or an external AND gate.
