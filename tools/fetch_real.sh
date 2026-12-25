#!/bin/sh
# Download the public recordings that test/test_real.py plays into the chip, and check them against the checksums in tools/real_sha256.txt.
# Source: https://github.com/sigrokproject/sigrok-dumps (the sigrok project's collection of captures of real devices; about 0.4 MB for the files
# below). They are third-party data and are not part of this repository: realdata/ is ignored by git.
#   tools/fetch_real.sh
set -eu
cd "$(dirname "$0")/.."
mkdir -p realdata
while read -r f; do
  [ -n "$f" ] || continue
  mkdir -p "realdata/$(dirname "$f")"
  [ -f "realdata/$f" ] || curl -sfL -o "realdata/$f" "https://raw.githubusercontent.com/sigrokproject/sigrok-dumps/master/$f"
done < tools/real_files.txt
(cd realdata && sha256sum -c ../tools/real_sha256.txt --quiet) && echo "all recordings present and unchanged"
