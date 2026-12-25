#!/bin/bash
# Replay recorded blind-test runs on the GATE-LEVEL netlist of the submitted layout and compare the output pins with the model's,
# clock by clock (the same test as the RTL replay, test/test_blind_replay.py, with GATES=yes).
# usage: blind/gl_replay.sh JOBFILE OUTDIR      JOBFILE has lines "name /path/to/dump.json"
# needs: PDK_ROOT (a tree made by blind/gl_prepare.py), test/gate_level_netlist.v (the netlist from the tt_submission artifact),
#        the venv with cocotb on PATH. One simulator run is about 150 clocks per second, so long runs take hours.
set -u
ROOT=$(cd "$(dirname "$0")/.." && pwd)
JOBS=$1; OUT=$2; mkdir -p "$OUT"
while read -r name dump; do
  [ -n "$name" ] || continue
  b=$(basename "$dump" .json)
  sim="$OUT/sim_$(basename "$JOBS" .txt)"
  rm -rf "$sim"
  (cd "$ROOT/test" && BLIND_DUMP_FILE="$dump" SIM_BUILD="$sim" COCOTB_RESULTS_FILE="$OUT/$b.xml" PLUSARGS=+nodump GATES=yes make -s COCOTB_TEST_MODULES=test_blind_replay > "$OUT/$b.log" 2>&1)
  if grep -q "agree at all" "$OUT/$b.log" && grep -q "FAIL=0" "$OUT/$b.log"; then
    echo "$b: GATE LEVEL $(grep -o 'agree at all [0-9]* clocks, [0-9]* output changes' "$OUT/$b.log")" | tee -a "$OUT/results.txt"
  else
    echo "$b: GATE LEVEL DIFFERS OR FAILED (see $OUT/$b.log)" | tee -a "$OUT/results.txt"
  fi
  rm -rf "$sim"
done < "$JOBS"
echo "DONE $JOBS" >> "$OUT/results.txt"
