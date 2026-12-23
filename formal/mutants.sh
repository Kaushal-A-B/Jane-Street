#!/bin/sh
# Sanity check of the properties ("are they too weak?"). Each mutant puts one wrong
# connection into a copy of the RTL (the same copy run.sh builds, with one exact text
# replaced), and the bounded check must find a counterexample within the given depth.
# A mutant that survives is reported as SURVIVED: the properties (or the depth) are then
# too weak to see that bug. The mutants here are limited to what is reachable at the depth
# used; deeper bugs (anything that needs a program to run first) are not tested.
# Usage: formal/mutants.sh [name ...]   (needs sby, yosys and z3 on the path, like run.sh)
# Writes formal/mutants.log.
here=$(cd "$(dirname "$0")" && pwd)
root=$(dirname "$here")
out=$here/mutants.log
want="$*"
{ "$here/run.sh" --header; echo; } > "$out"
n_caught=0; n_surv=0
run_mutant() {   # name depth from to
  name=$1; depth=$2; from=$3; to=$4
  if [ -n "$want" ]; then case " $want " in *" $name "*) ;; *) return ;; esac; fi
  work=$here/build_mutant_$name
  start=$(date +%s)
  if FORMAL_WORK="$work" FORMAL_LOG= FORMAL_DEPTH=$depth FORMAL_MUTANT_FROM="$from" FORMAL_MUTANT_TO="$to" \
       "$here/run.sh" bmc > "$work.out" 2>&1; then
    res="SURVIVED"; n_surv=$((n_surv + 1)); what=
  else
    if grep -q "failed assertion" "$work.out"; then res="caught  "; n_caught=$((n_caught + 1))
    else res="ERROR   "; fi
    what=$(grep -m1 "failed assertion" "$work.out" | sed 's/.*failed assertion //; s/.* at \(.*props.vh:[0-9]*\).*in step \([0-9]*\).*/\1 step \2/')
  fi
  line="$res $name (bmc depth $depth, $(( $(date +%s) - start )) s) $what"
  echo "$line" | tee -a "$out"
}
# ---- host-reachable bugs, depth 4 ----
run_mutant host_setpc_hits_thread0  4 "if (h_setpc) pc[cmd_addr[1:0]] <= cmd_wdata[7:0];" "if (h_setpc) begin pc[cmd_addr[1:0]] <= cmd_wdata[7:0]; pc[0] <= cmd_wdata[7:0]; end"
run_mutant host_setpc_wrong_thread  4 "if (h_setpc) pc[cmd_addr[1:0]] <= cmd_wdata[7:0];" "if (h_setpc) pc[cmd_addr[1:0] + 2'd1] <= cmd_wdata[7:0];"
run_mutant barrel_counter_skips     4 "c2 <= c2 + 2'd1;" "c2 <= c2 + 2'd2;"
run_mutant stage1_copy_counts_back  4 "c1q_n <= c1q_n - 2'd1;" "c1q_n <= c1q_n + 2'd1;"
run_mutant pinown_by_other_command  4 "end else if (cmd_pulse && cmd == H_PINOWN) begin" "end else if (cmd_pulse && (cmd == H_PINOWN || cmd == H_RDPC)) begin"
# ---- reset bugs, depth 3 ----
run_mutant reset_forgets_late       3 "late[g]   <= 1'b0;" "late[g]   <= late[g];"
run_mutant reset_forgets_own_hi     3 "own_hi <= 16'h0;" "own_hi <= own_hi;"
run_mutant reset_crcn_wrong         3 "crcn[g] <= 5'd8;" "crcn[g] <= 5'd7;"
run_mutant reset_leaves_iw_go       3 "iw_go <= rst_n && h_wri;" "iw_go <= h_wri;"
run_mutant reset_leaves_pout        3 "pout[g]   <= 16'h0;" "pout[g]   <= pout[g];"
echo "mutants: $n_caught caught, $n_surv survived" | tee -a "$out"
[ "$n_surv" = 0 ]
