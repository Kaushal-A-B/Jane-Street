# ac97 (Intel AC'97 AC-link) blind test

Verdict: **works, with limits.** The chip is the AC-link controller at the real bit rate (BIT_CLK 12.288 MHz, 48 kHz frames of 256 bits,
against the chip's 60 MHz clock), and sigrok's `ac97` decoder returns exactly the frames put in data memory. One part is not real AC'97 at
that rate: the chip's own receiver cannot store SDATA_IN word-aligned at 12.288 MHz (details below, with numbers).

Files: `firmware.pws` (new, 96 of 160 words, three threads), `check.py` (PASS in about 8 s), this file. No existing program is reused.
Effort: about 34 tool calls. Attempts: the transmit side decoded on the first run; the rest of the time went on the receiver, on the decoder
losing the first frame (fixed with PRE idle ticks), and on measuring where the limits are.

## What is built
- The chip is the controller. A Python codec model in check.py (a hook on `chip.hooks`, so it keeps running during host frames) generates BIT_CLK
  at exactly 12.288 MHz against the 60 MHz clock (a half period of 625/256 clocks, so edges are 2 or 3 clocks apart), samples SYNC and
  SDATA_OUT on falling edges like a codec, drives SDATA_IN on rising edges, answers register reads in the next frame (status address and data)
  and sends PCM-in slots in slots 3 and 4. It starts BIT_CLK 300 clocks after the chip releases RESET# (pin P2).
- Pins: input P0 = BIT_CLK, P1 = SDATA_IN; output P0 = SYNC, P1 = SDATA_OUT, P2 = RESET#.
- Thread 0 plays a ring of 8 frames (data memory words 0..127) through its serial transmitter as 16-bit chunks, gapless. Thread 1 does SYNC
  the same way (a 16-tick high pulse in 256, as two chunks and 14 zero chunks). Thread 2 receives SDATA_IN with the serial receiver and stores
  the words in words 128..255, then halts. No instruction runs per bit; the threads only refill the one-deep chunk slot every 16 ticks.
- The trick that makes 12.288 MHz possible: each thread's bit clock is hard-resynced to the **rising edge of BIT_CLK** (TCFG resync pin P0,
  T_RISE, T_RSRUN, INIT near the top so the tick comes one clock after the detected edge) and STEP is chosen so the free-running tick (8
  clocks) is slower than BIT_CLK (4.88 clocks): every edge reloads the phase first, so there is exactly one tick per BIT_CLK period, 4 or 5
  clocks apart, with no accumulated drift against the codec's crystal. The frame rate is therefore exactly BIT_CLK/256 (check.py measures 48000
  Hz, 1250.00 clocks, from the codec's falling edges) whatever the chip clock is. T_RSRUN starts all three lanes on the same first edge, so
  SYNC and SDATA_OUT stay aligned without any software alignment.
- Frame layout as the host stores it: tag 16 bits then 12 slots of 20 bits, MSB first on the wire; the host packs 16 wire bits per word, first
  bit in bit 0. SYNC rises on tick PRE (= 4, the link idles first: the sigrok decoder needs SYNC seen low and then high on falling edges, so a
  frame that starts on the very first BIT_CLK edge is lost); tick t of SDATA_OUT carries frame bit t-PRE-1, so the tag's first bit comes one
  BIT_CLK after SYNC rises, as AC-link requires. The ring is rotated by PRE+1 places for that (`ring_words` in check.py).

## What check.py asserts (all computed in check.py, nothing in the firmware)
Per run: sigrok `ac97` decodes SDATA_OUT as exactly the sent frames, all 13 slots of every frame, and the tag fields (READY, VALID, CODEC) and the
command fields (READ/WRITE, register address, data) of valid slots 1 and 2; SDATA_IN as exactly the codec model's frames (including status
replies); no `error` or `warning` annotation (reserved bits and odd register addresses are flagged by the decoder, so the frames are compliant);
the codec model, which samples the pins itself, received the same frames; at least two register reads were answered. Runs:
1. real rate, 8 hand-built frames (write master volume, read vendor id, PCM only, write plus PCM, all 12 slots valid, read back the volume written
   in frame 0, codec id 1, idle frame), decoded for 16 frames (the ring twice);
2. real rate, 8 seeded random frames of the same kinds;
3. and 4. the same two payload sets with BIT_CLK slowed by 6 (2.048 MHz, 8 kHz frames, a tick every 29 clocks), same firmware, with STEP changed
   (the only difference), where additionally the chip's receiver words in memory must equal the codec's stream bit for bit (all 128 words).
