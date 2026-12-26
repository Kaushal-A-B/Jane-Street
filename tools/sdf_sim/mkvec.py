#!/usr/bin/env python3
"""Turn a recorded run (tools/gl_fast/export_dump.py text) into per-clock vectors for the delay-annotated testbench sdf_tb.v.

usage: mkvec.py TRACE.txt CLOCKS [START] > VECTORS.hex
one line per clock k = 1..CLOCKS: ui_in uio_in (applied just after edge k-1) and the model's uo_out uio_out uio_oe (expected just before edge k), 5 bytes in hex.
The stimulus is exactly that of tools/gl_fast/trace.h (host frames of 400 clocks, input-pin changes).
"""
import sys

path, n = sys.argv[1], int(sys.argv[2])
SCK, MOSI, CSN = 5, 6, 7
frames, ev, outs, cycles = [], [], [], 0
for line in open(path):
    p = line.split()
    if not p:
        continue
    if p[0] == "C":
        cycles = int(p[1])
    elif p[0] == "F":
        frames.append(tuple(int(x) for x in p[1:5]))
    elif p[0] == "I":
        ev.append((int(p[1]), 2, int(p[2]), int(p[3])))
    elif p[0] == "O":
        outs.append(tuple(int(x) for x in p[1:5]))
t = 0
for c, cmd, addr, w in frames:
    s = max(c, t)
    word = (cmd << 24) | (addr << 16) | (w & 0xFFFF)
    ev.append((s, 0, CSN, 0))
    for i in range(32):
        ev.append((s + 4 + 12 * i, 0, MOSI, (word >> (31 - i)) & 1))
        ev.append((s + 4 + 12 * i, 0, SCK, 0))
        ev.append((s + 10 + 12 * i, 0, SCK, 1))
    ev.append((s + 388, 0, SCK, 0))
    ev.append((s + 392, 0, CSN, 1))
    t = s + 400
ev.sort(key=lambda e: e[0])          # stable, like std::stable_sort
ui, uio = 1 << CSN, 0
ne = no = 0
cur = (0, 0, 0, 0)
n = min(n, cycles)
print("%02x%02x%02x%02x%02x" % (ui, uio, 0, 0, 0), file=sys.stderr) if False else None
for k in range(1, n + 1):
    while ne < len(ev) and ev[ne][0] <= k - 1:
        _, kind, a, b = ev[ne]; ne += 1
        if kind == 0:
            ui = (ui & ~(1 << a)) | (b << a)
        else:
            ui = (ui & ~0x1F) | (a & 0x1F); uio = b
    while no < len(outs) and outs[no][0] <= k:
        cur = outs[no]; no += 1
    print("%02x%02x%02x%02x%02x" % (ui, uio, cur[1], cur[2], cur[3]))
