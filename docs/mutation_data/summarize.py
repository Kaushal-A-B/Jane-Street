#!/usr/bin/env python3
"""Print the numbers of a campaign as Markdown, from its result file and the equivalence logs.

    summarize.py campaign3.json [TOTAL]       # TOTAL (default 60): how many mutants the campaign has been asked for
"""
import collections
import json
import os
import sys

res = json.load(open(sys.argv[1]))
total = int(sys.argv[2]) if len(sys.argv) > 2 else 60
here = os.path.dirname(os.path.abspath(__file__))
n = len(res)
k = sum(r["status"] == "killed" for r in res)
s = sum(r["status"] == "survived" for r in res)
d = sum(r["status"] == "did_not_finish" for r in res)
print(f"{n} of {total} mutants have a result{'' if n == total else ' (the campaign is not finished)'}: "
      f"{k} killed, {s} survived, {d} did not finish. Unadapted score {k}/{n} = {100 * k / max(1, n):.1f}%"
      + (f" ({100 * (k + d) / n:.1f}% if the unfinished ones were counted as kills)" if d else "") + ".\n")
print("| Operator | Killed / mutants |\n|---|---|")
by = collections.defaultdict(list)
for r in res:
    by[r["op"]].append(r["status"] == "killed")
for op in sorted(by):
    print(f"| {op} | {sum(by[op])} / {len(by[op])} |")
print("\n| # | Where | Operator | Mutated line | Outcome | Equivalence check |\n|---|---|---|---|---|---|")
for r in res:
    if r["status"] == "killed":
        continue
    p = os.path.join(here, "equiv", f"{r['id']}.log")
    eq = "not run"
    if os.path.exists(p):
        eq = next((l.split(":", 1)[1].strip() for l in open(p) if l.startswith("result:")), "?")
    print(f"| {r['id']} | `{os.path.basename(r['file'])}:{r['line']}` | {r['op']} | `{r['text'][:80]}` | {r['status']} | {eq[:60]} |")
