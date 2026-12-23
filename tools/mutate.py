#!/usr/bin/env python3
"""Mutation testing of the RTL against the cocotb suite.

A test suite that never fails proves nothing. This tool changes the RTL in one small way at a time (flip
a comparison, swap an operator, change a constant, drop an inversion), runs the suite on the changed
design and counts the mutants the suite notices. A mutant that survives is either logic the tests do not
exercise or a change that makes no difference; the survivors are listed so that they can be read.

    tools/mutate.py --count 60 --seed 3 --jobs 1 --out docs/mutation_data/campaign3.json
    tools/mutate.py --count 60 --seed 3 --jobs 1 --out docs/mutation_data/campaign3.json --resume docs/mutation_data/campaign3.json
    tools/mutate.py --list --count 20 --seed 1          # only show the mutants
    tools/mutate.py --selftest                          # checks of the harness itself (a broken control must be reported, ...)

The mutants are drawn at random from the synthesisable lines of src/pw_core.v, src/pw_host.v and
src/pw_mem.v (not comments, declarations, parameters or the formal and simulation-only blocks).
Each mutant is checked to compile with Icarus Verilog before it counts. The suite runs in stages, fastest
first, and a mutant is killed by the first failing test.

Three outcomes are kept apart. A mutant is "killed" when a test fails or when a stage runs into its time limit (a mutant that
loops). It "survived" when every stage ran to the end and every test passed. It is "did_not_finish" when a stage ended without
a usable result file and without hitting the time limit (the simulator crashed, ran out of its memory cap, make failed): that
says nothing about the tests, so it is never counted as a kill, and the score is reported with and without it. The unmodified
design is run under the same memory cap before the campaign, and the campaign stops if it does not pass.

The operators are the 15 token swaps of the first version (`--ops basic` draws only from those) and, by default, 14 more: delete a
nonblocking assignment, stick the value a register is given at 0 or at 1, change a case-item constant (to the next constant of
the same family, or by one), compare with a different named constant, make a bit-slice or a bit-select off by one, change a
constant that a comparison uses by one, and move the boundary of a comparison (< to <=, > to >=, >= to >).
"""

import argparse
import hashlib
import json
import os
import random
import re
import resource
import shutil
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
FILES = ["src/pw_core.v", "src/pw_host.v", "src/pw_mem.v"]
MAKE = os.environ.get("MUTATE_MAKE", "make")      # replaced by a fake in --selftest

# Named constants of src/pw_core.v by family (OP_, CSR_, H_), in the order they are declared, for the operators that change one.
CONSTS = {}
for _m in re.finditer(r"\b((?:OP|CSR|H)_\w+)\s*=\s*\d+'[dh]", open(os.path.join(ROOT, "src/pw_core.v")).read()):
    CONSTS.setdefault(_m.group(1).split("_")[0], []).append(_m.group(1))


def next_const(name):
    fam = CONSTS.get(name.split("_")[0], [])
    return fam[(fam.index(name) + 1) % len(fam)] if name in fam and len(fam) > 1 else None


def lit_plus(m, d):
    """a sized literal with its value changed by d, modulo its width, in the base it was written in; None if it cannot be"""
    width, base, digits = int(m.group(1)), m.group(2).lower(), m.group(3).replace("_", "")
    if width > 32 or not re.fullmatch(r"[0-9a-fA-F]+", digits):
        return None
    v = (int(digits, {"d": 10, "h": 16, "b": 2}[base]) + d) % (1 << width)
    return f"{width}'{m.group(2)}" + {"d": str(v), "h": format(v, "x"), "b": format(v, "b").zfill(len(digits))}[base]


LIT = r"(\d+)'([dDhHbB])([0-9a-fA-F_]+)"
STMT = r"(?:^|(?<=;)|(?<=\))|(?<=\belse)|(?<=\bbegin)|(?<=:))\s*"          # where a statement can start on a line
NBA = STMT + r"([A-Za-z_]\w*(?:\[[^\]\n]*\])*)\s*<=\s*([^;]*?)\s*;"
ZERO = re.compile(r"(?:\d*'[dDhHbB]0+|'0)")
ONE = re.compile(r"(?:1'[bB]1|'1)")


