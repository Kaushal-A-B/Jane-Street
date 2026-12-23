#!/bin/bash
# Is the routed gate-level netlist the same circuit as the RTL?
#
#   formal/netlist_equiv.sh NETLIST.v LIBERTY.lib [plant[:MODE]]
#
# The netlist is the one the Tiny Tapeout flow writes (tt_submission/<top>.v), the Liberty file is the PDK's standard-cell library
# (its cell functions define what each cell does). Registers of the RTL and of the netlist are matched one to one by name, the
# kind of every register is compared (flop or latch, clock edge, asynchronous reset and its value), every register and the SRAM
# macro are cut out (outputs become inputs, inputs become outputs), and a SAT solver proves that the logic between the cuts is the
# same in both designs, for every value of the inputs. See formal/netlist_cut.py and docs/equivalence.md for what is and is not covered.
#
# With `plant` a fault is put into a copy of the netlist first and the check must FAIL: that shows it can. MODE is one of
#   nand2      a NAND2 becomes a NOR2 (the default)         dlogic     the D input of one flop is inverted
#   resetval   one flop resets to 1 instead of 0            resetkind  one flop loses its asynchronous reset
#   enpol      one latch is transparent on the other level  sram       two address pins of the SRAM macro are swapped
#   all        every mode above, one after the other
# Exit status: 0 when the proof succeeds (no plant) or when every planted fault is caught (plant); 1 otherwise.
# Needs yowasp-yosys (pip install yowasp-yosys) or yosys >= 0.50 as $YOSYS, and python3.
set -euo pipefail
NL=$(realpath "$1"); LIB=$(realpath "$2"); PLANT=${3:-}
ROOT=$(cd "$(dirname "$0")/.." && pwd)
YOSYS=${YOSYS:-yowasp-yosys}
BASE=${EQUIV_WORK:-$(mktemp -d)}
MODES="nand2 dlogic resetval resetkind enpol sram"

