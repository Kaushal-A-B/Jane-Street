# ir_rc5 on Rotor

Verdict: **works** (with the limits listed below; the static timing certifier could not be run).

- Tool calls used: about 16 (7 reading the brief, docs, tools, decoder and examples; the rest writing firmware, check and notes; no debugging round was needed).
- Attempts: firmware and check worked on the first run. A mutation test (a copy of the firmware that drops the toggle/address bits) made check.py fail, so the check does detect wrong pins.
- Firmware: new, `firmware.pws`, 54 program words (of 160), thread 0, output pin P0, tick = half bit = 64 clocks (one bit = 128 clocks; the decoder runs at
  samplerate 72000 so that its 1.78 ms bit is 128 samples). No existing program was reused (programs/ has no RC-5; nec_ir.pws was used for style only).
- How: the mailbox word `toggle<<12 | address<<7 | command7` is turned into the 14-bit frame (S1=1, S2 = not command bit 6, toggle, address MSB first,
  command MSB first), bit-reversed in a 14-iteration loop (the serial unit sends LSB first), and queued as one 14-bit chunk. The serial unit's Manchester mode
  with inverted polarity (TXCFG bit 13) makes each bit two ticks; line idles high (active-low demodulator output, the sigrok default).
  After the last bit the firmware waits for SUS busy to clear, one more tick, and puts the line back to idle high.
- check.py: sends 16 different mailbox words (standard and extended commands, toggle 0/1, last bit 0 and 1, back to back), and asserts three things:
  (1) an independent Manchester decode of the raw P0 trace (no sigrok) equals the frames built from the spec in check.py, and all in-frame edge
  spacings are exactly 64 or 128 clocks; (2) sigrok `ir_rc5` with protocol=extended gives exactly toggle, address and 7-bit command (and start bit 2 / CMD[6]#) of
  every frame; (3) sigrok with protocol=standard gives the same with the command's low 6 bits. The thread's late flag is also required to be 0. Expected values are
  computed in check.py only; the firmware never sees them. Output: `PASS`.
- Hard / notable: nothing hard. Details that matter: Manchester `TXCFG` bit 13 flips the polarity for the active-low line; the unit's busy bit clears at
  the tick that sends the *second half* of the last bit, so the idle level must be restored one tick later (TOUT, sync, POUT) or the last bit would be cut short.
  The sigrok decoder takes frame edges only after an idle-high line; frames ending in a 1 (line low at the end) followed by an immediate next frame decoded fine here.
- Hardware limits hit: none. A half bit of 889 us is slow for this chip (64 clocks per tick is far more than needed). Real RC-5 would need the 36 kHz carrier
  on top; this is the baseband only (as the sigrok decoder expects). The timing here is in clocks (rate 72000 Hz equivalent), not wall-clock 889 us at 60 MHz
  (that would be a tick of 53340 clocks, which also fits a 24-bit STEP: 2^24/53340 = 314; not run).
- Timing certifier: `pwasm.py firmware.pws -DSTEP_LO=.. -DSTEP_HI=.. --check --tick 64` **could not run**: tools/ has no `pwcheck.py`
  (`ModuleNotFoundError: No module named 'pwcheck'`), so the timing is **not certified statically**. What is established instead: the cycle-exact model runs it
  with the late flag clear and the pin edges at exact multiples of the tick. Per tick work: the longest stretch between two syncs is the 14-iteration reverse loop,
  which runs before the clock starts (not under a tick); once the clock runs, the loop `drain` is 4 instructions per tick (16 clocks of 64).
- Side note: while checking the assembler I wrote one scratch file (/tmp/x.hex, outside work/) and deleted it at once; nothing else outside this directory was touched.
