#!/usr/bin/env python3
"""Make a fault-injectable copy of the gate-level netlist.

Every output pin of every logic cell (gates, flip-flops, latches, tie cells, buffers) drives its net through
    net = (raw & ~fm0[k]) | fm1[k]
where fm0 and fm1 are new input ports of the top module. Setting bit k of fm0 makes that pin read 0 (stuck-at-0), setting bit k of fm1 makes it read 1
(stuck-at-1); with both clear the chip is the original netlist. Fill, decap and antenna cells have no output and are not touched; the SRAM macro is not
faulted here (its outputs are, as the nets they drive, through the cells that read them: no, they are not: see faults.tsv, which lists exactly the pins that are).

usage: mkfaults.py NETLIST.v CELLS.v OUT.v FAULTS.tsv
"""
import os
import re
import sys

netlist = open(sys.argv[1]).read()
cells = open(sys.argv[2]).read()
outpins = {}
for m in re.finditer(r"^module\s+(sg13cmos5l_\w+)\s*\((.*?)^endmodule", cells, re.M | re.S):
    outpins[m.group(1)] = re.findall(r"^\s*output\s+(?:reg\s+)?(\w+)\s*;", m.group(2), re.M)

inst_re = re.compile(r"^(\s*)(sg13cmos5l_\w+)\s+(\\\S+\s|\w+)\s*\((.*?)\);", re.M | re.S)
conn_re = re.compile(r"\.(\w+)\(\s*([^()]*?)\s*\)", re.S)
# FAULT_PINS=lo:hi makes only the pins numbered lo .. hi-1 (in the order of the full list) faultable, with local mask bits 0 .. hi-lo-1; the other
# pins are left as they are, so that the simulator can optimise them. The full list keeps the numbering of FAULTS.tsv in every case.
# FAULT_LIST=file: a file with one pin number per line (numbers as in FAULTS.tsv, counted over the full list); only those pins are faultable
only = None
if os.environ.get("FAULT_LIST"):
    only = {int(x) for x in open(os.environ["FAULT_LIST"]).read().split()}
lo_hi = os.environ.get("FAULT_PINS")
LO, HI = (int(x) for x in lo_hi.split(":")) if lo_hi else (0, 1 << 60)
seen = [0]
faults = []
skipped = []
extra = []


def fix(m):
    indent, ctype, iname, body = m.group(1), m.group(2), m.group(3).strip(), m.group(4)
    outs = outpins.get(ctype, [])
    if not outs:
        return m.group(0)

    def sub(cm):
        pin, net = cm.group(1), cm.group(2)
        if pin not in outs or not net or net.startswith("{"):
            return cm.group(0)
        if "clk" in net:       # the clock tree: a derived clock makes the simulator evaluate every flip-flop group separately and slowly
            skipped.append((iname, ctype, pin, net))
            return cm.group(0)
        g = seen[0]
        seen[0] += 1
        if not LO <= g < HI or (only is not None and g not in only):
            return cm.group(0)
        k = len(faults)
        faults.append((g, iname, ctype, pin, net))
        w = "fw%d" % k
        extra.append("wire %s;\nassign %s = (%s & ~fm0[%d]) | fm1[%d];" % (w, net if not net.startswith("\\") else net + " ", w, k, k))
        return ".%s(%s)" % (pin, w)
    body2 = conn_re.sub(sub, body)
    return "%s%s %s (%s);" % (indent, ctype, m.group(3).strip() + " ", body2)


text = inst_re.sub(fix, netlist)
n = len(faults)
if n == 0:
    open(sys.argv[3], "w").write(text)
    open(sys.argv[4], "w").write("")
    sys.exit(0)
text = re.sub(r"^module\s+tt_um_protocol_emulator\s*\(", "module tt_um_protocol_emulator (fm0, fm1,\n    ", text, count=1, flags=re.M)
text = text.replace(" input clk;", " input [%d:0] fm0;\n input [%d:0] fm1;\n input clk;" % (n - 1, n - 1), 1)
text = text.rstrip()
assert text.endswith("endmodule")
text = text[: -len("endmodule")] + "\n" + "\n".join(extra) + "\nendmodule\n"
open(sys.argv[3], "w").write(text)
with open(sys.argv[4], "w") as f:
    for k, iname, ctype, pin, net in faults:
        f.write("%d\t%s\t%s\t%s\t%s\n" % (k, iname, ctype, pin, net))
with open(sys.argv[4] + ".skipped", "w") as f:
    for r in skipped:
        f.write("\t".join(r) + "\n")
sys.stderr.write("%d clock-tree pins left out (see FAULTS.tsv.skipped)\n" % len(skipped))
sys.stderr.write("%d faultable output pins in this netlist (%d stuck-at faults); %d pins in all\n" % (n, 2 * n, seen[0]))
