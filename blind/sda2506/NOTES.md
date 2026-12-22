# sda2506 (Siemens SDA 2506-5 serial EEPROM, three-wire CLK / DATA / CE#) on Pinwheel: notes

Verdict: **works** (chip = the controller; read, write and erase, with an EEPROM model on the other end). Limits below.

## Effort
About 14 tool calls in this (second) attempt; the first attempt was interrupted before it wrote anything. Two small check failures
fixed on the way (the model saw a CE edge while the pins settled at power-up; the decoder prints `CB: 00`/`CB: 01`, two hex digits).
No decoder patch is needed: sigrok's `sda2506` runs unmodified.

## What the decoder expects (read from pd.py)
Channels CLK, DATA, CE#. CE high is command mode: every rising CLK samples DATA, bits are collected newest first. At CE falling
the command is decoded: the last bit is CB; CB = 0 is a read (7 address bits before it); CB = 1 with DATA low at CE fall is a write
(8 data bits, then 7 address bits, then CB), CB = 1 with DATA high at CE fall is an erase (7 address bits, CB). Everything goes out
LSB first. Write and erase end at the next CE rise. In a read, CE is low and each falling CLK gives one data bit, LSB first, taken
`int(2.5 * (1e6 / samplerate))` samples after the fall (or at the next rising CLK if that comes first); eight bits make a byte.
The real part's pinout and timing were not available, so the wire format here is the decoder's, nothing more.

## Firmware
`firmware.pws`, new, **118 words** of 160, thread 0, mailbox driven. Pins: CLK = P1, CE = P2 (push-pull outputs), DATA = P8
(uio[0], bidirectional, output enable on only while the chip sends). Mailbox word 1: `[9:8]` op (0 read, 1 write, 2 erase),
`[6:0]` address; a write takes the data byte as word 2. One reply word per command: the byte read, or 0 when a write/erase is over.
A command bit is three ticks (DATA set with CLK low, CLK high, CLK low); CE falls one tick after DATA is set to the write/erase
level and one tick after CLK fell; write/erase hold CE low for `PROG` ticks; a read releases DATA, clocks eight CLK pulses
(high 1 tick, low 2 ticks: the EEPROM has one tick after the falling edge to put the bit on DATA) and raises CE. The clock is
stopped while waiting for the mailbox, so those waits are not under the timing check.

## check.py
`python3 check.py` (real scale, 1 tick = 1500 clocks = 25 us at 60 MHz, about 40 s) or `--fast` (tick 100, 6 s). Sixteen commands
through the mailbox: 9 reads, 5 writes, 2 erases, addresses 0x00, 0x05, 0x2A, 0x40, 0x7F, data 0xA7 0x3C 0x81 0x00 0x5A, reads of
untouched cells, an erase followed by a read (0xFF), an overwrite. The EEPROM model (a hook on the chip clock, so it runs during host
frames too) shifts in the bits itself, programs a cell only if CE was low at least 30 ticks (it records an error otherwise), answers
reads on DATA with a pulled-up wired bus and counts clocks where chip and EEPROM drive DATA together (must be 0). Asserted:
the model saw exactly the script; its memory equals a reference memory computed in check.py; the byte the chip returned through the
mailbox equals the reference; no late flag; and sigrok's four annotation classes (commands, data fields and bytes, command bits,
data bits: 16, 55, 168, 72 annotations) equal lists built in check.py from the script alone, never from the firmware.
Two controls: (1) an EEPROM that answers 1.6 ticks after the falling edge is decoded wrongly (a write of 0x96 reads back as 0x2D),
so the decoder does see timing; (2) mutating the expected address bit order to MSB first makes the check fail (tried).

## Timing
`python3 tools/pwasm.py firmware.pws -DSTEP_LO=.. -DSTEP_HI=0 -DPROG=40 --check --tick N`: **CERTIFIED** (late flag and timed writes
proven, 4 hazards proven) for tick 44 and above (tried 44, 48, 52, 56, 60, 1500); at 40 it is rejected (the sample-and-shift work in
the read loop needs 38 clocks). The real check runs at tick 1500. Min CLK period for a command bit is therefore 3 x 44 clocks
(about 2.2 us at 60 MHz).

## Limits and honest caveats
- **Decoder timing quirk.** The decoder's data wait is `int(2.5 * (1e6 / samplerate))` samples, labelled "25 us" but not in seconds:
  it shrinks as the rate rises (at 60 MHz it is 0). So the check sets the sample rate to `2.5e6 / tick + 1`, which makes the wait one
  tick (25 us at 60 MHz = 1500 samples), and the EEPROM model answers after 0.8 tick. The decoder's annotation timestamps are
  then not real seconds; only the bit values and order are compared.
- The write/erase programming time (30 ticks minimum in the model, 40 ticks in the firmware, 1 ms) and the 25 us data-ready are
  my assumptions; I had no datasheet. The chip's bit order and command layout are the decoder's.
- One mailbox word per command (two for a write): the host link is not the bottleneck here since CLK is slow.
- No timeout: nothing in the firmware waits on the EEPROM (it is open loop), so none is needed; there is no busy polling, a real part
  may need one.
- Not done: multi-byte or block reads, status/write-enable commands of other EEPROM families (the decoder knows none). 
- Ran on the Python model only; not replayed on the RTL (the maintainers do that).
