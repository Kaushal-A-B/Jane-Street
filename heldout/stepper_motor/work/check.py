"""Held-out check: stepper_motor (sigrok) decodes what the firmware puts on STEP = P0 (uo0) and DIR = P1 (uo1).
Every move is sent through the mailbox (count, direction, period in ticks, period change per step); the expected speeds and
positions are computed here from those numbers only. Run: SIGROK_PREFIX=/tmp/sigrok/root python3 check.py"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "blind"))
from harness import Bench, step_defs  # noqa: E402

TICK = 64                    # clocks per tick
RATE = 50_000_000            # samples per second given to sigrok (1 sample = 1 clock)
GAP = 3000                   # clocks of idle the host leaves after a move (any value; the boundary speed depends on it)

MOVES = [                    # (steps, direction 1=+ 0=-, period in ticks, period change per step)
    (5, 1, 100, 0),
    (8, 0, 60, 0),           # reverses direction: the position goes negative
    (6, 1, 40, -3),          # accelerating ramp: periods 40, 37, 34, 31, 28
    (4, 0, 2, 0),            # the fastest the firmware can do: 2 ticks per step (128 clocks)
    (3, 1, 250, 0),
]


def expected(unit, spm):
    """List of (kind, text) in decoder output order; a speed of None is a boundary between moves (host dependent)."""
    scale = 1 if unit == "steps" else spm
    fmt = "%0.0f" if unit == "steps" else "%0.2f"
    steps = []                                  # (direction, interval to next step in samples or None)
    for n, d, p, dp in MOVES:
        for k in range(n):
            steps.append((d, (p + k * dp) * TICK if k < n - 1 else None))
    out, pos = [], 0
    for i, (d, iv) in enumerate(steps[:-1]):
        pos += 1 if d else -1                   # position after step i, shown over the interval to step i+1
        sp = None if iv is None else fmt % (RATE / iv / scale)
        out.append(("speed", sp, unit))
        out.append(("pos", fmt % (pos / scale), unit))
    return out


def run():
    b = Bench()
    b.own_pins({0: 0, 1: 0})
    b.load(0, open(os.path.join(HERE, "firmware.pws")).read(), step_defs(TICK))
    b.start(0b0001)
    b.run(400)
    for n, d, p, dp in MOVES:
        for w in (n, d, p, dp & 0xFFFF):
            b.send(0, w)
        b.run(n * (p + 4 * abs(dp) * n) * TICK // 1 + 3 * TICK + GAP)   # long enough for the move to end
    st = b.stat()
    assert (st >> 4) & 0xF == 0, "the thread reported late (%#x)" % st
    assert st & 0xF == 1, "thread 0 should still be running (%#x)" % st
    return b


def decode(b, unit, spm):
    opts = "stepper_motor:unit=%s:steps_per_mm=%s" % (unit, spm)
    lines = b.decode([("uo", 0), ("uo", 1)], opts, "stepper_motor", RATE)
    got, i = [], 0
    for l in lines:
        t = l.split(": ", 1)[1]
        if t.endswith(" mm/s") or t.endswith(" steps/s"):
            got.append(("speed", t.rsplit(" ", 1)[0], t.rsplit(" ", 1)[1].split("/")[0]))
        else:
            got.append(("pos", t.rsplit(" ", 1)[0], t.rsplit(" ", 1)[1]))
    return got


def compare(got, exp, label):
    assert len(got) == len(exp), "%s: %d annotations decoded, %d expected" % (label, len(got), len(exp))
    gaps = 0
    for i, (g, e) in enumerate(zip(got, exp)):
        assert g[0] == e[0] and g[2] == e[2], "%s #%d: decoded %r, expected %r" % (label, i, g, e)
        if e[1] is None:                        # boundary between two moves: only "slower than any step inside a move"
            assert float(g[1]) > 0
            gaps += 1
        else:
            assert g[1] == e[1], "%s #%d: decoded %r, expected %r" % (label, i, g, e)
    assert gaps == (len(MOVES) - 1), "%s: %d boundaries" % (label, gaps)


def main():
    b = run()
    for unit, spm in (("steps", 100.0), ("mm", 80.0)):
        got = decode(b, unit, spm)
        compare(got, expected(unit, spm), unit)
        print("%s: %d annotations match (last position %s)" % (unit, len(got), got[-1][1]))
    # the boundary speeds really are slower than the inside of the slowest move (idle gap >= GAP clocks)
    got = decode(b, "steps", 100.0)
    exp = expected("steps", 100.0)
    for g, e in zip(got, exp):
        if e[0] == "speed" and e[1] is None:
            assert float(g[1]) <= RATE / GAP, g
    print("PASS")


if __name__ == "__main__":
    main()
