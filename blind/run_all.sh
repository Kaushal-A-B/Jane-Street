#!/bin/bash
# Run every blind-test check (each blind/<protocol>/check.py) against the cycle-exact model with sigrok decoding the pins.
# usage: blind/run_all.sh [name ...]      (no names: all of them)   exit status 1 if any check fails
# Needs sigrok-cli (and SIGROK_PREFIX when sigrok is not installed system-wide). Prints one line per protocol and a total.
set -u
ROOT=$(cd "$(dirname "$0")/.." && pwd)
if [ $# -eq 0 ]; then set -- $(cd "$ROOT/blind" && for d in */; do [ -f "$d/check.py" ] && echo "${d%/}"; done); fi
fail=0; n=0
for p in "$@"; do
  s=$(date +%s)
  if (cd "$ROOT/blind/$p" && python3 check.py > "/tmp/blind_$p.log" 2>&1); then r=PASS; else r=FAIL; fail=$((fail+1)); fi
  n=$((n+1)); echo "$r $p ($(( $(date +%s) - s )) s)"
done
echo "$n checks, $fail failed"
[ "$fail" -eq 0 ]
