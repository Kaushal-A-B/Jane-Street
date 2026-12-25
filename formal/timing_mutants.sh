#!/bin/sh
# The timing proof must fail on deliberately wrong RTL. Each line below replaces one exact text of
# src/pw_core.v (in the built copy only; the chip sources are not touched) and formal/timing.sh must then
# NOT prove. Writes formal/timing_mutants.log.
#   formal/timing_mutants.sh [name ...]
set -u
here=$(cd "$(dirname "$0")" && pwd)
log=$here/timing_mutants.log
only="$*"
n=0; caught=0
{ echo "# timing proof mutants: each wrong RTL must make formal/timing.sh fail"
  echo "# date:       $(date -u +%Y-%m-%dT%H:%M:%SZ)"
  echo "# git HEAD:   $(git -C "$here/.." rev-parse HEAD 2>/dev/null || echo unknown)"
  echo; } > "$log"
while IFS='|' read -r name from to count; do
  case "$name" in ''|'#'*) continue ;; esac
  if [ -n "$only" ] && ! echo " $only " | grep -q " $name "; then continue; fi
  n=$((n + 1))
  rc=0
  TIMING_LOG= TIMING_WORK="$here/build_timing_$name" TIMING_MUTANT_FROM="$from" TIMING_MUTANT_TO="$to" TIMING_MUTANT_COUNT="${count:-1}" "$here/timing.sh" > "$here/build_timing_$name.out" 2>&1 || rc=$?
  if [ "$rc" = 0 ]; then
    echo "NOT CAUGHT  $name   ('$from' -> '$to')" | tee -a "$log"
  elif [ "$rc" = 3 ]; then
    echo "BAD SITE    $name   (the text to replace is not in src/pw_core.v exactly once)" | tee -a "$log"
  else
    caught=$((caught + 1))
    echo "caught      $name" | tee -a "$log"
  fi
  rm -rf "$here/build_timing_$name" "$here/build_timing_$name.out"
done <<'EOF'
accumulator_drifts|phase[g] <= sum[23:0];|phase[g] <= sum[23:0] + 24'd1;
tick_needs_overflow|wire        tick_ev = trun & sum[24];|wire        tick_ev = trun & (sum[24:0] > 25'h1000000);
resync_loads_wrong_phase|phase[g] <= {init_r[g], 8'h00};|phase[g] <= {init_r[g], 8'h01};|2
resync_loads_zero|phase[g] <= {init_r[g], 8'h00};|phase[g] <= 24'h0;|2
tcfg_write_restarts_clock|if (res3[6] && !tcfg[g][6]) phase[g] <= {init_r[g], 8'h00};|if (res3[6]) phase[g] <= {init_r[g], 8'h00};
sampling_uses_wrong_stage|smp[g] <= pins_s;|smp[g] <= pins_a;
synchroniser_one_stage|pins_s <= pins_a;|pins_s <= pins_raw;
timed_write_never_lands|pout[g] <= sout[g];|pout[g] <= pout[g];
timed_enable_never_lands|poe[g]  <= soe[g];|poe[g]  <= poe[g];
tout_does_not_queue|CSR_TOUT: begin sout[g] <= res3; pend[g] <= 1'b1; end|CSR_TOUT: begin sout[g] <= res3; end
toe_does_not_queue|CSR_TOE:  begin soe[g]  <= res3; pend[g] <= 1'b1; end|CSR_TOE:  begin soe[g]  <= res3; end
pout_forgets_shadow|CSR_POUT: begin pout[g] <= res3; sout[g] <= res3; end|CSR_POUT: begin pout[g] <= res3; end
poe_forgets_shadow|CSR_POE:  begin poe[g]  <= res3; soe[g]  <= res3; end|CSR_POE:  begin poe[g]  <= res3; end
edge_does_not_cancel_tick|if (tick_ev && !edge_ev) begin|if (tick_ev) begin
pending_never_clears|              pend[g] <= 1'b0;|              pend[g] <= pend[g];
tick_lands_before_sampling_pins|smp[g] <= pins_s;|smp[g] <= pins_d;
EOF
echo
echo "$caught of $n wrong cores make the timing proof fail" | tee -a "$log"
[ "$caught" = "$n" ]
