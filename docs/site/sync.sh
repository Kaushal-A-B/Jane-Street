#!/bin/sh
# Refresh the copies of repository files that the site serves.
# The site folder has to be self-contained (GitHub Pages serves only docs/site),
# so these are copies, not links. Run from anywhere; re-run after editing them.
set -e
here=$(cd "$(dirname "$0")" && pwd)
root=$(cd "$here/../.." && pwd)
cp "$root"/programs/*.pws "$here/programs/"
cp "$root"/docs/waves/*.svg "$here/waves/"
cp "$root/tools/pwasm.py" "$here/py/pwasm.py"      # run unmodified under Pyodide
if [ -f "$root/tools/pwsim.py" ]; then              # full-chip model, when it exists
  cp "$root/tools/pwsim.py" "$here/py/pwsim.py"
fi
echo "synced from $root"
