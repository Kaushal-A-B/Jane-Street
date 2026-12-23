#!/bin/bash
# Is a mutant the same circuit as the original RTL?
#
#   prove_equiv.sh MUTANT_SRC_DIR WORKDIR
#
# MUTANT_SRC_DIR holds src/*.v of the mutant (mutant_src.py writes it). WORKDIR keeps gold_flat.json (the unmodified RTL, flattened,
# made once) and the logs. Both designs go through the flow of formal/netlist_equiv.sh (proc, flatten, memory_map, techmap), their
# registers are matched by name and cut out with formal/netlist_cut.py (the SRAM macro is cut too: its outputs are shared free inputs,
# its inputs are compared), and one SAT call must show that, for every value of the inputs and of the register outputs, every register
# input, output pin and SRAM input is the same in both designs. If it does, the mutant is equivalent to the original for every reachable
# state too. If it does not, the logic differs for SOME state; whether that state can be reached is a separate question.
# No `-ignore_gold_x` on the miter: with Yosys 0.33 and plain `sat` it makes the comparison skip every bit where the original's value is 0
# (an undefined bit is modelled as 0), which proved a mutant that clears a flag instead of setting it 'equivalent'. The undefined constants
# the flow leaves in dead branches (a `x` input of a mux whose select is never that branch) are the same in both designs.
# Prints: EQUIVALENT, or NOT-PROVEN (a model is in WORKDIR/prove.log).
set -euo pipefail
MUT=$(realpath "$1"); W=$(realpath -m "${2:?workdir}"); mkdir -p "$W"
ROOT=$(cd "$(dirname "$0")/../.." && pwd)
YOSYS=${YOSYS:-yosys}
flow() {   # flow SRC_DIR OUT.json
  local d; d=$(mktemp -d); cp "$1"/*.v "$d/"
  ( cd "$d"; cat > f.ys <<'YS'
read_verilog -sv sram_bb.v
read_verilog -sv project.v pw_core.v pw_host.v pw_mem.v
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
write_json out.json
YS
    $YOSYS -q -l f.log f.ys > f.out 2>&1 || { tail -5 f.out; exit 1; } )
  mv "$d/out.json" "$2"; rm -rf "$d"
}
[ -s "$W/gold_flat.json" ] || flow "$ROOT/src" "$W/gold_flat.json"
flow "$MUT/src" "$W/mut_flat.json"
python3 "$ROOT/formal/netlist_cut.py" "$W/gold_flat.json" "$W/mut_flat.json" "$W/cut.json" > "$W/cut.log" 2>&1 || { tail -3 "$W/cut.log"; echo "NOT-PROVEN (registers of the mutant do not match the original's)"; exit 2; }
cat > "$W/prove.ys" <<YS
read_json cut.json
miter -equiv -flatten -make_outputs gold gate m
hierarchy -top m
flatten
opt -fast
opt_merge -share_all
opt -fast
opt_clean -purge
sat -verify -prove trigger 0 -show-ports -timeout 3000 m
YS
cd "$W"
set +e
$YOSYS -q -l prove.log prove.ys > prove.out 2>&1
set -e
if grep -q "SAT proof finished - no model found: SUCCESS" prove.log; then echo "EQUIVALENT"; else echo "NOT-PROVEN (see $W/prove.log)"; exit 1; fi
