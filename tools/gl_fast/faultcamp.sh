#!/bin/sh
# Stuck-at fault campaign on the netlist: tools/gl_fast/mkfaults.py made the netlist with a mask on every faultable pin of the sample, faultsim runs each fault
# against the recorded runs until one differs from the model at some clock.
#   faultcamp.sh FAULTSIM_BINARY NFAULTS OUTDIR TRACELIST [PARTS]
set -eu
bin=$1; n=$2; out=$3; list=$4; parts=${5:-3}
mkdir -p "$out"
per=$(( (n + parts - 1) / parts ))
i=0
while [ $i -lt "$parts" ]; do
  lo=$(( i * per )); hi=$(( lo + per )); [ $hi -gt "$n" ] && hi=$n
  "$bin" +lo=$lo +hi=$hi $(cat "$list") > "$out/part$i.txt" &
  i=$(( i + 1 ))
done
wait
cat "$out"/part*.txt > "$out/all.txt"
