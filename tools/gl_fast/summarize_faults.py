#!/usr/bin/env python3
"""Summarise a stuck-at fault campaign on the netlist (faultsim output) by kind of cell.

usage: summarize_faults.py FAULTS.tsv RESULTS.txt [TOTAL_PINS]
FAULTS.tsv from mkfaults.py (pin number, instance, cell type, pin, net); RESULTS.txt lines "ID detected RUN CLOCK" or "ID undetected", ID = 2*k (stuck-at-0) or 2*k+1 (stuck-at-1),
k the line of FAULTS.tsv. Prints how many of the sampled faults the recorded runs detected, overall and by cell kind, with a 95% interval for the whole netlist.
"""
import collections
import math
import sys

faults = [l.rstrip("\n").split("\t") for l in open(sys.argv[1])]
res = {}
for l in open(sys.argv[2]):
    p = l.split()
    if len(p) >= 2:
        res[int(p[0])] = p[1] == "detected"
total_pins = int(sys.argv[3]) if len(sys.argv) > 3 else None


def kind(cell):
    c = cell.replace("sg13cmos5l_", "")
    if c.startswith(("dfr", "dfs", "df")):
        return "flip-flop"
    if c.startswith("dl") and not c.startswith("dlyg"):
        return "latch"
    if c.startswith(("buf", "dlygate")):
        return "buffer / delay"
    if c.startswith("inv"):
        return "inverter"
    if c.startswith(("mux",)):
        return "multiplexer"
    if c.startswith(("tie",)):
        return "tie cell"
    return "gate"


by = collections.defaultdict(lambda: [0, 0])
n = d = 0
for i, f in enumerate(faults):
    for sv in (0, 1):
        r = res.get(2 * i + sv)
        if r is None:
            continue
        n += 1
        d += r
        k = kind(f[2])
        by[k][0] += 1
        by[k][1] += r


def wilson(k, n, z=1.96):
    if n == 0:
        return 0.0, 0.0
    p = k / n
    den = 1 + z * z / n
    c = p + z * z / (2 * n)
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    return (c - h) / den, (c + h) / den


lo, hi = wilson(d, n)
print("faults simulated: %d, detected %d (%.2f%%), 95%% interval for the whole netlist %.2f%% to %.2f%%" % (n, d, 100.0 * d / max(1, n), 100 * lo, 100 * hi))
for k, (nn, dd) in sorted(by.items()):
    a, b = wilson(dd, nn)
    print("  %-16s %5d simulated, %5d detected (%.1f%%; interval %.1f%% to %.1f%%)" % (k, nn, dd, 100.0 * dd / nn, 100 * a, 100 * b))
if total_pins:
    print("the netlist has %d faultable pins (%d stuck-at faults); the sample is %d faults" % (total_pins, 2 * total_pins, n))
und = [(i // 2, i % 2) for i, r in sorted(res.items()) if not r]
print("undetected, first 15:")
for k, sv in und[:15]:
    print("   stuck-at-%d  %s %s %s -> %s" % (sv, faults[k][2].replace("sg13cmos5l_", ""), faults[k][1], faults[k][3], faults[k][4]))
