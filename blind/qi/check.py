#!/usr/bin/env python3
"""Qi receiver->transmitter packets from Pinwheel firmware, decoded by sigrok's `qi` decoder.

Run:  cd /srv/asic-comp/blind/qi && SIGROK_PREFIX=/tmp/sigrok/root python3 check.py
      QI_REALTIME=1 ...   runs at real speed (60 MHz clock, 2 kbit/s: 15000 clocks per tick)

The payloads go to the chip through the thread mailbox (header, then message bytes); the firmware adds
parity, checksum, preamble and the differential bi-phase coding. The expected decode (bytes, checksum
and, for the packet types sigrok knows, the text) is built here, independently of the firmware.
"""
import os
import sys
import re
from functools import reduce

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
os.environ.setdefault("SIGROK_PREFIX", "/tmp/sigrok/root")
from harness import Bench, step_defs  # noqa: E402

REALTIME = os.environ.get("QI_REALTIME") == "1"
TICK = 15000 if REALTIME else 160          # clocks per half bit
BIT = 2 * TICK
RATE = 2000 * BIT                          # samples per second so that a bit is 500 us
PREAMBLE = 16
GAP = 8


def pkt_len(h):
    """Number of message bytes for a header (Qi spec table), written independently of the firmware."""
    for lo, hi, base, div in ((0x00, 0x1F, 1, 32), (0x20, 0x7F, 2, 16), (0x80, 0xDF, 8, 8), (0xE0, 0xFF, 20, 4)):
        if lo <= h <= hi:
            return base + (h - lo) // div
    raise ValueError(h)


# (header, message bytes, text sigrok should print or None)
PACKETS = [
    (0x01, [0x5A], "Signal Strength: 90"),
    (0x03, [0x85], "Control Error: -123"),                   # 0x85 as a signed byte
    (0x04, [0xC8], "Received Power: 200"),
    (0x71, [0x12, 0x34, 0x56, 0x80 | 0x1A, 0xBC, 0xDE, 0xF0],
     "Identification: Version = 1.2, Manufacturer = 3456, Device = 1abcdef0"),
    (0x02, [0x01], "End Power Transfer: Charge Complete"),
    (0x51, [0x0A, 0x00, 0x83, 0x2C, 0x00], None),            # configuration (decoder's own formatting)
    (0xE2, list(range(0xA0, 0xA0 + 20)), "Proprietary"),     # 22-byte packet, tests the long-header path
    # (header 0x81, extended identification, is not used: sigrok's decoder raises a TypeError formatting it,
    #  '%02x...' % <list>, so it never completes the packet. A decoder bug, not a waveform problem.)
    (0x85, [0xFF, 0x00, 0xA5, 0x5A, 0x01, 0x80, 0x7F, 0xF3], "Proprietary"),   # 8 message bytes
    (0xC4, [(i * 37 + 11) & 0xFF for i in range(16)], "Proprietary"),
]


def main():
    src = open(os.path.join(HERE, "firmware.pws")).read()
    b = Bench()
    d = step_defs(TICK)
    d.update(PREAMBLE=PREAMBLE, GAP=GAP)
    b.own_pins({0: 0})
    b.load(0, src, d)
    b.start(0b0001)
    b.run(300)

    spans = []                               # (first cycle, last cycle) per packet
    for h, msg, _ in PACKETS:
        assert len(msg) == pkt_len(h)
        t0 = b.cycle
        b.send(0, h)
        for m in msg:
            b.send(0, m)
        nbits = PREAMBLE + 11 * (len(msg) + 2)
        b.run((nbits + GAP + 8) * BIT + 40 * TICK // 4)
        spans.append((t0, b.cycle))
    b.run(10 * BIT)

    lines = b.decode([("uo", 0)], "qi:qi=0",
                     "qi=bytes-data:bytes-errors:packets-data:packets-checksum-ok:packets-checksum-err",
                     rate=RATE)
    # no framing errors of any kind, every checksum ok
    errs = [l for l in lines if re.search(r"(Start|Parity|Stop|Checksum) err|Checksum error|: (SE|PE|ERR)$", l)]
    assert not errs, f"sigrok reported errors: {errs[:5]}"
    got = [l.split(": ", 1)[1] if ": " in l else l for l in lines]

    # expected annotation sequence per packet: bytes in hex, packet text, checksum ok. sigrok's annotation
    # order is by end sample, so read the decoded bytes into packets by their checksum markers.
    pk_bytes, pk_text, cur = [], [], []
    for g in got:
        if re.fullmatch(r"[0-9a-f]{2}", g):
            cur.append(int(g, 16))
        elif g in ("Checksum OK", "OK"):
            pk_bytes.append(cur)
            cur = []
        elif g in ("Start bit", "Start", "S", "Parity bit", "Parity", "P"):
            pass
        elif not g.startswith("Checksum") and g not in ("ERR",):
            pk_text.append(g)
    assert not cur, f"bytes without a packet end: {cur}"

    exp_bytes = []
    for h, msg, _ in PACKETS:
        chk = reduce(lambda x, y: x ^ y, [h] + msg)
        exp_bytes.append([h] + msg + [chk])
    assert len(pk_bytes) == len(exp_bytes), f"decoded {len(pk_bytes)} packets, sent {len(exp_bytes)}"
    for i, (e, g) in enumerate(zip(exp_bytes, pk_bytes)):
        assert e == g, f"packet {i}: sent {e}, sigrok decoded {g}"
    # the packet-level texts that sigrok produces from these bytes
    for (h, msg, text), _ in zip(PACKETS, exp_bytes):
        if text is not None:
            assert text in pk_text, f"expected sigrok text {text!r} for header {h:#x}; got {pk_text}"
    assert len(pk_text) == len(PACKETS), pk_text
    print(f"decoded {len(pk_bytes)} packets, {sum(len(p) for p in pk_bytes)} bytes, all checksums OK")
    for p, t in zip(pk_bytes, pk_text):
        print("  ", " ".join("%02x" % x for x in p)[:60], "->", t[:70])
    print("PASS")


if __name__ == "__main__":
    main()
