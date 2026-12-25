#!/usr/bin/env python3
"""Turn a run dump of the blind bench (blind/harness.py, JSON) into the text the C++ replayer reads.

usage: export_dump.py DUMP.json > DUMP.txt
lines: C cycles | F cycle cmd addr wdata (host frame) | I cycle ui uio (input pins) | O cycle uo_out uio_out uio_oe (the model's outputs on every change)
"""
import json
import sys

d = json.load(open(sys.argv[1]))
out = ["C %d" % d["cycles"]]
out += ["F %d %d %d %d" % tuple(f) for f in d["frames"]]
out += ["I %d %d %d" % tuple(i) for i in d["inputs"]]
out += ["O %d %d %d %d" % (c, uo & 0x7F, uio, oe) for c, uo, uio, oe in d["outputs"]]
sys.stdout.write("\n".join(out) + "\n")
