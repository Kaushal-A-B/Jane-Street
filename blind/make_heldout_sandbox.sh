#!/bin/sh
# Build the directory a held-out agent works in: the instruction set, the assembler, the Python cycle model, a bench with sigrok decoding,
# generic example programs, the sigrok source of the protocol it was given, and a brief. Nothing of the chip's RTL, tests, other blind
# results or our firmware for that protocol is copied. See blind/HELDOUT.md.
#   blind/make_heldout_sandbox.sh PROTOCOL OUTDIR [excluded-example ...]
set -eu
ROOT=$(cd "$(dirname "$0")/.." && pwd)
proto=$1; out=$2; shift 2
SIGROK=${SIGROK_PREFIX:-/tmp/sigrok/root}/usr/share/libsigrokdecode/decoders
rm -rf "$out"
mkdir -p "$out/docs" "$out/tools" "$out/test" "$out/blind" "$out/programs" "$out/work" "$out/decoders"
cp "$ROOT/docs/isa.md" "$ROOT/docs/info.md" "$ROOT/docs/timing-check.md" "$out/docs/"
cp "$ROOT/tools/pwasm.py" "$ROOT/tools/pwsim.py" "$ROOT/tools/pwcheck.py" "$out/tools/"
cp "$ROOT/test/sigrok_util.py" "$out/test/"
cp "$ROOT/blind/harness.py" "$ROOT/blind/example_uart.py" "$out/blind/"
for f in "$ROOT"/programs/*.pws; do
  b=$(basename "$f")
  skip=no
  for x in "$@"; do [ "$b" = "$x" ] && skip=yes; done
  [ $skip = yes ] || cp "$f" "$out/programs/"
done
mkdir -p "$out/decoders/$proto"
cp "$SIGROK/$proto"/*.py "$out/decoders/$proto/"
# a decoder that stacks on another one needs the lower decoder's source for reading too
for dep in $(python3 - "$SIGROK/$proto/pd.py" <<'PY'
import re, sys
t = open(sys.argv[1]).read()
m = re.search(r"input\s*=\s*\[?'([a-z0-9_]+)'", t) or re.search(r"""inputs\s*=\s*\[\s*'([a-z0-9_]+)'""", t)
print(m.group(1) if m else "")
PY
); do
  [ -d "$SIGROK/$dep" ] && mkdir -p "$out/decoders/$dep" && cp "$SIGROK/$dep"/*.py "$out/decoders/$dep/"
done
cat > "$out/BRIEF.md" <<EOF
# Brief: a held-out protocol for a programmable protocol-emulator chip

The chip is called Rotor: a four-thread barrel processor whose pin writes and reads are timed by a hardware bit clock per thread, with a serial
unit and a CRC unit. You are given one protocol, drawn at random: **$proto** (a decoder of the sigrok project). Write firmware (or a host-side
sequence on top of a generic program) so that the chip speaks it on its pins, and show that sigrok decodes the pins as intended.

## What you have (everything is in this directory; work only here)

- docs/isa.md (the instruction set, the system registers, the serial and CRC units) and docs/info.md (pins, host link, memory).
- tools/pwasm.py (assembler; read its header; \`--check --tick N\` is a static timing checker) and tools/pwsim.py (a cycle-exact Python model of the chip).
- blind/harness.py (the bench; read its header and blind/example_uart.py) and test/sigrok_util.py.
- programs/*.pws: example firmware for other protocols, for style. You may reuse a generic program unchanged (say so).
- decoders/$proto/pd.py: sigrok's own decoder for your protocol. Read it as an engineer reads a specification, and use what you know of the protocol.
- Run python with \`SIGROK_PREFIX=/tmp/sigrok/root\`.

## Rules

- This directory is the whole world. **Do not open, list or search any other path** on this machine (there is a source repository of the chip's
  design elsewhere: you are being tested without it. Your tool calls are logged and will be read to check this). The only exception is
  SIGROK_PREFIX, which the bench uses.
- Do not modify tools/, docs/, blind/harness.py or test/. Write only in work/.
- The hardware is fixed. If the chip cannot do something (speed, pins, memory, instructions), say so plainly and do the best honest thing. Do not fake a result.
- The check must be meaningful: the payload must reach the pins through the firmware / mailbox / data memory, and work/check.py must assert that
  sigrok decodes exactly it. Use at least two different payloads or operations in one run. Expected values are computed in check.py, never in the
  firmware. If a responding device is needed, write a small Python device model in check.py (a callback device(bench, cycle) passed to Bench.run).
- If sigrok's decoder itself crashes on valid input, use a private patched copy inside work/ (assert the original text first) and say so.
- Stop when it works or after about 60 tool calls. Report honestly either way, including "does not work" with reasons.

## Deliverables in work/

- firmware.pws if you wrote new firmware (otherwise say which program you reuse),
- check.py, run as \`cd work && SIGROK_PREFIX=/tmp/sigrok/root python3 check.py\`, printing PASS or failing with an assertion,
- NOTES.md: tool calls used, attempts, what was hard, hardware limits hit, program size in words, whether \`pwasm.py ... --check --tick N\`
  certifies the timing, and an honest verdict: works / works with limits / does not work.

Finish with a short report of the same verdict.
EOF
echo "sandbox for $proto in $out ($(find "$out" -type f | wc -l) files)"
