# amulet_ascii: blind test notes

**Verdict: works** (host side of the Amulet ASCII protocol, real time at 115200 baud on a 60 MHz clock), with the limits below.

## What was built
- Firmware: **none written**. The existing `programs/uart_tx.pws` is reused unchanged (27 words). The Amulet ASCII protocol is
  plain 8N1 serial carrying command frames; the sigrok decoder `amulet_ascii` stacks on `uart`.
- `check.py` builds the frames (set byte `D5`, set word `D6`, set string `D7`, page change `A0 02 hh ll cs`, get requests
  `D0..D3`, `DD`, `DE`; nibbles as upper-case ASCII hex) and pushes every byte through the mailbox of thread 0. Expected values are
  computed in `check.py` only.
- Run 1 (115200 baud, real time at 60 MHz, tick 520.8 clocks): 9 commands, 69 bytes. Raw bytes seen by the plain uart decoder must
  equal the stream sent (no framing warnings), and `amulet_ascii` as shipped must decode exactly (command, address, value) for each,
  with no warning annotation (empty string, 0x00/0xFFFF/0xFF values, 14-char string included).
- Run 2: 38400 baud, other payloads, same judgement.
- Run 3: three page changes with checksum, decoded by a private patched copy of the decoder (see below) with "Checksum OK"; a frame
  with a corrupted checksum is flagged "Checksum error". Six get-variable requests are compared at the byte level only.
- Controls: flipping one bit of the stream on its way to the chip makes the check fail (shown by hand); mutated expectations differ.

## Timing certification
`python3 tools/pwasm.py programs/uart_tx.pws -D STEP_LO=32212 -D STEP_HI=0 --check --tick 520` -> CERTIFIED (late flag and timed
writes proven; 521 is accepted with a warning that 520 is the spacing the STEP gives). Also certified at ticks 64 and 24.

## Decoder problems found (sigrok, not the chip)
The shipped `amulet_ascii` decoder is only half finished:
- **Page change crashes it**: `self.page` is never created (AttributeError), `putf()` is called with two arguments, and
  `emit_cmd_end(Ann.PAGE)` passes a bare int. The exception ends the decode silently, so nothing after the first PAGE is decoded.
  Run 3 uses a private copy in a throw-away prefix with exactly those four call-shape fixes (each original text asserted to occur
  once first; the checksum logic is untouched).
- **Get requests (`D0..D4`, `DD`, `DE`, and the reply handlers)**: `handle_gbv` etc. call `emit_cmd_end` right after the command
  byte, so the address nibbles show as "Unknown command". This is a logic bug, not a crash, so it is NOT patched. These
  frames are verified at the byte level only (the uart decoder) and I do not claim an amulet_ascii decode for them.
- `handle_read` refers to an undefined name `pdata`; array commands (SBVA/SWVA, ...) refer to an undefined `stage`; drawing
  commands call an undefined `decode_coords`. I did not send those (SBVA/SWVA/LINE/RECT would not decode with this decoder).
- The harness strips trailing blanks from lines, so no payload string ends in a space.

## Hardware limits and caveats
- No limit hit. 115200 baud is 520.8 clocks per bit at 60 MHz; the program has about 500 clocks of margin per bit. Bytes inside a
  frame follow each other at one per mailbox write, with the stop bit stretched by up to ~30 clocks (0.06 bit), which a real UART
  receiver accepts. Amulet allows other bauds; the chip only needs a different STEP.
- Nothing here talks to a real Amulet module. The display's replies (`E0..`, ACK `F0`, NACK `F1`) are not modelled: the chip has
  no receive program in this test, and the decoder's reply handlers are unusable anyway. The 115200 default is from memory of the
  Amulet documentation, not verified here.
- Only the model (`tools/pwsim.py`) was run; I did not run the RTL replay.

## Effort
About 25 tool calls. Attempts: the first probes of the decoder showed which commands it can decode; the check failed first on a
blank-stripped line (empty string/space annotations), then on `self.page` missing while patching PAGE.
