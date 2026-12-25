#!/usr/bin/env python3
"""RC-5 on the chip: firmware.pws sends 14-bit Manchester frames from mailbox words; sigrok's ir_rc5 decoder must read them back.
Run: cd work && SIGROK_PREFIX=/tmp/sigrok/root python3 check.py
Expected values are computed here only; the firmware just gets the mailbox word (toggle<<12 | address<<7 | command7)."""
import os
import random
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "blind"))
os.environ.setdefault("SIGROK_PREFIX", "/tmp/sigrok/root")
from harness import Bench, step_defs  # noqa: E402

TICK = 64                    # clocks per half bit (one bit = 128 clocks)
RATE = 72000                 # sigrok samplerate: int(RATE*0.00178/2) == TICK, i.e. 1 half bit = 889 us at this rate
FRAME_GAP = 2600             # clocks between mailbox words (a frame is 28 ticks = 1792 clocks)

# (toggle, address, 7-bit command): standard (cmd < 64) and extended (cmd >= 64), last bit 1 and 0, toggle 0 and 1
payloads = [(1, 5, 0x35), (0, 20, 0x0C), (1, 0, 0x7F), (0, 31, 0x40), (1, 17, 0x00), (0, 7, 0x41), (0, 12, 0x2A)]
rnd = random.Random(5)
payloads += [(rnd.randint(0, 1), rnd.randint(0, 31), rnd.randint(0, 127)) for _ in range(9)]
assert len(set(payloads)) == len(payloads)


def mailbox(t, a, c):
    return (t << 12) | (a << 7) | c


def frame_bits(t, a, c):
    """The 14 RC-5 bits in transmit order, written from the specification, not from the firmware."""
    bits = [1, 0 if c & 0x40 else 1, t]
    bits += [(a >> i) & 1 for i in range(4, -1, -1)]
    bits += [(c >> i) & 1 for i in range(5, -1, -1)]
    return bits


b = Bench()
b.own_pins({0: 0})
b.load(0, open(os.path.join(HERE, "firmware.pws")).read(), step_defs(TICK))
b.start(0b0001)
b.run(300)
for p in payloads:
    b.send(0, mailbox(*p))
    b.run(FRAME_GAP)
late = (b.stat() >> 4) & 0xF
assert late == 0, f"thread reported late flag {late:#x}"

# ---- 1. independent decode of the raw pin (edges and levels), no sigrok
tr = [(r[0], r[2] & 1) for r in b.trace]           # (cycle, level of uo[0]) at every change of any pin: dedupe
edges, last = [], None
for cyc, lvl in tr:
    if last is not None and lvl != last:
        edges.append((cyc, lvl))
    last = lvl


def level_at(t):
    lv = 0
    for cyc, v in tr:
        if cyc <= t:
            lv = v
        else:
            break
    return lv


falls = [c for c, v in edges if v == 0]
got_pin = []
t_after = 0
for c in falls:
    if c < t_after or c < 300:
        continue
    bits = [1 if level_at(c + 128 * k - 20) else 0 for k in range(14)]   # high before the middle edge = a 1 (active low)
    got_pin.append(bits)
    t_after = c + 128 * 13 + 64
assert got_pin == [frame_bits(*p) for p in payloads], "raw pin Manchester decode differs from the payloads"
# every transition inside a frame is a multiple of a half bit from the first one (exact timing)
inter = [edges[j + 1][0] - edges[j][0] for j in range(len(edges) - 1)]
in_frame = [d for d in inter if d < 400]
assert set(in_frame) <= {TICK, 2 * TICK}, f"edge spacings are not half/whole bits: {sorted(set(in_frame))}"

# ---- 2. sigrok ir_rc5, both protocol options


def run_sigrok(proto):
    lines = b.decode([("uo", 0)], f"ir_rc5:polarity=active-low:protocol={proto}", "ir_rc5", rate=RATE)
    frames, cur = [], {}
    for l in lines:
        txt = l.split(": ", 1)[1]
        m = re.fullmatch(r"Startbit1: (\d)", txt)
        if m:
            cur = {"s1": int(m.group(1))}
        m = re.fullmatch(r"(?:Startbit2|CMD\[6\]#): (\d)", txt)
        if m:
            cur["s2"] = int(m.group(1))
        m = re.fullmatch(r"Togglebit: (\d)", txt)
        if m:
            cur["t"] = int(m.group(1))
        m = re.match(r"Address: (\d+)", txt)
        if m:
            cur["a"] = int(m.group(1))
        m = re.match(r"Command: (\d+)", txt)
        if m:
            cur["c"] = int(m.group(1))
            frames.append(cur)
    return frames


ext = run_sigrok("extended")
exp_ext = [{"s1": 1, "s2": 0 if c & 0x40 else 1, "t": t, "a": a, "c": c} for t, a, c in payloads]
assert ext == exp_ext, f"sigrok extended: expected\n{exp_ext}\ndecoded\n{ext}"

std = run_sigrok("standard")
exp_std = [{"s1": 1, "s2": 0 if c & 0x40 else 1, "t": t, "a": a, "c": c & 0x3F} for t, a, c in payloads]
assert std == exp_std, f"sigrok standard: expected\n{exp_std}\ndecoded\n{std}"

# the decoder must tell the payloads apart (a constant frame would not pass)
assert len({(f["t"], f["a"], f["c"]) for f in ext}) == len(payloads)
print(f"{len(payloads)} frames sent through the mailbox, decoded by sigrok in both modes, raw pin decode agrees")
print("PASS")
