#!/usr/bin/env python3
"""Write the source files of one mutant of a campaign, so that it can be inspected or handed to Yosys.

    mutant_src.py campaign3.json ID OUTDIR       # OUTDIR gets src/*.v with the mutation applied; the text of the changed line is printed

The mutant is found again the way tools/mutate.py drew it: same file, same line, same operator, same resulting text.
"""
import json
import os
import shutil
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
sys.path.insert(0, os.path.join(ROOT, "tools"))
sys.argv, argv = sys.argv[:1], sys.argv[1:]
import mutate as M          # noqa: E402

results = json.load(open(argv[0]))
r = next(x for x in results if x["id"] == int(argv[1]))
out = argv[2]
os.makedirs(out, exist_ok=True)
for c in M.candidates(r["file"]):
    if c[1] == r["line"] and M.OPS[c[2]][0] == r["op"]:
        shutil.rmtree(os.path.join(out, "src"), ignore_errors=True)
        shutil.copytree(os.path.join(ROOT, "src"), os.path.join(out, "src"))
        text = M.apply(c, out)
        if text == r["text"]:
            print(f"{r['file']}:{r['line']} [{r['op']}]  {text}")
            sys.exit(0)
sys.exit("mutant not found: the RTL or the operators changed since the campaign")
