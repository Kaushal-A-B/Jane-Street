#!/bin/sh
# Run the formal proofs on src/pw_core.v. See docs/formal.md for what is proved, what is
# assumed, and the exact list of changes made to the RTL text before it is checked.
#
#   formal/run.sh [task ...]       tasks: prove cover cover_prog bmc   (default: prove cover cover_prog)
#   formal/run.sh --header         print the provenance header only
#
# Each task writes formal/<task>.log, starting with a header that names the git commit,
# the state of the working tree and the sha256 of every file the result depends on.
#
# Environment (all optional):
#   SBY, YOSYS, Z3       tool names (default sby, yosys, z3)
#   FORMAL_WORK          build directory (default formal/build)
#   FORMAL_LOG           log directory (default formal/); empty = no log files
#   FORMAL_DEPTH         override "depth" of the task being run
#   FORMAL_MUTANT_FROM / FORMAL_MUTANT_TO
#                        replace one exact text in the built copy (used by mutants.sh)
set -eu
here=$(cd "$(dirname "$0")" && pwd)
root=$(dirname "$here")
work=${FORMAL_WORK:-$here/build}
logdir=${FORMAL_LOG-$here}
SBY=${SBY:-sby}
YOSYS=${YOSYS:-yosys}
Z3=${Z3:-z3}

header() {
  echo "# formal log: $*"
  echo "# date:       $(date -u +%Y-%m-%dT%H:%M:%SZ)"
  echo "# git HEAD:   $(git -C "$root" rev-parse HEAD 2>/dev/null || echo unknown)"
  dirty=$(git -C "$root" status --porcelain -- src formal/props.vh formal/core.sby formal/run.sh 2>/dev/null || true)
  if [ -n "$dirty" ]; then
    echo "# working tree: files under src/ and the formal inputs DIFFER from HEAD (uncommitted):"
    echo "$dirty" | sed 's/^/#   /'
  else
    echo "# working tree: src/ and the formal inputs are identical to HEAD"
  fi
  echo "# sha256 of the files the result depends on:"
  (cd "$root" && sha256sum src/*.v formal/props.vh formal/core.sby formal/run.sh) | sed 's/^/#   /'
  echo "# tools: sby=$($SBY --version 2>&1 | head -n 1)  yosys=$($YOSYS -V 2>&1 | head -n 1)  z3=$($Z3 --version 2>&1 | head -n 1)"
  [ -z "${FORMAL_MUTANT_FROM:-}" ] || echo "# MUTANT: '$FORMAL_MUTANT_FROM' -> '$FORMAL_MUTANT_TO'"
}

if [ "${1:-}" = "--header" ]; then header "header"; exit 0; fi
[ $# -gt 0 ] || set -- prove cover cover_prog

# ---- build the checked copy of the RTL: exactly these transformations, nothing else ----
rm -rf "$work"; mkdir -p "$work"
src=$root/src/pw_core.v
# The flow assumes one module and no falling-edge logic; stop if the RTL ever changes that.
[ "$(grep -c '^endmodule' "$src")" = 1 ] || { echo "run.sh: pw_core.v must hold exactly one module" >&2; exit 1; }
! grep -q 'negedge clk' "$src" || { echo "run.sh: pw_core.v has negedge clk logic, which this flow does not handle" >&2; exit 1; }
# T1: include the property block before the (only) endmodule.
# T2, T3: shrink the program and data memory to 16 words (the contents stay free).
awk '/^endmodule/ { print "`ifdef FORMAL"; print "`include \"props.vh\""; print "`endif" } { print }' "$src" |
  sed 's/localparam IMEM_WORDS = 160;/localparam IMEM_WORDS = 16;/; s/localparam RAM_WORDS = 256;/localparam RAM_WORDS = 16;/' > "$work/pw_core.v"
grep -q 'localparam IMEM_WORDS = 16;' "$work/pw_core.v" || { echo "run.sh: IMEM_WORDS transformation did not apply" >&2; exit 1; }
grep -q 'localparam RAM_WORDS = 16;'  "$work/pw_core.v" || { echo "run.sh: RAM_WORDS transformation did not apply" >&2; exit 1; }
if [ -n "${FORMAL_MUTANT_FROM:-}" ]; then
  python3 - "$work/pw_core.v" "$FORMAL_MUTANT_FROM" "$FORMAL_MUTANT_TO" <<'PY'
import sys
p, a, b = sys.argv[1:4]
s = open(p).read()
assert s.count(a) == 1, ("mutation site must occur exactly once", a, s.count(a))
open(p, "w").write(s.replace(a, b))
PY
fi
cp "$here/props.vh" "$here/core.sby" "$root/src/pw_mem.v" "$work/"
diff -u "$root/src/pw_core.v" "$work/pw_core.v" > "$work/transform.diff" || true
# pw_mem.v is used unchanged; -DPW_BEHAV (in core.sby) picks its plain register-array memories.

cd "$work"
rc_all=0
for task in "$@"; do
  sbyfile=core.sby
  if [ -n "${FORMAL_DEPTH:-}" ]; then sed -i "s/^$task: depth .*/$task: depth $FORMAL_DEPTH/" "$sbyfile"; fi
  if [ -n "$logdir" ]; then log=$logdir/$task.log; else log=$work/$task.log; fi
  { header "$task   ($(grep "^$task: depth" "$sbyfile"))"
    echo "# command:    $SBY -f $sbyfile $task   (in $work)"
    echo "# changes to src/pw_core.v before checking (diff -u src/pw_core.v built copy):"
    grep -v '^---\|^+++' transform.diff | sed 's/^/#   /'
    echo; } > "$log"
  rm -f "rc.$task"
  ( set +e; $SBY -f "$sbyfile" "$task"; echo $? > "rc.$task" ) 2>&1 | tee -a "$log"
  rc=$(cat "rc.$task")
  echo "run.sh: task $task exit status $rc" | tee -a "$log"
  [ "$rc" = 0 ] || rc_all=$rc
done
exit "$rc_all"
