# arm_tpiu (sigrok `arm_tpiu`, TPIU formatter frames, stacked on `uart`)

Verdict: **works with limits.** The chip plays the SWO pin as a UART byte stream; the limits are below.
No new firmware: the generic `programs/stream_tx.pws` is reused unchanged (46 words). The chip does not know TPIU; the host builds the
frames (`swo_common.py`), writes the UART bit stream into the data memory as 16-bit chunks and starts the player with two mailbox words.
Because the firmware is only a bit player, "the chip speaks TPIU" means "the chip's pin timing and data path carry a host-built TPIU stream".

## What the decoder needs (read from pd.py)
Input is `uart` (DATA items), stacked as `uart:rx=0:baudrate=B,arm_tpiu[:stream=N][:sync_offset=K]`. Bytes are collected into 16-byte frames;
a gap between bytes longer than one byte duration (8 bit times, the span of the data bits) throws the partial frame away; `FF FF FF 7F` resets
framing at any point. Even bytes 0..14: bit 0 set = ID change (id = byte >> 1), clear = data with bit 0 restored from byte 15; odd bytes are data;
byte 15's bit k belongs to even byte 2k: for data it is the stripped bit 0, for an ID byte it means "applies after the next data byte" (delayed).
It annotates only the bytes of the selected source (`stream`, default 1) and "Stream N" for each stretch of a source, and passes the bytes of that
source on as PYTHON output (that is what `arm_itm` stacks on).

## What check.py does
`cd /srv/asic-comp/blind/arm_tpiu && SIGROK_PREFIX=/tmp/sigrok/root python3 check.py` prints PASS (about 7 s).
- Four plays on the pin, each followed by 260 bit times idle: (1) two groups of frames, each after a TPIU sync word: source 1 carries ITM bytes (including
  odd values, so the stripped bit 0 and aux byte are exercised), source 2 carries other bytes, with immediate and delayed ID changes and ID 0 padding;
  (2) a frame cut after 9 bytes (must produce nothing); (3), (4) more frames. 84 bytes of source 1, 20 of source 2.
- Decoded with `stream=1` and `stream=2`: every data annotation (text and exact start/end sample, derived from the first start-bit edge on the pins
  recorded by the bench) must equal the bytes the host put into that source; every "Stream N" annotation (15 of them: text and span) must equal what the
  host's framer recorded. Wrong option -> mismatch (shown by `--selftest`).
- Separate capture with 5 junk bytes before the first frame: `sync_offset=6` decodes both sources exactly; without it the result differs (control).
- All of the above at 5 Mbaud (12 clocks per bit), 10 Mbaud (6 clocks) and 1 Mbaud (60 clocks) on the 60 MHz clock; the late flag is read and must be 0.
- `python3 check.py --selftest`: a bit flipped in the data memory, and a wrong `stream` option, are both caught.

## Decoder behaviour found (the decoder is the spec here)
- `sync_offset=K` skips K-1 bytes (the counter is incremented before the test), not K.
- Only the 4-byte full sync `FF FF FF 7F` is recognised; the half-word sync `7F FF` is not.
- A source's stretch is annotated only when the stream changes away from it, so the last stretch of a capture is not annotated unless an ID 0 (padding)
  closes it; the host always closes with ID 0.
- A delayed ID change in byte 14 would use `buf[15]` (the aux byte) as a data byte's end time; the host never places one there.
- The decoder prints `SyntaxWarning: invalid escape sequence` from `arm_itm` at load (Python 3.12 regex strings); harmless.

## Limits, honest
- It is a UART-mode SWO (NRZ), which is what the decoder reads. Manchester SWO and the parallel trace port are not played or decoded here.
- The chip's whole play must fit the 256-word data memory: 4096 bits = 409 UART bytes per play (largest here: 88 bytes); longer traces would need several
  plays with a pause between them, and the decoders reset on such a pause. The player has no gaps while a play runs; there are none inside frames.
- Bit rate = tick rate; ticks of 6 clocks and up work (10 Mbaud on a 60 MHz clock). No claim about the real target's SWO clock tolerance.
- No real Cortex-M, no objdump (the ITM decoder's location/function annotations need an ELF and are not exercised).

## Timing certification
`python3 tools/pwasm.py programs/stream_tx.pws -D STEP_LO=.. -D STEP_HI=.. --check --tick 12` **rejects** (same as for ook, ook_vis, ook_oregon, which use the same
program): "late flag: UNBOUNDED ... loop without sync after 0x21 full+8", plus one unproven mailbox-overwrite hazard; the tool notes that this may be conservative for
a program that uses the serial unit. Timing is shown by running only: the bench's `late` flag is 0 and sigrok decodes exact sample spans at 6, 12 and 60
clocks per bit. Not certified.

## Effort
About 18 tool calls. Attempts: (1) a probe of one short sequence to see what uart/arm_tpiu/arm_itm print (byte span = the 8 data bits, which sets the
gap tolerance); (2) first framer put padding data in an odd slot, so stream 2 showed stray 0x00 bytes; fixed by closing the stream with a delayed ID 0
after the last item; (3) full check passed, selftest, notes.
Shared code: `swo_common.py` is also used by `blind/arm_itm/check.py`.
