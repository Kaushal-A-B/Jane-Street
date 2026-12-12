#!/usr/bin/env python3
"""S/PDIF transmitter check: run firmware.pws on the cycle-exact model, feed stereo 24-bit samples (plus V, U, C bits)
through the mailbox, and have sigrok's `spdif` decoder (independent code) decode pin P0.  Passes when the decoder
returns exactly the samples that were sent, left and right channels in order, with the right preambles, V/U/C flags and
even parity, and when the 192-frame block structure (B every 384 subframes) is right.

    cd blind/spdif && SIGROK_PREFIX=/tmp/sigrok/root python3 check.py
"""
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
from harness import Bench  # noqa: E402

T = int(os.environ.get("SPDIF_T", 24))   # clocks per tick = per half time slot ("cell"); 24 is the smallest the static check certifies
STEP = (1 << 24) // T                    # floor, so the tick is never shorter than T clocks (the static check wants that)
RATE = 60_000_000                        # the demo board's 60 MHz: real time
SUBFRAME = 64 * T                        # clocks per subframe
FRAME = 2 * SUBFRAME
LINK = 400                               # clocks one host frame takes in the bench (harness.Host)
LINK_EFFECT = 392                        # ... until the mailbox word is written
LEAD = int(os.environ.get("SPDIF_LEAD", 28)) * T                           # a subframe's lo word lands this many clocks after the previous subframe began
                                         # (the firmware fetches at about tick 39 of the previous subframe; the hi word
                                         # follows 400 clocks later, so lo must be read before it lands: ticks 22..33)

# ---- what we send: (audio24, V, U, C) per subframe, left then right; V=0 is "valid audio"
SAMPLES = [
    ((0x123456, 0, 0, 1), (0xABCDEF, 0, 1, 0)),
    ((0x800001, 0, 0, 0), (0x7FFFFF, 0, 0, 1)),
    ((0x000001, 0, 1, 1), (0xFFFFFF, 0, 0, 0)),
    ((0xA5A5A5, 0, 0, 0), (0x5A5A5A, 0, 1, 1)),
    ((0x0F0F0F, 0, 0, 1), (0xF0F0F0, 0, 0, 1)),
    ((0x000000, 0, 0, 0), (0x010203, 0, 1, 0)),
    ((0xDEADBE, 0, 1, 0), (0x13579B, 0, 0, 0)),
    ((0x2468AC, 0, 0, 1), (0xFEDCBA, 0, 1, 1)),
    ((0x400000, 0, 0, 0), (0xC00000, 0, 0, 1)),
    ((0x00FF00, 0, 1, 0), (0xFF00FF, 0, 0, 0)),
]
FIRST_FRAME = 2                          # frames 0 and 1 go out as silence before the host's data starts
FRAMES_RUN = 197                         # long enough to see the second block start (frame 192)
SILENCE = (0, 1, 0, 0)                   # what the firmware sends when the mailbox is empty


def words(s):
    a, v, u, c = s
    return [a & 0xFFFF, (a >> 16) | (v << 8) | (u << 9) | (c << 10)]


def first_edge(b):
    last = b.trace[0][2] & 1
    for rec in b.trace:
        if (rec[2] & 1) != last:
            return rec[0]
    return None


