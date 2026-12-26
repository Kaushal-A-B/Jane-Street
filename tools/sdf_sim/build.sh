#!/bin/sh
# build.sh CORNER_DIR CELLS_SPEC.v N      (CORNER_DIR made by prep.py; CELLS_SPEC.v by tools/gl_fast/mkcells.py --specify)
set -eu
here=$(cd "$(dirname "$0")" && pwd); root=$(cd "$here/../.." && pwd)
d=$1; C=$2; N=${3:-1000}
tb="$here/sdf_tb.v"
# TS / TIN (ns, env) override the read and input-change times of the bench, e.g. TS=3.0 for a negative control that must fail
if [ -n "${TS:-}" ] || [ -n "${TIN:-}" ]; then
  tb="$d/sdf_tb.v"; sed -e "s/parameter real TS  = [0-9.]*/parameter real TS  = ${TS:-14.0}/" -e "s/parameter real TIN = [0-9.]*/parameter real TIN = ${TIN:-2.0}/" "$here/sdf_tb.v" > "$tb"
fi
iverilog -g2012 -gspecify -DFUNCTIONAL -DSIM -DGL_TEST -s sdf_tb -Psdf_tb.N=$N -o "$d/tb" "$tb" "$C" \
  "$d/sram.v" "$root/test/sram_model/RM_IHPSG13_1P_core_behavioral_bm_bist.v" "$d/nl.v" 2>&1 | grep -v 'delayed signal' || true
