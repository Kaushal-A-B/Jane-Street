#!/usr/bin/env python3
"""Exhaustive mutation campaign on the RTL, fast: Verilator instead of the cocotb suites.

Every mutation the 27 operators of tools/mutate.py can make at every place, plus twelve more operator families (below), is applied to the RTL one at a
time (src/pw_core.v, pw_host.v, pw_mem.v). Each mutant is compiled with Verilator and run through stage 1, the recorded firmware runs (blind-test
and held-out protocols), compared with the Python model's outputs at every clock; the first clock that differs kills it. The mutants that survive go to
stage 2, a random-stimulus run of the mutant against the unmodified RTL (tools/gl_fast/lockstep.cpp), clock by clock. What survives both is left for
the equivalence check (docs/mutation_data/prove_equiv.sh) or the full cocotb suite; this tool does not decide those.

  tools/mutate_fast.py --list                          how many mutants there are, by operator
  tools/mutate_fast.py --run OUT.jsonl [--jobs 3] [--limit N] [--sample K --seed S]
                                                       run them; appends one JSON line per mutant, resumes where it stopped
  tools/mutate_fast.py --summary OUT.jsonl

A mutant that does not compile is "invalid" and not counted. The extra operators:
  lit+1 lit-1 lit-lsb lit-msb lit-0 lit-1s   a sized literal: value +1, -1, bit 0 flipped, top bit flipped, all zeros, all ones
  if-not if-0 if-1                           the condition of an if: negated, always false, always true
  opd-0 opd-1s opd-not                       an operand of an expression read as 0, as all ones, or inverted (identifiers only)
  shift+1 shift-1                            a literal shift amount
  not-drop2                                  a logical negation `!x` dropped
  vro                                        an operand replaced by another signal of the same width of the same file (up to ten per place)
"""
import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
import mutate  # noqa: E402

FILES = ("src/pw_core.v", "src/pw_host.v", "src/pw_mem.v")
KEYWORDS = set("""if else begin end case endcase default for generate endgenerate posedge negedge assign wire reg input output inout always initial
module endmodule function endfunction task endtask localparam parameter integer genvar or and not signed unsigned""".split())
LITERAL = re.compile(r"(\d+)'([bBhHdD])([0-9a-fA-F_]+)")
IDENT = re.compile(r"(?<![\w$'`.])([A-Za-z_]\w*)(?![\w(])")


def lit_value(m):
    w, base, digits = int(m.group(1)), m.group(2).lower(), m.group(3).replace("_", "")
    try:
        v = int(digits, {"b": 2, "h": 16, "d": 10}[base])
    except ValueError:
        return None
    return w, base, v


