#!/usr/bin/env python3
"""Cut a Liberty file down to the cells a netlist uses (Yosys's Liberty reader stops at the first cell without a logic function)."""
import re, sys
lib, net, out = sys.argv[1:4]
used = set(re.findall(r"\bsg13[a-z0-9]*_[a-z0-9_]+", open(net).read()))
text = open(lib).read()
i = text.index("cell (")
head, body = text[:i], text[i:]
cells, pos = [], 0
for m in re.finditer(r'cell\s*\(\s*"?([A-Za-z0-9_]+)"?\s*\)\s*\{', body):
    if m.start() < pos:
        continue
    depth, j = 0, m.end() - 1
    while True:
        c = body[j]
        depth += (c == "{") - (c == "}")
        j += 1
        if depth == 0:
            break
    cells.append((m.group(1), body[m.start():j]))
    pos = j
keep = [t for n, t in cells if n in used]
open(out, "w").write(head + "\n".join(keep) + "\n}\n")
print(f"{len(keep)} of {len(cells)} cells kept")
