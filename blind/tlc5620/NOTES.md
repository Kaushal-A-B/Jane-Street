# tlc5620 (TI TLC5620 quad 8-bit DAC, sigrok `tlc5620`)

Verdict: **works** (no hardware limit hit; the chip is the controller of the DAC's three-wire interface plus LDAC).

- Firmware: `firmware.pws`, new, thread 0, **70 words** of 160.
- Check: `cd /srv/asic-comp/blind/tlc5620 && SIGROK_PREFIX=/tmp/sigrok/root python3 check.py` prints PASS (about 1 s). Options: `--tick N`
  (default 30 clocks per half CLK period, i.e. CLK = 1 MHz at 60 MHz, real time), `--probe` (print decoded and expected text), `--fw FILE`.
- Tool calls used: about 14.

## What the firmware does
Pins: CLK = P0 (idle low), DATA = P1, LOAD = P2 (idle high), LDAC = P3 (idle high), all push-pull outputs `uo[0..3]`.
One mailbox word per operation: a DAC write (bits 10:0 = A1 A0 RNG D7..D0, sent MSB first, DATA changes as CLK rises and is taken at CLK falling, then
LOAD low for one tick), `0x8000` = pulse LDAC for one tick, `0x4000 | level` = set the LDAC level (0 holds it low, so every LOAD updates at once).
Each command is answered with the command word echoed, once the pins are done. The host must read each reply: the firmware waits for the reply slot to be
free before it writes the next one (this is the certifier's mailbox-overwrite hazard, now proven away).

## What the check asserts
- The script has 14 DAC writes (all four DACs, both gains, values 0x00, 0x01, 0x55, 0x7F, 0x80, 0xA5, 0xFF and six random ones), 3 LDAC pulses, and LDAC held low
  for three writes (immediate update) and released. Expected values come only from `check.py`: a model of the DAC (input registers, gain, LDAC rule) produces
  the exact list of sigrok annotations (DAC select, gain, value, each of the 11 bits, LOAD fall, "Setting ... register value" / "... voltage to" with the voltage from
  per-DAC Vref options 2.5, 3.3, 5.0 and 1.8 V, LDAC fall, "Updating voltages") and sigrok must decode exactly that list (231 annotations).
- A second, independent TLC5620 model runs as a hook on the chip's clock (data at CLK falling, register at LOAD falling, outputs at LDAC falling or at LOAD while LDAC is low).
  After every operation its output state must equal the script's, it must see no protocol error (LOAD with CLK high, LOAD with other than 11 bits), and its load log
  must equal the script's writes in order.
- Replies echo the commands; thread 0 is running and `late` is clear at the end.
- Mutation tests (via `--fw`): shifting the data by 8 instead of 9, never pulling LOAD low, pulsing LOAD instead of LDAC, and clocking 10 bits instead of 11 each
  make the check fail (the pin model trips first, before sigrok is reached).

## Timing
`python3 tools/pwasm.py blind/tlc5620/firmware.pws -DSTEP_LO=0 -DSTEP_HI=1 --check --tick N` (the STEP defs are only there to assemble; the tick is declared):
CERTIFIED at ticks 26, 28, 30 and above ("late flag: PROVEN, timed writes: PROVEN"); rejected at 25 and below (the TOUT after the data-prepare instructions needs 22 clocks
after the tick's consumption, the tick gives 21). The check at `--tick 22` also fails when run, as it should. The default tick of 30 gives a 1 MHz CLK at 60 MHz;
the real part's data sheet limits are met comfortably (LOAD and LDAC low for one tick = 500 ns, 15 clocks of data setup before CLK falls, data held one tick after).

## What was hard / notes
- Nothing in the chip was in the way. The first version computed the next data bit in too many instructions between two ticks; the certifier showed it (30 clocks
  needed, 20 available), and the fix was to build the LOAD-low word before the bit loop and spread the bit preparation over both ticks of a bit.
- The decoder is read as: it takes DATA at each CLK falling edge, keeps the last 11 bits, and at LOAD falling decodes them; LDAC low at that moment means "set voltage",
  otherwise "register value", and a falling LDAC edge emits the "Updating voltages" line only if a write happened since the last one. The decoder ran unpatched.
- The decoder's annotation "Updating voltages" prints a "?" for a DAC never written; the script writes all four DACs before the first LDAC pulse, so it is not exercised.
- Not modelled: the analogue outputs (the voltages are the decoder's arithmetic and the pin model's codes), the TLC5620's startup state, the REF pins.