def fmt(w, base, v):
    v &= (1 << w) - 1
    if base == "b":
        return "%d'b%s" % (w, format(v, "0%db" % w))
    if base == "h":
        return "%d'h%s" % (w, format(v, "0%dx" % ((w + 3) // 4)))
    return "%d'd%d" % (w, v)


def match_paren(s, i):
    """index of the parenthesis that closes the one at s[i]"""
    d = 0
    for j in range(i, len(s)):
        if s[j] == "(":
            d += 1
        elif s[j] == ")":
            d -= 1
            if d == 0:
                return j
    return -1


def rhs_start(code):
    """index in code after the last assignment operator at parenthesis depth 0 (the part of the line that is read), or 0"""
    d, pos = 0, 0
    for i, ch in enumerate(code):
        if ch == "(":
            d += 1
        elif ch == ")":
            d -= 1
        elif d == 0 and ch == "=" and (i + 1 >= len(code) or code[i + 1] != "=") and code[i - 1] not in "=!<>":
            pos = i + 1
        elif d == 0 and code[i:i + 2] == "<=" and (i + 2 >= len(code) or code[i + 2] != "="):
            pos = i + 2
    return pos


DECL = re.compile(r"^\s*(?:input|output|wire|reg)\s*(?:wire\s*|reg\s*)?(?:\[(\d+):(\d+)\])?\s*([A-Za-z_]\w*(?:\s*,\s*[A-Za-z_]\w*)*)\s*[;=,)]", re.M)


def widths(path):
    """name -> width of every scalar or vector declared in the file (arrays and names declared twice with different widths are left out)"""
    w = {}
    bad = set()
    text = open(os.path.join(ROOT, path)).read()
    for m in DECL.finditer(text):
        wd = 1 if m.group(1) is None else abs(int(m.group(1)) - int(m.group(2))) + 1
        for nm in re.split(r"\s*,\s*", m.group(3)):
            if nm in w and w[nm] != wd:
                bad.add(nm)
            w[nm] = wd
    return {k: v for k, v in w.items() if k not in bad}


def extra_for_line(path, n, code, base):
    out = []
    # literals
    for m in LITERAL.finditer(code, base):
        v = lit_value(m)
        if not v:
            continue
        w, b, val = v
        for name, nv in (("lit+1", val + 1), ("lit-1", val - 1), ("lit-lsb", val ^ 1), ("lit-msb", val ^ (1 << (w - 1))), ("lit-0", 0), ("lit-1s", (1 << w) - 1)):
            if (nv & ((1 << w) - 1)) != val:
                out.append((path, n, m.start(), m.end(), fmt(w, b, nv), name))
    # if conditions
    for m in re.finditer(r"\bif\s*\(", code):
        i = m.end() - 1
        j = match_paren(code, i)
        if j < 0:
            continue
        cond = code[i:j + 1]
        out.append((path, n, i, j + 1, "(!" + cond + ")", "if-not"))
        out.append((path, n, i, j + 1, "(1'b0)", "if-0"))
        out.append((path, n, i, j + 1, "(1'b1)", "if-1"))
    # operands: identifiers in the part of the line that is read
    start = max(base, rhs_start(code))
    isif = re.match(r"\s*(end\s+)?(else\s+)?if\s*\(", code) is not None
    if isif or start:
        regions = []
        if isif:
            m = re.search(r"\bif\s*\(", code)
            j = match_paren(code, m.end() - 1)
            if j > 0:
                regions.append((m.end(), j))
        if start and not isif:
            regions.append((start, len(code)))
        for a, b in regions:
            for m in IDENT.finditer(code, a, b):
                nm = m.group(1)
                if nm in KEYWORDS or re.fullmatch(r"[A-Z0-9_]+", nm) or nm.startswith("$"):
                    continue
                out.append((path, n, m.start(), m.end(), "1'b0", "opd-0"))
                out.append((path, n, m.start(), m.end(), "{32{1'b1}}", "opd-1s"))
                out.append((path, n, m.start(), m.end(), "(~" + nm + ")", "opd-not"))
                # variable replacement: up to ten other names of the same width, picked by a fixed hash of the place
                wd = WIDTHS.get(path, {})
                nxt = code[m.end():m.end() + 1]
                if nm in wd and nxt not in ("[", ".") and code[m.start() - 1:m.start()] != ".":
                    same = sorted(k for k, v in wd.items() if v == wd[nm] and k != nm and not k.startswith("fw") and k not in KEYWORDS)
                    if same:
                        h = int(hashlib.sha256(("%s:%d:%d:%s" % (path, n, m.start(), nm)).encode()).hexdigest(), 16)
                        pick = []
                        for q in range(10):
                            c = same[(h >> (8 * q)) % len(same)]
                            if c not in pick:
                                pick.append(c)
                        for c in pick:
                            out.append((path, n, m.start(), m.end(), c, "vro"))
    # shifts by a literal
    for m in re.finditer(r"(<<|>>)\s*(\d+)\b(?!')", code[base:]):
        a, b = base + m.start(2), base + m.end(2)
        v = int(m.group(2))
        out.append((path, n, a, b, str(v + 1), "shift+1"))
        if v > 0:
            out.append((path, n, a, b, str(v - 1), "shift-1"))
    # logical negation dropped
    for m in re.finditer(r"!(?=[A-Za-z_(])", code):
        if code[m.end() - 2:m.end() - 1] not in ("=",):
            out.append((path, n, m.start(), m.end(), "", "not-drop2"))
    return out


WIDTHS = {}


def enumerate_mutants():
    muts = []
    for path in FILES:
        WIDTHS[path] = widths(path)
    for path in FILES:
        # the original 27 operators
        for (p, n, k, a, b) in mutate.candidates(os.path.join(ROOT, path) if False else path, "all"):
            with open(os.path.join(ROOT, path)) as f:
                code = f.readlines()[n - 1].split("//")[0]
            m = mutate.OPS[k][1].match(code, a)
            if not m or m.end() != b:
                continue
            muts.append((path, n, a, b, mutate.replacement(k, m), mutate.OPS[k][0]))
        # the extra ones, on the same lines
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
                base = 0
                wa = mutate.WIRE_ASSIGN.match(line)
                if wa:
                    base = wa.end()
                if not s or (mutate.SKIP.match(line) and not wa) or s.startswith(("//", "end ", "end;", "begin", "else begin", "case", "default")) and "if" not in s:
                    continue
                code = line.split("//")[0]
                if "ifdef" in code or "PW_BEHAV" in code or "FORMAL" in code:
                    continue
                muts.extend(extra_for_line(path, n, code, base))
    # drop mutants that change nothing, and duplicates
    seen, out = set(), []
    for (path, n, a, b, new, name) in muts:
        with open(os.path.join(ROOT, path)) as f:
            code = f.readlines()[n - 1]
        if code[a:b] == new:
            continue
        key = (path, n, code[:a] + new + code[b:])
        if key in seen:
            continue
        seen.add(key)
        out.append((path, n, a, b, new, name))
    out.sort(key=lambda t: (t[0], t[1], t[2], t[5], t[4]))
    return out


def sha(path):
    return hashlib.sha256(open(path, "rb").read()).hexdigest()


def run_mutant(i, mut, work, runtime, stage1, lockstep_ref, args):
    path, n, a, b, new, name = mut
    d = os.path.join(work, "m%d" % i)
    shutil.rmtree(d, ignore_errors=True)
    os.makedirs(d + "/src")
    for f in ("project.v", "pw_core.v", "pw_host.v", "pw_mem.v"):
        shutil.copy(os.path.join(ROOT, "src", f), d + "/src/" + f)
    with open(os.path.join(d, path)) as f:
        lines = f.readlines()
    line = lines[n - 1]
    code, sep, comment = line.partition("//")
    lines[n - 1] = code[:a] + new + code[b:] + (sep + comment if sep else ("" if code.endswith("\n") else ""))
    if not lines[n - 1].endswith("\n"):
        lines[n - 1] += "\n"
    with open(os.path.join(d, path), "w") as f:
        f.writelines(lines)
    rec = {"id": i, "file": path, "line": n, "op": name, "text": lines[n - 1].strip()}
    t0 = time.time()
    sram = [os.path.join(ROOT, "test/sram_model/RM_IHPSG13_1P_256x16_c2_bm_bist.v"), os.path.join(ROOT, "test/sram_model/RM_IHPSG13_1P_core_behavioral_bm_bist.v")]
    srcs = [d + "/src/" + f for f in ("project.v", "pw_core.v", "pw_host.v", "pw_mem.v")] + sram
    vflags = ["verilator", "-Wno-fatal", "-Wno-lint", "-Wno-style", "-Wno-UNOPTFLAT", "-Wno-TIMESCALEMOD", "-DFUNCTIONAL", "-DSIM", "-DSYNTHESIS", "--no-timing",
              "--top-module", "tt_um_protocol_emulator", "--x-assign", "fast", "--x-initial", "0", "-O3", "--cc", "--exe", "--Mdir", d + "/obj", "-o", "replay"]
    # stage 1 and stage 2 are one harness each; build both models in one directory tree each
    res = {}
    od = d + "/m"
    cmd = vflags[:-2] + ["--Mdir", od, "-o", "mutrun"] + srcs + [os.path.join(HERE, "gl_fast", "mutrun.cpp")]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
    if r.returncode:
        res["build"] = "invalid"
        rec["error"] = r.stderr.strip().splitlines()[-1][:200] if r.stderr.strip() else "verilator failed"
    else:
        for f in os.listdir(runtime):          # the Verilator runtime objects are the same for every mutant: do not compile them again
            shutil.copy2(os.path.join(runtime, f), os.path.join(od, f))
            os.utime(os.path.join(od, f), None)
        r = subprocess.run(["make", "-C", od, "-f", "Vtt_um_protocol_emulator.mk", "-j", "1", "OPT_FAST=-O1", "OPT_SLOW=-O0", "OPT_GLOBAL=-O1"], capture_output=True, text=True, timeout=600)
        if r.returncode:
            res["build"] = "invalid"
            rec["error"] = "g++: " + (r.stderr.strip().splitlines() or ["failed"])[-1][:200]
        else:
            try:
                r = subprocess.run([od + "/mutrun", "replay", "+stop"] + stage1, capture_output=True, text=True, timeout=args.timeout)
                if r.returncode == 0 and "TOTAL" in r.stdout:
                    res["replay"] = "survived"
                else:
                    first = [l for l in r.stdout.splitlines() if "DIFFERS" in l][:1]
                    res["replay"] = "killed"
                    rec["killed_by"] = ("replay " + os.path.basename(first[0].split(":")[0])) if first else "replay (crash)"
            except subprocess.TimeoutExpired:
                res["replay"] = "killed"
                rec["killed_by"] = "replay (timeout: the mutant hangs)"
            if res["replay"] == "survived":
                res["lockstep"] = "survived"
                for jobargs, ref in lockstep_ref:
                    try:
                        r = subprocess.run([od + "/mutrun", "lockstep"] + jobargs, capture_output=True, text=True, timeout=args.timeout)
                        same = r.stdout.strip() == ref.strip()
                    except subprocess.TimeoutExpired:
                        same = False
                    if not same:
                        res["lockstep"] = "killed"
                        rec["killed_by"] = "lockstep " + " ".join(jobargs[:3])
                        break
    rec["status"] = "invalid" if "invalid" in res.values() else ("killed" if "killed" in res.values() else "survived")
    rec["stage"] = [k for k, v in res.items() if v == "killed"][0] if rec["status"] == "killed" else None
    rec["seconds"] = round(time.time() - t0, 1)
    shutil.rmtree(d, ignore_errors=True)
    return rec


def build_reference(work, args):
    """runtime objects of Verilator (verilated.o ...) to reuse, and the reference outputs of the stage-2 runs on the unmodified RTL"""
    base = os.path.join(work, "base")
    shutil.rmtree(base, ignore_errors=True)
    subprocess.run(["env", "HARNESS=mutrun.cpp", os.path.join(HERE, "gl_fast", "build.sh"), "rtl", base + "/mutrun"], check=True, capture_output=True)
    runtime = os.path.join(work, "runtime")
    shutil.rmtree(runtime, ignore_errors=True)
    os.makedirs(runtime)
    for f in os.listdir(base + "/mutrun/obj"):
        if f.startswith("verilated") and (f.endswith(".o") or f.endswith(".d")):
            shutil.copy2(os.path.join(base, "mutrun/obj", f), os.path.join(runtime, f))
    jobs = [["+seed=%d" % s, "+clocks=%d" % args.lockclocks] for s in (101, 102, 103)]
    jobs += [["+mode=fw", "+trace=" + t, "+seed=%d" % (200 + i), "+clocks=%d" % args.lockclocks] for i, t in enumerate(args.fwtraces)]
    ref = []
    for j in jobs:
        out = subprocess.run([base + "/mutrun/replay", "lockstep"] + j, capture_output=True, text=True, check=True).stdout
        ref.append((j, out))
    return runtime, ref


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--run")
    ap.add_argument("--summary")
    ap.add_argument("--jobs", type=int, default=3)
    ap.add_argument("--limit", type=int)
    ap.add_argument("--sample", type=int)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--shuffle", action="store_true", help="run the mutants in a random order (fixed by --seed), so that a campaign stopped early is still a random sample")
    ap.add_argument("--shard", help="I/N: only the mutants whose number is I modulo N (to run N copies of the campaign side by side, each with its own --run file)")
    ap.add_argument("--stage1", default=os.path.join(HERE, "gl_fast", "stage1.lst"), help="file with the run traces of stage 1, one per line (paths relative to the repository; tar xJf test/traces/run_traces.tar.xz -C gl/txt first)")
    ap.add_argument("--fwtraces", nargs="*", default=["gl/txt/qi.1.txt", "gl/txt/ho_spiflash.1.txt", "gl/txt/usb_request.1.txt"], help="traces whose firmware is used in the stage-2 runs")
    ap.add_argument("--lockclocks", type=int, default=1500000)
    ap.add_argument("--timeout", type=int, default=600)
    ap.add_argument("--work", default=os.path.join(ROOT, "gl/mut"), help="scratch directory (each copy of the campaign needs its own)")
    args = ap.parse_args()
    if args.summary:
        recs = [json.loads(l) for l in open(args.summary)]
        from collections import Counter
        c = Counter(r["status"] for r in recs)
        print(dict(c), "of", len(recs))
        valid = [r for r in recs if r["status"] != "invalid"]
        print("killed %d of %d valid mutants (%.2f%%); by stage: %s" % (c["killed"], len(valid), 100.0 * c["killed"] / max(1, len(valid)), dict(Counter(r.get("stage") for r in recs if r["status"] == "killed"))))
        ops = {}
        for r in valid:
            o = ops.setdefault(r["op"], [0, 0])
            o[0] += 1
            o[1] += r["status"] == "killed"
        for k, (n, kd) in sorted(ops.items()):
            print("  %-14s %5d  killed %5d  (%.0f%%)" % (k, n, kd, 100.0 * kd / n))
        return
    muts = enumerate_mutants()
    if args.list:
        from collections import Counter
        c = Counter(m[5] for m in muts)
        print(len(muts), "mutants")
        for k, v in sorted(c.items()):
            print("  %-14s %5d" % (k, v))
        return
    if args.run:
        idx = list(range(len(muts)))
        if args.sample:
            import random
            random.Random(args.seed).shuffle(idx)
            idx = sorted(idx[:args.sample])
        if args.shard:
            si, sn = (int(x) for x in args.shard.split("/"))
            idx = [i for i in idx if i % sn == si]
        if args.limit:
            idx = idx[:args.limit]
        done = set()
        if os.path.exists(args.run):
            done = {json.loads(l)["id"] for l in open(args.run)}
        todo = [i for i in idx if i not in done]
        if args.shuffle:
            import random
            random.Random(args.seed).shuffle(todo)
        stage1 = [l.strip() if os.path.isabs(l.strip()) else os.path.join(ROOT, l.strip()) for l in open(args.stage1) if l.strip()]
        args.fwtraces = [t if os.path.isabs(t) else os.path.join(ROOT, t) for t in args.fwtraces]
        os.makedirs(args.work, exist_ok=True)
        runtime, ref = build_reference(args.work, args)
        print("%d mutants to run, %d done" % (len(todo), len(done)), flush=True)
        out = open(args.run, "a")

        def job(i):
            try:
                return run_mutant(i, muts[i], args.work, runtime, stage1, ref, args)
            except Exception as e:  # noqa: BLE001
                return {"id": i, "file": muts[i][0], "line": muts[i][1], "op": muts[i][5], "status": "error", "error": repr(e)[:200]}
        with ThreadPoolExecutor(args.jobs) as ex:
            for k, rec in enumerate(ex.map(job, todo)):
                out.write(json.dumps(rec) + "\n")
                out.flush()
                if k % 25 == 0:
                    print(k, rec["status"], flush=True)


if __name__ == "__main__":
    main()
