"""Rotary encoder (quadrature / Gray code) simulator: firmware.pws plays an encoder on A = P0, B = P1, with an index pulse Z = P2.
The host moves the "shaft" forward and backward by mailbox commands (speed in ticks per edge, number of edges, direction), at two
speeds. sigrok's `graycode` decoder reads A and B (channels d0, d1) and must report exactly the intended positions, directions,
turns and speeds. The index pulse is NOT given to sigrok (see NOTES.md: the decoder has no index input, an extra channel becomes
a third Gray bit); it is checked on the pins and the check also shows what happens when it is wired to the decoder.

    cd /srv/asic-comp/blind/graycode && SIGROK_PREFIX=/tmp/sigrok/root python3 check.py        (about 20 s)

Everything is real time on the 60 MHz demo clock (tick = 64 clocks = 1.067 us), decoder sample rate 60 MHz.
"""
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
os.environ.setdefault("SIGROK_PREFIX", "/tmp/sigrok/root")
from harness import Bench, step_defs  # noqa: E402

DECODER = os.path.join(os.environ["SIGROK_PREFIX"], "usr/share/libsigrokdecode/decoders/graycode/pd.py")

CLK = 60_000_000
TICK = 64
ZMASK = 31                 # index once per 32 edges (the firmware's define); decoder option edges = 32 (8 cycles per turn)
EDGES = ZMASK + 1
AVG = 4
GRAY = [0, 1, 3, 2]        # (B A) for phase 0..3; A = bit 0 = decoder channel d0, B = bit 1 = d1

SLOW, FAST = 600, 150      # ticks per edge: 0.64 ms and 0.16 ms per edge = 2.9 and 11.7 krpm at 32 edges per turn
# (name, ticks per edge, edges, backward)
MOVES = [
    ("slow forward", SLOW, 50, False),
    ("slow backward", SLOW, 20, True),
    ("fast forward", FAST, 45, False),
    ("fast backward", FAST, 70, True),
    ("slow backward", SLOW, 18, True),
]
FLUSH = (FAST, 1, False)   # one more edge: the decoder reports each value only when the next change arrives (see NOTES.md)


def send_move(b, k, n, back):
    for w in (k, n, 1 if back else 0):
        b.send(0, w)
    b.run(n * k * TICK + 3000)


def seconds(text):
    m = re.fullmatch(r"([\d.]+) (µs|ms|ns|s), ([\d.]+) ([kMG]?)Hz", text)
    assert m, f"unexpected interval text {text!r}"
    return float(m.group(1)) * {"ns": 1e-9, "µs": 1e-6, "ms": 1e-3, "s": 1.0}[m.group(2)]


def rpm(text):
    m = re.fullmatch(r"([\d.]+) ([kM]?)rpm", text)
    assert m, f"unexpected rpm text {text!r}"
    return float(m.group(1)) * {"": 1, "k": 1e3, "M": 1e6}[m.group(2)]


def rel(a, b):
    return abs(a - b) / b


def row(b, name, channels=(("uo", 0), ("uo", 1)), end=None, edges=EDGES):
    # explicit channel mapping: without d0=0:d1=1 sigrok-cli maps a third (always low) input to d2 and the decoder counts in 3-bit Gray
    spec = "graycode:" + ":".join(f"d{i}={i}" for i in range(len(channels))) + f":edges={edges}:avg_period={AVG}"
    lines = b.decode(list(channels), spec, f"graycode={name}", rate=CLK, end=end)
    return [ln.split(": ", 1)[1] for ln in lines]


def dedupe(seq):
    return [v for i, v in enumerate(seq) if i == 0 or v != seq[i - 1]]


