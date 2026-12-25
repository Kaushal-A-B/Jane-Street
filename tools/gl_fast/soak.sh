#!/bin/sh
# Netlist against RTL under random stimulus, clock by clock (as a hash of every output pin at every clock, printed every 2^20 clocks).
#   soak.sh JOBS OUTDIR RTL_LOCKSTEP GL_LOCKSTEP [PARALLEL]
# JOBS: lines "NAME ARGS..." where ARGS go to lockstep (e.g. "fw_qi +mode=fw +trace=traces/qi.1.txt +seed=7 +clocks=12000000").
# One line per job is appended to OUTDIR/results.tsv:  NAME  clocks  SAME|DIFFERENT  output-changes
set -u
jobs=$1; out=$2; rtl=$3; gl=$4; par=${5:-3}
here=$(cd "$(dirname "$0")" && pwd)
mkdir -p "$out"
grep -v '^$' "$jobs" | xargs -P "$par" -L 1 "$here/soak_one.sh" "$out" "$rtl" "$gl" >> "$out/results.tsv"
