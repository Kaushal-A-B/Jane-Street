# jtag_ejtag (MIPS EJTAG, sigrok `jtag` + `jtag_ejtag`): notes

Verdict: **works** (with the decoder limits listed below; nothing the chip could not do). Tool calls used: about 25.

## What was built
- `firmware.pws`: **new**, 60 words of 160. A general JTAG host engine, not an IDCODE reader (`programs/jtag_master.pws` only reads one IDCODE
  with a fixed sequence and could not drive IR scans, so it was not reused). The mailbox takes three words per chunk of 1..16 TCK cycles
  (n, TMS bits, TDI bits) and returns the TDO bits sampled at each rising TCK. The firmware knows nothing about the TAP state machine; the host
  walks it with TMS. TCK = P0, TMS = P1, TDI = P2, TDO = input P3. Two ticks per TCK cycle.
- `jtaglib.py` (identical copy in `jtag_stm32/`): the host driver (reset, IR scan, DR scan), an IEEE 1149.1 TAP state machine (TDO changes on
  falling TCK), sigrok helper.
- `check.py`: EJTAG TAP model (5-bit IR, IDCODE 0x2A0E114F, IMPCODE 0x61004000, ADDRESS, DATA, CONTROL with PrAcc/PRnW/ProbEn/DM, FASTDATA with
  SPrAcc) plus a "processor" that posts accesses. Probe sequences (all instructions: IDCODE, IMPCODE, CONTROL, ADDRESS, DATA, FASTDATA):
  1. IDCODE and IMPCODE reads;
  2. a processor store (A=0xA0001F00, D=0xCAF0F00D) served through CONTROL / ADDRESS / DATA / CONTROL(finish) / CONTROL(poll);
  3. an instruction fetch (A=0xFF200200, the probe supplies 0x3C08BF80) served the same way;
  4. FASTDATA: one store read (0x12345678) and three fetches supplied (0x3C09A000, 0x35290010, 0xAD280000).
- Checks: (a) through the chip, every TDO word read equals what the device model sent, and the model's processor side saw exactly the stored
  and fetched values (TDI/TMS/TCK all travelled through the pins); (b) sigrok `jtag` layer: all 32 IR/DR scans, TDI and TDO bit strings, equal the
  expected list; (c) `jtag_ejtag` instruction annotations: 16, in order, each with the right name and IR code; (d) `PrAcc: Store, A: 0xA0001F00,
  D: 0xCAF0F00D` and `PrAcc: Load/Fetch, A: 0xFF200200, D: 0x3C08BF80`; (e) FASTDATA data words and SPrAcc bits in both directions;
  (f) register labels and control-field texts; (g) late flag clear. Expected values are computed in check.py, never in the firmware.
- Negative controls: `MUTATE=1` (one expected TDO bit flipped) fails; a firmware with TMS shifted to the wrong bit fails at the first IDCODE
  ("IDCODE 0x0"), checked on a scratch copy.

## Timing
`python3 tools/pwasm.py firmware.pws -D STEP_LO=0 -D STEP_HI=4 -D TDOPIN=3 --check --tick 64` prints CERTIFIED (late flag and timed writes PROVEN);
`--tick 56` is CERTIFIED with margin 0 on the tightest segment (14 slots = 56 clocks), `--tick 48` is rejected (margin -8). The check runs at tick 64 (TCK =
60 MHz / 128 = 469 kHz). On the model the run also passes at tick 56 and 48 (not certified there) and fails at 44. The slow part is the host link:
a chunk of 16 cycles needs 4 mailbox frames (400 clocks each), so a 32-bit DR scan (three bursts) takes on the order of 15,000 chip clocks (about 0.25 ms at 60 MHz) with the host link between the TCK bursts; TCK is
left high and idle between chunks, which JTAG allows (no minimum TCK frequency).

## Hardware limits and honest points
- The chip does not run an EJTAG sequence by itself: the host builds every scan; TCK bursts are at most 16 cycles with gaps between them.
- TCK idles high between chunks; TDO is one chip input pin (P3). No TRST/SRST/RTCK pins are driven (optional decoder channels left unused).
- No real MIPS target, only a model of mine. IDCODE/IMPCODE values are plausible, not from a real part.
- EJTAG DMA, TCB (trace) registers, PCsample, the processor-reset / EJTAGBOOT behaviours are not modelled.

## sigrok decoder quirks found (all with the unpatched decoder, nothing crashed, no patched copy)
1. **Register labels and control-field analysis lag by one DR scan.** The `jtag` layer announces `NEW STATE UPDATE-DR` *before* it sends that scan's
   `DR TDI`/`DR TDO`, but `jtag_ejtag` analyses the scan that finished at an Update-DR when it sees `UPDATE-DR`, i.e. it uses the previous scan's data and
   the register selected for the current one. Result: the k-th register label (DEVICE_ID, IMPLEMENTATION, ...) is the name of scan k+1's register,
   the first scan gets no label, the last scan is never analysed, and a CONTROL scan is analysed only if the next scan is also CONTROL (otherwise
   the next register's scan is read as a control register, which produces junk field annotations). check.py states this rule and asserts it instead of
   asserting aligned labels. The values themselves are not affected: the `jtag` layer bit strings and the FASTDATA annotations (which are produced immediately)
   are exact.
2. **PrAcc detection depends on that lag.** It fires when a finishing CONTROL scan (PrAcc written 0, read back 1) is followed by another CONTROL scan, so
   the probe polls CONTROL after finishing (a debugger does this anyway). A DATA scan whose value has bit 18 set and is followed by a CONTROL scan would
   raise a false PrAcc report; the payload data 0xCAF0F00D was chosen with bit 18 clear for that reason.
3. The decoder never prints IDCODE/IMPCODE/ADDRESS/DATA/CONTROL values itself (only names and control bits); the values are checked on the `jtag` layer
   (`DR TDO: ... (0x2a0e114f), 32 bits`). FASTDATA data and SPrAcc are printed by the decoder and checked there.
4. `Rocc` and other fields are annotated through the same lag; the "Pending processor access", "Write processor access" and "Finish processor access"
   texts appear for the finishing scan as expected.

Run: `cd /srv/asic-comp/blind/jtag_ejtag && SIGROK_PREFIX=/tmp/sigrok/root python3 check.py` prints `PASS: jtag_ejtag: 32 IR/DR scans, 16 instructions decoded, 2 PrAcc reports, ...` (about 5 s).
