#!/bin/bash
# Run each held-out check (heldout/<protocol>/work/check.py) with the bench recording the host frames and input pins, then play every run
# into the RTL simulation and require the output pins to equal the model's at every clock (test/test_blind_replay.py).
# usage: blind/replay_heldout.sh protocol [protocol ...]      results in /tmp/hodump/<protocol>.*.log and on stdout
set -u
ROOT=$(cd "$(dirname "$0")/.." && pwd)
OUT=${HELDOUT_OUT:-/tmp/hodump}
mkdir -p "$OUT"
for n in "$@"; do
  rm -f "$OUT/$n".*.json
  (cd "$ROOT/heldout/$n/work" && BLIND_DUMP="$OUT/$n" python3 check.py > "$OUT/$n.check.log" 2>&1) || { echo "$n: check FAILED"; continue; }
  for f in "$OUT/$n".*.json; do
    [ -f "$f" ] || { echo "$n: no run was recorded"; continue; }
    b=$(basename "$f" .json)
    rm -rf "$OUT/sim_$b"
    (cd "$ROOT/test" && BLIND_DUMP_FILE="$f" SIM_BUILD="$OUT/sim_$b" PLUSARGS=+nodump make -s COCOTB_TEST_MODULES=test_blind_replay > "$OUT/$b.log" 2>&1)
    if grep -q "agree at all" "$OUT/$b.log" && grep -q "FAIL=0" "$OUT/$b.log"; then
      echo "$b: $(grep -o 'agree at all [0-9]* clocks, [0-9]* output changes' "$OUT/$b.log")"
    else
      echo "$b: RTL DIFFERS OR FAILED (see $OUT/$b.log)"
    fi
    rm -rf "$OUT/sim_$b"
  done
done