def main():
    src = open(os.path.join(HERE, "firmware.pws")).read()
    b = Bench()
    b.load(0, src, {"STEP_LO": STEP & 0xFFFF, "STEP_HI": STEP >> 16})
    b.start(0b0001)
    e0 = None
    while e0 is None and b.cycle < b.t_start + 20000:
        b.run(100)
        e0 = first_edge(b)
    assert e0 is not None, "P0 never moved: the firmware did not start transmitting"

    # the host: one pair of mailbox words per subframe, at a fixed phase of the subframe period (no polling: a host
    # frame costs 400 clocks in this bench)
    for k, (l, r) in enumerate(SAMPLES):
        for ch, s in enumerate((l, r)):
            sub = 2 * (FIRST_FRAME + k) + ch
            t = e0 + SUBFRAME * (sub - 1) + LEAD - LINK_EFFECT
            assert b.cycle <= t, "host schedule is behind"
            b.run(t - b.cycle)
            for w in words(s):
                b.send(0, w)
    b.run(e0 + FRAMES_RUN * FRAME - b.cycle)
    assert not (b.stat() & 0xF0), "late flag set: a tick deadline was missed"      # STAT[7:4] = late

    # sigrok spdif decoder.  It measures its first pulse from sample 0, so the capture starts at the first edge, like a
    # logic analyser triggered on the line.
    lines = b.decode([("uo", 0)], "spdif", "spdif=bitrate:preamble:samples:validity:subcode:chan_stat:parity",
                     rate=RATE, start=e0 - 1)
    if isinstance(lines, str):
        lines = lines.splitlines()
    lines = [re.sub(r"^spdif-1: ", "", ln).strip() for ln in lines if ln.strip()]

    if os.environ.get("DUMP"):
        print("\n".join(lines[:200]))
    m = re.match(r"Signal Bitrate: (\d+) Mbit/s \(=> (\d+) kHz\)", lines[0])
    assert m, lines[0]
    slot_rate = RATE / (2 * T)                       # time slots per second
    assert abs(int(m.group(1)) - slot_rate) <= 1, (m.group(1), slot_rate)
    print(f"decoder: {m.group(1)} slots/s (its unit label is wrong), frame rate {int(m.group(2))} Hz "
          f"= {RATE / FRAME:.1f} Hz expected")

    subs = []
    cur = None
    for ln in lines[1:]:
        if ln.startswith("Preamble") or ln.startswith("Unknown"):
            cur = {"pre": ln.split()[-1]}
            subs.append(cur)
        elif ln.startswith("Audio"):
            cur["audio"] = int(ln.split()[1], 16)
        elif ln in ("V", "E"):
            cur["v"] = 0 if ln == "V" else 1
        elif ln.startswith("S:"):
            cur["u"] = int(ln.split()[1])
        elif ln.startswith("C:"):
            cur["c"] = int(ln.split()[1])
        elif ln.startswith("P:"):
            cur["p"] = int(ln.split()[1])
        else:
            raise AssertionError("unexpected decoder line " + ln)
    if subs and len(subs[-1]) < 6:
        subs.pop()                                   # the capture ended inside this subframe
    for s in subs:
        assert set(s) == {"pre", "audio", "v", "u", "c", "p"}, s
        assert s["pre"] in "BMW" and len(s["pre"]) == 1, f"bad preamble {s}"
        assert s["p"] in (0, 1), f"P bit is not a clean 0/1 (a stretched pulse, i.e. a gap in the stream): {s}"
        assert (bin(s["audio"]).count("1") + s["v"] + s["u"] + s["c"] + s["p"]) % 2 == 0, f"parity is odd: {s}"

    # the stream must be gapless and complete: about one subframe per 64 ticks since the first edge
    expect = (b.cycle - e0) // SUBFRAME
    assert expect - 3 <= len(subs) <= expect, (len(subs), expect)
    # preambles: W on right subframes, B/M on left, left and right alternate
    kinds = "".join(s["pre"] for s in subs)
    assert re.fullmatch(r"(?:[BM]W)+|W(?:[BM]W)*[BM]?", kinds), kinds[:40]
    # the decoder loses the first subframe or two while it recovers the clock: find where we are in the block
    sent = []
    for l, r in SAMPLES:
        sent += [l, r]
    exp_sub = [dict(zip(("audio", "v", "u", "c"), x)) for x in sent]
    idx = None
    for i in range(len(subs) - len(exp_sub) + 1):
        if all(subs[i + j]["audio"] == x["audio"] for j, x in enumerate(exp_sub)):
            idx = i
            break
    assert idx is not None, "the sent samples were not found in the decoded stream"
    for j, x in enumerate(exp_sub):
        s = subs[idx + j]
        assert (s["audio"], s["v"], s["u"], s["c"]) == (x["audio"], x["v"], x["u"], x["c"]), (j, s, x)
        right = j % 2 == 1
        assert (s["pre"] == "W") == right, f"channel mismatch at sample {j}: {s['pre']}"
    # everything around them is silence frames, V=1 (not valid)
    for i, s in enumerate(subs):
        if idx <= i < idx + len(exp_sub):
            continue
        assert (s["audio"], s["v"], s["u"], s["c"]) == (0, 1, 0, 0), f"subframe {i} is not silence: {s}"
    # block structure: B on the left subframe of frame 0 of every 192-frame block, i.e. exactly every 384 subframes
    # The host's first sample is stream subframe 2*FIRST_FRAME; the decoder drops the first subframe(s) while it recovers
    # the clock, so decoded subframe i is stream subframe i + lost.
    lost = 2 * FIRST_FRAME - idx
    assert 1 <= lost <= 3, f"unexpected number of subframes lost by the decoder: {lost}"
    bs = [i for i, s in enumerate(subs) if s["pre"] == "B"]
    assert bs, "no block start (preamble B) seen"
    for i in bs:
        assert (i + lost) % 384 == 0, f"B at stream subframe {i + lost}, not a multiple of 384 (192 frames)"
    assert bs == [i for i in range(len(subs)) if (i + lost) % 384 == 0], "a block start is missing or misplaced"
    assert any(i + lost == 384 for i in bs), "the second block start (frame 192) was not seen"
    for i, s in enumerate(subs):                       # every other left subframe is M, every right one is W
        want = "W" if (i + lost) % 2 else ("B" if (i + lost) % 384 == 0 else "M")
        assert s["pre"] == want, f"subframe {i + lost}: preamble {s['pre']}, expected {want}"
    print(f"decoded {len(subs)} subframes ({sum(1 for i in range(len(subs)) if idx <= i < idx + len(sent))} "
          f"from the host, the rest silence), block starts (B) at decoded subframes {bs}")
    print("sent samples found in order at decoded subframe", idx)
    for j in range(0, len(sent), 2):
        s0, s1 = subs[idx + j], subs[idx + j + 1]
        print(f"  frame: L {s0['pre']} {s0['audio']:06x} (V{s0['v']} U{s0['u']} C{s0['c']} P{s0['p']})   "
              f"R {s1['pre']} {s1['audio']:06x} (V{s1['v']} U{s1['u']} C{s1['c']} P{s1['p']})")
    print("PASS")


if __name__ == "__main__":
    main()
