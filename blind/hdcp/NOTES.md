# hdcp (HDCP register traffic over DDC, I2C address 0x3A) on Pinwheel: notes

Verdict: **works** (for what the decoder decodes: which HDCP register or message is accessed, plus RxStatus and Bstatus values). No new
firmware: the unchanged `programs/i2c_master.pws` (136 words, thread 3, SCL = P8, SDA = P9 open drain, tick 150 = 100 kHz SCL at 60 MHz)
is the I2C master, one mailbox word per bus event. sigrok `hdcp` stacked on `i2c` prints exactly the expected annotation for each of 39
transactions, with the expected span. No chip limit was hit.

Note on provenance: this decoder was not drawn at random; it was in a set the team had set aside earlier and was handed to this batch.

## What is and is not real
The receiver is a Python model of an HDCP port: offsets, auto-increment (Bksv, Ri', V'H, Bstatus), FIFO windows (KSV FIFO at 0x43,
Read_Message at 0x80 do not advance the pointer), RxStatus (10-bit length, READY 0x400, REAUTH_REQ 0x800), HDCP2Version, message flow
(AKE_Init -> AKE_Send_Cert, AKE_No_stored_km -> AKE_Send_H_prime, LC_Init -> LC_Send_L_prime, SKE_Send_Eks -> re-auth request). It does no
HDCP cryptography: no device keys, no real V', H', L' or certificate; those are SHA-1/SHA-256 stand-ins of what was written, so the bytes
are deterministic and checkable. The point is the bus traffic of the port, which is what the decoder sees. The Bksv/KSVs are valid KSVs (20 ones).

## What check.py does
- Two sinks, swapped between runs: A (HDCP 1.4 and 2.2 capable, Bstatus 2 devices depth 1 HDMI) and B (1.4 repeater, 5 devices depth 2, not
  HDMI, no HDCP 2.x).
- 39 transactions: HDCP 1.4 (read Bksv, Bcaps, write An, Aksv, Ainfo, read Ri' twice (changing), Bstatus, KSV FIFO, V'H0..H4, Pj'; for sink B
  also another Bksv/Bcaps/An/Aksv/Ri'/Bstatus/KSV FIFO/V'H0); HDCP 2.x on sink A (HDCP2Version = 0x04 -> "HDCP2", sink B -> "NOT HDCP2";
  Write_Message AKE_Init / AKE_No_stored_km (129 bytes) / LC_Init / SKE_Send_Eks; RxStatus polled not-ready then ready (length 522 and 33);
  Read_Message AKE_Send_Cert (all 522 bytes), AKE_Send_H_prime, LC_Send_L_prime; final RxStatus with REAUTH_REQ).
- Asserted: every byte read by the chip (firmware mailbox reply) equals what the check expects (Bksv constants, hash-derived stand-ins);
  the sink's own latched writes (An, Aksv, Ainfo, the four messages) equal what the host sent; the sigrok i2c layer (2129 packets) equals the
  operations sent; the hdcp layer equals the expected annotation list, one per transaction in order (text, e.g. "RxStatus, reauth True,
  ready False, length 0" or "1.4 Bstatus, 5 devices, depth 2, hdmi mode False"), and each annotation's sample span equals first START to
  last NACK (reads) or STOP (writes) of its transaction as sigrok's i2c layer shows; selecting only annotation classes 0x03 and 0x07
  returns only the AKE_Send_Cert and AKE_Send_H_prime reads (message id = annotation class). Mutation test: flipping a Bstatus bit in the
  model is caught.

## Decoder facts and quirks (read from pd.py)
- Needs address 0x3A. For reads the offset write must be followed by a repeated START (after a STOP + START the decoder has reset and the
  transaction yields nothing). Only offsets in its table are recognised (others print nothing and are not used here). The transaction is
  printed at its end (NACK of the last read byte, or STOP for writes), spanning from the first START.
- Most registers (Bksv, Ri', Aksv, An, V'H, KSV FIFO...) print only the register name: the key and nonce bytes are not decoded; they are
  verified on the i2c layer. Bstatus (device count, depth, HDMI mode), RxStatus (reauth, ready, length), HDCP2Version (bit 2) and message ids
  (Read_Message / Write_Message) are decoded from the data.
- sigrok's decoder works unpatched.

## Timing certificate
`python3 tools/pwasm.py programs/i2c_master.pws -D STEP_LO=46312 -D STEP_HI=1 --check --tick 150 --thread 3`: 136 words, late flag PROVEN,
timed writes PROVEN, CERTIFIED (one informational unproven hazard: mailbox-out-overwrite, avoided by the one-command-at-a-time host use).

## Effort and limits
About 22 tool calls. First run of the hdcp layer was clean once the annotation-class list used ":" instead of "," in the -A string and two
KSVs had their ones count fixed. Limits: one mailbox word per bus event (SCL idles low between bytes, legal I2C); a full 522-byte certificate
read takes about 2.8 M clocks (about 47 ms at 60 MHz); no real HDCP cryptography or key material; Python model, not a real display or repeater.
