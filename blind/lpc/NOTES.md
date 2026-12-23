# lpc: the Low Pin Count bus (LAD[3:0], LFRAME#, LCLK, LRESET#), sigrok decoder `lpc`

Verdict: **works with limits.** The chip runs as an LPC host: I/O, memory and firmware-memory reads and writes with START,
CYCTYPE/IDSEL, ADDR, TAR, SYNC (wait states, error, no target), DATA and TAR, at a bus clock of 60 MHz / 160 = 375 kHz, not 33 MHz.
sigrok's decoder reads the reads in full and the writes partly, and only from a waveform that is not strictly LPC (see the three
decoder problems below). The strictly-LPC waveform is verified by an independent monitor and a target model written from the
specification, not by sigrok.

Run: `cd /srv/asic-comp/blind/lpc && SIGROK_PREFIX=/tmp/sigrok/root python3 check.py` prints two run summaries and `PASS`.

## Files

- `firmware.pws`: new, **152 of 160 words**, one thread. `python3 tools/pwasm.py blind/lpc/firmware.pws -DSTEP_LO=13107 -DSTEP_HI=3 --check --tick 80`
  reports **CERTIFIED** (late flag proven, timed writes proven). It is certified at ticks 76, 78 and 80, and rejected at 72
  (timed writes unproven; the model run at 72 and below also shows the target seeing LAD driven when it should be released).
  The step is `step_defs(80)`. The mailbox-out-overwrite hazard is reported as informational (unproven) and is harmless here: the program
  writes one mailbox word per list and the host reads it.
- `check.py`: the bench, the target model, the independent monitor, the sigrok comparison.

## How it works

Pins: LCLK P0 (uo0), LFRAME# P1 (uo1), LRESET# P2 (uo2, held high), LAD[3:0] P8..P11 (uio0..3, output enable switched with `TOE`, so the
host drives LAD only in the START, CYCTYPE, ADDR, data and first TAR clocks and lets go otherwise). One bus clock is two ticks: LAD
and LFRAME# change on the first (falling LCLK) tick, LCLK rises on the second, the target's LAD is read from `SMP` at that rising tick.

The host puts a list of cycles in data memory (four words each: header, address low, address high, write data) and sends one mailbox
word; the chip then runs the whole list by itself and writes each result back into the cycle's data word
(`[7:0]` data read, `[11:8]` last SYNC seen, `[15:12]` wait clocks), and answers 1 on the mailbox. So unlike the SPI/I2C generic hosts
the bytes of a cycle are not mailbox words: the bus clock inside a cycle is exact (every LCLK period is exactly two ticks, checked from the pins).

Header: bit 0 write, bit 1 memory (else I/O), bit 2 firmware-memory cycle, bit 3 "decoder profile" (see below), bits 11:8 IDSEL (firmware
cycles; leave 0 otherwise). SYNC handling: `0000` ready; `0101`/`0110` wait (up to 15 clocks, counted in the result); `1010` error (no data,
the cycle ends); anything else for 15 clocks = nobody answers, the host aborts with START `1111` and LFRAME# low.
Firmware-memory cycles are 1 byte (MSIZE 0) only.

## What check.py proves

