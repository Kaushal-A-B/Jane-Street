#!/usr/bin/env python3
"""Make the netlist and an SDF of the layout flow usable by Icarus Verilog's SDF annotator.

Icarus cannot take (a) the escaped instance names `core\\.dram\\.sram...` (the SRAM macro and the tie cells named after it): they become core_dram_sram...;
(b) the SRAM macro's per-bit IOPATH entries `A_CLK -> A_DOUT[i]`: the macro's CELL is cut out of the SDF, and its clock-to-output delay
(5.0 ns, the same for all bits to 0.05 ns) is put into a copy of the SRAM model's own `specify` line instead (the largest rise and fall of the bits).

usage: prep.py NETLIST.v SDF SRAM_MODEL.v OUT_DIR       writes OUT_DIR/nl.v, OUT_DIR/design.sdf, OUT_DIR/sram.v
"""
import os
import re
import sys

nl, sdf, sram, out = sys.argv[1:5]
os.makedirs(out, exist_ok=True)
open(os.path.join(out, "nl.v"), "w").write(open(nl).read().replace("\\core.dram.sram", "core_dram_sram"))
text = open(sdf).read().replace("core\\.dram\\.sram", "core_dram_sram")
i = text.index('(CELLTYPE "RM_IHPSG13_1P_256x16_c2_bm_bist")')
start = text.rfind("(CELL", 0, i)
depth, j = 0, start
while True:
    c = text[j]
    if c == "(":
        depth += 1
    elif c == ")":
        depth -= 1
        if depth == 0:
            break
    j += 1
block = text[start:j + 1]
rise = fall = 0.0
for m in re.finditer(r"IOPATH A_CLK A_DOUT\[\d+\] \(([\d.]+):([\d.]+):([\d.]+)\) \(([\d.]+):([\d.]+):([\d.]+)\)", block):
    rise = max(rise, float(m.group(2))); fall = max(fall, float(m.group(5)))
open(os.path.join(out, "design.sdf"), "w").write(text[:start] + text[j + 1:])
model = open(sram).read()
assert model.count("(posedge A_CLK *> (A_DOUT : A_DIN)) = (1.0, 1.0);") == 1
model = model.replace("(posedge A_CLK *> (A_DOUT : A_DIN)) = (1.0, 1.0);", "(posedge A_CLK *> (A_DOUT : A_DIN)) = (%.3f, %.3f);" % (rise, fall))
open(os.path.join(out, "sram.v"), "w").write(model)
print("SRAM clock-to-output: rise %.3f ns, fall %.3f ns" % (rise, fall))
