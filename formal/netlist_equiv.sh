#!/bin/bash
# Is the routed gate-level netlist the same circuit as the RTL?
#
#   formal/netlist_equiv.sh NETLIST.v LIBERTY.lib [plant]
#
# The netlist is the one the Tiny Tapeout flow writes (tt_submission/<top>.v), the Liberty file is the PDK's standard-cell library
# (its cell functions define what each cell does). Registers of the RTL and of the netlist are matched one to one by name, every
# register and the SRAM macro are cut out (outputs become inputs, inputs become outputs), and a SAT solver proves that the logic
# between the cuts is the same in both designs, for every value of the inputs. See formal/netlist_cut.py for what is matched and
# what is not. With `plant` a gate of the netlist is changed first and the proof must FAIL: that shows it can.
# Needs yowasp-yosys (pip install yowasp-yosys) or yosys >= 0.50 as $YOSYS, and python3.
set -euo pipefail
NL=$(realpath "$1"); LIB=$(realpath "$2"); PLANT=${3:-}
ROOT=$(cd "$(dirname "$0")/.." && pwd)
YOSYS=${YOSYS:-yowasp-yosys}
W=${EQUIV_WORK:-$(mktemp -d)}
rm -rf "$W/src"; mkdir -p "$W/src"
cp "$ROOT"/src/*.v "$W/src/"
cp "$NL" "$W/netlist.v"
if [ "$PLANT" = plant ]; then
  python3 - "$W/netlist.v" <<'PY'
import sys, re
p = sys.argv[1]
t = open(p).read()
i = t.index(" sg13cmos5l_nand2_1 ", len(t) // 2)          # a NAND2 in the middle of the design becomes a NOR2
t = t[:i] + " sg13cmos5l_nor2_1 " + t[i + len(" sg13cmos5l_nand2_1 "):]
open(p, "w").write(t)
print("planted a fault: one NAND2 is now a NOR2")
PY
fi
python3 "$ROOT/formal/trim_lib.py" "$LIB" "$W/netlist.v" "$W/used.lib"
cd "$W"
cat > flow.ys <<EOF
read_verilog -sv src/sram_bb.v
read_verilog -sv src/project.v src/pw_core.v src/pw_host.v src/pw_mem.v
hierarchy -top tt_um_protocol_emulator
proc
flatten
memory_map
opt -fast
techmap
opt -fast
dffunmap
splitnets
opt_clean
rename -wire
design -stash gold_d
read_liberty -overwrite -ignore_miss_dir -ignore_miss_data_latch used.lib
read_verilog -sv netlist.v
hierarchy -top tt_um_protocol_emulator
flatten
techmap
opt -fast
select -set cellw w:* a:hdlname %i
rename -hide @cellw
select -clear
opt_clean
rename -wire
design -stash gate_d
design -load gold_d
write_json -noscopeinfo gold_flat.json
design -load gate_d
write_json -noscopeinfo gate_flat.json
EOF
$YOSYS -q -l flow.log flow.ys > flow.out 2>&1 || { tail -5 flow.out; exit 1; }
python3 "$ROOT/formal/netlist_cut.py" gold_flat.json gate_flat.json cut.json
cat > prove.ys <<EOF
read_json cut.json
miter -equiv -ignore_gold_x -flatten -make_outputs gold gate m
hierarchy -top m
sat -verify -prove trigger 0 -timeout 3000 m
EOF
set +e
$YOSYS -q -l prove.log prove.ys > prove.out 2>&1
set -e
if grep -q "SAT proof finished - no model found: SUCCESS" prove.log; then
  if [ "$PLANT" = plant ]; then echo "the planted fault was NOT detected: the proof is vacuous"; exit 1; fi
  echo "EQUIVALENT: the routed netlist and the RTL compute the same function at every register, output and SRAM pin"
else
  if [ "$PLANT" = plant ]; then echo "the planted fault was detected, as it must be"; exit 0; fi
  echo "NOT EQUIVALENT (see $W/prove.log)"; exit 1
fi