Run A (decoder profile, sigrok): 7 cycles, I/O and memory, reads and writes, different payloads (0x5A, 0xC3, 0x96 written; 0xA7, 0x3C,
and the bytes just written read back: 0xC3, 0x5A). sigrok's 72 annotations equal the expected list computed in check.py, exactly.
Run B (specification profile, 28 cycles): I/O, memory and firmware memory, reads and writes, three wait clocks, a SYNC error, a missing
target with the host abort, and four random I/O/memory write+read-back pairs with random 16 and 32-bit addresses and data. A monitor
that parses the recorded pins, the target model and the result words all agree with the list; the target model also asserts no
contention on LAD and that TAR 1 is driven 1111 by the host and TAR 2 is released. The late flag stays 0. Mutations of the firmware
(START without LFRAME# low, swapped data nibble, one address shift changed, TAR release removed) each make the check fail.
Expected values (addresses, data, what is read back, the sigrok text) come only from the cycle list in check.py.

## sigrok's `lpc` decoder: three problems found, all worked around, none hidden

1. **START is read one clock late.** In `pd.py` the first clock with LFRAME# low only moves the state machine from IDLE to GET START
   (the LAD value of that clock is discarded); the START annotation takes LAD at the next clock, and the machine moves on when
   that clock has LFRAME# high. In LPC the START field is the last clock with LFRAME# low and the clock after it already carries CYCTYPE.
   A waveform that follows the LPC specification therefore decodes with every field shifted by one nibble (a memory read
   crashes the decoder with `negative shift count` in `handle_get_addr`; I checked this on a synthetic waveform before writing firmware).
   Work-around: header bit 3 ("decoder profile") repeats the START nibble for one more clock with LFRAME# high. That is **not LPC**: a real
   target would read the repeated START as CYCTYPE. Run A uses it, run B does not. In run B sigrok is not asserted.
2. **Any change of LAD or LFRAME# while LCLK is high is taken as another clock edge**, because the decoder does not update its stored
   LCLK level after handling an edge. A target that launches LAD right after the rising edge, as real silicon does, would make it decode
   garbage (I saw it: duplicated nibbles). The chip changes LAD only while LCLK is low; the target model in check.py also launches on the
   falling edge. Both the chip and the model sample on the rising edge, so this is a half-clock launch, which is fine timing-wise, but a
   capture from a real target would not decode with this decoder.
3. **Writes are decoded in read order.** The decoder walks every cycle as START, CT, ADDR, TAR, TAR, SYNC, DATA, DATA, TAR, TAR. A write is
   ADDR, DATA, DATA, TAR, TAR, SYNC, TAR, TAR. The clock count is the same (7), so no crash, but the fields are mislabelled: the data nibbles
   show up in the decoder's "TAR" annotations (with "expected 1111" warnings), the real TAR as "SYNC" (reserved warning), `DATA: 0x0f`.
   check.py asserts exactly that text, computed from the nibble order, so the written byte is checked through sigrok, but
   only through the TAR annotations. Also, wait states cannot be decoded (after one SYNC the decoder goes straight to data) and
   firmware-memory cycles are not understood by the decoder at all (no IDSEL, 7 address nibbles, MSIZE), so those are checked only by
   the monitor and the target model. The decoder also never reads LRESET#, LDRQ#, SERIRQ and the other optional lines.

## Hardware limits met

- Speed: the program needs 18 instruction slots between the last sample of a clock and the next timed write in the worst path (the end of the
  address loop to the first data or TAR nibble), so the tick is 76 to 80 clocks at the least: LCLK 375 kHz at 60 MHz, not the specified
  33 MHz (about 90 times slower). Fewer ticks per nibble are not possible (LCLK needs both edges). A real LPC target that has no
  minimum clock frequency would work (LPC allows the clock to be stopped, and this firmware stops it between cycles with LCLK high),
  but a device timed against 33 MHz would not.
- Program memory: 152 of 160 words. That is why firmware cycles are 1 byte only, there is no 2- or 4-byte memory size, no DMA, no
  bus-master grants, no SERIRQ, no LDRQ#, and the abort path is minimal.
- The chip is a host only: it never answers as a target. The target in check.py is a Python model.
- Calls are one level deep, so `nib` is the only subroutine; the address loop shifts a 32-bit value in two registers.
- LCLK is stopped between cycles (held high) and between list entries, not free-running.
- The recorded waveform is decoded at the chip's clock as sample rate, scaled so 60 MHz is real time; no timing of a real device is involved.

## Effort

About 24 tool calls. First firmware was 162 words and failed `--check` at every tick up to 80; moving the address/CYCTYPE set-up in front of
the clock start and merging the MSIZE nibble into the 32-bit address shift got it to 152 words and certified. The longest debugging was
the decoder: the duplicated nibbles turned out to be decoder problem 2.