def _stick(v):
    def f(m):
        rhs = m.group(2)
        if (ZERO if v == "0" else ONE).fullmatch(rhs.strip()):
            return None                                   # it already is that constant
        return m.group(0).replace(rhs, "'" + v, 1) if rhs else None
    return f


def _label(m):
    lab = m.group(1)
    if re.fullmatch(r"(?:OP|CSR|H)_\w+", lab):
        n = next_const(lab)
        return m.group(0).replace(lab, n, 1) if n else None
    mm = re.fullmatch(LIT, lab)
    if mm and lit_plus(mm, 1):
        return m.group(0).replace(lab, lit_plus(mm, 1), 1)
    return None


def _cmpconst(d):
    def f(m):
        n = lit_plus(re.fullmatch(LIT, m.group(0)[len(m.group(1)):]), d)      # group 1 is the comparison operator, the rest the literal
        return m.group(1) + n if n else None
    return f


def _slice(m):
    hi, lo = int(m.group(1)), int(m.group(2))
    return f"[{hi - 1}:{lo}]" if hi > lo else None


def _constref(m):
    n = next_const(m.group(2))
    return m.group(1) + n if n else None


# (name, pattern, replacement): the replacement is a string, or a function of the match that returns the new text of the whole match
# (None: this match is not a mutant). The first 15 are the operators of the first version; do not reorder them (a seed draws from them).
BASIC = [
    ("eq-ne", r"(?<![=!<>])==(?!=)", "!="),
    ("ne-eq", r"!=(?!=)", "=="),
    ("and-or", r"&&", "||"),
    ("or-and", r"\|\|", "&&"),
    ("bitand-bitor", r"(?<![&])&(?![&])", "|"),
    ("bitor-bitand", r"(?<![|])\|(?![|])", "&"),
    ("xor-and", r"\^(?!~)", "&"),
    ("lt-ge", r"(?<![<>=!])<(?![<=])", ">="),
    ("gt-le", r"(?<![<>=-])>(?![>=])", "<="),
    ("add-sub", r" \+ ", " - "),
    ("sub-add", r" - (?=[a-zA-Z_(])", " + "),
    ("drop-not", r"~(?=[a-zA-Z_(])", ""),
    ("bit0-bit1", r"1'b0", "1'b1"),
    ("bit1-bit0", r"1'b1", "1'b0"),
    ("ternary-negate", r"\? ", "? ~"),                 # swaps the meaning of a condition on a ternary
]
EXTENDED = [
    ("delete-nba", NBA, ";"),                         # the statement `reg <= value;` is removed (an `if (c)` in front keeps an empty body)
    ("stuck-at-0", NBA, _stick("0")),                 # the register is always given 0
    ("stuck-at-1", NBA, _stick("1")),                 # the register is always given all ones
    ("case-label", r"^\s*([A-Za-z_]\w*|\d+'[bdhBDH][0-9a-fA-F_]+)\s*:(?!:)", _label),   # a case item: the next constant of its family, or +1
    ("const-ref", r"((?:==|!=)\s*)((?:OP|CSR|H)_\w+)", _constref),                    # compared with the next named constant
    ("slice-msb-1", r"\[(\d+):(\d+)\]", _slice),
    ("bitsel+1", r"(?<=\w)\[(\d+)\]", lambda m: f"[{int(m.group(1)) + 1}]"),
    ("cmpconst+1", r"((?:==|!=|>=|(?<!<)<(?![<=])|(?<![>=-])>(?![>=]))\s*)" + LIT, _cmpconst(1)),
    ("cmpconst-1", r"((?:==|!=|>=|(?<!<)<(?![<=])|(?<![>=-])>(?![>=]))\s*)" + LIT, _cmpconst(-1)),
    ("lt-le", r"(?<![<>=!])<(?![<=])", "<="),
    ("gt-ge", r"(?<![<>=-])>(?![>=])", ">="),
    ("ge-gt", r"(?<![>])>=", ">"),
]


