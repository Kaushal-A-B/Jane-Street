# Qi (receiver -> transmitter) on Pinwheel: notes

Verdict: **works.** Nine packets (header types 0x01, 0x03, 0x04, 0x71, 0x02, 0x51, 0xE2, 0x85, 0xC4; 3 to 22 bytes each, 78
bytes in all) go in through the mailbox and sigrok's `qi` decoder returns exactly those bytes, with every checksum OK and no
start/parity/stop error, and the packet texts it prints (Signal Strength: 90, Received Power: 200, Identification ...) match.

## Files
- `firmware.pws`: 116 words of the 160 (thread 0, pin P0).
- `check.py`: `cd /srv/asic-comp/blind/qi && SIGROK_PREFIX=/tmp/sigrok/root python3 check.py` prints PASS (about 6 s).
  `QI_REALTIME=1` runs the same check at the real rate (60 MHz clock, tick 15000 clocks, 2 kbit/s; PASS in 4 min 25 s in the Python model).

## How it works
Differential bi-phase at 2 kbit/s: a transition at every bit boundary, one more in the middle for a 1. That is NRZI (0 toggles,
1 holds) at half-bit rate with the symbol pair (0, !bit), so the serial unit's NRZI mode at one tick = half a bit does the
line coding and the program only queues one 2-bit chunk per Qi bit (TXD = 0 for a 1, 2 for a 0, TXN = 2). The program:
reads the header from the mailbox, works out the message length from the header (the Qi table: 1; h/16; h/8-8; h/4-36) with
shifts and compares, reads that many message words into data memory while XOR-ing them, stores the checksum, then sends
PREAMBLE one-bits, and per byte: start 0, 8 data bits LSB first, odd parity (computed by xor folding), stop 1. After the last stop
bit it queues one more toggle (the decoder only finishes a bit when it sees the edge that ends it), waits for the transmitter
to go idle, keeps GAP ticks of silence (the decoder needs a pause longer than 1.25 bit times to end a packet) and stops the clock.
The NRZI start level is taken from the pin (`POUT`) before every packet, so the first preamble edge is a real edge.

The whole packet is buffered before the clock starts, so a slow host cannot open a gap inside a packet.

## Process
- Tool calls: about 20. Attempts: the firmware assembled and decoded on the first try; the failures were in check.py only
  (my error regex matched "Control Error" in a legitimate packet text; the expectation for the signed value of 0x85 is -123 in
  sigrok; extra "Stop bit" annotations in the filter).
- What was hard: nothing in the hardware. Reading the decoder for the exact edge rules (a bit is only emitted when the edge that ends
  it arrives, so a final edge is needed; a gap > 1.25 bit between packets) took the most thought.
- A bug in sigrok's decoder, not in the waveform: for header 0x81 (Extended Identification) `'%02x...' % self.packet[1:-1]` formats a
  list, which raises a TypeError, so that packet never completes in sigrok. The firmware sends it fine (the bytes appear in the
  decode) but the check does not use it. 0x85 (8 message bytes) is used for the 8-byte length class instead.
- Limits hit: none. Notes: 11 bits per byte and up to 27 message bytes fit the 256-word data memory easily; the timing check
  needs a tick of at least 128 clocks because the byte-framing path between two `sync`s is 32 instruction slots (the real tick is 15000
  clocks at 60 MHz, so that is not a restriction in practice). It is not a limit of real operation either: while the serial unit
  is busy the hardware does not set `late`.

## Timing certification
`python3 tools/pwasm.py blind/qi/firmware.pws -DSTEP_LO=1118 -DSTEP_HI=0 -DPREAMBLE=16 -DGAP=8 --check --tick 15000 -o out.hex`
-> CERTIFIED (late flag PROVEN), 116 words. Also certified at `--tick 128` (the smallest) and at 160, which is what the fast run
of check.py uses (STEP = 0x1999A). Below 128 it is rejected (the path with the parity computation needs 128 clocks).

The Qi side of the pins is only the demodulated data line. The actual coil load modulation, the 100-205 kHz power signal and the
charger's ASK reply are analogue and out of scope; no input pins are needed.
