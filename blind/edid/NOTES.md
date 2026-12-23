# edid (display EDID read over DDC, I2C address 0x50) on Pinwheel: notes

Verdict: **works.** No new firmware: the unchanged `programs/i2c_master.pws` (136 words, thread 3, SCL = P8, SDA = P9 open drain, tick 150 =
100 kHz SCL at 60 MHz, the DDC limit) is the I2C master, sequenced from `check.py` with one mailbox word per bus event (START / WRITE /
READ+ACK / READ+NACK / STOP). sigrok `edid` stacked on `i2c` decodes every byte of three different EDIDs, four 128-byte blocks, exactly as
expected. No chip limit was hit.

Note on provenance: this decoder was not drawn at random; it was in a set the team had set aside earlier and was handed to this batch.

## What check.py does
- The display is a Python model of an I2C ROM at 0x50 (offset byte, then sequential read with auto-increment, writes ignored) on the bus in
  a per-clock hook, wired-AND resolved. It holds a 256-byte ROM so the extension block can be read at offset 128.
- Three displays are connected one after another (content swapped between them), each read the standard DDC way: START, 0x50+W, offset,
  repeated START, 0x50+R, 128 bytes (last NACKed), STOP:
  1. digital 24" monitor, DEL, one block: preferred 1920x1080 DTD (148.50 MHz), range-limits, name, serial-number descriptors, established
     and standard timings, DPMS/sRGB/preferred flags, chromaticity;
  2. analog 17" monitor, ACR, EDID 1.3 with a CEA-861 extension (offset 128): two DTDs (SXGA, 720p), name, text descriptor; extension has
     video, audio (LPCM 2ch 32/44/48 kHz), vendor-specific (HDMI OUI, physical address 1.0.0.0), speaker-allocation data blocks and an
     interlaced 480i DTD; analog input flags (blank-to-black, separate syncs);
  3. another single block, LGD (different serial, date, modes, DTD, descriptors).
- Each EDID is a parameter dict. `enc_base()`/`enc_ext()` build the ROM bytes (checksum fixed), and `exp_base()`/`exp_ext()` independently
  build the annotation texts sigrok must print from the dict (never from the firmware or from the bytes). The span (sample range) of each
  expected annotation is computed from the i2c layer's data-byte positions, so the check also asserts which bytes each annotation covers.
- Asserted: what the chip read over the pins equals the ROM (per byte, by the firmware's mailbox reply); the i2c layer sigrok decodes
  (1068 packets) equals the transactions sent; the `edid` decoder's 164 field and 49 section annotations (text and span, as multisets)
  equal the expected ones. Mutation test: expecting a different sync offset in one DTD makes the check fail (shown with the exact diff).

## Decoder facts and quirks (read from pd.py)
- Needs ADDRESS WRITE 0x50 + offset byte, then ADDRESS READ 0x50 and data bytes; waits for the 8-byte header. The extension block is only
  decoded after an offset write of 128 (it is how the decoder knows it is block 1).
- Bugs in the decoder, worked around not hidden: (1) chromaticity green and white drop their two low bits (the shifts `>> 6` / `>> 4` are on
  already-masked bits), so I chose 10-bit green and white values whose two low bits are zero; red and blue use low bits and are decoded right.
  (2) "Preferred timing descriptor" for the first DTD of an extension block depends on the preferred-timing flag of the last base block read
  (state carried over); the expectation models that (display 2's base block has the flag clear, so its extension DTD is "Detailed").
  (3) The ADDRESS READ packet (section "EDID" / "Extension: 1") ends at the start of the ACK annotation. (4) The data block code is spelled
  "Speacker Allocation Data Block" (kept as printed). No pnpids.txt is installed, so the vendor is printed as its three letters.
- sigrok's decoder works unpatched.

## Timing certificate
`python3 tools/pwasm.py programs/i2c_master.pws -D STEP_LO=46312 -D STEP_HI=1 --check --tick 150 --thread 3`: 136 words, late flag PROVEN,
timed writes PROVEN, CERTIFIED (one informational unproven hazard: mailbox-out-overwrite, which the host's one-command-at-a-time use avoids).

## Effort and limits
About 22 tool calls. Hard part: the expected-annotation builder (about 150 lines, one clause per decoder branch) and the span rule for the
address packet; the i2c layer matched on the first run except for annotation order (Write before Address write). Limits of the approach: one
mailbox word per bus event, so SCL idles low between bytes (legal I2C, but a 128-byte read takes about 11.5 ms of SCL time at 100 kHz plus the idle
gaps); no E-DDC segment pointer (0x30) tested, a single 256-byte window is read with offsets 0 and 128; the display is a Python model, not a real monitor.
