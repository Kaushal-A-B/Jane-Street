#!/bin/sh
# Run the formal proofs. Usage: formal/run.sh [task ...]  (prove, cover)
set -e
here=$(cd "$(dirname "$0")" && pwd)
root=$(dirname "$here")
work=$here/build
rm -rf "$work"; mkdir -p "$work"
# The proofs are about src/pw_core.v with the property block added at the end. Program
# and data memories are shrunk to 16 words each (the plain register-array versions of
# src/pw_mem.v, selected with PW_BEHAV) so the solvers finish; nothing in the properties
# depends on their size, and their contents are free (any program).
awk -v props="$here/props.vh" '
  /^endmodule/ { print "`ifdef FORMAL"; print "`include \"" props "\""; print "`endif" }
  { print }' "$root/src/pw_core.v" | sed 's/localparam IMEM_WORDS = [0-9]*;/localparam IMEM_WORDS = 16;/; s/localparam RAM_WORDS = [0-9]*;/localparam RAM_WORDS = 16;/; s/always @(negedge clk)/always @(posedge clk)/' > "$work/pw_core.v"
cp "$root/src/pw_host.v" "$work/pw_host.v"
cp "$root/src/pw_mem.v" "$work/pw_mem.v"
cd "$work"
SBY=${SBY:-sby}
for f in "$here"/*.sby; do
  echo "== $(basename "$f")"
  cp "$f" .
  $SBY -f "$(basename "$f")" "$@"
done
