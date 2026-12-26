#!/bin/sh
# run.sh WORKDIR CORNER_NAME TRACE.txt CLOCKS      one delay-annotated simulation of one recorded run (prepared corner directory WORKDIR/CORNER_NAME, see prep.py)
set -eu
here=$(cd "$(dirname "$0")" && pwd)
w=$1; c=$2; t=$3; n=$4
name=$(basename "$t" .txt)
out=$w/$c/$name; mkdir -p "$out"
python3 "$here/mkvec.py" "$t" "$n" > "$out/vec.hex"
N=$(wc -l < "$out/vec.hex")
cp "$w/$c/sram.v" "$out/sram.v"; cp "$w/$c/nl.v" "$out/nl.v"
"$here/build.sh" "$out" "$w/cells_spec.v" "$N"
( cd "$out" && /usr/bin/time -v vvp tb +vec=vec.hex ${VVPARGS:-} +sdf="$w/$c/design.sdf" ) > "$out/result.txt" 2>&1
grep -E "RESULT|first difference" "$out/result.txt"
