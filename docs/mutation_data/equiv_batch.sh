#!/bin/bash
# equiv_batch.sh RESULTS.json ID...   : run prove_equiv.sh on each mutant, keep a short log of each in docs/mutation_data/equiv/ID.log
# (the big files stay in $EQUIV_WORK, default /tmp/mutation_equiv)
set -u
D=$(cd "$(dirname "$0")" && pwd); R=$(realpath "$1"); shift
WK=${EQUIV_WORK:-/tmp/mutation_equiv}; mkdir -p "$WK" "$D/equiv"
for id in "$@"; do
  w="$WK/w$id"; mkdir -p "$w"; [ -s "$WK/gold_flat.json" ] && cp -n "$WK/gold_flat.json" "$w/" 2>/dev/null
  {
    echo "mutant $id: $(python3 "$D/mutant_src.py" "$R" "$id" "$w/m")"
    res=$(nice -n 10 "$D/prove_equiv.sh" "$w/m" "$w" 2>&1 | tail -1)
    echo "result: $res"
    case "$res" in NOT-PROVEN*) python3 "$D/modeldiff.py" "$w/prove.log" 2>&1 | cut -c1-700;; esac
  } > "$D/equiv/$id.log" 2>&1
  [ -s "$w/gold_flat.json" ] && [ ! -s "$WK/gold_flat.json" ] && cp "$w/gold_flat.json" "$WK/gold_flat.json"
  rm -f "$w/cut.json" "$w/mut_flat.json" "$w/prove.log"
done
