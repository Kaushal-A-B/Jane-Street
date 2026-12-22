# sdcard_sd (SD card, native SD bus) blind test

Verdict: **works, with limits.** The chip is an SD host on CLK + CMD + DAT0 (a 1-bit SD bus) with a real command/response
sequence, CRC-7 and CRC-16 made by the chip's CRC unit, and sigrok's `sdcard_sd` decodes it exactly. It is **not** a 4-bit bus and
**not** a 25 MHz bus: see "What is not real SD" for the numbers.

Files: `firmware.pws` (new, **160 of 160 words**, one thread), `check.py` (PASS in about 15 s), `fast/clkgen.pws` + `fast/fast.py`
(a separate speed probe, see below), this file. No existing program is reused by the main firmware; the probe reuses
`programs/stream_tx.pws` unchanged.
Effort: about 42 tool calls. (An earlier attempt was interrupted before writing any file; this is the second pass.)

## What sigrok's decoder does (read from pd.py) and what that means for the check
- `sdcard_sd` samples **only CMD, on rising CLK**. DAT0..DAT3 are declared (optional) but never read: **it decodes no data block and
  no CRC-16**, and it does not verify CRC-7 either. So the data blocks cannot be checked by sigrok; they are checked by the card model
  in check.py on the same pins (CRC-16 compared with `binascii.crc_hqx`). Everything on CMD is checked by sigrok.
- Decoder quirks found: after a command with no response (CMD0) its handler eats the next rising edge, so a command whose start bit
  follows on the very next edge loses it (bit 1 of the next frame decoded wrong at first); real SD needs 8 clocks there anyway, so the
  host sends `WAIT` (64 clocks) after every frame. CMD16 is missing from its dispatch list, so "Set the block length" is never printed
  (the argument is checked through the field decode). CMD7 is parsed as R6 (it is R1b). R2/R3 annotations carry no values (the
  check compares the raw bits). CMD10 is labelled as class 9.

## What is built
- Pins: CLK = P1 (push-pull), CMD = P8, DAT0 = P9 (bidirectional, output enable per pin). DAT1..DAT3 are not driven. One tick is half a
  CLK period; data changes when CLK falls, is read by the receiver when CLK rises. CLK idles low and is stopped between commands.
- Mailbox commands: `CMD` (index, response type, 32-bit argument in two words): the chip builds start/transmission bits, index,
  argument, **CRC-7 from the CRC unit** (poly 0x48 reflected, one bit per CRCIN write), end bit; releases CMD; counts the clocks until
  the card's start bit (up to 64); stores 48 or 136 response bits in data memory words 0xF0..; replies with the clock count.
  `WAIT` (64 clocks, CMD released). `BLOCK` (n words from data memory word 0): start bit, data, **CRC-16 from the CRC unit** (0x8408
  reflected), end bit on DAT0 with CMD released.
- Words are in wire order (first bit sent = bit 0, the convention of `stream_tx`): that removed a bit-reversal routine (needed 12
  words; there were none to spare). The host (check.py) reverses the index and argument fields.
- Trick that saved space: the same bit is put on P8 and P9 and the pin enables pick the driven one (CMD for frames, DAT0 for blocks),
  so one send loop serves both. A shared tail (CRC bits, end bit, release, response) serves both too.
- Not in the firmware, for lack of words: reading the card's CRC status token and busy on DAT0 (the card model sends them, the host
  runs `WAIT` to clock them out, the chip ignores them), a read path (CMD17/18 data), 4 data lines.

## What check.py asserts (expected values computed in check.py; the CRC-7 and CRC-16 references are bitwise implementations of its own, pinned to the SD spec's example frames: CMD0 0x95, CMD8 0x87, ACMD41 0x77, CMD17 0x55)
17 host commands, 16 card responses in one session: power-up clocks, CMD0, CMD8 (R7, echo 0x1AA), CMD55 + ACMD41 twice (R3, busy then
ready), CMD2 (R2, 136 bits), CMD3 (R6), CMD9 (R2), CMD7, CMD13 (R1), CMD16 = 32, CMD24, **32-byte block**, CMD13, CMD16 = 64, CMD24,
**64-byte block with different content**, CMD13.
1. sigrok decodes CMD/CLK as exactly this token sequence: all raw bits of all 33 tokens (1760 bits) equal the expected bits; the decoder's
   own fields (command index, argument, CRC, transmission bit) and command names (CMD / ACMD) equal the expected ones; R2 and R3 counts.
2. The chip's stored copy of every response in data memory equals what the card model drove (including the 136-bit R2 with its
   partial last word) and its reply word equals the clocks the card model waited (2, 3, 4, 5, 6, 8, 13).
3. The card model, sampling like a card, received every command with a good CRC-7, and the two blocks byte for byte with a good CRC-16.
4. `late` of thread 0 is 0, and every CLK period measured inside a command is exactly 2 x tick clocks.
Mutations that fail the check (run): `SD_MUTATE=cmd` (expected argument flipped, sigrok mismatch at bit 39), `resp` (expected stored
word flipped), `data` (expected block byte flipped). Card output delay after the rising edge 0, 1, 2, 3, 8, 20, 60: PASS. Tick 78 and
tick 150 (200 kHz): PASS.

