#!/bin/bash
# Replay the blind-test runs on the RTL: for each protocol folder given, run its check with BLIND_DUMP so the host frames and input
# pin changes are recorded, then play every recorded run into the RTL simulation (test/test_blind_replay.py) and compare the pins.
# usage: blind/replay_all.sh name [name...]      results in /tmp/blinddump/<name>.log, one PASS/FAIL line per run on stdout
set -u
ROOT=$(cd "$(dirname "$0")/.." && pwd)
OUT=${BLIND_OUT:-/tmp/blinddump}
mkdir -p "$OUT"
for n in "$@"; do
  rm -f "$OUT/$n".*.json
  (cd "$ROOT/blind/$n" && BLIND_DUMP="$OUT/$n" python3 check.py > "$OUT/$n.check.log" 2>&1) || { echo "$n: check FAILED"; continue; }
  for f in "$OUT/$n".*.json; do
    b=$(basename "$f" .json)
    rm -rf "$OUT/sim_$b"
    (cd "$ROOT/test" && BLIND_DUMP_FILE="$f" SIM_BUILD="$OUT/sim_$b" PWD="$ROOT/test" PLUSARGS=+nodump make -s COCOTB_TEST_MODULES=test_blind_replay > "$OUT/$b.log" 2>&1)
    if grep -q "agree at all" "$OUT/$b.log" && grep -q "FAIL=0" "$OUT/$b.log"; then
      echo "$b: $(grep -o 'agree at all [0-9]* clocks, [0-9]* output changes' "$OUT/$b.log")"
    else
      echo "$b: RTL DIFFERS OR FAILED (see $OUT/$b.log)"
    fi
    rm -rf "$OUT/sim_$b"
  done
done
