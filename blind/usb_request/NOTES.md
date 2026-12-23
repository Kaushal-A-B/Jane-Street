# usb_request (sigrok `usb_request` on `usb_packet` on `usb_signalling`, low speed) on Rotor (Pinwheel): notes

Verdict: **works with limits**. sigrok prints 9 control requests (6 with a data stage in, 2 with a data stage out, 1 with no data) exactly as expected,
and the usb_packet layer shows all 99 packets exactly as expected (SETUP/IN/OUT tokens, DATA0/DATA1, ACK, CRC5 and CRC16 verified by the decoder).

## What was done
- New firmware `firmware.pws`, **132 words** of 160. `programs/usb_tx.pws` sends one fixed SETUP+DATA0 pair, so it cannot do a control transfer. The new program
  is a mailbox-driven USB packet sender: word 1 = full PID byte (kind from its low bits), then token (address | ep << 7, CRC5 by the CRC unit),
  data (byte count, then the bytes, 0 to 64, odd lengths work, CRC16 by the CRC unit, zero length works) or handshake. It reads the whole packet into data
  memory first so the packet leaves gapless, sends SYNC/PID/fields/CRC with NRZI, stuffing and SE0 SE0 J from the serial unit, then replies with one mailbox word.
  The EOP, `put` and CRC set-up are taken from `usb_tx.pws`.
- `check.py`: the chip is the USB host at 1.5 Mbit/s (tick 40 at 60 MHz, real time). A Python **device model sits on the pins**: the bus is resolved per clock
  (chip drive when its output enable is on, otherwise the device, idle J), the device samples D+/D- at bit centres, undoes NRZI and stuffing, checks PID, CRC5 and CRC16,
  and answers from what it decoded: ACK after SETUP+DATA0, DATA0/DATA1 chunks of 8 bytes on IN, zero-length DATA1 status, ACK after OUT data, SET_ADDRESS taking effect
  after its status stage (tokens to address 0 are ignored afterwards). If the chip's packets are wrong the device stays silent and the run fails.
- Enumeration-like scenario: GET_DESCRIPTOR device (8 bytes, addr 0), SET_ADDRESS 5, GET_DESCRIPTOR device (18 bytes: 8+8+2), GET_DESCRIPTOR configuration (34 bytes: 8+8+8+8+2),
  GET_DESCRIPTOR string 1 (host asks 255, device sends 12 = 8+4, short packet), SET_CONFIGURATION 1, SET_REPORT (class, 1 byte out), a vendor request with 11 bytes
  out (8+3, DATA1 then DATA0, includes 0xFF runs that need stuffing), GET_STATUS.
- Checks: the packets the device decoded from the pins equal exactly the host's list; the device's final state (address, configuration, report, vendor bytes) matches;
  `usb_request` output equals `SETUP in|out: [ <8 setup bytes> ][ <data> ] : ACK` lines computed from the requests and the descriptor tables in check.py;
  `usb_packet` packet row equals the full packet list; no `ERR` lines; late flag clear. Mutation: a one-bit change in the firmware's CRC5 makes the device report a CRC5 error and the check fails.

## Limits and honest points
- **sigrok's usb_request does not print request names** (GET_DESCRIPTOR etc.); it prints the raw SETUP bytes and data in hex. The names in check.py's output are mine.
- The chip does not receive in this firmware: the host sequencing (next token, ACK, when a data stage ends) is in Python, using the packets the device model sent (the model's own
  log, not a firmware-side reception). `programs/usb_rx.pws` on a second thread could receive device packets, but each packet it reports is 5 mailbox words and it would also see the host's
  own packets; not done.
- Low speed only (1.5 Mbit/s), no PRE, no SOF generation, no reset or suspend signalling, no NAK/STALL/retry logic, one control endpoint; data up to 64 bytes per packet (low speed uses 8).
  The device model is mine; no real device.
- Timing: runtime check passes with late = 0 at tick 40 (real), and also at 112, 32, 28; fails at 24 (device sees a partial byte: the gaps between chunks).
  **The static certifier does not certify tick 40**: `python3 tools/pwasm.py blind/usb_request/firmware.pws -D STEP_LO=1 -D STEP_HI=1 --check --tick N` says CERTIFIED for N >= 112 and REJECTED
  at 108 and below (the `put` loop with CRC set-up needs 112 clocks); the existing `usb_tx.pws` is rejected at 40 the same way (its documented certified tick is 108). This is the known conservatism with the serial unit:
  hardware does not set `late` while the transmitter is busy, and the certifier does not use that. So timing at the real 1.5 Mbit/s rate is shown by running, not by proof.
- sigrok decoders needed no patch. The usb_signalling decoder at low speed needs the sample rate to be 1.5 Mbit/s times the clocks per bit (so `rate = 1_500_000 * TICK`).

## Effort
About 22 tool calls for this protocol (shared session). The firmware and check.py passed on the first full run (the only mistakes were an indentation slip while tidying and the sample rate when testing other ticks).
