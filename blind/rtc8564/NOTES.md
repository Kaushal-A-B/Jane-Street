# rtc8564 (NXP PCF8563 / Epson RTC-8564 real-time clock) on Pinwheel: notes

Verdict: **works.** No new firmware: the unchanged `programs/i2c_master.pws` (136 words, thread 3, SCL = P8, SDA = P9, open drain,
tick 125 clocks = 120 kHz SCL at 60 MHz) is the I2C master. An RTC register access is just a sequence of I2C bus events
(write: START, 0xA2, register pointer, data..., STOP; read: START, 0xA2, pointer, repeated START, 0xA3, data..., STOP), each one a
mailbox word from `check.py`. Nothing in the chip is specific to this part. There is no `firmware.pws` because none was needed.

Decoder (`rtc8564`, stacked on `i2c`): the pd.py is a small state machine: START, ADDRESS WRITE, DATA WRITE (register pointer), then either
data writes until STOP ("Write register NN: VV" per byte plus a "Write date/time: DD.MM.YY hh:mm:ss" summary at STOP) or START REPEAT,
ADDRESS READ, DATA READ bytes until STOP (same, "Read ..."). It does not check the slave address (its own TODO), ignores ACK/NACK, keeps the
last decoded value of each time field across transactions (so a partial access prints stale fields; initially -1), and has handlers for
registers 0x00..0x0F only (a pointer running past 0x0F would crash it: the check never goes there). Quirk: the decoder emits the
"Write date/time" text with annotation class 9, which is declared as "read" (and class 10 as "write"; same swap for the register
accesses, 14/15), so the check selects all four classes and tells read from write by the text. Only the unmasked 0x02..0x08 fields get field
annotations: VL bit, century bit, reserved bits, second/minute/hour/day/weekday/month/year; reg 0x01 prints a multi-line AF/TF/AIE/TIE text.

## Effort
About 10 tool calls (reading the brief/decoder/examples, one check.py draft that passed first time, a mutation run, the timing check,
this file). No hardware limit was hit.

## What check.py does
- A Python PCF8563 model (7-bit address 0x51, 16 registers with the part's bit masks, auto-incrementing pointer, VL=1 at power-up,
  frozen clock) sits on the bus in a per-clock hook, wired AND resolved, no clock stretching.
- Operations through the mailbox: power-up read of regs 2..8 (VL=1 decoded); a 9-byte write from reg 0 (control regs + 31.12.26 23:59:30,
  weekday 4); a 7-byte burst read back; a second, different payload written to regs 2..8 (29.02.99 08:05:07, weekday 1, century bit 1);
  single-register reads (minutes, month/century, years); a 2-byte read running from reg 8 into reg 9; an alarm write (regs 9, 10); a control
  register 2 write (AIE=1); a final burst read.
- Values the model stored / the firmware read are asserted equal to the intended ones (expected data is computed in check.py).
- sigrok decodes three ways and each is compared with lists built in check.py from the intended operations: the `i2c` layer (86
  annotations: addresses, directions, data bytes), the `rtc8564` register/date-time layer (44 register accesses + 10 date/time summaries),
  the field layer (112 annotations: VL, century, reserved bits, each time field), plus the reg 0x01 text (AIE=0 once, AIE=1 once).
- Mutation: corrupting the minutes byte (0x59 -> 0x58) in transit on the mailbox makes the check fail on the model assertion (shown).

## Timing certificate
`python3 tools/pwasm.py programs/i2c_master.pws -D STEP_LO=3146 -D STEP_HI=2 --check --tick 125 --thread 3` prints CERTIFIED
(late flag PROVEN, timed writes PROVEN; the tool uses a 124-clock spacing because STEP_LO/HI give 124; the smallest margin is 56 clocks).

## Limits
Each bus event is one mailbox word from the host, so bytes within a transaction are far apart (SCL idles low between them, which is
legal I2C); no sustained 400 kHz burst. The model RTC does not count time and has no INT/CLKOUT pins. The 32.768 kHz CLKOUT and
interrupt output are separate pins the decoder does not look at; not generated. Only a Python model of the part was used, not a real RTC.
The check was run on the Python model (cycle-exact to the RTL) only; no RTL replay was done here.
