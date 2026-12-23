# arm_etmv3 (sigrok `arm_etmv3`, ARM ETMv3 instruction-trace packets, on `uart`, optionally behind `arm_tpiu`)

Verdict: **works with limits.** No new firmware: the generic `programs/stream_tx.pws` is reused unchanged (46 words). The chip is a bit player here: the host builds
ETMv3 packets (and TPIU frames in one scenario), writes the UART bit stream to the data memory and starts the player with two mailbox words. The chip does not know
ETM. "Works" means: the pin timing and data path carry a host-built trace, and sigrok decodes exactly the packets that were sent. The limits are mostly the decoder's own
(it implements only part of ETMv3), see below.

## What the decoder handles (read from pd.py)
`inputs = ['uart']`: it stacks directly on `uart` (raw trace bytes) or on `arm_tpiu` (whose PYTHON output emulates uart; `arm_tpiu:stream=N` selects the trace source).
Packets by first byte: a-sync (`00 00 00 00 80`, "Synchronization"), I-sync (`08` or `70`+cycle-count varint; info byte; 4-byte LE address, bit 0 = Thumb; no context-ID bytes:
the decoder hard-codes context-ID size 0), branch address (bit 0 set; 1..5 bytes, compressed against the last branch address; state change and exception info in the
5-byte form, or in the "alternative" encoding the top bit of the last address byte of any 2+ byte packet), P-headers (format 1 = E/N atoms 1..15 E + 0/1 N, format 2 = two atoms),
exception entry `7E` / exit `76`, trigger `0C`. Everything else (cycle count 04, timestamp, context ID 6E, data packets, ooo, ignore, value-not-traced, ...) gets
only `Unhandled <type>: <first byte>` and the following bytes of such a multi-byte packet would be decoded as new packets, so they are not usable in a real stream.
Without an ELF file the PC annotations step +2 (Thumb) / +4 (ARM) per atom, E or N alike. A gap of more than 16 byte durations between bytes drops a half-received packet.

## What check.py does
`cd /srv/asic-comp/blind/arm_etmv3 && SIGROK_PREFIX=/tmp/sigrok/root python3 check.py` prints PASS (about 6 s). Three scenarios, six runs, 288 annotations; the check compares text and the
exact start/end sample of every annotation, in order (all classes at once) and then per annotation class (trace, branch, exception, execution, pc). Expected values come from
`model()`, written from the packet fields (target address, state, exception number, atoms, reason ...), not from the bytes and never from the firmware.
- s1, Thumb, default (alternative) branch encoding, **through TPIU** (source 16, with 3 bytes of source 2 mixed in after every third packet; `uart,arm_tpiu:stream=16,arm_etmv3`),
  two plays: a-sync; I-sync (tracing enabled, after overflow, periodic with the predicted PC); branch addresses of **1, 2, 3, 4 and 5 bytes**; P-headers of both formats (E, E+N,
  15E, two-atom E/S combinations); branches with exception info (SysTick, IRQ3 + cancel, SVC + non-secure + AltISA + resume, IRQ1 + non-secure in the 5-byte form); exception entry/exit; trigger.
- s2, ARM state, **original** branch encoding (`branch_enc=original`), raw UART (no TPIU): ARM word-aligned branches of 1, 2, 3, 4 bytes; a 5-byte ARM->Thumb branch ("to thumb state");
  a 5-byte branch with a 2-byte exception info (PendSV, resume 4); a 5-byte NMI branch; Thumb branches of 1 and 2 bytes.
- s3, raw UART: I-sync with cycle count 0x70 (cycle counts 5, 300, 70000 = 1, 2, 3 bytes), all four reasons, the decoder's "WARN: Unexpected PC change" for a periodic I-sync whose PC does
  not match the traced PC, and four one-byte packets the decoder only names (ignore, value-not-traced, data-suppressed, store-failed).
- Runs: s1 at 12 and 6 clocks per bit (5 and 10 Mbaud on the 60 MHz clock), s2 at 12 and 60 (1 Mbaud), s3 at 12 and 6. The late flag is read and must be 0.
- `python3 check.py --selftest`: a flipped bit in the data memory, and a packet missing in the model, are both caught.
- The tail of check.py asserts two documented decoder quirks (below) so they are not silent; they are not part of the PASS claim.

## Decoder quirks found (the decoder is the spec here; the host avoids them in the main scenarios)
- A 5-byte branch **to ARM state** prints a 33-bit address (`0x100008040` for 0x00008040): the state marker bit 31 of the varint is not masked before the shift. Thumb 5-byte branches and
  all 1..4-byte ARM branches are exact. Main scenarios enter ARM state only by I-sync.
- With two exception bytes the low two bits of the "resume" field leak into the exception number (SVC with resume 9 prints "IRQ126"); resume values 0, 4, 8, 12 decode right, which is all the main scenarios use.
  Exception numbers above 15 (the second normal exception byte) are not exercised: the decoder's formula for those bits looks wrong, and the host would have no reference to check against.
- In the alternative encoding a 1-byte branch treats address bit 6 as "unknown" and ORs it with the previous address, so the host only sends 1-byte branches when bit 6 equals the previous branch's.
- Not exercised: context ID, timestamp, cycle-count packets, data trace, out-of-order, Jazelle, hypervisor/LSIP I-sync (decoder warns "not implemented"), 5-byte cycle counts, ELF/objdump annotations (no ARM binary).
- The decoder prints `SyntaxWarning: invalid escape sequence` at load (Python 3.12 regex strings); harmless.

## Limits, honest
- UART-mode (NRZ) trace pin only; a real ETM sits behind the TPIU formatter on a trace port; here that is the same TPIU framing and UART mode as blind/arm_tpiu. No parallel trace port, no Manchester SWO.
- A play must fit the 256-word data memory (409 UART bytes, 6 plays here each far smaller); between plays the line idles 260 bit times and the decoder resets.
- The "trace" is host-built: not an ETM of a CPU, no real instruction stream. The check shows the chip's pin timing and data path are right for the decoder, not that the chip emulates a CoreSight macrocell.
- Bit rate = tick rate; ticks of 6 clocks and up work.

## Timing certification
`python3 tools/pwasm.py programs/stream_tx.pws -D STEP_LO=12 -D STEP_HI=0 --check --tick 12` **rejects** (same as for arm_tpiu, ook, ook_vis): "timing not proven", one unproven
mailbox-overwrite hazard; the tool notes the rejection may be conservative for a program that uses the serial unit. Timing is shown by running only (late flag 0, exact sample spans at 6, 12, 60 clocks per bit). Not certified.

## Effort
About 17 tool calls. Attempts: (1) read brief, pd.py, the arm_tpiu/arm_itm files; (2) wrote encoders, model and check in one go; first run failed on an arrangement of mine (a branch not compressible after an
earlier test change), then on the sigrok output's number after the decoder name being the instance, not the annotation class (classes are found by the per-class runs instead); then the resume-bit leak above
(SVC decoded as IRQ126), fixed by using resume values the decoder gets right and documenting the quirk; (3) selftest, timing check, notes.
Shared code: imports `../arm_tpiu/swo_common.py` (Play, frame_items, play_all, sigrok, byte_span), unmodified.
