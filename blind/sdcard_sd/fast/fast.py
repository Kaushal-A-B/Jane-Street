#!/usr/bin/env python3
"""Probe: how fast can the chip's serial unit clock an SD CMD line? CLK from clkgen.pws (thread 1, Manchester ones on P1),
CMD from the existing stream_tx.pws (thread 0, P0, unchanged), CMD0 frames (no response, so the decoder needs no card) built by the
host, decoded by sigrok sdcard_sd. Prints which CLK frequencies decode. Not part of check.py."""
import os, sys
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(HERE, ".."))
from harness import Bench, step_defs, ROOT
import check as C

def run(t, phase, args):
    b = Bench()
    b.own_pins({0: 0, 1: 1})
    b.load(0, open(os.path.join(ROOT, "programs", "stream_tx.pws")).read(), step_defs(2 * t))
    b.load(1, open(os.path.join(HERE, "clkgen.pws")).read(), step_defs(t), base=60)
    b.start(0b0011)
    b.run(300)
    b.send(1, 1)                                  # start the clock
    b.run(400 + phase)
    bits = []
    for a in args:
        bits += [1] * 32 + C.host_frame(0, a) + [1] * 32
    chunks = [sum(bits[16 * k + i] << i for i in range(16) if 16 * k + i < len(bits)) for k in range((len(bits) + 15) // 16)]
    for k, w in enumerate(chunks):
        b.ram_write(k, w)
    b.send(0, len(chunks)); b.send(0, len(bits) - 16 * (len(chunks) - 1))
    assert b.recv(0, limit=4000) == 0
    b.run(400)
    late = (b.stat() >> 4) & 0xF
    lines = b.decode([("uo", 0), ("uo", 1), ("one", 0), ("one", 0), ("one", 0), ("one", 0)],
                     "sdcard_sd:cmd=0:clk=1:dat0=2:dat1=3:dat2=4:dat3=5", "sdcard_sd=bits:field-arg:field-crc:cmd0", rate=60_000_000)
    got = C.parse(lines)
    gb = [int(x) for _, _, x in got if x in "01" and len(x) == 1]
    want = [x for a in args for x in C.host_frame(0, a)]
    args_ok = [x for _, _, x in got if x.startswith("Argument: 0x")] == ["Argument: 0x%08x" % a for a in args]
    return gb == want and args_ok, late

if __name__ == "__main__":
    args = [0x00000000, 0xDEADBEEF]
    for t in [float(x) if '.' in x else int(x) for x in sys.argv[1:]] or [3, 4, 6, 12]:
        res = [(ph, run(t, ph, args)) for ph in range(0, int(4 * t), max(1, int(t // 3)))]
        ok = [ph for ph, (g, l) in res if g]
        print("CLK %.2f MHz (half period %g clocks, CMD bit %g clocks): decodes at %d of %d start phases; late flags %s" % (
            60 / (2 * t), t, 2 * t, len(ok), len(res), sorted(set(l for _, (g, l) in res))))
