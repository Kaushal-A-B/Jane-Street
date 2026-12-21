#!/usr/bin/env python3
"""SEGA Maple bus frames from Pinwheel firmware, decoded by sigrok's `maple_bus` decoder.

Run:  cd /srv/asic-comp/blind/maple_bus && SIGROK_PREFIX=/tmp/sigrok/root python3 check.py

Each frame is put into data memory by the host (one byte per word, in wire order: length, source, destination, command,
data), and the byte count goes in the mailbox. The firmware appends the XOR checksum and does all of the wire coding. The
expected decode (bytes per field, checksum, start/end patterns, no error annotation) is built here.
"""
import os
import sys
import re
from functools import reduce

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
os.environ.setdefault("SIGROK_PREFIX", "/tmp/sigrok/root")
from harness import Bench, step_defs  # noqa: E402

TICK = 25                   # clocks per wire step (the smallest tick that pwasm --check certifies)
RATE = 60_000_000           # real time at 60 MHz (the decoder has no timing rules)
FRAME = 32                  # where the firmware expects the frame in data memory

# frames in wire order as the decoder reads them: [length in words, source, destination, command, data...]
FRAMES = [
    [0x00, 0x00, 0x20, 0x01],                                                      # request device info, no data
    [0x02, 0x20, 0x00, 0x08, 0xDE, 0xAD, 0xBE, 0xEF, 0x00, 0xFF, 0x55, 0xAA],       # two data words
    [0x01, 0x00, 0x21, 0x09, 0x81, 0x7E, 0x3C, 0xC3],                               # one data word
    [0x05, 0x20, 0x00, 0x05] + [(i * 29 + 7) & 0xFF for i in range(20)],            # five data words
]


def xor(bs):
    return reduce(lambda x, y: x ^ y, bs, 0)


def run(frames, mutate=None):
    src = open(os.path.join(HERE, "firmware.pws")).read()
    b = Bench()
    b.own_pins({0: 0, 1: 0})
    b.load(0, src, step_defs(TICK))
    b.start(0b0001)
    b.run(400)
    for f in frames:
        assert len(f) == 4 * (f[0] + 1)
        for i, v in enumerate(f):
            b.ram_write(FRAME + i, v)
        b.send(0, len(f))
        assert b.recv(0, limit=4000) == 0
        b.run(10 * TICK)
    stat = b.stat()
    return b, stat


def main():
    b, stat = run(FRAMES)
    lines = b.decode([("uo", 0), ("uo", 1)], "maple_bus",
                     "maple_bus=start:end:start-with-crc:occupancy:reset:size:source:dest:command:data:checksum:"
                     "frame-error:checksum-error:size-error", rate=RATE)
    if os.environ.get("MAPLE_SHOW"):
        print("\n".join(lines[:60]))
    got = [l.split(": ", 1)[1] if ": " in l else l for l in lines]
    bad = [g for g in got if re.search(r"error|Error|^(FE|KE|LE|F error|K error|L error)", g)]
    assert not bad, f"sigrok reported errors: {bad[:5]}"

    # sigrok output -> frames: ("S"), field bytes, ("E")
    names = {"Size": 0, "SrcAP": 1, "DstAP": 2, "Cmd": 3}
    frames, cur, state = [], None, None
    for g in got:
        if g.startswith("Start pattern"):
            assert cur is None, "start pattern inside a frame"
            cur = []
        elif g.startswith("End pattern"):
            assert cur is not None, "end pattern without a start"
            frames.append(cur)
            cur = None
        elif ": " in g and g.split(": ")[0] in ("Size", "SrcAP", "DstAP", "Cmd", "Data", "Cksum"):
            assert cur is not None, f"byte outside a frame: {g}"
            cur.append((g.split(": ")[0], int(g.split(": ")[1], 16)))
        elif g.startswith(("Start pattern with CRC", "SDCKB occupancy", "RESET")):
            raise AssertionError(f"unexpected pattern {g}")
    assert cur is None, "frame without an end pattern"
    assert len(frames) == len(FRAMES), f"decoded {len(frames)} frames, sent {len(FRAMES)}"

    for k, (f, fr) in enumerate(zip(FRAMES, frames)):
        exp = [("Size", f[0]), ("SrcAP", f[1]), ("DstAP", f[2]), ("Cmd", f[3])] + [("Data", d) for d in f[4:]]
        exp.append(("Cksum", xor(f)))
        assert fr == exp, f"frame {k}: sent {exp}, sigrok decoded {fr}"
    assert (stat >> 4) & 1 == 0, "thread 0 reported a missed tick (late)"
    nb = sum(len(f) + 1 for f in FRAMES)
    print(f"decoded {len(frames)} frames, {nb} bytes (with checksums), no errors; late flag clear")
    for f in FRAMES:
        print("  ", " ".join("%02X" % x for x in f), "| cksum %02X" % xor(f))
    print("PASS")


if __name__ == "__main__":
    main()
