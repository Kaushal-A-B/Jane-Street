#!/bin/sh
# Sanity check of the properties: each mutant puts one wrong connection into a copy of
# the RTL that a host command can reach within a few clocks, and the bounded check must
# find a counterexample. A mutant that survives would mean the properties are too weak.
# Usage: formal/mutants.sh   (needs sby and z3 on the path, like run.sh)
here=$(cd "$(dirname "$0")" && pwd)
root=$(dirname "$here")
SBY=${SBY:-sby}
run_mutant() {
  name=$1; from=$2; to=$3
  work=$here/build_mutant_$name
  rm -rf "$work"; mkdir -p "$work"
  awk -v props="$here/props.vh" '
    /^endmodule/ { print "`ifdef FORMAL"; print "`include \"" props "\""; print "`endif" }
    { print }' "$root/src/pw_core.v" | sed 's/localparam IMEM_WORDS = 160;/localparam IMEM_WORDS = 16;/' > "$work/pw_core.v"
  python3 - "$work/pw_core.v" "$from" "$to" <<'PY'
import sys
p, a, b = sys.argv[1:4]
s = open(p).read()
assert s.count(a) == 1, (a, s.count(a))
open(p, "w").write(s.replace(a, b))
PY
  sed 's/^bmc: depth 16/bmc: depth 4/' "$here/core.sby" > "$work/core.sby"
  cd "$work"
  if $SBY -f core.sby bmc > log.txt 2>&1; then echo "SURVIVED  $name"; else echo "caught    $name"; fi
  cd "$here"
}
run_mutant host_setpc_hits_thread0 "if (h_setpc) pc[cmd_addr[1:0]] <= cmd_wdata[7:0];" "if (h_setpc) begin pc[cmd_addr[1:0]] <= cmd_wdata[7:0]; pc[0] <= cmd_wdata[7:0]; end"
run_mutant host_setpc_wrong_thread "if (h_setpc) pc[cmd_addr[1:0]] <= cmd_wdata[7:0];" "if (h_setpc) pc[cmd_addr[1:0] + 2'd1] <= cmd_wdata[7:0];"
run_mutant barrel_counter_skips "c2 <= c2 + 2'd1;" "c2 <= c2 + 2'd2;"
