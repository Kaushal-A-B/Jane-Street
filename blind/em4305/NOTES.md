# EM4305 (EM4205 / EM4305 125 kHz RFID, reader-to-tag commands) on Pinwheel

Verdict: **works** (reader-to-tag write side only, which is all the decoder reads). New firmware `firmware.pws`, 49 words of the 160.

- Effort: about 14 tool calls in this (resumed) run; the first run had been interrupted before writing anything. Firmware v1 failed the
  timing certifier at tick 28 (9 instruction slots in one tick on command entry); fixed by moving the first-bit fetch behind one more
  `sync`; v2 certified. check.py needed two fixes, both in the check (an invalid config word I chose, and a negative control that flipped a
  parity bit instead of a data bit). Run: `cd /srv/asic-comp/blind/em4305 && SIGROK_PREFIX=/tmp/sigrok/root python3 check.py` prints PASS
  (about 40 s); `check.py --realtime` sends one 57-bit frame at true 125 kHz on the 60 MHz clock (tick 240 clocks) and passes (about 25 s).
- What the decoder reads (pd.py): one channel, the field itself, edges only. A field stop longer than 40 field clocks (fc = 1/125 kHz) starts
  a frame; any silence longer than 12 fc is a write gap; the carrier time between two gaps is a 0 if 15..27 fc, a 1 if more than 32 fc
  (floor(T/32) ones; if the gap that follows is 15..27 fc it also appends an extra 0, so gaps must be 12..15 fc); 300 fc of uninterrupted
  carrier ends the frame ("Write mode exit"), which is decoded into fields only if it is exactly 50 bits (command + 32-bit word, Login /
  Disable ...) or 57 bits (command + address + word). Other lengths (e.g. Read word, 12 bits) give bit values only. Decoder conventions
  followed: command 3 bits MSB first + even parity, address 4 bits LSB first + 2 zero bits + parity, each data byte MSB first + parity, the
  least significant byte of the word first, then a column-parity byte and a stop 0.
- Design: one tick = half a carrier period (240 clocks at 60 MHz); P0 toggles every tick while the field is on. The host writes the frame
  ONE BIT PER WORD and sends the bit count as a mailbox word. The firmware makes the first field stop (SG ticks), then per bit a burst
  (ZB or OB edges) and a write gap (GPL ticks edge to edge), fetching the next bit from data memory while the field is off, replies 0 on
  the mailbox and returns to the idle loop (carrier on). It knows nothing about commands, parities or passwords; SG, GPL, ZB, OB are
  assemble-time constants.
- What is checked: 12 frames in two timing profiles (A: stop 50 fc, gap 14 fc, 0 = 20 fc, 1 = 40 fc; B: 45/13/24/35 fc): Write word (blocks 1, 2
  password, 3, 4 configuration, 12, 15, Protect with an address), Login (three passwords incl. all zeros), Disable, and a 12-bit Read word. check.py
  builds each frame from the definition; sigrok must return exactly the sent bit sequence and exactly the expected multiset of field
  annotations (command name, address, the four data bytes, password text, every row parity OK, column parity OK, stop bit; for the config word
  also data rate RF/64, encoder, and the other config fields). No missing or extra frames; every P0 edge on the tick grid (+-1 clock); `late`
  flag clear. Negative controls: a bit flipped on the pins is decoded as flipped and sigrok then reports Row and Column parity failed (so the
  parity annotations really come from the pins); a 10 fc gap (below the decoder's 12 fc) decodes to nothing.
- Timing certification: `python3 tools/pwasm.py blind/em4305/firmware.pws -DSTEP_LO=.. -DSTEP_HI=.. -DSG=100 -DGPL=28 -DZB=41 -DOB=81 --check --tick N`
  (STEP from `pwsim.step_defs(N)`) gives late flag PROVEN and timed writes PROVEN at N = 28 and N = 240, for profile A and profile B. N = 24 is
  rejected (one TOUT write unproven), so the minimum certified tick is 28 clocks. One informational hazard remains unproven: the mailbox
  reply could overwrite an unread one (the host reads it every time).

## Limits and honest notes
- Reader side only. The tag's answer (load modulation of the field) is not decoded by this decoder and is not generated; the carrier is simply
  left on after a frame, as a reader does. The pin is the logic-level gate of a coil driver; field amplitude and the antenna are analogue.
- The decoder's timing differs in detail from the datasheet's write timing and its "1" handling (a run of carrier of 32 fc multiples counts as
  that many ones); I followed the decoder's windows. I did not check against a real tag, and the decoder's config-word field layout is the
  decoder's own reading (the check derives data rate and encoder from the word, the other config fields from the transmitted stream positions).
- Not exercised: addresses 5 and 6 (the decoder adds EM4100 nibble annotations that reuse the "0"/"1" texts of the bit row).
- The decoder measures from sample 0, so the check lets the carrier run 900 ticks first and leaves 700 ticks (> 300 fc) after each frame.
- No hardware limit blocked this protocol: 125 kHz ticks leave about 60 instruction slots per tick at 60 MHz.
