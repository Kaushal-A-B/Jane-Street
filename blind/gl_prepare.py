#!/usr/bin/env python3
"""Make the gate-level simulation of the submitted netlist work in Icarus Verilog.

The IHP standard-cell models drive their flip-flops through wires called delayed_CLK, delayed_D, delayed_RESET_B ... that a
`$setuphold` timing check is supposed to drive. Icarus does not drive them, so every flip-flop stays undefined and the whole
chip reads X (the Tiny Tapeout CI does not show this because its tests pass there, so its flow must treat the models differently).
This script copies a fetched PDK tree and, for each such wire, adds `assign delayed_X = X;`: the same function with zero delay,
which is what a functional gate-level simulation means. The netlist itself is not touched. It also adds an empty stub for the IO
cell library that test/Makefile lists (the netlist uses no IO cell).

usage: blind/gl_prepare.py PDK_ROOT_SRC PDK_ROOT_DST      (PDK_ROOT_SRC is the directory that contains ihp-sg13cmos5l)
then:  PDK_ROOT=PDK_ROOT_DST GATES=yes make -C test ...   with the netlist copied to test/gate_level_netlist.v
"""
import os
import re
import shutil
import sys

src, dst = sys.argv[1:3]
rel = "ihp-sg13cmos5l/libs.ref/sg13cmos5l_stdcell/verilog"
shutil.rmtree(dst, ignore_errors=True)
os.makedirs(os.path.join(dst, rel))
os.makedirs(os.path.join(dst, "ihp-sg13cmos5l/libs.ref/sg13cmos5l_io/verilog"))
open(os.path.join(dst, "ihp-sg13cmos5l/libs.ref/sg13cmos5l_io/verilog/sg13cmos5l_io.v"), "w").write("// empty: the netlist instantiates no IO cell\n")
for f in os.listdir(os.path.join(src, rel)):
    if f.endswith("_udp.v"):
        shutil.copy(os.path.join(src, rel, f), os.path.join(dst, rel, f))
text = open(os.path.join(src, rel, "sg13cmos5l_stdcell.v")).read()
count = [0]


def fix(m):
    names = [x.strip() for x in m.group(1).split(",")]
    count[0] += 1
    return m.group(0) + "\n" + "".join("assign %s = %s;\n" % (x, x[len("delayed_"):]) for x in names)


text = re.sub(r"wire\s+((?:delayed_\w+\s*,?\s*)+);", fix, text)
open(os.path.join(dst, rel, "sg13cmos5l_stdcell.v"), "w").write(text)
print("patched %d declarations of delayed_* wires" % count[0])
