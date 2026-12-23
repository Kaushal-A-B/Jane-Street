# jtag_stm32 (STM32F1 JTAG chain, sigrok `jtag` + `jtag_stm32`): notes

Verdict: **works** (no chip limit hit; two decoder bugs noted). Tool calls used: about 25 (shared with jtag_ejtag, which uses the same firmware).

## What was built
- `firmware.pws`: **new**, 60 words of 160, byte-identical to `blind/jtag_ejtag/firmware.pws` (a general JTAG host engine: host sends n, TMS bits, TDI
  bits for up to 16 TCK cycles, chip returns the TDO bits sampled at each rising edge; TCK = P0, TMS = P1, TDI = P2, TDO = input P3).
  `programs/jtag_master.pws` was not reused because it can only read one IDCODE. `jtaglib.py` is the same shared helper as in `jtag_ejtag/`.
- `check.py`: a model of the STM32F1 chain as a debugger sees it: TDI -> boundary-scan TAP (5-bit IR, left in BYPASS = 0b11111) -> Cortex-M3 JTAG-DP
  (4-bit IR) -> TDO, so IR scans are 9 bits and every DR scan has one extra bypass bit (33 bits for IDCODE, 36 for DPACC/APACC/ABORT, 2 for BYPASS).
  The model implements ADIv5 JTAG-DP semantics: IDCODE 0x3BA00477, DPACC (CTRL/STAT with power-up request/ack bits, SELECT, RDBUFF), APACC to a MEM-AP
  (CSW, TAR, DRW with auto-increment, IDR 0x14770011 in bank 0xF) with a posted-read pipeline (each scan returns the previous request's result with ACK = OK),
  ABORT and BYPASS.
- Probe sequence: IDCODE; DPACC write CTRL/STAT (0x50000000) and read it back (0xF0000000); SELECT; APACC write CSW, TAR=0x20000000, DRW=0xDEADBEEF,
  DRW=0x01234567 (auto-increment), TAR again, two posted DRW reads and RDBUFF; SELECT bank 0xF, IDR read; BYPASS with 0b01; ABORT; IDCODE again. 40 IR/DR scans,
  16 DPACC/APACC requests.
- Checks: (a) every TDO word through the chip equals what the model sent (ack bits and posted results included); the model's memory, CTRL/STAT, SELECT, CSW and
  abort bit equal what the probe wrote; (b) the sigrok `jtag` layer bit strings (TDI and TDO, IR and DR, lengths, order) equal the expected list; (c) `jtag_stm32`
  `command` annotations: 55, exactly equal to the list built from the plan: `IR: IDCODE`, `IDCODE: 0x3ba00477 (ARM Ltd.: JTAG-DP/JTAG-DP)`, `IR: DPACC`,
  `New transaction: DATA: 0x50000000, A: DP CTRL/STAT, RnW: Write request`, `Previous transaction result: DATA: 0xf0000000, ACK: OK/FAULT`, APACC requests, ...;
  (d) `item` annotations (IDCODE continuation/identity codes, `BYPASS: 01`); (e) `field` annotations (`IR (BS TAP): BYPASS`, `IR (M3 TAP): DPACC` ...,
  Manufacturer/Part/Version); (f) the decoder's warning list; (g) late flag clear. Expected values are computed in check.py, not in the firmware.
- Negative controls: `MUTATE=1` (one expected TDI bit flipped) fails; a firmware with TMS shifted to the wrong bit fails at the first IDCODE (scratch copy).

## Timing
`python3 tools/pwasm.py firmware.pws -D STEP_LO=0 -D STEP_HI=4 -D TDOPIN=3 --check --tick 64` prints CERTIFIED; `--tick 56` is CERTIFIED with margin 0;
`--tick 48` is rejected. The check runs at tick 64 (TCK = 60 MHz / 128 = 469 kHz). TCK is not continuous: bursts of at most 16 cycles, idle high between them,
because the host feeds three mailbox words per burst (400 clocks per frame). JTAG has no minimum TCK rate, so this is legal.

## Hardware limits and honest points
- The chip does not run a debug sequence by itself; every scan is built by the host. No TRST/SRST/RTCK. TDO is one input pin.
- The boundary-scan TAP is only modelled in BYPASS (its own IDCODE 0x16410041 / boundary register are not scanned: the decoder would label that IR 'UNKNOWN').
- The target is my model, not an STM32; ACK is always OK (no WAIT/FAULT sequences).

## sigrok decoder quirks found (unpatched decoder, nothing crashed)
1. **ABORT always warns and ignores what was written.** The ABORT handler runs on `DR TDO`, so it reports DAPABORT from the captured bits (here 0:
   `DAPABORT = 0: No DAP abort generated`) even though the probe wrote 1 (the `jtag` layer shows the TDI value 0x1; the device model confirms it saw
   the abort bit). It also compares a 34-character slice with a 31-character string, so every ABORT scan raises `WARNING: DAPABORT[31:1] reserved!`.
   The check asserts exactly that text.
2. For APACC the address is printed as the raw 2-bit field (`A: 01`), not an AP register name (a TODO in the decoder); DPACC names CTRL/STAT, SELECT, RDBUFF.
3. `DPACC`/`APACC` are decoded only for the scan right after the IR scan that selected them (the decoder returns to idle after one DR pair), so the probe
   loads the IR before every DR scan, as the check does.

Run: `cd /srv/asic-comp/blind/jtag_stm32 && SIGROK_PREFIX=/tmp/sigrok/root python3 check.py` prints `PASS: jtag_stm32: 40 scans, 16 DPACC/APACC requests, 55 commands decoded, ...` (about 3 s).
