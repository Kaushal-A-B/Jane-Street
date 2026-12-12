# SWIM (STM8 single wire debug) on Pinwheel: notes

Verdict: **works with limits.** The chip, running `firmware.pws` on thread 0, is a SWIM host in low-speed mode. sigrok's `swim`
decoder decodes exactly what the mailbox payloads said (57 annotations, 32 frames, 1 NACK), and the program fits (159 of 160
words). The timing is **not certified** by `pwasm --check` (details below), and the receive half has no timeout.

## Effort
- About 30 tool calls in all, 2 firmware drafts, 3 revisions of check.py.
- Draft 1 was 208 words (limit 160). Draft 2 cut it to 159 with shared `wait`/`txbit` subroutines, one frame operation for
  commands and bytes, the CRC unit for parity, and by dropping the receive timeout. Draft 2 decoded correctly on its first
  simulation run; the rest of the time went to the harness and to the certifier.
- Mutation checks: removing the parity bit, or changing a data byte, makes check.py fail.

## What it does
- P8 (uio[0]) open drain; one tick = 2 SWIM clocks = 30 chip clocks at 60 MHz (SWIM clock 4 MHz); bit = 11 ticks, a 0 is low
  10 ticks, a 1 low 1 tick.
- Mailbox operations (see the header of `firmware.pws`): 1 = entry sequence (nine 250 us low pulses: four with a 1 ms
  period, four with 0.5 ms, then the last) followed by a measurement of the target's sync frame (reported in ticks); 2 = send a
  frame (3-bit command or 8-bit byte, with start bit and even parity) and read the target's ACK/NACK; 3 = receive N bytes
  from the target, ACK each one, store them in data memory (the host reads them back through the host link).
- ROTF, WOTF and SRST are sequenced by the host from these operations (command, count, three address bytes, data).
- Parity comes from the CRC unit with polynomial 1 (state = XOR of the bits fed in). The RTL's `crc_chunk` is the same
  generic shift/xor as the model's, so this should hold on the RTL, but I only ran the model.

## The check (`check.py`)
A Python target model sits on the wire (wired AND resolved in the callback): it recognises the entry sequence from the pulse
periods, answers with a 128-clock sync frame, ACKs or NACKs each host frame after checking start bit and parity (the decoder
does not check parity, so this is where a parity bug shows), stores WOTF data, serves ROTF data, and ACK-checks the bytes it
sends. The run: entry; WOTF 2 bytes at 0x007F80; WOTF 3 bytes at 0x005000; ROTF 4 bytes from 0x005000 (the read request is queued
behind the last address byte, the target answers at once); SRST; a command frame the target NACKs (injected) and the retry;
a WOTF byte at 0x0100F0. All payloads come from constants in check.py, go through the mailbox, and reach the wire only via the firmware.
The expected annotation list is built from those payloads and compared for equality with sigrok's output
(`enterseq, cmd, bytes, address, data-write, data-read, ack, nack`). The bytes the firmware read from the target are also
compared with the target's memory, and the sync frame length (64 ticks) is checked.

## Problems and hardware limits
1. **The sigrok swim decoder in this build crashes by itself.** `start()` reads `self.samplerate`, which arrives (via
   `metadata()`) only after `start()`, so sigrok-cli fails with an AttributeError for any input. This has nothing to do with the
   chip. check.py builds a throw-away prefix tree with a private copy of `swim/pd.py` in which the timing set-up block is moved from
   `start()` to the first line of `decode()`; the decoding logic is unchanged, and the real tree is untouched. It asserts that the
   original text is as expected before patching.
2. **Program memory:** 160 words is tight. 159 are used, so there is no room for more (timeouts, high-speed mode, a retry).
3. **No receive timeout.** In operation 3 the program waits for the target's start bit with `wpin` and waits forever if the
   target never answers; the host must reset the thread (`PCRST`). Operation 2 does time out (reply 2 = no ACK), and
   operation 1 replies 0 when there is no sync frame.
4. **Timing is not certified.** `python3 tools/pwasm.py blind/swim/firmware.pws -D STEP_LO=34953 -D STEP_HI=8 --check --tick 29`
   (STEP = round(2^24/30) = 559241, so the checker uses 29) reports `late flag: VIOLATED, timed writes: UNPROVEN => REJECTED`.
   Reasons: (a) the receive path uses `wpin` while the tick clock runs (unbounded) and has up to 14 instruction slots between
   `sync`s where 6 are proven safe; (b) a few exits to `reply` (after the sync-frame measurement, the ACK search and the ACK bit)
   are 7 slots; (c) the timed writes that go through the shared `wait`/`txbit` subroutines could not be proven.
   What the model shows: the thread's `late` flag stays 0 through the entry sequence and all host-to-target frames, and goes to 1
   when the receive path runs (it waits for the target with the clock running; the hardware resync discards the stale ticks, and
   the bits were sampled correctly). Making the receive path certifiable would need the clock stopped while waiting (T_RSRUN) and
   about 10 more words than remain.
5. **Scope.** Low-speed mode only (no high-speed mode); the host does not retime itself from the measured sync length (it is
   reported, the bit time stays 22 SWIM clocks of 250 ns); the entry sequence timing follows the sigrok decoder (rise-to-rise periods
   P x4 then P/2 x4, with a ninth pulse supplying the last rising edge) and the usual 1 kHz / 2 kHz description, not a real STM8, which I
   had no way to try; the sync frame is sent by the target, as I remember the STM8 documentation. The real-time scale is exact only at
   a 60 MHz chip clock.
6. The mailbox is one word deep, so the host cannot pipeline more than one operation behind the running one; ROTF works because the
   target's answer is delayed by 40 SWIM clocks after the last ACK, which is longer than the firmware needs to pick up the queued read.
   A target that answers sooner than a few hundred chip clocks after the ACK would be missed.

## Run
    cd /srv/asic-comp/blind/swim && SIGROK_PREFIX=/tmp/sigrok/root python3 check.py     # prints PASS (about 8 s)
