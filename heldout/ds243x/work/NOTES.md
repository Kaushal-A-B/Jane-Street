# ds243x on Rotor: notes

Verdict: **works, with limits** (limits below).

## What was done
- Firmware: **no new firmware**. `programs/onewire_master.pws` is reused unchanged (103 words, mailbox commands 1 reset / 2 write byte /
  3 read byte / 4 clear CRC / 5 read CRC). Tick 3 us = 64 clocks (`step_defs(64)`; 64 divides 2^24, so ticks are exact).
- `check.py` plays the master through the mailbox (every byte on the wire comes from a `b.send(0, (2<<8)|byte)` mailbox word,
  the firmware drives P8 open drain) against a Python DS2432/DS2433 slave model (reset/presence, Read ROM, Match ROM, Skip ROM,
  write scratchpad + CRC16, read scratchpad + CRC16, copy scratchpad + 0xAA, read memory), then decodes the bus (`bus` channel of P8,
  the wired-AND resolved by the model) with sigrok `onewire_link -> onewire_network -> ds243x`.
- Operations in one run: no-device reset (presence false); Read ROM of a DS2433 (family 0x23) then Read memory 0x0010 x4;
  Match ROM of a DS2432 (0x33) then Write scratchpad TA 0x0008 + 8 bytes (device CRC read back); Skip ROM + Read scratchpad;
  Skip ROM + Copy scratchpad with 20 MAC bytes -> 0xAA; Skip ROM + Read memory 0x0008 x8 (returns the data written earlier).
- Expected values are computed in check.py (own Dallas CRC-8 and CRC-16 code, own ROM construction); nothing is computed in firmware
  except the Dallas CRC-8 over the ROM that the unit accumulates (check.py asserts it ends at 0, and compares with its own CRC).
- Assertions: master-side returned bytes (presence, ROM, memory, scratchpad, CRC, 0xAA); what the slave model received per reset
  equals what the script sent; the full list of 37 `ds243x` annotations equals the expected list exactly (including "CRC: ok",
  "ROM: ... DS2433/DS2432 detected", "Operation succeeded"); the 83 `onewire_network` annotations equal the expected list; late flag clear.
- Negative control: flipping one CRC bit in the slave model made check.py fail (master-side CRC assertion; the decoder would say "CRC: error").
- Run: `cd work && SIGROK_PREFIX=/tmp/sigrok/root python3 check.py` (about 35 s) prints PASS. `TICK=n` env var overrides the tick.

## Tool calls: about 22. Attempts: check.py ran 3 times to PASS at tick 64 (first run: my own sloppy end-of-run assertions failed, rewritten);
then tick sweep.

## What was hard / limits
- **`--check --tick N` could not be run**: `tools/pwasm.py` imports `pwcheck`, which is not in tools/ (ModuleNotFoundError). So the timing is
  **not statically certified**. Evidence instead: the cycle model's `late` flag stays clear for the whole run, and sigrok's link decoder raises no
  timing warnings (the decoded list is exact). The sweep of ticks 32, 40, 48, 56, 64, 80 all PASS in the model (the firmware's own header says
  at least 64 clocks; 64 is used).
- The bench's `Bench.run(device=...)` only calls the device during `run()`, not while host frames (mailbox send/receive) run, and the firmware
  executes during those frames. So the slave model is installed as a persistent hook, `b.chip.hooks.append(...)` (the harness documents this and runs the
  recorder last), instead of being passed to `Bench.run`. `b.run(...)` is used without `device`.
- Reset low in this firmware is exactly 160 ticks = 480.0 us, the minimum of sigrok's link decoder. If the sigrok sample rate is rounded up (or a tick
  period that does not divide 2^24 makes the pulse one sample short) the link decoder prints "Erroneous signal" and the decode is empty. check.py
  floors the sample rate and uses N=64 (exact ticks) to stay on the right side. This is a margin issue of the reused firmware, not of the chip.
- The sigrok `ds243x` decoder is DS2432-shaped: write scratchpad is exactly 8 data bytes and copy scratchpad carries a 20-byte MAC, also for family 0x23.
  A real DS2433 takes 1..32 data bytes and no MAC; I followed the decoder as the specification, and my slave model accepts any MAC and
  answers 0xAA at once (a real DS2432 needs a valid MAC and a programming delay). The model is a protocol fixture, not a full device.
- Not exercised: Read authenticated page (0xA5), Load first secret (0x5A), Compute next secret (0x33), overdrive, Search ROM, and the decoder's
  `mem_read` binary output; the firmware has no overdrive timing (3 us tick).
- Rate of the run: simulated, not on silicon/RTL; the model is the cycle-exact Python model in tools/pwsim.py.

## Size
103 program words (of 160). No modifications to tools/, docs/, blind/ or test/. sigrok's decoder did not crash, so no patched copy was needed.
