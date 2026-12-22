#!/usr/bin/env python3
"""Mutation testing of the RTL against the cocotb suite.

A test suite that never fails proves nothing. This tool changes the RTL in one small way at a time (flip
a comparison, swap an operator, change a constant, drop an inversion), runs the suite on the changed
design and counts the mutants the suite notices. A mutant that survives is either logic the tests do not
exercise or a change that makes no difference; the survivors are listed so that they can be read.

    tools/mutate.py --count 60 --seed 1 --jobs 3 --out mutation.json
    tools/mutate.py --list --count 20 --seed 1          # only show the mutants

The mutants are drawn at random from the synthesisable lines of src/pw_core.v, src/pw_host.v and
src/pw_mem.v (not comments, declarations, parameters or the formal and simulation-only blocks).
Each mutant is checked to compile with Icarus Verilog before it counts. The suite runs in stages, fastest
first, and a mutant is killed by the first failing test.
"""

import argparse
import json
import os
import random
import re
import resource
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
FILES = ["src/pw_core.v", "src/pw_host.v", "src/pw_mem.v"]

# (pattern, replacement): each pattern is matched against one line and one match is replaced
OPS = [
    (r"(?<![=!<>])==(?!=)", "!="),
    (r"!=(?!=)", "=="),
    (r"&&", "||"),
    (r"\|\|", "&&"),
    (r"(?<![&])&(?![&])", "|"),
    (r"(?<![|])\|(?![|])", "&"),
    (r"\^(?!~)", "&"),
    (r"(?<![<>=!])<(?![<=])", ">="),
    (r"(?<![<>=-])>(?![>=])", "<="),
    (r" \+ ", " - "),
    (r" - (?=[a-zA-Z_(])", " + "),
    (r"~(?=[a-zA-Z_(])", ""),
    (r"1'b0", "1'b1"),
    (r"1'b1", "1'b0"),
    (r"\? ", "? ~"),                   # swaps the meaning of a condition on a ternary
]
SKIP = re.compile(r"^\s*(//|`|module|endmodule|input|output|inout|parameter|localparam|wire\s*\[|reg\s*\[|"
                  r"initial|\$|always\s*@|assert|assume|cover|`ifdef|`endif|`else)")


def candidates(path):
    out = []
    in_block = False
    with open(os.path.join(ROOT, path)) as f:
        for n, line in enumerate(f, 1):
            s = line.strip()
            if "/*" in s:
                in_block = "*/" not in s
                continue
            if in_block:
                in_block = "*/" not in s
                continue
            if not s or SKIP.match(line) or s.startswith(("//", "end", "begin", "else begin", "case", "default")):
                continue
            code = line.split("//")[0]
            if "ifdef" in code or "PW_BEHAV" in code or "FORMAL" in code:
                continue
            for k, (pat, rep) in enumerate(OPS):
                for m in re.finditer(pat, code):
                    out.append((path, n, k, m.start(), m.end()))
    return out


def apply(mut, workdir):
    path, n, k, a, b = mut
    dst = os.path.join(workdir, path)
    with open(dst) as f:
        lines = f.readlines()
    code, _, comment = lines[n - 1].partition("//")
    new = code[:a] + OPS[k][1] + code[b:]
    lines[n - 1] = new + (("//" + comment) if comment else ("\n" if not new.endswith("\n") else ""))
    with open(dst, "w") as f:
        f.writelines(lines)
    return lines[n - 1].strip()


MEM_LIMIT = 3 << 30        # address space of one mutant's simulation; a runaway mutant must not take the machine down


def limit_memory():
    resource.setrlimit(resource.RLIMIT_AS, (MEM_LIMIT, MEM_LIMIT))


def stage_commands():
    # (modules, per-stage timeout seconds): the first failing test ends the mutant
    return [
        ("test", "test_host_link_and_basic_thread|test_uart_tx_exact_timing|test_spi_master|test_late_flag|test_uart_rx", 600),
        ("test_memory", "", 900),
        ("test_serial", "", 1200),
        ("test", "", 2400),
        ("test_protocols", "", 2400),
    ]


def make_tree(idx, mut):
    work = tempfile.mkdtemp(prefix=f"mut{idx}_")
    for d in ("src", "test", "tools", "programs"):
        shutil.copytree(os.path.join(ROOT, d), os.path.join(work, d),
                        ignore=shutil.ignore_patterns("sim_build", "*.fst", "results.xml", "__pycache__", "*.vcd"))
    return work, apply(mut, work)


def compiles(work):
    """a mutant that does not compile is not a mutant"""
    comp = subprocess.run(["iverilog", "-g2012", "-DSIM", "-DFUNCTIONAL", "-o", os.path.join(work, "chk.vvp"),
                           *[os.path.join(work, "src", f) for f in ("project.v", "pw_core.v", "pw_host.v", "pw_mem.v", "sram_bb.v")],
                           *[os.path.join(work, "test", "sram_model", f) for f in os.listdir(os.path.join(work, "test", "sram_model")) if f.endswith(".v")]],
                          capture_output=True, text=True)
    return comp.returncode == 0


