#!/bin/sh
# Mutation check: each mutant breaks one thing in a copy of the RTL, and the proof must fail.
# Usage: formal/mutate.sh   (needs sby and z3 on the path, like run.sh)
here=$(cd "$(dirname "$0")" && pwd)
root=$(dirname "$here")
SBY=${SBY:-sby}
run_mutant() {
  name=$1; from=$2; to=$3
  work=$here/build_mut_$name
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
  cp "$here/core.sby" "$work/"; cd "$work"
  if $SBY -f core.sby prove > log.txt 2>&1; then echo "MUTANT SURVIVED: $name"; else echo "killed: $name"; fi
  cd "$here"
}
run_mutant regs_wrong_thread  "regs[{t3, rd3}] <= res3;"  "regs[{t2, rd3}] <= res3;"
run_mutant timed_write_immediate  "CSR_TOUT: begin sout[g] <= res3; pend[g] <= 1'b1; end"  "CSR_TOUT: begin sout[g] <= res3; pout[g] <= res3; pend[g] <= 1'b1; end"
run_mutant phase_skips  "phase[g] <= sum[23:0];"  "phase[g] <= sum[23:0] + {23'h0, wr};"
run_mutant pc_leak  "if (h_setpc) pc[cmd_addr[1:0]] <= cmd_wdata[7:0];"  "if (h_setpc) begin pc[cmd_addr[1:0]] <= cmd_wdata[7:0]; pc[0] <= cmd_wdata[7:0]; end"