OPS = [(n, re.compile(p), r) for n, p, r in BASIC] + [(n, re.compile(p), r) for n, p, r in EXTENDED]
NBASIC = len(BASIC)
SKIP = re.compile(r"^\s*(//|`|module|endmodule|input|output|inout|parameter|localparam|wire\s*\[|reg\s*\[|"
                  r"initial|\$|always\s*@|assert|assume|cover|`ifdef|`endif|`else)")
WIRE_ASSIGN = re.compile(r"^\s*wire\s*\[[^\]]*\]\s*\w+\s*=(?!=)")      # `wire [7:0] x = expr;` is logic: only the expression is mutated


def replacement(k, m):
    rep = OPS[k][2]
    return rep(m) if callable(rep) else rep


def candidates(path, ops="all"):
    """every (file, line, operator, start, end) that can be mutated; ops="basic" reproduces the first version's pool"""
    out = []
    in_block = False
    last = NBASIC if ops == "basic" else len(OPS)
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
            wa = WIRE_ASSIGN.match(line) if ops != "basic" else None
            if wa:
                base = wa.end()
            if not s or (SKIP.match(line) and not wa) or s.startswith(("//", "end", "begin", "else begin", "case", "default")):
                continue
            code = line.split("//")[0]
            if "ifdef" in code or "PW_BEHAV" in code or "FORMAL" in code:
                continue
            for k in range(last):
                pat = OPS[k][1]
                for m in pat.finditer(code, base) if base else pat.finditer(code):
                    if replacement(k, m) is not None:
                        out.append((path, n, k, m.start(), m.end()))
    return out


def apply(mut, workdir):
    path, n, k, a, b = mut
    dst = os.path.join(workdir, path)
    with open(dst) as f:
        lines = f.readlines()
    code, _, comment = lines[n - 1].partition("//")
    m = OPS[k][1].match(code, a)
    assert m and m.end() == b, f"{path}:{n}: the operator {OPS[k][0]} no longer matches where it was drawn"
    new = code[:a] + replacement(k, m) + code[b:]
    lines[n - 1] = new + (("//" + comment) if comment else ("\n" if not new.endswith("\n") else ""))
    with open(dst, "w") as f:
        f.writelines(lines)
    return lines[n - 1].strip()


MEM_LIMIT = 3 << 30        # address space of one simulation; a runaway mutant must not take the machine down. The control run has the same cap.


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


COPY_IGNORE = shutil.ignore_patterns("sim_build", "*.fst", "results.xml", "__pycache__", "*.vcd")


def copy_tree(work):
    for d in ("src", "test", "tools", "programs"):
        shutil.copytree(os.path.join(ROOT, d), os.path.join(work, d), ignore=COPY_IGNORE)


def make_tree(idx, mut):
    work = tempfile.mkdtemp(prefix=f"mut{idx}_")
    copy_tree(work)
    return work, apply(mut, work)


def compiles(work):
    """a mutant that does not compile is not a mutant"""
    comp = subprocess.run(["iverilog", "-g2012", "-DSIM", "-DFUNCTIONAL", "-o", os.path.join(work, "chk.vvp"),
                           *[os.path.join(work, "src", f) for f in ("project.v", "pw_core.v", "pw_host.v", "pw_mem.v", "sram_bb.v")],
                           *[os.path.join(work, "test", "sram_model", f) for f in os.listdir(os.path.join(work, "test", "sram_model")) if f.endswith(".v")]],
                          capture_output=True, text=True)
    return comp.returncode == 0


def stage_env(work):
    env = dict(os.environ)
    env["PATH"] = os.path.join(ROOT, ".venv/bin") + ":" + env["PATH"]
    env.setdefault("REQUIRE_SIGROK", "0")
    env["PLUSARGS"] = "+nodump"                  # no waveform file: a mutant that loops would grow it without bound
    env["PWD"] = os.path.join(work, "test")      # the test Makefile builds its paths from $(PWD)
    return env


