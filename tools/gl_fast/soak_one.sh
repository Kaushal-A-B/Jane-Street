#!/bin/sh
# one job of soak.sh:  soak_one.sh OUTDIR RTL GL NAME ARGS...
out=$1; rtl=$2; gl=$3; name=$4; shift 4
"$rtl" "$@" > "$out/$name.rtl" 2>&1
"$gl" "$@" > "$out/$name.gl" 2>&1
if cmp -s "$out/$name.rtl" "$out/$name.gl" && grep -q '^END' "$out/$name.rtl"; then
  printf '%s\t%s\tSAME\t%s\n' "$name" "$(tail -n 1 "$out/$name.rtl" | cut -d' ' -f2)" "$(tail -n 1 "$out/$name.rtl" | cut -d' ' -f4)"
  rm -f "$out/$name.rtl" "$out/$name.gl"
else
  printf '%s\t-\tDIFFERENT\t-\n' "$name"
fi
