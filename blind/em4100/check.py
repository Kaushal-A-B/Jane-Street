#!/usr/bin/env python3
"""EM4100 check: the existing generic programs/stream_tx.pws (unchanged, no new firmware) plays a bit stream that the
host builds in data memory; sigrok's `em4100` decoder (independent code) must decode exactly the tags that were sent.

The host builds, for each tag, the 64-bit EM4100 frame (9 header ones, ten 4-bit nibbles each followed by an even row
parity bit, four even column parity bits, stop bit 0) and expands every bit into two half-bit levels (Manchester, 1 =
high then low, 0 = low then high: that is what the decoder's default 'active-high' polarity reads; 'active-low' would be the reverse). stream_tx plays one level per tick.

    cd blind/em4100 && SIGROK_PREFIX=/tmp/sigrok/root python3 check.py            # scaled, fast
    ... check.py --realtime                                                       # true 125 kHz / RF/64 timing at 60 MHz (slow)
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
os.environ.setdefault("SIGROK_PREFIX", "/tmp/sigrok/root")
from harness import Bench, step_defs, ROOT  # noqa: E402

REALTIME = "--realtime" in sys.argv
# One bit = 64 coil clocks (RF/64) = 2 ticks. At 125 kHz and a 60 MHz chip clock, a tick (half bit) is 15360 clocks.
TICK = 15360 if REALTIME else 64
COIL = 125000
RATE = 60_000_000 if REALTIME else TICK * 2 * COIL // 64      # decoder samples per second: bit_width = RATE/COIL*64 = 2*TICK samples


def frame_bits(tag):
    """The 64 bits of an EM4100 frame for a 40-bit tag (8-bit version/customer + 32-bit data), in transmit order."""
    bits = [1] * 9
    cols = [0, 0, 0, 0]
    for i in range(10):
        nib = (tag >> (36 - 4 * i)) & 0xF
        nb = [(nib >> k) & 1 for k in (3, 2, 1, 0)]
        bits += nb + [sum(nb) & 1]
        cols = [c ^ x for c, x in zip(cols, nb)]
    return bits + cols + [0]


def half_bits(bits):
    out = []
    for b in bits:
        out += [1, 0] if b else [0, 1]
    return out


def pack(levels):
    words = []
    for i in range(0, len(levels), 16):
        w = 0
        for k, v in enumerate(levels[i:i + 16]):
            w |= v << k
        words.append(w)
    return words


CORRUPT = None   # (tag, bit index) to flip in the frame: used by the negative control below


def run(tags, repeat, flip=None):
    """Send the tags (each repeated `repeat` times back to back, as a real tag does), return (bench, bit stream start)."""
    levels = []
    for t in tags:
        for _ in range(repeat):
            fb = frame_bits(t)
            if flip is not None and t == flip[0]:
                fb[flip[1]] ^= 1
            levels += half_bits(fb)
    # A real tag never stops: the next frame's first header bits follow. The decoder emits a bit only when the next edge arrives, so
    # without them the stop bit of the last frame is never reported. Two header ones are appended (an incomplete frame, no tag).
    levels += half_bits([1, 1])
    assert len(levels) <= 256 * 16
    ws = pack(levels)
    nlast = len(levels) - 16 * (len(ws) - 1)
    b = Bench()
    b.own_pins({0: 0})
    b.load(0, open(os.path.join(ROOT, "programs", "stream_tx.pws")).read(), step_defs(TICK))
    b.start(0b0001)
    b.run(300)
    for a, w in enumerate(ws):
        b.ram_write(a, w)
    b.send(0, len(ws))
    b.send(0, nlast)
    b.run((len(levels) + 4) * TICK + 2000)
    b.run(4 * 2 * TICK)                      # quiet line after the last frame
    assert b.recv(0) == 0, "firmware did not report the end of the stream"
    assert (b.stat() >> 4) & 0xF == 0, "late flag set"
    # every edge of P0 must sit on the tick grid: spacing between edges is a whole number of ticks (+-1 clock, or 0.1 % at the real-time tick where STEP=1092 gives 15363 clocks)
    edges, last = [], b.trace[0][2] & 1
    for rec in b.trace:
        if (rec[2] & 1) != last:
            edges.append(rec[0])
            last = rec[2] & 1
    edges = edges[1:]                    # the first edge is not on the grid relative to the next (idle level / start of the clock)
    for e0, e1 in zip(edges, edges[1:]):
        k = round((e1 - e0) / TICK)
        assert k >= 1 and abs((e1 - e0) - k * TICK) <= max(1, k * TICK // 1000), f"edge spacing {e1 - e0} not a multiple of the tick {TICK}"
    return b


def decode(b):
    lines = b.decode([("uo", 0)], f"em4100:coilfreq={COIL}:datarate=64", "em4100=tag:header:stopbit:rowparity-ok:rowparity-err:colparity-ok:colparity-err", rate=RATE)
    return lines


def check(tags, repeat, label):
    b = run(tags, repeat)
    lines = decode(b)
    got = [ln.split(": ", 1)[1].strip() for ln in lines]
    tag_lines = [g for g in got if g.startswith("Tag:")]
    errs = [g for g in got if "ERROR" in g]
    want = []
    for t in tags:
        want += ["Tag: %010X" % t] * repeat
    print(f"{label}: sent {['%010X' % t for t in tags]} x{repeat}; sigrok tags {[g[5:] for g in tag_lines]}")
    assert not errs, f"parity errors reported by sigrok: {errs[:3]}"
    assert tag_lines == want, f"sigrok {tag_lines} != sent {want}"
    return len(want)


if __name__ == "__main__":
    n = 0
    if REALTIME:
        n += check([0x1D00A5C3F7], 1, "realtime")
    else:
        # run 1: several different tags, each sent twice back to back (also checks the repeat boundary)
        n += check([0x1D00A5C3F7, 0xFFFFFFFFFF, 0x0000000000, 0x5A3C96E1B2], 2, "run 1")
        # run 2: a different set, single frames, parity-sensitive patterns
        n += check([0x0123456789, 0xA5A5A5A5A5, 0x80000000FF, 0x7F13579BDF], 1, "run 2")
    if not REALTIME:
        # negative control: one flipped row-parity bit (frame bit 14) must make sigrok report a row parity error and no tag for that frame
        b = run([0x1D00A5C3F7, 0x5A3C96E1B2], 1, flip=(0x1D00A5C3F7, 14))
        got = [ln.split(": ", 1)[1].strip() for ln in decode(b)]
        tags = [g for g in got if g.startswith("Tag:")]
        assert tags == ["Tag: 5A3C96E1B2"] and any("Row parity: ERROR" in g for g in got), f"negative control: {tags}"
        print("negative control: a flipped parity bit is reported as a row parity error and its tag is dropped")
    print(f"PASS: {n} EM4100 frames decoded by sigrok em4100 exactly as sent (stream_tx.pws reused unchanged)")