## Speed and certification
- `python3 tools/pwasm.py blind/sdcard_sd/firmware.pws -DSTEP_LO=0 -DSTEP_HI=0 --check --tick N` certifies the timing for N = 78 and
  above (half period 78 clocks, **CLK 384.6 kHz**); N = 77 and below is rejected (the longest path between two ticks is 19 instructions
  after the end bit; at 74 the model also fails: the chip counts 14 clocks to a start bit the card put at 13). One informational hazard
  stays unproven: the reply write does not wait for the host to have read the previous reply; the check always reads it.
- So the clock is a software loop: the ID-mode range (100 to 400 kHz) is reachable, and 384.6 kHz is the ceiling of this firmware.

## What is not real SD, with numbers
1. **Bus width: 1 bit, not 4.** DAT1..DAT3 stay released. The pins would be there (CLK + CMD + DAT0..3 = 6 of the 8 + 7 usable pins), but
   the CRC unit holds one CRC state per thread and the card wants a CRC-16 on each data line. Four lines need four CRC passes plus a
   transposition of the four results into nibbles; my estimate is 40 or more words and the program memory is full. Not built, not tested.
   The sigrok decoder would not show it anyway (it ignores DAT0..3).
2. **Clock: 384.6 kHz at most, against 25 MHz (default speed): 65 times slower; 50 MHz (high speed): 130 times.** 60 MHz also cannot be
   divided into 25 MHz (2.4 clocks per period). UHS-I (up to 208 MHz, 1.8 V signalling) is out of the question for a 60 MHz chip with
   3.3 V pins. Data transfer at 384.6 kHz on one line is about 48 kbyte/s peak (less with the WAITs).
3. **Faster clocks with the serial unit (probe, `fast/`, command line only).** `clkgen.pws` makes CLK as Manchester ones from the
   transmitter (thread 1, no instruction per bit), `stream_tx.pws` (thread 0, unchanged) sends CMD0 frames the host built (CRC-7 by the
   host there, not by the chip, no response, no DAT0). Result, sigrok decoding two different CMD0 arguments, bits and arguments equal
   to expected, `late` 0: 2.5, 5, 7.5, 10, 15 and 20 MHz decode at every start phase tried (12, 12, 16, 12, 8, 6 phases); **25 MHz
   (half period 1.2 clocks) decodes at 0 of 4 phases.** I did not investigate why (two free-running tick generators on a 2.4-clock
   grid: the data edge can land on the clock edge; a shared phase source might fix it, untried). `clkgen.pws` is not certified by
   `pwasm --check` (the checker cannot prove serial-unit programs). What this probe does **not** show: receiving a response or DAT0 at
   those speeds. The chip's receiver cannot hand over word-aligned data much faster than 2.5 MHz bit rate (measured in the ac97 blind
   test, not re-measured here), and the full firmware's sampling loop stops at 384.6 kHz. So a full-speed SD host is not reachable;
   a command-only transmitter up to 20 MHz is.
4. **The clock stops between commands.** SD wants at least 8 clocks after a response before the next command (and cards use them to
   finish work); the host provides them with `WAIT` (64 clocks). Within a frame the clock never stops (all words are fetched before
   it starts).
5. **No CRC status and busy handling by the chip; no read path.** The block is sent and the chip clocks on only when the host says so.
6. **Block size.** Data memory is 256 words = 512 bytes in total and the response area takes words 0xF0..; so the largest block is 235
   words (470 bytes) and **a 512-byte block, which SDHC/SDXC cards require, does not fit.** I used an SDSC-style card model
   (CMD16 sets the block length) with blocks of 32 and 64 bytes. ACMD41 was sent with HCS = 0 for the same reason.
7. The card is a Python model written by me from the spec; no real card has met this chip, and CMD is driven push-pull with the bus
   levels resolved by the bench (as an SD host does). No electrical levels, no 1.8 V, no card detect or write protect.

## Hard / what went wrong on the way
- First version (MSB-first words, bit-reversal routine, status read, two copies of the receive loop) was 222 words; the memory is 160.
  Cut by wire-order words, a shared tail, one clock-cycle subroutine with the sample, no pad loop for the last response word.
- Bugs the check found: a stale high bit in the last (partial) response word (0x111 against 0x11); the decoder losing the start bit
  after CMD0 (needs the WAITs); the first version of my "Transmission" expectation (R2 and R3 print one too).
- Timing: the certifier showed the path from the end bit to the first response clock was 78 clocks against 76 allowed at tick 80;
  moving the response-type shift earlier fixed it, and the NCR computation moved out of the end of the receive loop.
- Not replayed on the RTL: cocotb is not installed in this environment. `BLIND_DUMP=prefix python3 check.py` writes the dumps for the
  maintainers' replay (the card model is a hook, so the recorded inputs include it).

## Verdict
Works with limits: SD host, 1-bit bus, CLK up to 384.6 kHz (ID-mode speed), real init sequence and CMD24 writes of 32 and 64 bytes with
chip-made CRC-7 and CRC-16, sigrok-verified on CMD (and card-model-verified on DAT0, because the decoder ignores DAT). Not reachable:
4-bit bus in this firmware, 25 MHz or faster with responses, 512-byte blocks, reading data, chip-side CRC status.