# put a fault into the netlist copy $1 (mode $2)
plant_fault() {
python3 - "$1" "$2" <<'PY'
import re, sys
p, mode = sys.argv[1], sys.argv[2]
t = open(p).read()
tie = set(n.strip() for n in re.findall(r"sg13cmos5l_tiehi\s+\S+\s*\(\s*\.L_HI\(([^)]*)\)", t))
def insts(cell):
    return list(re.finditer(r"\n[ \t]*%s[ \t]+(\S+)[ \t]*\((.*?)\);" % cell, t, re.S))
def pins(m):                    # an escaped name needs a space before the closing parenthesis
    return {a: (b.strip() + " ") if b.strip().startswith("\\") else b.strip() for a, b in re.findall(r"\.(\w+)\(([^()]*)\)", m.group(2))}
def replace(m, new):
    global t
    t = t[:m.start()] + "\n " + new + t[m.end():]
if mode == "nand2":
    i = t.index(" sg13cmos5l_nand2_1 ", len(t) // 2)
    t = t[:i] + " sg13cmos5l_nor2_1 " + t[i + len(" sg13cmos5l_nand2_1 "):]
    msg = "one NAND2 is now a NOR2"
elif mode == "dlogic":
    ms = insts("sg13cmos5l_dfrbpq_1"); m = ms[len(ms) // 2]; pn = pins(m)
    t = t[:m.start()] + m.group(0).replace(".D(%s)" % pn["D"].strip(), ".D(plant_dn)") + t[m.end():]
    t = t.replace("endmodule", " wire plant_dn;\n sg13cmos5l_inv_1 plant_inv (.A(%s), .Y(plant_dn));\nendmodule" % pn["D"].strip(), 1)
    msg = "the D input of flop %s (Q=%s) is inverted" % (m.group(1), pn["Q"].strip())
elif mode in ("resetval", "resetkind"):
    m = next(m for m in insts("sg13cmos5l_dfrbpq_1") if pins(m)["RESET_B"] not in tie); pn = pins(m)   # a flop whose reset is really used
    if mode == "resetval":      # reset to 1 instead of 0: the PDK's set/reset flop, reset pin tied off, set pin on the reset net
        replace(m, "sg13cmos5l_sdfbbp_1 %s (.CLK(%s), .D(%s), .SCD(1'b0), .SCE(1'b0), .SET_B(%s), .RESET_B(1'b1), .Q(%s));"
                % (m.group(1), pn["CLK"], pn["D"], pn["RESET_B"], pn["Q"]))
        msg = "flop %s (Q=%s) resets to 1 instead of 0" % (m.group(1), pn["Q"].strip())
    else:                       # the asynchronous reset is gone
        replace(m, "sg13cmos5l_dfrbpq_1 %s (.CLK(%s), .D(%s), .RESET_B(1'b1), .Q(%s));" % (m.group(1), pn["CLK"], pn["D"], pn["Q"]))
        msg = "flop %s (Q=%s) has lost its asynchronous reset" % (m.group(1), pn["Q"].strip())
elif mode == "enpol":
    ms = insts("sg13cmos5l_dlhq_1"); m = ms[len(ms) // 2]; pn = pins(m)
    replace(m, "sg13cmos5l_dllrq_1 %s (.D(%s), .GATE_N(%s), .RESET_B(1'b1), .Q(%s));" % (m.group(1), pn["D"], pn["GATE"], pn["Q"]))
    msg = "latch %s (Q=%s) is transparent when its enable is low instead of high" % (m.group(1), pn["Q"].strip())
elif mode == "sram":
    m = re.search(r"(\.A_ADDR\(\{)\s*([^,]+),\s*([^,]+),", t)
    assert m.group(2).strip() != m.group(3).strip()
    t = t[:m.start()] + "%s%s,\n    %s," % (m.group(1), m.group(3).strip(), m.group(2).strip()) + t[m.end():]
    msg = "the two top address pins of the SRAM macro (A_ADDR[7], A_ADDR[6]) are swapped"
else:
    sys.exit("unknown plant mode " + mode)
open(p, "w").write(t)
print("planted a fault:", msg)
PY
}

# prove WORKDIR: the netlist is WORKDIR/netlist.v. Returns 0 if it is proven equivalent, 1 if not (the message says at which
# stage: the comparison of the registers, or the SAT proof), 2 if a tool failed.
prove() {
  local W=$1 rc=0
  python3 "$ROOT/formal/trim_lib.py" "$LIB" "$W/netlist.v" "$W/used.lib" || return 2
  cat > "$W/flow.ys" <<EOF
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
dffunmap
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
  ( cd "$W" && $YOSYS -q -l flow.log flow.ys > flow.out 2>&1 ) || { tail -5 "$W/flow.out"; return 2; }
  rm -f "$W/cut.json"
  python3 "$ROOT/formal/netlist_cut.py" "$W/gold_flat.json" "$W/gate_flat.json" "$W/cut.json" > "$W/cut.txt" 2>&1 || rc=$?
  sed 's/^/  /' "$W/cut.txt"
  if [ $rc -ne 0 ]; then
    if grep -qE "Traceback|UNSUPPORTED|cannot interpret" "$W/cut.txt"; then return 2; fi
    echo "NOT EQUIVALENT at the comparison of the registers and the SRAM macro (see $W/cut.txt)"; return 1
  fi
  cat > "$W/prove.ys" <<EOF
read_json cut.json
miter -equiv -ignore_gold_x -flatten -make_outputs gold gate m
hierarchy -top m
sat -verify -prove trigger 0 -timeout 3000 m
EOF
  ( cd "$W" && $YOSYS -q -l prove.log prove.ys > prove.out 2>&1 ) || true
  if grep -q "SAT proof finished - no model found: SUCCESS" "$W/prove.log"; then
    echo "EQUIVALENT: the routed netlist and the RTL compute the same function at every register, output and SRAM pin"; return 0
  fi
  echo "NOT EQUIVALENT in the SAT proof (see $W/prove.log)"; return 1
}

# a fresh work directory $1 with the RTL and the netlist
setup() {
  rm -rf "$1"; mkdir -p "$1/src"
  cp "$ROOT"/src/*.v "$1/src/"
  cp "$NL" "$1/netlist.v"
}

case "$PLANT" in
  "")
    setup "$BASE"
    rc=0; prove "$BASE" || rc=$?
    exit $rc ;;
  plant|plant:*)
    M=${PLANT#plant}; M=${M#:}; [ -n "$M" ] || M=nand2
    [ "$M" = all ] && M=$MODES
    ok=1
    for m in $M; do
      W="$BASE"; [ "$M" = "$MODES" ] && W="$BASE/plant_$m"
      setup "$W"; plant_fault "$W/netlist.v" "$m"
      rc=0; prove "$W" > "$W/result.txt" 2>&1 || rc=$?
      if [ $rc = 0 ]; then
        echo "[$m] the planted fault was NOT detected: the check is vacuous"; ok=0
      elif [ $rc = 1 ]; then
        echo "[$m] the planted fault was detected, as it must be: $(grep -E 'NOT EQUIVALENT' "$W/result.txt" | head -1)"
        grep -E "MISMATCH|FAIL:|UNMATCHED" "$W/result.txt" | head -2 | sed 's/^ */        /' || true
      else
        echo "[$m] a tool failed, the planted fault was not tested (see $W/result.txt)"; ok=0
      fi
    done
    [ $ok = 1 ] ;;
  *) echo "usage: $0 NETLIST.v LIBERTY.lib [plant[:nand2|dlogic|resetval|resetkind|enpol|sram|all]]"; exit 2 ;;
esac
