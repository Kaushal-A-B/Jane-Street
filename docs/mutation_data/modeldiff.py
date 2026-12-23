#!/usr/bin/env python3
"""From the log of a failed proof (prove_equiv.sh, `sat -show-ports`): which outputs of the cut differ between the original (gold) and the
mutant (gate) in the counterexample, and the value of every register output (q:...) the counterexample uses that is 1.

    modeldiff.py prove.log
"""
import re
import sys

lines = open(sys.argv[1], errors="replace").read().splitlines()
start = max(i for i, l in enumerate(lines) if l.startswith("SAT proof finished"))
val = {}
for l in lines[start:]:
    m = re.match(r"\s+\\(\S.*?)\s{2,}(\d+)\s+([0-9a-f]+)\s+([01]+)\s*$", l)
    if m:
        val[m.group(1)] = int(m.group(2))
diff = sorted(k[5:] for k in val if k.startswith("gold_") and "gate_" + k[5:] in val and val["gold_" + k[5:]] != val["gate_" + k[5:]])
print(f"{len(diff)} cut outputs differ:")
for k in diff[:20]:
    print(f"  {k}: original {val['gold_' + k]}, mutant {val['gate_' + k]}")
ones = sorted(k for k, v in val.items() if k.startswith("in_q:") and v)
print(f"registers that are nonzero in the counterexample ({len(ones)}): " + ", ".join(k[5:] for k in ones[:60]) + (" ..." if len(ones) > 60 else ""))
