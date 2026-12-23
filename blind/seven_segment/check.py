"""seven_segment on Rotor (Pinwheel): the chip drives a 4-digit multiplexed 7-segment display; sigrok `seven_segment` decodes the
segment pins and the check compares the decoded characters with the strings that were sent.

Firmware: firmware.pws (new, thread 0). Wiring: a..g = P0..P6, dp = P8, digit select 0..3 = P9..P12 (the decoder has no
digit-select input, so the select lines are checked here, from the recorded pins, against the decoder's character per digit period).
Digit strings only reach the pins through mailbox words (position, hex value, dp, blank); the font is in the firmware, expected
characters are computed here from the strings, and sigrok's own table is the judge of the segment patterns.

Run:  cd /srv/asic-comp/blind/seven_segment && SIGROK_PREFIX=/tmp/sigrok/root python3 check.py
"""
import bisect
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
from harness import Bench, step_defs  # noqa: E402

RATE = 60_000_000                                   # real time at 60 MHz
SEG = [("uo", i) for i in range(7)]                 # a..g = P0..P6
DP = ("uio", 0)                                     # P8
SEL_BIT = [1, 2, 3, 4]                              # uio_out bit of P9..P12 (digit 0..3)
CHANNELS = SEG + [DP]
FW = open(os.path.join(HERE, "firmware.pws")).read()


def parse(text):
    """'08.5C' -> [(value or None for blank, dp)] per digit. A '.' sets the decimal point of the digit before it."""
    digits = []
    for ch in text:
        if ch == ".":
            digits[-1] = (digits[-1][0], 1)
        else:
            digits.append((None if ch == " " else int(ch, 16), 0))
    assert len(digits) == 4
    return digits


def word(pos, val, dp):
    return pos << 8 | (0x20 if val is None else val) | dp << 4


def expected_char(val, dp):
    """What the decoder prints for a digit: its character (a space when blank), then '.' if dp is lit."""
    return (" " if val is None else "%X" % val) + ("." if dp else "")


def norm(s):
    return s.rstrip()


