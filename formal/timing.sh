#!/bin/sh
# Timing proof: closed-form contracts of the bit clock, the timed pin writes and the input sampling (formal/timing_props.vh).
# See docs/timing-proof.md.
#
#   formal/timing.sh              prove, write formal/timing.log
#   formal/timing.sh --header     print the provenance header only
#
# Uses plain Yosys (the SAT solver and k-induction of the `sat` pass), no other tool. The
# built copy of src/pw_core.v differs from the original in the same three ways as the one of
# formal/run.sh (the include of the property file, programme and data memory of 16 words).
#
# Environment (all optional):
#   YOSYS                  tool name (default yosys)
#   TIMING_WORK               build directory (default formal/build_timing)
#   TIMING_LOG                log directory (default formal/); empty = no log file
#   TIMING_MUTANT_FROM / TIMING_MUTANT_TO   replace one exact text in the built copy (used by isa_mutants.sh)
#   TIMING_MAXSTEPS           longest induction (default 6)
set -eu
here=$(cd "$(dirname "$0")" && pwd)
root=$(dirname "$here")
work=${TIMING_WORK:-$here/build_timing}
logdir=${TIMING_LOG-$here}
YOSYS=${YOSYS:-yosys}
maxsteps=${TIMING_MAXSTEPS:-6}

header() {
  echo "# timing proof log: $*"
  echo "# date:       $(date -u +%Y-%m-%dT%H:%M:%SZ)"
  echo "# git HEAD:   $(git -C "$root" rev-parse HEAD 2>/dev/null || echo unknown)"
  dirty=$(git -C "$root" status --porcelain -- src formal/timing_props.vh formal/timing.sh 2>/dev/null || true)
  if [ -n "$dirty" ]; then
    echo "# working tree: files under src/ and the proof inputs DIFFER from HEAD (uncommitted):"
    echo "$dirty" | sed 's/^/#   /'
  else
    echo "# working tree: src/ and the proof inputs are identical to HEAD"
  fi
  echo "# sha256 of the files the result depends on:"
  (cd "$root" && sha256sum src/*.v formal/timing_props.vh formal/timing.sh) | sed 's/^/#   /'
  echo "# tool: yosys=$($YOSYS -V 2>&1 | head -n 1)"
  [ -z "${TIMING_MUTANT_FROM:-}" ] || echo "# MUTANT: '$TIMING_MUTANT_FROM' -> '$TIMING_MUTANT_TO'"
}

if [ "${1:-}" = "--header" ]; then header "header"; exit 0; fi

src=$root/src/pw_core.v
[ "$(grep -c '^endmodule' "$src")" = 1 ] || { echo "timing.sh: pw_core.v must hold exactly one module" >&2; exit 1; }
! grep -q 'negedge clk' "$src" || { echo "timing.sh: pw_core.v has negedge clk logic, which this flow does not handle" >&2; exit 1; }
mkdir -p "$work"
awk '/^endmodule/ { print "`ifdef FORMAL"; print "`include \"timing_props.vh\""; print "`endif" } { print }' "$src" |
  sed 's/localparam IMEM_WORDS = 160;/localparam IMEM_WORDS = 16;/; s/localparam RAM_WORDS = 256;/localparam RAM_WORDS = 16;/' > "$work/pw_core.v"
grep -q 'localparam IMEM_WORDS = 16;' "$work/pw_core.v" || { echo "timing.sh: IMEM_WORDS transformation did not apply" >&2; exit 1; }
grep -q 'localparam RAM_WORDS = 16;'  "$work/pw_core.v" || { echo "timing.sh: RAM_WORDS transformation did not apply" >&2; exit 1; }
if [ -n "${TIMING_MUTANT_FROM:-}" ]; then
  python3 - "$work/pw_core.v" "$TIMING_MUTANT_FROM" "$TIMING_MUTANT_TO" "${TIMING_MUTANT_COUNT:-1}" <<'PY' || exit 3
import sys
p, a, b, n = sys.argv[1:5]
s = open(p).read()
if s.count(a) != int(n):
    sys.stderr.write("mutation site must occur %s time(s): %r found %d times\n" % (n, a, s.count(a)))
    sys.exit(3)
open(p, "w").write(s.replace(a, b))
PY
fi
cp "$here/timing_props.vh" "$root/src/pw_mem.v" "$work/"
diff -u "$root/src/pw_core.v" "$work/pw_core.v" > "$work/transform.diff" || true
cat > "$work/timing.ys" <<EOF
read_verilog -formal -DFORMAL -DPW_BEHAV ${TIMING_DEFS:-} pw_core.v pw_mem.v
prep -top pw_core
flatten
async2sync
dffunmap
memory_map
opt -fast
sat -tempinduct -prove-asserts -set-assumes -maxsteps $maxsteps -verify
EOF
if [ -n "$logdir" ]; then log=$logdir/timing.log; else log=$work/timing.log; fi
{ header "k-induction, at most $maxsteps steps"
  echo "# command:    $YOSYS -q -l yosys.log timing.ys   (in $work)"
  echo "# changes to src/pw_core.v before checking (diff -u src/pw_core.v built copy):"
  grep -v '^---\|^+++' "$work/transform.diff" | sed 's/^/#   /'
  echo; } > "$log"
cd "$work"
rc=0
$YOSYS -q -l yosys.log timing.ys > yosys.out 2>&1 || rc=$?
# the result lines of the sat pass; the long listing of imported assertions is left out of the log
grep -E "Base case|Induction step|proof failed|SUCCESS|Time steps|ERROR" yosys.log >> "$log" || true
echo "timing.sh: yosys exit status $rc" | tee -a "$log"
exit "$rc"
