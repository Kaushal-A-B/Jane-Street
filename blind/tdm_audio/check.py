"""Check for firmware.pws: multi-channel TDM audio decoded by sigrok's tdm_audio decoder.

Run:  cd /srv/asic-comp/blind/tdm_audio && SIGROK_PREFIX=/tmp/sigrok/root python3 check.py

The samples are written into the chip's data memory by the host (ram_write), the frame count is sent through the
mailbox, the firmware clocks them out on P1 (BCLK), P2 (FSYNC), P3 (SD). Nothing about the expected output is in
the firmware. sigrok-cli decodes the three pins; the decoded (slot, value) list must equal what was written,
slot by slot and frame by frame, over two bursts with different data, and for two different frame sizes
(4 and 8 slots of 16 bits). The BCLK edge spacing is also checked straight from the pin trace (no gaps inside a burst).
"""
import os
import random
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
from harness import Bench, step_defs  # noqa: E402

TICK = 25            # clocks per tick = half a BCLK period (STEP from step_defs(25); pwasm --check certifies it)
BPS = 16


def clock_trace_edges(b, pin, t0):
    """Rising-edge cycle numbers of an output pin, from the recorded trace."""
    edges, last = [], 0
    for rec in b.trace:
        cyc, uo = rec[0], rec[2]
        lvl = (uo >> pin) & 1
        if lvl and not last and cyc >= t0:
            edges.append(cyc)
        last = lvl
    return edges


def run_case(nch, bursts, seed):
    rng = random.Random(seed)
    b = Bench()
    b.own_pins({p: 0 for p in range(16)})
    src = open(os.path.join(HERE, "firmware.pws")).read()
    defs = dict(step_defs(TICK))
    defs["NCH"] = nch
    b.load(0, src, defs)
    b.start(0b0001)
    b.run(400)

    expected = []            # (slot number as sigrok prints it, value), over all bursts
    for nframes in bursts:
        frames = []
        for f in range(nframes):
            frame = [rng.randrange(0, 1 << 16) for _ in range(nch)]
            frames.append(frame)
        # make sure the corners are exercised: all ones, all zeros, MSB only, LSB only in different slots
        frames[0][0], frames[0][1] = 0x0000, 0xFFFF
        frames[-1][-1], frames[-1][-2] = 0x8000, 0x0001
        for f, frame in enumerate(frames):
            for s, v in enumerate(frame):
                b.ram_write(f * nch + s, v)
                expected.append((s + 1, v))
        t0 = b.cycle
        b.send(0, nframes)
        # burst length: lead-in + frames + trailing bit, two ticks per BCLK period
        bclks = 1 + nframes * nch * BPS + 1
        b.run(bclks * 2 * TICK + 600)
        edges = clock_trace_edges(b, 1, t0)
        gaps = {edges[i + 1] - edges[i] for i in range(len(edges) - 1)}
        assert len(edges) == bclks, (len(edges), bclks)
        assert gaps <= {2 * TICK, 2 * TICK - 1, 2 * TICK + 1}, f"BCLK not steady: spacings {sorted(gaps)}"

    spec = f"tdm_audio:bps={BPS}:channels={nch}:edge=rising"
    lines = b.decode([("uo", 1), ("uo", 2), ("uo", 3)], spec, "tdm_audio", rate=60_000_000)
    got = []
    for ln in lines:
        m = re.search(r"Channel (\d+): ([0-9a-fA-F]+)", ln)
        if m and ln.strip().startswith("tdm_audio"):
            got.append((int(m.group(1)), int(m.group(2), 16)))
    nonann = [ln for ln in lines if "Channel" not in ln]
    assert not nonann or all(not ln.strip() for ln in nonann), nonann[:5]
    if got != expected:
        for i, (g, e) in enumerate(zip(got, expected)):
            if g != e:
                print("first mismatch at", i, "got", g, "expected", e)
                break
        print("got", len(got), "expected", len(expected))
        print(lines[:12])
    assert got == expected, "sigrok tdm_audio did not decode the payload that was sent"
    assert len(set(v for _, v in expected)) > 8
    late = (b.stat() >> 4) & 0xF
    assert late == 0, f"thread late flags {late:#x}"
    print(f"NCH={nch}: {len(expected)} slots decoded OK ({nch} slots x {sum(bursts)} frames in {len(bursts)} bursts), "
          f"late flag clear")
    return b


if __name__ == "__main__":
    run_case(4, [3, 5], seed=1)
    run_case(8, [2, 4], seed=2)
    print("PASS")
