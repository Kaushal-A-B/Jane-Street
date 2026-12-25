#!/bin/sh
# One command that re-runs the checks of this repository from a fresh clone and prints a table.
#
#   tools/verify_all.sh            quick set (a few minutes): sigrok accounting, certifier unit tests, instruction-set proof
#   tools/verify_all.sh --full     everything that runs without the gate-level flow (about an hour)
#
# A step whose tool is not installed is reported SKIP with the missing tool, never PASS. The exit status is 1 if any step FAILED.
# What the full set needs: iverilog, cocotb, sigrok-cli with libsigrokdecode (set SIGROK_PREFIX if it is not a system install),
# yosys, and for the SymbiYosys proofs sby and z3. The gate-level checks (area, timing, netlist equivalence) run only in CI
# (.github/workflows/gds.yaml); their logs are in the Actions run of the commit.
cd "$(dirname "$0")/.." || exit 2
mode=quick
[ "${1:-}" = "--full" ] && mode=full
fail=0
rows=""
step() {   # step NAME NEEDED-TOOLS... -- COMMAND
  name=$1; shift
  need=""
  while [ "$1" != "--" ]; do need="$need $1"; shift; done
  shift
  for t in $need; do
    if [ "$t" = sigrok ]; then [ -n "${SIGROK_PREFIX:-}" ] && continue; t=sigrok-cli; fi
    command -v "$t" >/dev/null 2>&1 || { rows="$rows
$(printf '%-46s %-5s %s' "$name" SKIP "needs $t")"; echo "SKIP  $name (needs $t)"; return; }
  done
  start=$(date +%s)
  if sh -c "$*" > "/tmp/verify_all_$$.log" 2>&1; then res=PASS; else res=FAIL; fail=1; tail -n 15 "/tmp/verify_all_$$.log"; fi
  dur=$(( $(date +%s) - start ))
  rows="$rows
$(printf '%-46s %-5s %ss' "$name" "$res" "$dur")"
  echo "$res  $name (${dur}s)"
}

step "every sigrok decoder is accounted for"      python3 sigrok -- python3 tools/sigrok_accounting.py --check
step "timing certifier unit tests"                cocotb-config make -- "cd test && make unit"
step "instruction-set proof (Yosys)"              yosys -- formal/isa.sh
if [ "$mode" = full ]; then
  step "instruction-set proof: 31 wrong cores fail it" yosys -- formal/isa_mutants.sh
  step "RTL tests (cocotb, Icarus)"               iverilog make -- "cd test && make"
  step "formal: prove and cover (SymbiYosys, z3)"  sby z3 yosys -- formal/run.sh prove cover
  step "formal: wrong cores are caught"            sby z3 yosys -- formal/mutants.sh
  step "blind protocols (62 sigrok checks)"       sigrok -- blind/run_all.sh
fi
echo
echo "mode: $mode"
printf '%-46s %-5s %s\n' step result time
echo "$rows" | sed '/^$/d'
rm -f "/tmp/verify_all_$$.log"
[ "$fail" = 0 ] || { echo "SOME STEPS FAILED"; exit 1; }
echo "no step failed (SKIP means the step did not run)"