Mutations that fail the check: a flipped bit in the expected slot (`AC97_MUTATE=out`), SYNC one tick short, the ring wrapping at 64 words.
Robustness: the real-rate decode passes for every BIT_CLK phase against the chip clock tried (11 start offsets) and for a codec SDATA_IN
delay of 0, 1 and 2 clocks after the rising edge (3 clocks puts the change after the codec's own falling edge, so the codec model breaks first).

## What is not real AC'97, with numbers
1. **The receiver at the real rate.** SDATA_IN is sampled correctly bit by bit (sigrok, which sees the pin, decodes the codec's frames), but the
   chip's receiver word cannot be read at a fixed alignment. RXD is the live 16-bit shift register: after `rx_full` it keeps shifting on every
   tick, and a thread can read it only after polling SUS (3 slots, 12 clocks) and then reading RXD (another 12 clocks): 12 to 24 clocks, which is 2.5
   to 5 ticks of 4.88 clocks. Measured at 12.288 MHz: 46 of the 128 stored words differ from the codec's word grid (all the non-zero ones), and
   the unambiguous ones are windows that start 2, 3 or 4 ticks late (9, 20 and 16 words), so bits are also lost between words. Measured by slowing
   BIT_CLK (same firmware): exact for all 128 words at 2.4576 MHz (tick 24 clocks) and below; at 3.072 MHz 20 words differ, at 4.096 MHz 46.
   The model has the same behaviour as the RTL here (same cycle-exact model), but I did not replay it on the RTL. So the controller can *send* a full
   real-rate AC-link (including register reads, whose replies are visible on the pin) but cannot *capture* the codec's replies exactly above about
   2.5 MHz. No software fix exists at 4.88 clocks per bit: even the shortest poll (read, test, branch) is 12 clocks, longer than a tick.
2. **BIT_CLK is not generated by the chip** (the controller does not generate it in AC'97; the codec does). A chip-as-codec emulation would need
   BIT_CLK edges every 2.44 clocks; I did not try it (a Manchester all-ones stream at 2.44 clocks per tick is the obvious way, untested).
3. **Output timing at the pins is on the 16.7 ns clock grid, one bit late.** The chip's output changes 4 or 5 clocks after the BIT_CLK edge that
   caused it (2-flop synchroniser, edge detect, tick, output), i.e. 0 or 1 clock after the *next* rising edge (measured from the trace: SYNC
   changes 0 clocks after a rising edge in all 184 cases, SDATA_OUT 0 clocks in 1535 and 1 clock in 215). SYNC and SDATA_OUT are delayed
   together, so the link is consistent for a codec, but the spec's 15 ns clock-to-output limit is met only to the 16.7 ns the grid allows, and
   on silicon the asynchronous BIT_CLK input adds up to one more clock of jitter that the model does not have. Not claimed as meeting AC-link
   timing, only as correct in the model's time grid.
   A dead zone: the same firmware slowed by 2 (6.144 MHz) fails, because the output change (4-5 clocks) lands on the falling edge (4.88 clocks) where
   the decoder samples (decoded frames come out one bit off). 12.288 MHz (change lands just after the next rising edge), 4.096 MHz and below are fine.
4. **The payload comes from an 8-frame ring in data memory** (128 words = half of the data memory; the other half is the receive ring). The host link
   moves one word per 400 clocks in this bench; the line consumes one word per 78 clocks (16 bits at 4.88 clocks). Rewriting a whole 16-word frame
   takes 6400 clocks, 5 times a frame period (1250 clocks), so continuous 48 kHz audio with changing data in all slots from the host is not
   reachable; the 8 frames repeat every 167 us. Only sparse changes (about 3 words per frame period: a tag and one stereo sample pair) would fit
   the link budget; I did not test that.
5. **No link management**: RESET# is only a level; no cold or warm reset sequencing, no power-down, no variable sample rate, no slot request
   handling; the 4th thread is unused. The tag's slot-valid bits are whatever the host stored. The sigrok decoder itself is incomplete
   (it only splits slots and decodes tag, command address and data; slots 3 to 12 are shown as hex), so that is all that is verified at the field level.
6. 20-bit PCM is carried as 20-bit slots exactly as stored, so there is no sample-rate conversion or codec behaviour: the codec is a model written by me.

## Timing certification
`pwasm --check` / `pwcheck.py` on each thread (`--thread T --entry tT`) **rejects** the program ("loop without sync while the clock runs"). This is the
checker's limit with serial-unit threads (it says so itself: `late` is suppressed in hardware while the transmitter is busy or the receiver is on,
and the check does not model that); it reports the slot-full hazards of `TXD`/`TXN` as proven (5 and 8, 0 unproven). So the timing is **not certified**.
My own argument, not machine-checked: a chunk refill must land within 16 ticks (at least 64 clocks, ticks are at least 4 clocks apart with
resync) of the slot being freed. The longest path from the slot freeing to the `TXN` write is one poll iteration (3 slots) plus csrr, csrw, csrw
(about 7 to 9 slots = 36 clocks, plus 4 if a host RAM access steals the data port), under 64. The sigrok decode of 16 frames and the all-zero `late`
flags read back by check.py (STAT bits 7:4) agree.

## Hardware limits hit
- Receiver cannot be read atomically at tick spacings below about 24 clocks (above).
- Output latency of 4-5 clocks relative to BIT_CLK (above) puts a dead zone at 6 MHz.
- Data memory (256 words) is the whole budget: 128 transmit, 128 receive.
- Host link at 400 clocks per word is 5 times too slow to stream frames at the line rate.
- Program memory was not a limit (96 of 160 words).
