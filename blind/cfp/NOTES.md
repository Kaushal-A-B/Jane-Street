# cfp (CFP MSA management registers over MDIO, sigrok `cfp` on `mdio`) on Rotor/Pinwheel: notes

Verdict: **works** (host-sequenced, one mailbox word per bus phase; no real CFP module, a Python module model answers).
No new firmware: the unchanged `programs/sync2wire.pws` (86 words, thread 1, MDC = P1, MDIO = P8) is the MDIO master, as for the
earlier Clause-22 MDIO test (`test/test_buses.py`). There is no `firmware.pws`.

## What the decoder understands (read from pd.py)
`cfp` is stacked on `mdio` and looks only at its Python output. It handles only clause-45 READ and READ-INC frames
(writes and ADDRESS frames are skipped; for clause 22 the address is -1 so nothing is labelled). For the address the mdio layer tracks
(ADDRESS frame, then +1 after each READ-INC) it prints the register block (NVR 1..4, Vendor NVR 1/2, User NVR 1/2, Module VR 1,
MLG VR 1; any other address prints nothing). For address 0x8000 only it adds "Module identifier: <name>" from a table
(0x00 Unknown or unspecified, 0x0D QSFP+, 0x0E CFP, 0x11 CFP2, 0x12 CFP4, anything else Reserved). It does not decode any other register
(vendor name, alarms, DDM...). So the "register map" that matters for the labels is the address and, at 0x8000, the identifier;
the rest of the contents (vendor/part-number ASCII, a few placeholder words) are my choice and are checked only at the mdio layer
(the 16-bit data values of every read), not by cfp. I did not verify the CFP MSA register contents against the MSA text (not available
here); the block ranges are the ones in pd.py, which I also wrote down independently in check.py from my knowledge of the MSA layout and they agree.

## What check.py does
- Host: clause-45 frames (preamble 32 ones, ST=00, OP, PRTAD, DEVAD=1, TA, 16 bits) built from `sync2wire` commands (SEND 16, SEND 14, SEND 2,
  SEND 16; RECV 2 for TA, RECV 16 for the data).
- Module model on MDC/MDIO in a per-clock hook (PRTAD match, DEVAD 1; ADDRESS, WRITE, READ, READ-INC with post-increment; drives TA bit 2 = 0).
- Run 1 (CFP, module id 0x0E, PRTAD 3): READ-INC burst 0x8000..0x8003 (identifier labelled once, NVR 1 four times), 12-char vendor name
  burst, one READ in each of the other nine blocks, a READ-INC pair across a block boundary (0x807F -> 0x8080), three reads outside every block (nothing printed),
  WRITE of 0xBEEF to user NVR 0x8800 and of 1 to 0xA010 with read back, a part-number burst.
- Run 2 (CFP2 id 0x11, PRTAD 9): the identifier is changed on the model between reads (CFP2, CFP4, QSFP+, 0x00, 0x55 -> Reserved, CFP) and 13 reads spread over blocks.
- Two layers are compared exactly with lists built in check.py from the intended operations: `mdio` decode lines (every frame, including
  WRITE frames, the 16-bit data of every read, PRTAD and DEVAD) and `cfp` annotations (both classes, "register" and "decode").
  Results: run 1 40 mdio frames and 36 cfp annotations, run 2 19 frames and 25 annotations.
- Mutation shown: one data bit of a WRITE changed in transit (0xBEEF -> 0xBEEE) fails the check (the read back no longer returns 0xBEEF).

## Effort
About 12 tool calls for this folder (reading brief, decoders, examples; one check.py that passed on the first run; a mutation; timing sweep).

## Timing certificate
`python3 tools/pwasm.py programs/sync2wire.pws -D STEP_LO=17476 -D STEP_HI=4 --check --tick 60 --thread 1` prints CERTIFIED (late flag PROVEN, timed writes PROVEN;
the smallest margin is 12 clocks). Swept with `pwsim.step_defs(N)`: certified for tick 50 and above (49 rejected). The check runs at tick 60 (MDC = 500 kHz at 60 MHz;
`TICK=50` also passes, 600 kHz). The program is already in the repo, so the size is 86 words, not new.

## Limits
- MDC is at most 600 kHz certified (IEEE 802.3 allows up to 2.5 MHz; the engine's loop cannot go below a 50-clock half period at 60 MHz).
- The bits of one frame arrive in mailbox chunks of at most 16 bits, so MDC pauses (low) between chunks; the decoder samples on rising MDC edges, so it is legal and invisible to it.
  A 64-bit frame needs about 8 mailbox words. Reading 0x8000..0x80FF in a loop is therefore host-bound, not wire-bound.
- The first TA bit on a read is not driven by the module (pulled up to 1 on the bench) and the second is 0, as in clause 45.
- No real CFP module, no MDIO interrupt/ALARM/TX_DIS/MOD_ABS pins, no electrical levels (the management bus is 1.2 V on real CFP).
- cfp decoder quirks seen: it ignores `clause45` and the PRTAD/DEVAD, it labels only reads, and it never labels the registers' contents beyond 0x8000. "CFP NVR 4" has no description text in the decoder.
