# avr_pdi (Atmel AVR XMEGA Program and Debug Interface) on Pinwheel: notes

Verdict: **works with limits.** New firmware `firmware.pws` (thread 0, 110 of 160 words) makes the chip a PDI programmer; sigrok's
`avr_pdi` decoder, run on the pins, decodes exactly the 35 PDI commands the host meant to send (and, for the reads, the values the device
model answered). `pwasm --check` **certifies** the timing. Two limits come from the decoder (a crash on BREAK that needs a one-line private
patch, and a second BREAK case it cannot decode) and the clock is stopped between frames; details below.

## Effort
- About 30 tool calls, one firmware draft (certifier rejected it at a 32-clock tick, so the tick went to 40; no code change), five
  fixes in check.py: two bugs in my device model (collision test too eager, guard counter reset every clock), two wrong expectations in my
  own scenario (byte order of a 4-byte store; an STS opcode with a 1-byte address field), and the decoder crash.

## What it does
- CLK = P1 (uo[1]), idle low, a rising edge samples DATA. DATA = P8 (uio[0]), driven by the chip with the output enable, released while the
  device answers; the bench resolves the wire (wired AND with a pull-up) in the device model. DATA changes with the clock low (device side:
  after the falling edge), as the decoder expects (it samples on rising edges and ends a bit slot on the falling edge).
- One tick = half a PDI clock = 40 chip clocks, so the PDI clock is 750 kHz at 60 MHz. (The certifier proves any tick spacing >= 39.)
- Mailbox command word (bits 15:8 command, 7:0 argument), every command replies with one word:
  1 BYTE (second word = the byte; the firmware builds start bit, even parity (xor fold) and two stop bits, 12 clocks),
  2 RECV (release DATA, clock until a start bit appears, at most `arg` clocks; then 11 more bits; reply = 8 data bits, parity bit,
  2 stop bits, or 0x8000 on time-out), 3 BREAK (`arg` clocks low, then DATA high), 4 IDLE (`arg` clocks with DATA high: the enable
  sequence and the idle clocks that flush the decoder).
- The PDI instruction layer (STCS, LDCS, KEY, STS, LDS, ST, LD, REPEAT, pointer modes, 1..4 byte addresses and data) is sequenced from the
  host in check.py, one byte per mailbox command.

## The check (`check.py`)
- A Python model of the XMEGA PDI device sits on the wires: samples on rising CLK, checks parity and stop bits, detects BREAK (12 low
  clocks), implements control registers, the NVM key (status NVMEN only after the right 8 bytes), memory with STS/LDS, a pointer with
  `*(ptr)`, `*(ptr++)`, `ptr`, and REPEAT, and answers after a guard time of 3 (later 9) clocks. It flags collisions and bad frames.
- The run: enable clocks; STCS/LDCS ctrl; LDCS status (0) then KEY with the NVM key, LDCS status (NVMEN set); STS/LDS with 4-, 2- and
  3-byte addresses and 1-, 2- and 4-byte data; ST ptr, REPEAT + ST `*(ptr++)` (4 bytes), ST `*(ptr)`, LD with REPEAT (5 bytes), 16 bit
  items, LD ptr (4 bytes); two BREAKs inside instructions (12 and 14 clocks) followed by correct instructions; a RECV with nothing to
  read (time-out path, reply 0x8000); STCS/LDCS reset; slower device (guard 9); data bytes 0x00 and 0xFF. 110 frames on the wire.
- Expected values are built in check.py from what the host meant to send and from the values read back. The host asserts the read values
  against what it stored (e.g. LDS of what STS wrote, byte order), the model asserts its own memory contents and that it saw no frame error,
  no collision, and exactly the BREAKs sent. sigrok's command-level annotations (`pdi_cmds`) must equal the expected list exactly, and the
  UART-level annotations must contain no parity or stop-bit error and one BREAK per BREAK sent.
- Mutation: `MUTATE=1` flips one data bit of one frame on the wire; the check fails. `TICK=48` and `TICK=100` also pass (the firmware is
  not tied to one speed). The `late` flag is checked at the end (0).

## Problems and hardware limits
1. **sigrok's avr_pdi decoder crashes on every BREAK in this build.** In `handle_bits()` it tests `if bitval == '0':` (a string) against an
   integer bit, so `break_es` is never set and `self.put(break_ss, None, ...)` raises TypeError ("argument 2 must be int, not None");
   sigrok-cli then prints what it decoded so far and stops. Nothing about the chip is involved. As in blind/swim, check.py builds a
   throw-away prefix tree with a private copy of `avr_pdi/pd.py` where that one comparison reads `bitval == 0` (the original text is asserted
   first, the real tree is untouched). The stock decoder is also used: on everything before the first BREAK it must (and does) give the same
   list as expected. With the fix a BREAK of 12 or more low clocks is one BREAK annotation (the 12th low bit is not mistaken for a start bit).
2. **A BREAK between instructions still cannot be decoded** even with that fix: `handle_byte()` then calls `put(self.cmd_ss, ...)` with
   `cmd_ss` None (the output stops at that point in a quick test). The BREAKs in the check are therefore inside an instruction (a real
   use: abort an instruction), where the decoder prints e.g. `LDS BREAK`. This is a decoder limitation, not a chip one. The first BREAK
   of a real session (to resynchronise after enable) can be sent by the chip (command 3), only sigrok cannot show it at idle.
3. **The clock stops between frames.** Each frame is one mailbox command with the clock idle low in between (the host link needs
   about 100 chip clocks per command). A real XMEGA PDI wants a continuous clock while enabled; the decoder does not care, and real
   timing (guard times, the PDI disabling after clock inactivity) is not modelled. Running the clock continuously over a whole instruction would
   need the firmware to take an instruction (opcode, operands, read count) in one command; the 160-word program memory has room for that
   (110 used), but I did not write it. The throughput is host-link bound: 856860 chip clocks for the whole scenario.
4. **Clock idle level and polarity.** PDI_CLK is the RESET pin of the part; here it idles low and rises to sample. I did not model the
   reset behaviour of the pin (the real part is held in reset while PDI clocks), and the enable handshake is only "DATA high, clock running".
5. **Speed.** 750 kHz PDI clock at 60 MHz (tick 40 clocks; certified for ticks >= 39 clocks, 32 was rejected: 9 instruction slots between
   syncs where 8 fit). I did not try to go faster. XMEGA PDI runs up to a few MHz, so this is slower than the part allows but valid.
6. The model device is mine (no real XMEGA); the NVM key bytes and register numbers follow my memory of the datasheet and the decoder
   (status 0, reset 1, ctrl 2), and the model is only as faithful as that.

## Timing certificate
`python3 tools/pwasm.py blind/avr_pdi/firmware.pws -D STEP_LO=26214 -D STEP_HI=6 --check --tick 39 -o out.hex` :
110 words, `late flag: PROVEN   timed writes: PROVEN   => CERTIFIED` (tick spacing 39, as 2^24/26214/256 gives 40 or 39 clocks). One
informational hazard remains, mailbox-out-overwrite (the reply write while the previous reply may be unread), which holds only if the host
reads each reply before the next command; check.py does.
Only the Python model (tools/pwsim.py) was run, not the RTL.

Run: `cd /srv/asic-comp/blind/avr_pdi && SIGROK_PREFIX=/tmp/sigrok/root python3 check.py` prints PASS.