def run_stage(work, mod, flt, limit):
    """One stage, the same way for a mutant and for the control (same memory cap, same environment).
    Returns (outcome, failed test or None, detail): outcome is "timeout", "no_result" (no usable results.xml and no timeout),
    "fail" or "pass"."""
    res = os.path.join(work, "test", "results.xml")
    if os.path.exists(res):
        os.remove(res)                            # a result file left by an earlier stage must not stand in for this one
    args = [MAKE, "-s", f"COCOTB_TEST_MODULES={mod}"] + ([f"COCOTB_TEST_FILTER='{flt}'"] if flt else [])
    try:
        p = subprocess.run(args, cwd=os.path.join(work, "test"), env=stage_env(work), capture_output=True, text=True,
                           timeout=limit, preexec_fn=limit_memory)
    except subprocess.TimeoutExpired:
        return "timeout", None, f"no result after {limit} s"
    tail = f"rc={p.returncode}; " + " | ".join((p.stdout + p.stderr).strip().splitlines()[-4:])[-400:]
    if not os.path.exists(res):
        return "no_result", None, tail
    try:
        cases = list(ET.parse(res).getroot().iter("testcase"))
    except ET.ParseError:
        return "no_result", None, "results.xml is not valid XML; " + tail
    if not cases:
        return "no_result", None, "results.xml holds no test case; " + tail
    bad = [tc.get("name") for tc in cases if tc.find("failure") is not None or tc.find("error") is not None]
    if bad:
        return "fail", bad[0], f"{len(cases)} tests, {len(bad)} failed"
    return "pass", None, f"{len(cases)} tests"


def run_mutant(idx, mut, keep=False, limits=None):
    t0 = time.time()
    work, text = make_tree(idx, mut)
    result = {"id": idx, "file": mut[0], "line": mut[1], "op": OPS[mut[2]][0], "text": text, "status": "survived", "killed_by": None}
    for mod, flt, limit in stage_commands():
        outcome, test, detail = run_stage(work, mod, flt, (limits or {}).get(mod, limit))
        if outcome == "timeout":
            result["status"] = "killed"
            result["killed_by"] = f"{mod} (timeout: the mutant hangs or loops)"
            break
        if outcome == "no_result":
            result["status"] = "did_not_finish"
            result["killed_by"] = None
            result["detail"] = f"{mod}: {detail}"
            break
        if outcome == "fail":
            result["status"] = "killed"
            result["killed_by"] = f"{mod}.{test}"
            break
    result["seconds"] = round(time.time() - t0)
    if not keep:
        shutil.rmtree(work, ignore_errors=True)
    return result


def control(all_stages=False):
    """The unmodified design must pass, under the same limits as a mutant, or every mutant would count as killed for the wrong reason.
    Returns (ok, number of tests, detail)."""
    work = tempfile.mkdtemp(prefix="mutctl_")
    copy_tree(work)
    n, detail = 0, ""
    ok = True
    for mod, flt, limit in (stage_commands() if all_stages else stage_commands()[:1]):
        t0 = time.time()
        outcome, test, d = run_stage(work, mod, flt, limit)
        detail += f"{mod}{'[' + flt + ']' if flt else ''}: {outcome} ({d}, {round(time.time() - t0)} s); "
        if outcome != "pass":
            ok = False
            break
        n += int(d.split()[0])
    shutil.rmtree(work, ignore_errors=True)
    return ok, n, detail


def tally(results):
    c = {k: sum(r["status"] == k for r in results) for k in ("killed", "survived", "did_not_finish")}
    c["total"] = len(results)
    return c