class Run:
    def __init__(self, tick, hold, anode=False):
        self.tick, self.hold, self.anode = tick, hold, anode
        self.P = tick * hold                          # clocks per digit
        self.b = Bench()
        self.b.own_pins({0: 0})
        defs = step_defs(tick)
        defs["HOLD"] = hold
        self.b.load(0, FW, defs)
        self.b.start(0b0001)
        self.b.run(600)
        if anode:
            self.b.send(0, 0x8001)
            self.b.run(self.P)

    def show(self, text, cycles=2):
        for pos, (val, dp) in enumerate(parse(text)):
            self.b.send(0, word(pos, val, dp))
            self.b.run(self.P)
        self.b.run(4 * (cycles + 2) * self.P)         # settle two refresh cycles, then the window is the last `cycles` cycles

    def window(self, text, cycles):
        """Decode `cycles` full refresh cycles of what is on the display now, starting on a digit boundary."""
        b = self.b
        digits = parse(text)
        # digit boundaries from the select lines in the recorded pins
        sel = [(c, uio_out >> 1 & 15) for c, ui, uo, uio_in, uio_out, oe in b.trace]
        cyc = [r[0] for r in b.trace]
        bounds = [c for (c, s), (c0, s0) in zip(sel[1:], sel[:-1]) if s != s0]
        n = 4 * cycles
        j = len(bounds) - (n + 1)                     # the last n digit periods of the run, after the settling time
        assert j >= 0, "run is too short for the window"
        bnd = bounds[j:j + n + 1]
        t0, end = bnd[0], bnd[-1] + 1
        rec0 = b.trace[bisect.bisect_right(cyc, t0) - 1]
        s0 = rec0[4] >> 1 & 15
        s0 = s0 if self.anode else ~s0 & 15
        assert s0 in (1, 2, 4, 8), f"select lines at the window start are not one-hot: {s0:04b}"
        k0 = s0.bit_length() - 1                      # digit shown at the start of the window (read from the pins)
        # independent check from the pins: every digit period has exactly one digit selected, in order, of the right length
        # (the tick is 2^24/STEP clocks, not an integer, so a period is P or P+1 clocks)
        for i in range(n + 1):
            c = bnd[i]
            if i < n:
                assert bnd[i + 1] - c in (self.P, self.P + 1), f"period {i}: {bnd[i + 1] - c} clocks, expected {self.P}"
            rec = b.trace[bisect.bisect_right(cyc, c) - 1]
            _, ui, uo, uio_in, uio_out, oe = rec
            s = uio_out >> 1 & 15
            active = (~s & 15) if not self.anode else s
            assert active == 1 << ((k0 + i) % 4), f"period {i}: select lines {s:04b} do not select digit {(k0 + i) % 4}"
            if i < n:
                # segments and dp change only together with the select lines (no glitch, no ghosting)
                nxt = b.trace[bisect.bisect_right(cyc, bnd[i]):bisect.bisect_left(cyc, bnd[i + 1])]
                assert not nxt, f"period {i}: pins changed inside the digit period at {nxt[0][0] - c}"
            seg = uo & 0x7F
            dpv = uio_out & 1
            val, dp = digits[(k0 + i) % 4]
            # dp pin matches what was sent; blank digit has no segment lit
            assert (dpv ^ self.anode) == dp, f"period {i}: dp pin {dpv}, sent {dp}"
            if val is None:
                assert (seg ^ (0x7F if self.anode else 0)) == 0, "blank digit lights segments"
        # what sigrok must print: one character per change of the segment pins (equal neighbours merge); the last run is
        # still open at the end of the window and is not printed
        states = [(expected_char(*digits[(k0 + i) % 4])) for i in range(n + 1)]
        runs = []
        for s in states:
            if runs and runs[-1] == s:
                continue
            runs.append(s)
        want = [norm(x) for x in runs[:-1]]
        opts = "seven_segment:polarity=%s" % ("common-anode" if self.anode else "common-cathode")
        lines = b.decode(CHANNELS, opts, "seven_segment=decoded-digits", RATE, start=t0, end=end)
        got = []
        for l in lines:
            assert l.startswith("seven_segment-1:"), l
            c = l[len("seven_segment-1:"):]
            got.append(norm(c[1:] if c.startswith(" ") else c))
        assert got == want, f"sigrok decoded {got}, expected {want}"
        return got


def go(name, run, strings, cycles=2):
    for text in strings:
        run.show(text, cycles)
        got = run.window(text, cycles)
        print(f"  {name}: sent {text!r:8} -> sigrok {got}")
    return len(strings)


total = 0
print("common cathode, real-time scan: 1 ms per digit (tick 192 clocks, 312 ticks), 250 Hz refresh at 60 MHz")
total += go("cathode", Run(192, 312), ["08.5C"])
print("common cathode, 0.25 ms per digit (78 ticks of 192 clocks), 1 kHz refresh; the string is changed while the display scans")
total += go("cathode", Run(192, 78), ["B1.9E", " 7. 3", "2A.4F", "5522"])

print("common anode (config word 0x8001: segments and dp inverted, select active high), 0.25 ms per digit")
r = Run(192, 78, anode=True)
total += go("anode  ", r, ["9.A7B", "6.0D.1", " .C1.A"], cycles=3)

print("fast scan at the certified limit: tick 168, 1 tick per digit (168 clocks = 2.8 us per digit at 60 MHz, 90 kHz refresh)")
r = Run(168, 1)
r.show("4.E19", 6)
got = r.window("4.E19", 6)
print("  fast   : sent '4.E19' ->", got[:4], "...")
total += 1
print("PASS: %d digit strings decoded exactly by sigrok seven_segment, select lines verified per digit period" % total)
