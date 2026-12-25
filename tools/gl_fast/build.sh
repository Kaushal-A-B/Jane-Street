#!/bin/sh
# Build the Verilator replayer for the RTL or for the gate-level netlist.
#   build.sh rtl OUTDIR
#   build.sh gl  OUTDIR NETLIST.v CELLS.v        (CELLS.v made by mkcells.py)
# The result is OUTDIR/replay. Needs verilator 5.x and g++.
set -eu
here=$(cd "$(dirname "$0")" && pwd)
root=$(cd "$here/../.." && pwd)
mode=$1; out=$2
mkdir -p "$out"
sram="$root/test/sram_model/RM_IHPSG13_1P_256x16_c2_bm_bist.v $root/test/sram_model/RM_IHPSG13_1P_core_behavioral_bm_bist.v"
common="-Wno-fatal -Wno-lint -Wno-style -Wno-UNOPTFLAT -Wno-TIMESCALEMOD -DFUNCTIONAL -DSIM -DSYNTHESIS --no-timing --top-module tt_um_protocol_emulator --x-assign fast --x-initial 0 -O3 --cc --exe --Mdir $out/obj -o replay"
if [ "$mode" = rtl ]; then
  srcs="$root/src/project.v $root/src/pw_core.v $root/src/pw_host.v $root/src/pw_mem.v $sram"
else
  srcs="$4 $sram $3 -DGL_TEST"
fi
{ verilator $common ${EXTRA_VFLAGS:-} $srcs $here/${HARNESS:-replay.cpp} &&
  make -C "$out/obj" -f Vtt_um_protocol_emulator.mk -j 3 OPT_FAST=-O2 OPT_SLOW=-O1 OPT_GLOBAL=-O2; } > "$out/build.log" 2>&1 || { tail -30 "$out/build.log"; exit 1; }
cp "$out/obj/replay" "$out/replay"
echo "built $out/replay"