def summary(results):
    c = tally(results)
    t = max(1, c["total"])
    lines = [f"{c['killed']} of {c['total']} mutants killed ({100 * c['killed'] / t:.1f}%), {c['survived']} survived, "
             f"{c['did_not_finish']} did not finish (not counted as killed)"]
    if c["did_not_finish"]:
        lines.append(f"  if every unfinished mutant were a kill the score would be {100 * (c['killed'] + c['did_not_finish']) / t:.1f}%")
    by = {}
    for r in results:
        by.setdefault(r.get("op", "?"), []).append(r["status"])
    lines.append("  by operator (killed/total):")
    for op, st in sorted(by.items()):
        lines.append(f"    {op:16} {st.count('killed')}/{len(st)}")
    for r in results:
        if r["status"] != "killed":
            lines.append(f"  {r['status']}: {r['file']}:{r['line']} [{r.get('op', '?')}] {r['text'][:100]}  {r.get('detail', '')}")
    return "\n".join(lines)


def sha256(path):
    return hashlib.sha256(open(path, "rb").read()).hexdigest()


def meta(a, ctl):
    git = lambda *x: subprocess.run(["git", "-C", ROOT, *x], capture_output=True, text=True).stdout.strip()
    return {"argv": sys.argv[1:], "seed": a.seed, "count": a.count, "ops": a.ops, "commit": git("rev-parse", "HEAD"),
            "src_dirty": git("status", "--short", "src"), "sha256": {f: sha256(os.path.join(ROOT, f)) for f in sorted(
                os.path.join("src", x) for x in os.listdir(os.path.join(ROOT, "src")) if x.endswith(".v"))},
            "memory_cap_bytes": MEM_LIMIT, "stage_timeouts_s": [s[2] for s in stage_commands()],
            "control": {"ok": ctl[0], "tests": ctl[1], "detail": ctl[2]}, "started": time.strftime("%Y-%m-%d %H:%M:%S")}