def run_mutant(idx, mut, keep=False):
    work, text = make_tree(idx, mut)
    result = {"id": idx, "file": mut[0], "line": mut[1], "text": text, "status": "survived", "killed_by": None}
    env = dict(os.environ)
    env["PATH"] = os.path.join(ROOT, ".venv/bin") + ":" + env["PATH"]
    env.setdefault("REQUIRE_SIGROK", "0")
    env["PLUSARGS"] = "+nodump"                  # no waveform file: a mutant that loops would grow it without bound
    env["PWD"] = os.path.join(work, "test")      # the test Makefile builds its paths from $(PWD)
    for mod, flt, limit in stage_commands():
        try:
            args = ["make", "-s", f"COCOTB_TEST_MODULES={mod}"] + ([f"COCOTB_TEST_FILTER='{flt}'"] if flt else [])
            subprocess.run(args, cwd=os.path.join(work, "test"), env=env, capture_output=True, text=True, timeout=limit, preexec_fn=limit_memory)
        except subprocess.TimeoutExpired:
            result["status"] = "killed"
            result["killed_by"] = f"{mod} (timeout: the mutant hangs or loops)"
            break
        res = os.path.join(work, "test", "results.xml")
        if not os.path.exists(res):
            result["status"] = "killed"
            result["killed_by"] = f"{mod} (did not finish)"
            break
        bad = [tc.get("name") for tc in ET.parse(res).getroot().iter("testcase") if tc.find("failure") is not None or tc.find("error") is not None]
        if bad:
            result["status"] = "killed"
            result["killed_by"] = f"{mod}.{bad[0]}"
            break
    if not keep:
        shutil.rmtree(work, ignore_errors=True)
    return result


def control():
    """The unmodified design must pass the first stage, or every mutant would count as killed for the wrong reason."""
    work = tempfile.mkdtemp(prefix="mutctl_")
    for d in ("src", "test", "tools", "programs"):
        shutil.copytree(os.path.join(ROOT, d), os.path.join(work, d),
                        ignore=shutil.ignore_patterns("sim_build", "*.fst", "results.xml", "__pycache__", "*.vcd"))
    env = dict(os.environ)
    env["PATH"] = os.path.join(ROOT, ".venv/bin") + ":" + env["PATH"]
    env["PWD"] = os.path.join(work, "test")
    mod, flt, limit = stage_commands()[0]
    subprocess.run(["make", "-s", f"COCOTB_TEST_MODULES={mod}", f"COCOTB_TEST_FILTER='{flt}'"], cwd=os.path.join(work, "test"),
                   env=env, capture_output=True, text=True, timeout=limit)
    res = os.path.join(work, "test", "results.xml")
    ok = os.path.exists(res) and not any(tc.find("failure") is not None or tc.find("error") is not None
                                         for tc in ET.parse(res).getroot().iter("testcase"))
    n = len(list(ET.parse(res).getroot().iter("testcase"))) if os.path.exists(res) else 0
    shutil.rmtree(work, ignore_errors=True)
    return ok and n > 0, n


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--count", type=int, default=40)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--jobs", type=int, default=2)
    ap.add_argument("--out", default="mutation.json")
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--resume", help="a result file of an interrupted run with the same --count and --seed: keep its results and run the rest")
    ap.add_argument("--retest", help="a result file from an earlier run: run the mutants that survived it again")
    a = ap.parse_args()
    if a.retest:
        old = json.load(open(a.retest))
        chosen = []
        for r in old:
            if r["status"] != "survived":
                continue
            for m in candidates(r["file"]):
                if m[1] == r["line"]:
                    work, text = make_tree("r", m)
                    shutil.rmtree(work, ignore_errors=True)
                    if text == r["text"]:
                        chosen.append(m)
                        break
        ok, n = control()
        print(f"control run of the unmodified design: {'pass' if ok else 'FAIL'} ({n} tests)", flush=True)
        results = []
        with ThreadPoolExecutor(a.jobs) as ex:
            futs = [ex.submit(run_mutant, i, m) for i, m in enumerate(chosen)]
            for n, fu in enumerate(futs, 1):
                r = fu.result()
                results.append(r)
                print(f"[{n}/{len(chosen)}] {r['status']:9} {r['file']}:{r['line']}  {r['text'][:90]}  {r['killed_by'] or ''}", flush=True)
        killed = sum(r["status"] == "killed" for r in results)
        print(f"\n{killed} of {len(results)} earlier survivors are now killed")
        json.dump(results, open(a.out, "w"), indent=1)
        return
    pool = []
    for f in FILES:
        pool += candidates(f)
    rnd = random.Random(a.seed)
    rnd.shuffle(pool)
    print(f"{len(pool)} possible mutations in {len(FILES)} files", flush=True)
    chosen = []
    for m in pool:                       # the first mutants that compile
        if len(chosen) >= a.count:
            break
        work, _ = make_tree("c", m)
        ok = compiles(work)
        shutil.rmtree(work, ignore_errors=True)
        if ok:
            chosen.append(m)
    if a.list:
        for i, m in enumerate(chosen):
            print(i, m[0], m[1], OPS[m[2]])
        return
    ok, n = control()
    print(f"control run of the unmodified design: {'pass' if ok else 'FAIL'} ({n} tests)", flush=True)
    if not ok:
        sys.exit("the unmodified design does not pass the first stage; fix that before mutating")
    results = json.load(open(a.resume)) if a.resume else []
    done = len(results)
    if done:
        print(f"resuming: {done} mutants already have a result", flush=True)
    with ThreadPoolExecutor(a.jobs) as ex:
        futs = [ex.submit(run_mutant, i, m) for i, m in enumerate(chosen) if i >= done]
        for n, fu in enumerate(futs, done + 1):
            r = fu.result()
            results.append(r)
            print(f"[{n}/{len(chosen)}] {r['status']:9} {r['file']}:{r['line']}  {r['text'][:90]}  {r['killed_by'] or ''}", flush=True)
            with open(a.out, "w") as f:
                json.dump(results, f, indent=1)
    killed = sum(r["status"] == "killed" for r in results)
    print(f"\n{killed} of {len(results)} mutants killed ({100 * killed // max(1, len(results))}%)")
    for r in results:
        if r["status"] == "survived":
            print("  survived:", r["file"], r["line"], r["text"][:100])


if __name__ == "__main__":
    main()
