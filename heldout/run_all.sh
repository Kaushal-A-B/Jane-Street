#!/bin/bash
# Re-run the eight held-out checks (the agents' files, unchanged) and the static timing certifier on the six firmwares that are new.
# needs: python3, sigrok-cli (SIGROK_PREFIX if it is not a system install)
set -u
cd "$(dirname "$0")"
fail=0
for p in spiflash stepper_motor mrf24j40 lm75 gpib ds243x ir_rc5 t55xx; do
  if (cd "$p/work" && python3 check.py > "/tmp/heldout_$p.log" 2>&1); then echo "PASS  $p"; else echo "FAIL  $p (see /tmp/heldout_$p.log)"; tail -5 "/tmp/heldout_$p.log"; fail=1; fi
done
# the certifier, with the tick and the definitions each firmware was written for
cert() {  # name tick [extra -D ...]
  n=$1; t=$2; shift 2
  d=$(python3 -c "import sys; sys.path.insert(0,'../tools'); import pwsim; d=pwsim.step_defs($t); print(' '.join('-D%s=%s' % kv for kv in d.items()))")
  if python3 ../tools/pwasm.py "$n/work/firmware.pws" $d "$@" --check --tick "$t" -o /tmp/heldout_cert.hex 2>&1 | grep -q "=> CERTIFIED"; then echo "CERTIFIED  $n at tick $t"; else echo "NOT CERTIFIED  $n at tick $t"; fail=1; fi
}
cert spiflash 64 -DMISOPIN=0
cert stepper_motor 64
cert mrf24j40 48 -DMISOPIN=0
cert gpib 128
cert ir_rc5 64
cert t55xx 240
exit $fail