def selftest():
    """Checks of the harness itself, with a fake `make` standing in for the simulator. No RTL is simulated."""
    global MAKE
    fails = []

    def check(cond, what):
        print(("ok   " if cond else "FAIL ") + what, flush=True)
        if not cond:
            fails.append(what)

    def op(name):
        return next(k for k, o in enumerate(OPS) if o[0] == name)

    def mutate_line(name, code):
        k = op(name)
        m = OPS[k][1].search(code)
        return None if not m or replacement(k, m) is None else code[:m.start()] + replacement(k, m) + code[m.end():]

    # 1. the operators do what they say
    for name, before, after in [
        ("delete-nba", "    if (h_run) run <= cmd_wdata[3:0];", "    if (h_run);"),
        ("delete-nba", "      pc[i] <= 8'h0;", ";"),
        ("stuck-at-0", "    rd3 <= fd; csr3 <= csr;", "    rd3 <= '0; csr3 <= csr;"),
        ("stuck-at-1", "    hr_go <= h_ramw | h_ramr;", "    hr_go <= '1;"),
        ("case-label", "      CSR_TCFG: begin", "      CSR_TSTAT: begin"),
        ("case-label", "      2'd0:    lvl_n = t_bit;", "      2'd1:    lvl_n = t_bit;"),
        ("const-ref", "if (csr == CSR_MBXI) mbi_cons = 1'b1;", "if (csr == CSR_MBXO) mbi_cons = 1'b1;"),
        ("slice-msb-1", "res3[7:0]", "res3[6:0]"),
        ("bitsel+1", "imm8[4]", "imm8[5]"),
        ("cmpconst+1", "(crc_n3 > 5'd6)", "(crc_n3 > 5'd7)"),
        ("cmpconst-1", "(opd == 16'h0)", "(opd == 16'hffff)"),
        ("lt-le", "if (a < b)", "if (a <= b)"),
        ("gt-ge", "if (a > b)", "if (a >= b)"),
        ("ge-gt", "if (a >= b)", "if (a > b)"),
    ]:
        check(mutate_line(name, before) == after, f"operator {name}: {before.strip()!r} -> {after.strip()!r} (got {mutate_line(name, before)!r})")
    check(mutate_line("stuck-at-0", "      pc[i] <= 8'h0;") is None, "stuck-at-0 of a register already given 0 is not a mutant")
    check(mutate_line("delete-nba", "    if (a <= b) c <= d;") == "    if (a <= b);", "a comparison with <= is not taken for an assignment")
    check(mutate_line("delete-nba", "    wire x = a <= b;") is None, "a continuous assignment with <= is not an assignment to delete")
    check(all(len(candidates(f)) > 0 for f in FILES), "every source file has candidates")
    ks = {OPS[c[2]][0] for f in FILES for c in candidates(f)}
    check({o[0] for o in OPS} <= ks, "every operator has at least one candidate in the RTL (missing: %s)" % sorted({o[0] for o in OPS} - ks))
    check(all(c[2] < NBASIC for f in FILES for c in candidates(f, "basic")), "--ops basic only draws the first 15 operators")
    # every candidate of every operator re-applies to the same text (the seed + resume contract)
    work = tempfile.mkdtemp(prefix="mutself_")
    copy_tree(work)
    allc = [c for f in FILES for c in candidates(f)]
    bad = 0
    for c in allc[::13]:
        shutil.copy(os.path.join(ROOT, c[0]), os.path.join(work, c[0]))
        try:
            apply(c, work)
        except AssertionError:
            bad += 1
    check(bad == 0, f"{len(allc[::13])} sampled candidates re-apply at the place they were drawn")
    # 2. the memory cap is really set in the child
    p = subprocess.run([sys.executable, "-c", "import resource; print(resource.getrlimit(resource.RLIMIT_AS)[0])"], capture_output=True,
                       text=True, preexec_fn=limit_memory)
    check(p.stdout.strip() == str(MEM_LIMIT), "limit_memory sets RLIMIT_AS in the child process")
    # 3. a fake make for the stage logic
    fake = os.path.join(work, "fakemake")
    xml = lambda bad: '<testsuites><testsuite><testcase name="t1"/>' + ('<testcase name="t2"><failure/></testcase>' if bad else '') + '</testsuite></testsuites>'
    open(fake, "w").write(f"""#!/bin/bash
mode=$(cat "$FAKE_MODE_FILE"); stage=$(cat "$FAKE_STAGE_FILE" 2>/dev/null || echo 0); echo $((stage+1)) > "$FAKE_STAGE_FILE"
case "$mode" in
  crash) echo "make: *** Error 2" >&2; exit 2;;
  hang) sleep 30;;
  pass) echo '{xml(False)}' > results.xml;;
  fail) echo '{xml(True)}' > results.xml;;
  crash_after_first) if [ "$stage" = 0 ]; then echo '{xml(False)}' > results.xml; else exit 2; fi;;
  empty) echo '<testsuites><testsuite/></testsuites>' > results.xml;;
esac
exit 0
""")
    os.chmod(fake, 0o755)
    MAKE = fake
    mf, sf = os.path.join(work, "mode"), os.path.join(work, "stage")
    os.environ["FAKE_MODE_FILE"], os.environ["FAKE_STAGE_FILE"] = mf, sf

    def setmode(m):
        open(mf, "w").write(m)
        if os.path.exists(sf):
            os.remove(sf)

    mut = next(c for c in allc if OPS[c[2]][0] == "delete-nba")
    for m, want in [("crash", "did_not_finish"), ("crash_after_first", "did_not_finish"), ("empty", "did_not_finish"),
                    ("fail", "killed"), ("pass", "survived"), ("hang", "killed")]:
        setmode(m)
        r = run_mutant("self", mut, limits={"test": 2, "test_memory": 2, "test_serial": 2, "test_protocols": 2} if m == "hang" else None)
        check(r["status"] == want, f"a mutant whose make behaves as '{m}' is {want} (got {r['status']}: {r['killed_by'] or r.get('detail')})")
        if m == "hang":
            check("timeout" in (r["killed_by"] or ""), "a hang is a kill by timeout, and says so")
    for m, want in [("pass", True), ("crash", False), ("fail", False), ("empty", False)]:
        setmode(m)
        ok, n, detail = control()
        check(ok == want, f"the control run with a make that behaves as '{m}' is {'accepted' if want else 'reported as FAIL'} ({detail.strip()})")
    MAKE = "make"
    shutil.rmtree(work, ignore_errors=True)
    print("\nselftest:", "FAILED" if fails else "all checks passed")
    sys.exit(1 if fails else 0)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--count", type=int, default=40)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--jobs", type=int, default=2)
    ap.add_argument("--out", default="mutation.json")
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--ops", choices=("all", "basic"), default="all", help="basic: only the 15 operators of the first version")
    ap.add_argument("--full-control", action="store_true", help="run all five stages on the unmodified design before the campaign")
    ap.add_argument("--selftest", action="store_true", help="check the harness itself with a fake simulator, then exit")
    ap.add_argument("--resume", help="a result file of an interrupted run with the same --count, --seed and --ops: keep its results and run the rest")
    ap.add_argument("--retest", help="a result file from an earlier run: run the mutants that survived it again")
    a = ap.parse_args()
    if a.selftest:
        selftest()
    if a.retest:
        old = json.load(open(a.retest))
        chosen = []
        for r in old:
            if r["status"] == "killed":
                continue
            for m in candidates(r["file"]):
                if m[1] == r["line"]:
                    work, text = make_tree("r", m)
                    shutil.rmtree(work, ignore_errors=True)
                    if text == r["text"]:
                        chosen.append(m)
                        break
        ok, n, detail = control()
        print(f"control run of the unmodified design: {'pass' if ok else 'FAIL'} ({n} tests; {detail})", flush=True)
        if not ok:
            sys.exit("the unmodified design does not pass the first stage; fix that before mutating")
        results = []
        with ThreadPoolExecutor(a.jobs) as ex:
            futs = [ex.submit(run_mutant, i, m) for i, m in enumerate(chosen)]
            for n, fu in enumerate(futs, 1):
                r = fu.result()
                results.append(r)
                print(f"[{n}/{len(chosen)}] {r['status']:9} {r['file']}:{r['line']}  {r['text'][:90]}  {r['killed_by'] or r.get('detail', '')}", flush=True)
        print(f"\n{sum(r['status'] == 'killed' for r in results)} of {len(results)} earlier survivors are now killed")
        json.dump(results, open(a.out, "w"), indent=1)
        return
    pool = []
    for f in FILES:
        pool += candidates(f, a.ops)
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
            print(i, m[0], m[1], OPS[m[2]][0])
        return
    ok, n, detail = control(a.full_control)
    print(f"control run of the unmodified design: {'pass' if ok else 'FAIL'} ({n} tests; {detail})", flush=True)
    if not ok:
        sys.exit("the unmodified design does not pass under the same limits as a mutant; fix that before mutating")
    results = json.load(open(a.resume)) if a.resume and os.path.exists(a.resume) else []
    done = len(results)
    for i, r in enumerate(results):       # a resumed file must belong to this draw
        if (r["file"], r["line"]) != (chosen[i][0], chosen[i][1]):
            sys.exit(f"{a.resume}: result {i} is for {r['file']}:{r['line']}, this draw has {chosen[i][0]}:{chosen[i][1]}; not the same --seed/--count/--ops or the RTL changed")
    if done:
        print(f"resuming: {done} mutants already have a result", flush=True)
    with open(a.out + ".meta.json", "w") as f:
        json.dump(meta(a, (ok, n, detail)), f, indent=1)
    with ThreadPoolExecutor(a.jobs) as ex:
        futs = [ex.submit(run_mutant, i, m) for i, m in enumerate(chosen) if i >= done]
        for n, fu in enumerate(futs, done + 1):
            r = fu.result()
            results.append(r)
            print(f"[{n}/{len(chosen)}] {r['status']:14} {r['file']}:{r['line']} [{r['op']}] {r['text'][:80]}  {r['killed_by'] or r.get('detail', '')}", flush=True)
            with open(a.out, "w") as f:
                json.dump(results, f, indent=1)
    print("\n" + summary(results))


if __name__ == "__main__":
    main()