def main():
    pd = open(DECODER).read()
    # facts about the decoder that the check relies on (read from its source)
    assert "optional_channels" in pd and "'d{}'.format(i)" in pd and "{'id': 'edges'" in pd and "{'id': 'avg_period'" in pd
    assert "self.ENCODER_STEPS = 1 << self.num_channels" in pd and "bitpack(bits[:self.num_channels])" in pd

    b = Bench()
    b.own_pins({0: 0})
    d = step_defs(TICK)
    d["ZMASK"] = ZMASK
    b.load(0, open(os.path.join(HERE, "firmware.pws")).read(), d)
    b.start(0b0001)
    b.run(300)
    for name, k, n, back in MOVES:
        send_move(b, k, n, back)
    t_flush_cmd = b.cycle
    send_move(b, *FLUSH)
    b.run(2000)
    assert (b.stat() >> 4) & 0xF == 0, "late flag set"

    # ---- what was intended (computed here, never by the firmware): the position after every edge, and its Gray code and index
    plan = [(name, k, n, back) for name, k, n, back in MOVES] + [("flush", *FLUSH)]
    pos, positions, owner = 0, [0], [None]       # positions[j] after edge j; owner[j] = (move number, edge number within it)
    for mi, (name, k, n, back) in enumerate(plan):
        for e in range(n):
            pos += -1 if back else 1
            positions.append(pos)
            owner.append((mi, e))
    nedge = len(positions) - 1                   # real edges plus the flush edge
    net = positions[-2]                          # intended net position, without the flush edge
    want_AB = [GRAY[p & 3] for p in positions]
    want_Z = [1 if p % EDGES == 0 else 0 for p in positions]
    steps = [positions[j] - positions[j - 1] for j in range(1, nedge + 1)]
    print(f"intended: {len(MOVES)} moves, net position {net:+d} edges ({net / EDGES:+.3f} turns), "
          f"minimum {min(positions[:-1])}, maximum {max(positions[:-1])}, plus one flush edge")
    assert net == 50 - 20 + 45 - 70 - 18 == -13

    # ---- the pins: every edge of A/B, one at a time, in the Gray sequence, at the intended time spacing
    t0 = b.t_start + 150
    edge_t, state, seq = [], None, []
    for c, ui, uo, uio_in, uio_out, oe in b.trace:
        s = uo & 7
        if state is not None and (s ^ state) & 3:
            assert bin((s ^ state) & 3).count("1") == 1, f"A and B changed together at clock {c}"
            edge_t.append(c)
            seq.append(s)
        state = s
    assert len(edge_t) == nedge, f"pins show {len(edge_t)} edges, intended {nedge}"
    assert [s & 3 for s in seq] == want_AB[1:], "A/B sequence on the pins differs from the intended Gray sequence"
    assert [s >> 2 for s in seq] == want_Z[1:], "Z (index) on the pins differs from the intended index positions"
    # Z toggles together with an A/B edge (same clock), and is high exactly in the states at multiples of one turn
    nz = sum(1 for j in range(1, nedge + 1) if want_Z[j] and not want_Z[j - 1])
    # edge spacing: inside a move exactly ticks * 64 clocks
    gaps_in_move = 0
    for j in range(2, nedge + 1):
        (mi, e), (mi0, e0) = owner[j], owner[j - 1]
        if mi == mi0:
            assert edge_t[j - 1] - edge_t[j - 2] == plan[mi][1] * TICK, \
                f"edge {j}: spacing {edge_t[j - 1] - edge_t[j - 2]} clocks, intended {plan[mi][1] * TICK}"
            gaps_in_move += 1
    print(f"pins: {nedge} A/B edges one at a time in Gray order, Z high at {sum(want_Z)} states ({nz} index pulses on the way), "
          f"{gaps_in_move} edge spacings exactly ticks x {TICK} clocks, late flag 0")

    # ---- sigrok: A -> d0, B -> d1 (index not connected)
    phase = row(b, "phase")
    incr = row(b, "increment")
    count = row(b, "count")
    turns = row(b, "turns")
    interval = row(b, "interval")
    avg = row(b, "average")
    rpmrow = row(b, "rpm")
    if "-v" in sys.argv:
        for nm, r in (("phase", phase), ("incr", incr), ("count", count), ("turns", turns), ("interval", interval),
                      ("avg", avg), ("rpm", rpmrow)):
            print(nm, r)

    # every value is reported when the next change arrives, so with the flush edge the rows end at the value before the flush
    want_phase = [str(p & 3) for p in positions[:-1]]                     # phases 0..nedge-1 (Gray decoded by sigrok from A, B)
    assert phase == want_phase, f"phase row: {phase[:20]} ... differs from {want_phase[:20]}"
    want_incr = ["%+d" % s for s in dedupe(steps)[:-1]]            # the decoder merges equal neighbours: one annotation per run
    # (a run of equal increments is one annotation, emitted when the run ends; the last run is never emitted)
    assert incr == want_incr, f"increment row differs ({len(incr)} vs {len(want_incr)})"
    want_count = [str(p) for p in positions[:-1]]                         # counts 0..net, emitted at the next edge
    assert count == want_count, f"count row: {count[:10]} ... {count[-5:]} differs from {want_count[-5:]}"
    assert count[-1] == str(net)
    want_turns = dedupe([p // EDGES for p in positions])[:-1]
    assert turns == ["%+d" % t for t in want_turns], f"turns row {turns} vs {want_turns}"
    print(f"sigrok graycode: {len(count)} counts 0 -> {count[-1]}  (net {net:+d} edges), turns row {turns}, "
          f"direction runs {incr}, all {len(phase)} phases match")

    # directions: the runs are forward, backward, forward, backward (moves 4 and 5 are both backward and merge), then the flush
    assert incr == ["+1", "-1", "+1", "-1"], incr

    # speed: interval/rpm/average rows against the intended speed (inside a move), and against the pins (everywhere)
    assert len(interval) == nedge and len(rpmrow) == nedge and len(avg) == nedge
    fast_rpm, slow_rpm = None, None
    checked = 0
    for j in range(2, nedge + 1):          # edge 1's interval starts at the start of the capture, not at an edge
        wire = (edge_t[j - 1] - edge_t[j - 2]) / CLK
        assert rel(seconds(interval[j - 1]), wire) < 0.011, f"edge {j}: interval {interval[j - 1]} vs wire {wire}"
        assert rel(rpm(rpmrow[j - 1]), 60 / (wire * EDGES)) < 0.011, f"edge {j}: rpm {rpmrow[j - 1]} vs wire {wire}"
        (mi, e), (mi0, e0) = owner[j], owner[j - 1]
        if mi == mi0:                      # inside a move: the intended speed
            per = plan[mi][1] * TICK / CLK
            assert rel(seconds(interval[j - 1]), per) < 0.011, f"edge {j}: interval {interval[j - 1]} vs intended {per}"
            r = rpm(rpmrow[j - 1])
            assert rel(r, 60 / (per * EDGES)) < 0.011
            if plan[mi][1] == FAST:
                fast_rpm = r
            elif plan[mi][1] == SLOW:
                slow_rpm = r
            if e >= AVG:                   # the average over the last AVG edges is inside the move
                assert rel(seconds(avg[j - 1]), per) < 0.011, f"edge {j}: average {avg[j - 1]} vs intended {per}"
            checked += 1
    assert fast_rpm and slow_rpm and abs(fast_rpm / slow_rpm - SLOW / FAST) < 0.05 * SLOW / FAST
    print(f"speed: {checked} edge intervals inside moves match the intended ticks x 64 clocks; slow = {slow_rpm / 1e3:.2f} krpm, "
          f"fast = {fast_rpm / 1e3:.2f} krpm (60 MHz clock, {EDGES} edges per turn); the rest match the pin edge times")

    # ---- the decoder's one-edge lag, shown: cut the capture just before the flush edge
    cut = edge_t[-1]
    count_cut = row(b, "count", end=cut)
    assert count_cut[-1] == str(positions[-3]), f"without the flush edge the last reported count would be {count_cut[-1]}"
    print(f"decoder lag: without the flush edge sigrok's last count is {count_cut[-1]} (one edge behind the net {net:+d}); "
          f"with it the row ends at {count[-1]}")

    # ---- what happens if Z is wired to the decoder as a third channel: it becomes a third Gray bit and the count is wrong
    count3 = row(b, "count", channels=(("uo", 0), ("uo", 1), ("uo", 2)), edges=EDGES)
    assert count3 != want_count and count3[-1] != str(net), "Z as d2 unexpectedly decoded the same"
    print(f"index wired to d2 (3-bit Gray): final count {count3[-1]} instead of {net}, {len(count3)} counts instead of {len(want_count)}"
          f" -> the decoder cannot take an index pulse")

    print(f"PASS: sigrok graycode reports {len(MOVES)} moves (forward, backward, two speeds, index every {EDGES} edges on P2) "
          f"as intended: net {net:+d} edges, directions {incr}, speeds {slow_rpm / 1e3:.2f} and {fast_rpm / 1e3:.2f} krpm")


if __name__ == "__main__":
    main()
