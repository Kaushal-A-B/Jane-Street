# aud (Renesas/Hitachi SuperH Advanced User Debugger trace port, sigrok `aud`)

Verdict: **works with limits** (the limit is speed, and that the decoder only understands the branch-address messages).

- Firmware: `firmware.pws`, new, thread 0, **60 words** of 160. No generic program reused.
- Check: `cd /srv/asic-comp/blind/aud && SIGROK_PREFIX=/tmp/sigrok/root python3 check.py` prints PASS (a few seconds). Options: `--tick N`
  (default 32 clocks per half AUDCK period), `--fw FILE`, `--selftest` (three mutated firmwares must fail, and do).
- Tool calls used: about 14. One attempt; the first run of check.py passed.

## Wiring
`AUDCK` = P0 (idles low), `nAUDSYNC` = P1, `AUDATA0..3` = P2..P5; all push-pull `uo[5:0]`, one thread (0) owns the six pins. The pin order is a wiring
choice made so the nibble sits in bits 5:2 of `TOUT`; the check maps the pins to the decoder's channels (`audata3` = P5 ... `audata0` = P2).

## What the firmware does
Mailbox, three words per message: command nibble (bits 3:0) plus number of data nibbles (bits 7:4), then the 32-bit value (low, high halves). The firmware
sends the command nibble with SYNC high for one AUDCK clock, then the data nibbles, least significant first, with SYNC low, one per clock; SYNC and the
nibble change while AUDCK is low (one tick before the rising edge), and it returns the pins to idle (SYNC high, nibble 0x3, clock low) and replies 0.
Every `TOUT` is timed by the bit clock, so a clock period is two ticks. The firmware knows nothing of what the command nibbles mean.

## What the check asserts
- The script is a list of absolute destination addresses (plus idle codes and two malformed messages). The host compresses each address like a trace unit:
  it sends only the low 1, 2, 4 or 8 nibbles that differ from the previous address (commands 0x8, 0x9, 0xA, 0xB). The expected decode is the list of
  absolute addresses `0x%08X`; sigrok must produce exactly that list (26 addresses, among them 0, 0xFFFFFFFF, repeats, single-nibble changes, back-to-back
  messages with no idle between, and a seeded random walk of 14 more).
- Ignored cases: a shift cut short (command 0xB with 3 nibbles) and an undefined command (0x5 with data). The decoder must announce neither and the address after
  them must still be relative to the last announced one (it is).
- The annotation sample positions: each starts on the AUDCK rising edge of its command nibble and ends on the next SYNC-high edge, compared with the edges
  seen by an independent pin monitor in check.py.
- That pin monitor (no sigrok) also asserts the whole (SYNC, nibble) stream at every AUDCK rising edge equals the script's, that SYNC and AUDATA do not change on
  the rising edge itself, that AUDCK has a constant period of two ticks inside a message, and that the `late` flag is clear.
- Mutants of the firmware (nibble order, SYNC level of the command, wrong high-word carry) fail.

## Timing
`python3 tools/pwasm.py blind/aud/firmware.pws -DSTEP_LO=0 -DSTEP_HI=1 --check --tick 32 -o x.hex`: **CERTIFIED** ("late flag: PROVEN, timed writes: PROVEN") at tick
32 and above; tick 31 and below are rejected (31: the late-flag proof fails; 28 and below also fail the timed-write proof). The model run at tick 31 still passes,
so the certifier is conservative there, but 32 is the proven figure. At 60 MHz tick 32 is AUDCK = 60e6 / 64 = 0.94 MHz.
The `pwasm --check` output also shows the mailbox-overwrite hazard proven away (the firmware waits for the previous reply to be read).

## Hardware limits and honest caveats
- Speed: AUDCK about 0.94 MHz at the certified tick. Real AUD ports run at tens of MHz (the SH7750 era parts up to the CPU bus clock), so this is a functional
  emulation of the waveform at a reduced clock, not a full-rate trace port. The six pins would have to switch at 30 MHz and the thread cannot do that.
- Only the one thread-owned stream: a continuous trace needs a message every few clocks; each message is three mailbox words from the host and the clock stops
  between messages, so there is no continuous clock (the decoder ignores gaps because it only reacts to AUDCK rising edges).
- Not modelled: the real AUD output formats beyond the branch-address messages the decoder understands (data trace, mode and sync-message cycles); AUDATA is simply
  whatever nibbles the host asks for.

## What sigrok's decoder does that deserves a note (no crash, no patch needed)
- It decodes only branch-destination addresses. A nibble is a command when SYNC is high (0x8..0xB = 1, 2, 4, 8 address nibbles follow while SYNC is low, least
  significant first); everything else, including the idle code 0x3, is silently ignored. The address is relative: the nibbles shifted in replace the low nibbles of the last
  announced address, so a short message depends on state the decoder carries between messages.
- An address is announced only when the next SYNC-high clock edge arrives, so the last message of a capture is lost unless something (an idle code) follows;
  the check ends with one. The annotation is also not announced when fewer nibbles arrived than the command promised (by design), but more nibbles than promised are not
  detected either: the counter just keeps going and the address is dropped as well (not exercised).
- The decoder's text is only `0x%08X`; no annotation for the command, the idle level, or the "cut short" case. Channel naming is `nAUDSYNC` yet the decoder treats SYNC *high*
  as the command phase; the check follows the decoder.
