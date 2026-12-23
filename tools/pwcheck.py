#!/usr/bin/env python3
"""pwcheck: static worst-case timing certifier for Pinwheel firmware.

Question answered: can the `late` flag of a thread ever be set by this program, and do its
timed writes (TOUT/TOE) always land on the tick they are meant for?

The answer is one of
    proven     the bound was derived and fits (an "ok" is only ever printed for this)
    violated   a path exists that does not fit; a witness path is printed
    unbounded  a loop (or an external wait) without `sync` while the bit clock runs
    unknown    the analysis could not decide (state limit, unresolved ret, no tick period)
Anything but `proven` is a rejection. Details, the model and its assumptions are in
docs/timing-check.md.

Usage
    pwcheck.py prog.pws [-D NAME=VALUE ...] [--tick N] [--thread T] [--entry LABEL|ADDR]
                        [--base B] [--json cert.json] [--strict]
    pwcheck.py --config threads.json [--json cert.json]

A source file may carry directives in comments:   ; pwcheck: tick=64 thread=1 entry=main
    tick=N     guaranteed minimum spacing of the thread's ticks, in system clocks. Optional
               when the program writes a constant STEP: the spacing is then derived as
               floor(2^24 / STEP). If both are known the smaller one is used.
    thread=T   thread number the program runs on (default 0; only used for `csrr TID`)
    entry=X    start label or address (default: first word)

--config takes {"threads": [{"source": "a.pws", "thread": 0, "tick": 64, "defs": {...},
"entry": "main", "base": 0}, ...]}, one entry per thread.

Exit status: 0 every thread certified, 1 some thread rejected, 2 usage or assembly error.
"""

import argparse
import hashlib
import json
import math
import os
import re
import sys
from collections import namedtuple

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pwasm  # noqa: E402

VERSION = 1
SLOT = 4  # clocks per instruction slot of one thread
M16 = 0xFFFF
TWO24 = 1 << 24
STATE_CAP = 20000  # states explored per segment before giving up ("unknown")

NAMES = {v: k for k, v in pwasm.OPS.items()}
CSRN = {}
for _k, _v in pwasm.CSRS.items():
    CSRN.setdefault(_v, _k)

Insn = namedtuple("Insn", "word mn rd rs imm csr pin lvl")


def decode(w):
    imm = w & 0xFF
    return Insn(w, NAMES[w >> 11], (w >> 8) & 7, (w >> 5) & 7, imm, w & 31, imm & 15, (imm >> 4) & 1)


# ------------------------------------------------------------- abstract state
# regs: 8 entries, each an int (known), None (unknown) or a tag ('csr', NAME) meaning "the raw
# value of that status register as read". flag: 0, 1, None or ('bit', NAME, n).
# tcfg/init/stl/sth: the thread's timer registers when the program wrote them (None unknown).
# txfree: transmit holding slot known empty; mbiok: mailbox input known waiting; mbofree:
# mailbox output known read. The last three feed the hazard checks.
St = namedtuple("St", "regs flag lr tcfg init stl sth txfree mbiok mbofree")


def join(a, b):
    if a == b:
        return a
    return St(
        tuple(x if x == y else None for x, y in zip(a.regs, b.regs)),
        a.flag if a.flag == b.flag else None,
        a.lr if a.lr == b.lr else None,
        a.tcfg if a.tcfg == b.tcfg else None,
        a.init if a.init == b.init else None,
        a.stl if a.stl == b.stl else None,
        a.sth if a.sth == b.sth else None,
        a.txfree and b.txfree, a.mbiok and b.mbiok, a.mbofree and b.mbofree)


def clean_start():
    """State of a thread after chip reset or PCRST (the documented way to start one)."""
    return St((None,) * 8, None, 0, 0, 0, None, None, True, False, True)


def kv(x):
    return x if isinstance(x, int) else None


def clk_run(st):
    """True when the bit clock is, or may be, running or armed to start on an edge."""
    return st.tcfg is None or (st.tcfg & 0xC0) != 0


def resync_possible(st):
    return st.tcfg is None or (st.tcfg & 0xB0) != 0  # bits 4, 5 (edge) and 7 (edge starts)


def step_of(st):
    if st.stl is None or st.sth is None:
        return None
    return ((st.sth & 0xFF) << 16) | (st.stl & M16)


def setreg(st, r, v):
    regs = list(st.regs)
    regs[r] = v
    return st._replace(regs=tuple(regs))


def scrub(st, name):
    """Forget snapshots of a status register after the thread changed that resource."""
    regs = tuple(None if (isinstance(x, tuple) and x[0] == "csr" and x[1] == name) else x for x in st.regs)
    fl = st.flag
    if isinstance(fl, tuple) and fl[1] == name:
        fl = None
    return st._replace(regs=regs, flag=fl)


def learn(st, flag, value):
    """Facts that follow from F == value when F is a snapshot bit of a status register."""
    if isinstance(flag, tuple):
        _, name, n = flag
        if name == "SUS" and n == 1 and value == 0:
            st = st._replace(txfree=True)
        elif name == "MBXS" and n == 0 and value == 1:
            st = st._replace(mbiok=True)
        elif name == "MBXS" and n == 1 and value == 0:
            st = st._replace(mbofree=True)
    return st._replace(flag=value)


def exec_basic(ins, st, tid):
    """Effect of every instruction that does not change the PC (apart from +1)."""
    mn, d, s = ins.mn, ins.rd, ins.rs
    R = st.regs
    a, b = kv(R[d]), kv(R[s])
    imm = ins.imm
    sx = imm - 256 if imm & 0x80 else imm

    def put(v):
        return setreg(st, d, None if v is None else v & M16)

    def flag(v):
        return st._replace(flag=None if v is None else int(v))

    if mn == "nop":
        return st
    if mn == "ldi":
        return put(imm)
    if mn == "ldh":
        return put(None if a is None else (imm << 8) | (a & 0xFF))
    if mn == "addi":
        return put(None if a is None else a + sx)
    if mn == "andi":
        return put(0 if imm == 0 else (None if a is None else a & imm))
    if mn == "ori":
        return put(None if a is None else a | imm)
    if mn == "xori":
        return put(None if a is None else a ^ imm)
    if mn == "mov":
        return setreg(st, d, R[s])
    if mn in ("add", "sub", "and", "or", "xor"):
        if mn in ("sub", "xor") and d == s:
            return put(0)
        if mn == "and" and (a == 0 or b == 0):
            return put(0)
        if a is None or b is None:
            return put(None)
        return put({"add": a + b, "sub": a - b, "and": a & b, "or": a | b, "xor": a ^ b}[mn])
    if mn == "shli":
        return put(None if a is None else a << ins.pin)
    if mn == "shri":
        return put(None if a is None else a >> ins.pin)
    if mn == "tz":
        return flag(None if a is None else a == 0)
    if mn == "tbit":
        if isinstance(R[d], tuple) and R[d][0] == "csr":
            return st._replace(flag=("bit", R[d][1], ins.pin))
        return flag(None if a is None else (a >> ins.pin) & 1)
    if mn == "teq":
        if d == s:
            return flag(1)
        return flag(None if a is None or b is None else a == b)
    if mn == "tltu":
        if d == s:
            return flag(0)
        return flag(None if a is None or b is None else a < b)
    if mn == "teqi":
        return flag(None if a is None else a == imm)
    if mn == "tpin":
        return st._replace(flag=None)
    if mn == "csrr":
        name = CSRN.get(ins.csr)
        v = None
        if ins.csr == 31:
            v = 0
        elif name == "TID":
            v = tid
        elif name in ("SUS", "MBXS"):
            v = ("csr", name)
        elif name == "STEPL":
            v = st.stl
        elif name == "STEPH":
            v = st.sth
        elif name == "INIT":
            v = st.init
        st2 = setreg(st, d, v)
        if name == "MBXI":
            st2 = scrub(st2._replace(mbiok=False), "MBXS")
        return st2
    if mn == "csrw":
        name = CSRN.get(ins.csr)
        v = a
        if name == "STEPL":
            return st._replace(stl=v)
        if name == "STEPH":
            return st._replace(sth=None if v is None else v & 0xFF)
        if name == "INIT":
            return st._replace(init=v)
        if name == "TCFG":
            return st._replace(tcfg=None if v is None else v & 0xFF)
        if name == "TXN":
            if v is None or (v & 0x1F) != 0:
                return scrub(st._replace(txfree=False), "SUS")
            return st
        if name == "MBXO":
            return scrub(st._replace(mbofree=False), "MBXS")
        return st
    raise ValueError(f"exec_basic: {mn}")


# ----------------------------------------------------------------- program
class Program:
    def __init__(self, words, base=0, labels=None, lines=None, entry=None):
        self.words = list(words)
        self.base = base
        self.labels = labels or {}
        self.lines = lines or [None] * len(words)
        self.entry = base if entry is None else entry
        self.insns = [decode(w) for w in self.words]
        # every address a `ret` can return to when the link register is not known
        self.retaddrs = sorted({base + i + 1 for i, x in enumerate(self.insns) if x.mn == "call"} | {0})

    def fetch(self, pc):
        i = pc - self.base
        return self.insns[i] if 0 <= i < len(self.insns) else None

    def line(self, pc):
        i = pc - self.base
        return self.lines[i] if 0 <= i < len(self.lines) else None

    def loc(self, pc):
        best = None
        for name, a in self.labels.items():
            if a <= pc and (best is None or a > best[1] or (a == best[1] and name < best[0])):
                best = (name, a)
        s = f"0x{pc:02x}"
        if best:
            s += f" {best[0]}" + (f"+{pc - best[1]}" if pc != best[1] else "")
        ln = self.line(pc)
        if ln:
            s += f" (line {ln})"
        return s

    def mnemonic(self, pc):
        x = self.fetch(pc)
        if x is None:
            return "?"
        if x.mn in ("csrr", "csrw"):
            return f"{x.mn} r{x.rd}, {CSRN.get(x.csr, x.csr)}"
        return x.mn


def classify(ins, st):
    """Role of an instruction in the schedule analysis."""
    if ins.mn == "sync":
        return "sync"
    if ins.mn == "halt":
        return "halt"
    if ins.mn == "wpin":
        return "wpin"
    if ins.mn == "csrw":
        name = CSRN.get(ins.csr)
        if name == "TCFG":
            return "tcfg"
        if name == "TSTAT":
            v = kv(st.regs[ins.rd])
            if v is None or (v & 1):
                return "tickclr"
    return "plain"


def successors(prog, pc, ins, st, tid):
    """Possible (next pc, state) after executing a non-terminal instruction."""
    mn = ins.mn
    nxt = (pc + 1) & 0xFF
    tgt = ins.imm
    if mn == "jmp":
        return [(tgt, st)]
    if mn == "call":
        return [(tgt, st._replace(lr=nxt))]
    if mn == "ret":
        if st.lr is not None:
            return [(st.lr, st)]
        return [(a, st) for a in prog.retaddrs]
    if mn in ("bt", "bf"):
        f = st.flag
        want = 1 if mn == "bt" else 0
        if f in (0, 1):
            return [(tgt, st)] if f == want else [(nxt, st)]
        return [(tgt, learn(st, f, want)), (nxt, learn(st, f, 1 - want))]
    if mn == "djnz":
        v = kv(st.regs[ins.rd])
        if v is not None:
            v2 = (v - 1) & M16
            st2 = setreg(st, ins.rd, v2)
            return [(tgt if v2 else nxt, st2)]
        return [(tgt, setreg(st, ins.rd, None)), (nxt, setreg(st, ins.rd, 0))]
    if mn in ("sync", "wpin", "halt"):
        return [(nxt, st)]
    return [(nxt, exec_basic(ins, st, tid))]


# ------------------------------------------------------ phase A: dataflow
class Flow:
    """Joined abstract state in front of every reachable (pc, link register) pair."""

    def __init__(self, prog, tid):
        self.prog, self.tid = prog, tid
        self.IN = {}
        self.hang = set()      # sync instructions reached with the clock stopped
        self.leaves = set()    # control transfers that leave the supplied image
        self.run()

    def run(self):
        prog = self.prog
        work = []

        def push(pc, st):
            key = (pc, st.lr)
            old = self.IN.get(key)
            new = st if old is None else join(old, st)
            if new != old:
                self.IN[key] = new
                work.append(key)

        push(prog.entry, clean_start())
        while work:
            key = work.pop()
            pc = key[0]
            st = self.IN[key]
            ins = prog.fetch(pc)
            if ins is None:
                self.leaves.add(pc)
                continue
            cls = classify(ins, st)
            if cls == "halt":
                continue
            if cls == "sync" and not clk_run(st):
                self.hang.add(pc)
                continue
            for npc, st2 in successors(prog, pc, ins, st, self.tid):
                push(npc, st2)


# ------------------------------------------------- phase B: one segment
class Segment:
    """All paths from just after a boundary instruction to the next boundary."""

    def __init__(self, prog, tid, start_pc, st0, cap=STATE_CAP, coarse=False):
        self.prog = prog
        self.coarse = coarse    # registers and flag forgotten: every branch is possible
        if coarse:
            st0 = st0._replace(regs=(None,) * 8, flag=None)
        self.status = "ok"      # ok | cycle | cap
        self.cycle_pcs = []
        self.nodes = [(start_pc, st0)]
        self.succ = [[]]
        self.term = [None]
        idx = {self.nodes[0]: 0}
        stack = [0]
        while stack:
            i = stack.pop()
            pc, st = self.nodes[i]
            ins = prog.fetch(pc)
            if ins is None:
                self.term[i] = ("invalid", pc)
                continue
            cls = classify(ins, st)
            if cls != "plain":
                self.term[i] = (cls, pc)
                continue
            outs = successors(prog, pc, ins, st, tid)
            for npc, st2 in outs:
                if coarse:
                    st2 = st2._replace(regs=(None,) * 8, flag=None)
                key = (npc, st2)
                j = idx.get(key)
                if j is None:
                    if len(self.nodes) >= cap:
                        self.status = "cap"
                        return
                    j = len(self.nodes)
                    idx[key] = j
                    self.nodes.append(key)
                    self.succ.append([])
                    self.term.append(None)
                    stack.append(j)
                self.succ[i].append(j)
        self._longest()

    def _longest(self):
        n = len(self.nodes)
        indeg = [0] * n
        for i in range(n):
            for j in self.succ[i]:
                indeg[j] += 1
        self.pos = [0] * n      # most instructions executed before reaching the node
        self.pred = [None] * n
        order = []
        queue = [i for i in range(n) if indeg[i] == 0]
        while queue:
            i = queue.pop()
            order.append(i)
            for j in self.succ[i]:
                if self.pos[i] + 1 > self.pos[j] or self.pred[j] is None:
                    self.pos[j] = self.pos[i] + 1
                    self.pred[j] = i
                indeg[j] -= 1
                if indeg[j] == 0:
                    queue.append(j)
        self.order = order
        if len(order) < n:
            self.status = "cycle"
            self.cycle_pcs = sorted({self.nodes[i][0] for i in range(n) if indeg[i] > 0})
            return
        # which nodes can still reach a sync terminal
        self.reach_sync = [False] * n
        for i in reversed(order):
            t = self.term[i]
            self.reach_sync[i] = (t is not None and t[0] == "sync") or any(self.reach_sync[j] for j in self.succ[i])

    def path(self, i):
        out = []
        while i is not None:
            out.append(self.nodes[i][0])
            i = self.pred[i]
        return out[::-1]


# -------------------------------------------------------------- the checker
TIMED = ("TOUT", "TOE")
HOST_MIN_GAP = 124      # clocks between two host commands: 32 SCK periods of more than 4 clocks (pw_host.v)

_A_START = ("The thread starts from chip reset or PCRST (bit clock stopped, INIT = 0, link register 0, "
            "transmit slot empty) and is never halted and resumed by the host while its clock runs.")
_A_SLOT = ("Each instruction takes one 4-clock slot of the thread; only sync and wpin retry (RTL: pw_core.v). "
           "A host data-memory access (RAMW, RAMR) takes the single data port for one clock, and the thread "
           "whose own data access (csrr/csrw of DATA or DATAN) falls in that clock repeats it in its next "
           "slot, 4 clocks late; a host program write (WRI) likewise costs whichever thread fetches in that "
           "clock one slot. No other host command takes a slot.")
_A_TICK = ("Two consecutive ticks of the thread with no hard resync edge and no TCFG write between them are "
           "at least S clocks apart (S declared with tick=, or derived from the constant STEP written by "
           "the program as floor(2^24/STEP)). A resync edge clears the pending tick, which the proof accounts for.")
_A_IMAGE = ("The program image is exactly the supplied words; nothing else (host writes, other threads) "
            "changes the thread's registers, program words or timer registers while it runs.")
_A_SUPP = ("The suppression of `late` while the serial transmitter is busy or the receiver is enabled "
           "is not used: the bound has to hold without it.")
ASSUMPTIONS = [
    _A_START, _A_SLOT, _A_TICK, _A_IMAGE,
    "The host performs no data-memory access (RAMW, RAMR) and no program-memory write (WRI) while the "
    "thread's bit clock runs. Each such command costs one thread one 4-clock slot, and a loop with zero "
    "margin has no slack to win it back: every lost slot adds 4 clocks of lag for good, so enough of "
    "them set `late`. (Option --host-traffic replaces this assumption by a bounded one.)",
    _A_SUPP,
]


def host_assumptions(k):
    """The assumptions of a run with --host-traffic=k: k lost slots per sync interval are budgeted."""
    return [
        _A_START, _A_SLOT, _A_TICK, _A_IMAGE,
        f"Between two consecutive syncs of the thread (and before a timed write, and from the clock start to "
        f"the first sync) the host takes at most {k} slot(s) from it with RAMW, RAMR or WRI commands "
        f"(each costs 4 clocks; the bound is given {k * 4} extra clocks per interval). Host commands are at "
        f"least {HOST_MIN_GAP} clocks apart when SCK is slower than clk/4 (pw_host.v), which gives this "
        f"for any interval shorter than {HOST_MIN_GAP * k + 1} clocks including the lost slots; a warning is "
        f"printed for longer ones. The host never halts, resumes or SETPCs the thread, and does not change "
        f"program words that the thread executes, while its clock runs.",
        _A_SUPP,
    ]


def ceil_div(a, b):
    return -(-a // b)


def first_tick_lb(init, step, S):
    """Lower bound on the clocks from the end of a TCFG write that starts the clock (phase loaded
    from INIT) to the first tick. Exact when INIT and STEP are known."""
    gap = TWO24 - (init * 256 if init is not None else TWO24 - 256)
    if step:
        k = ceil_div(gap, step)
    elif S:
        k = ceil_div(gap * S, TWO24)
    else:
        k = 1
    return max(1, k)


def analyse(prog, tid=0, tick=None, host_slots=0):
    """Analyse one thread. Returns a dict (the certificate body). host_slots: slots that a host RAMW,
    RAMR or WRI may take from the thread between two syncs (0: none, see ASSUMPTIONS)."""
    HD = SLOT * int(host_slots)
    fl = Flow(prog, tid)
    findings = []

    def note(level, msg, pc=None):
        findings.append({"level": level, "msg": msg, **({"pc": pc, "loc": prog.loc(pc)} if pc is not None else {})})

    for pc in sorted(fl.leaves):
        note("unknown", "control reaches an address outside the supplied program", pc)
    for pc in sorted(fl.hang):
        note("warning", "sync reached while the bit clock is stopped: it waits forever", pc)

    # --- tick period
    steps = set()
    step_unknown = False
    for st in fl.IN.values():
        if clk_run(st):
            s = step_of(st)
            if s is None:
                step_unknown = True
            elif s > 0:
                steps.add(s)
    S_step = None if (step_unknown or not steps) else min(TWO24 // s for s in steps)
    S_decl = None if tick is None else int(math.floor(tick))
    if S_decl is not None and S_step is not None and S_decl > S_step:
        note("warning", f"declared tick {S_decl} is above the minimum spacing {S_step} that the STEP "
                        f"written by the program gives; using {S_step}")
    cands = [x for x in (S_decl, S_step) if x is not None]
    S = min(cands) if cands else None
    src = ("declared and STEP-derived" if S_decl is not None and S_step is not None else
           "declared" if S_decl is not None else "STEP-derived" if S_step is not None else "none")

    uses_serial = any(i.mn == "csrw" and CSRN.get(i.csr) in ("TXN", "RXCFG") for i in prog.insns)
    if uses_serial:
        note("info", "the program uses the serial unit; `late` is suppressed in hardware while the transmitter "
                     "is busy or the receiver is enabled, which this check does not use. A rejection of "
                     "such a program may be conservative.")

    # --- origins and segments
    origins = []
    for key in sorted(fl.IN, key=lambda k: (k[0], -1 if k[1] is None else k[1])):
        pc = key[0]
        st = fl.IN[key]
        ins = prog.fetch(pc)
        if ins is None:
            continue
        cls = classify(ins, st)
        if cls not in ("sync", "tcfg", "tickclr"):
            continue
        if cls == "sync":
            if not clk_run(st):
                continue
            post, kind, d = st, "sync", 0
        elif cls == "tickclr":
            if not clk_run(st):
                continue
            post, kind, d = st, "tickclr", 2
        else:
            post = exec_basic(ins, st, tid)
            kind = "tcfg"
            if not clk_run(post):
                origins.append({"kind": kind, "pc": pc, "lr": key[1], "d": None, "seg": None, "stopped": True})
                continue
            if clk_run(st):
                d = 2
            else:
                d = 1 + first_tick_lb(post.init, step_of(post), S)
        seg = Segment(prog, tid, (pc + 1) & 0xFF, post)
        if seg.status == "cap":
            seg = Segment(prog, tid, (pc + 1) & 0xFF, post, coarse=True)
        origins.append({"kind": kind, "pc": pc, "lr": key[1], "d": d, "seg": seg, "post": post, "stopped": False})

    reasons = []      # why the thread is not proven
    rows = {}         # (origin pc, terminal kind, terminal pc) -> row

    def addrow(row):
        k = (row["origin"]["pc"], row["terminal"]["kind"] if row["terminal"] else None,
             row["terminal"]["pc"] if row["terminal"] else None)
        old = rows.get(k)
        if old is None or (row["margin"] if row["margin"] is not None else -10**9) < \
                (old["margin"] if old["margin"] is not None else -10**9) or row["status"] != "ok" and old["status"] == "ok":
            rows[k] = row

    active = [o for o in origins if not o["stopped"]]
    if active and S is None:
        reasons.append(("unknown", "no tick period: declare `tick=N` or write a constant STEP"))
    if active and S is not None and S < SLOT:
        reasons.append(("violated", f"tick spacing {S} is below one instruction slot ({SLOT} clocks)"))

    Lmax = SLOT + HD
    Nmax = 0
    Wmax = 0
    for o in active:
        seg = o["seg"]
        origin = {"kind": o["kind"], "pc": o["pc"], "loc": prog.loc(o["pc"])}
        if seg.status == "cap":
            row = {"origin": origin, "terminal": None, "slots": None, "clocks": None, "required": None,
                   "budget": None, "margin": None, "status": "unknown", "path": [],
                   "why": f"more than {STATE_CAP} states between boundaries"}
            addrow(row)
            reasons.append(("unknown", f"state limit after {origin['loc']}"))
            continue
        if seg.status == "cycle":
            row = {"origin": origin, "terminal": None, "slots": None, "clocks": None, "required": None,
                   "budget": None, "margin": None, "status": "unbounded", "path": seg.cycle_pcs,
                   "why": "loop without sync while the clock runs, through " +
                          ", ".join(prog.loc(p) for p in seg.cycle_pcs[:6])}
            addrow(row)
            reasons.append(("unbounded", f"loop without sync after {origin['loc']}"))
            continue
        best = {}
        for i, t in enumerate(seg.term):
            if t is None:
                continue
            n = seg.pos[i] + 1
            k = (t[0], t[1])
            if k not in best or n > best[k][0]:
                best[k] = (n, i)
        for (tk, tpc), (n, i) in sorted(best.items(), key=lambda kv_: kv_[0][1]):
            term = {"kind": tk, "pc": tpc, "loc": prog.loc(tpc)}
            row = {"origin": origin, "terminal": term, "slots": n, "clocks": SLOT * n, "host_clocks": HD,
                   "coarse": seg.coarse,
                   "path": seg.path(i) if tk in ("sync", "tcfg", "tickclr") else seg.path(i)}
            if tk in ("sync", "tcfg", "tickclr"):
                extra = 0 if tk == "sync" else 2
                row["required"] = SLOT * n + extra + HD
                Wmax = max(Wmax, SLOT * n + extra + HD)
                row["budget"] = None if S is None else o["d"] + S
                if S is None:
                    row["margin"], row["status"] = None, "unknown"
                else:
                    row["margin"] = row["budget"] - row["required"]
                    row["status"] = "ok" if row["margin"] >= 0 else "violated"
                if tk == "sync":
                    Nmax = max(Nmax, n)
                if tk == "sync" and o["kind"] in ("tcfg", "tickclr") and S is not None:
                    Lmax = max(Lmax, SLOT * n + HD - o["d"])
            elif tk == "halt":
                row.update(required=None, budget=None, margin=None, status="violated",
                           why="thread halts while the bit clock runs: ticks stop being consumed")
                reasons.append(("violated", f"halt at {term['loc']} with the clock running"))
            elif tk == "wpin":
                row.update(required=None, budget=None, margin=None, status="unbounded",
                           why="wpin waits for an external pin while the clock runs")
                reasons.append(("unbounded", f"wpin at {term['loc']} with the clock running"))
            else:
                row.update(required=None, budget=None, margin=None, status="unknown",
                           why="control leaves the supplied program")
                reasons.append(("unknown", f"control leaves the program at {term['loc']}"))
            if row["status"] == "violated" and tk in ("sync", "tcfg", "tickclr"):
                reasons.append(("violated", f"{origin['loc']} -> {term['loc']}: {SLOT * n} clocks"
                                            f"{' + 2' if tk != 'sync' else ''}{f' + {HD} host' if HD else ''} needed, {row['budget']} available"))
            addrow(row)

    if any(o["seg"] is not None and o["seg"].coarse for o in active):
        note("info", "some segments exceeded the state limit with exact registers and were re-analysed with "
                     "registers forgotten (every branch possible); bounds there are valid but may be pessimistic")

    # data-memory accesses with the clock running: a host RAMW/RAMR can cost the thread a slot there
    dpcs = set()
    for key, st in fl.IN.items():
        ins = prog.fetch(key[0])
        if ins is not None and ins.mn in ("csrr", "csrw") and CSRN.get(ins.csr) in ("DATA", "DATAN") and clk_run(st):
            dpcs.add(key[0])
    if dpcs and not HD:
        note("info", "the thread accesses the data memory with its bit clock running (" +
                     ", ".join(prog.loc(pc) for pc in sorted(dpcs)[:4]) + (", ..." if len(dpcs) > 4 else "") +
                     "): a host RAMW or RAMR at the wrong clock costs it a slot of 4 clocks, which the "
                     "certificate assumes does not happen (or use --host-traffic)")
    if HD and Wmax > HOST_MIN_GAP * host_slots:
        note("warning", f"--host-traffic {host_slots}: an interval of {Wmax} clocks (with the lost slots) can see more "
                        f"than {host_slots} host command(s), since commands are {HOST_MIN_GAP} clocks apart at best; "
                        f"the certificate then assumes the host sends no more than that per interval")

    # --- timed writes
    sites = {}
    for o in active:
        seg = o["seg"]
        if seg.status != "ok":
            continue
        for i, (pc, st) in enumerate(seg.nodes):
            ins = prog.fetch(pc)
            if ins is None or ins.mn != "csrw" or CSRN.get(ins.csr) not in TIMED:
                continue
            if not seg.reach_sync[i]:
                continue
            j = seg.pos[i] + 1
            if S is None:
                avail, why = None, "tick period unknown"
            elif o["kind"] == "sync":
                avail = S - Lmax
                why = f"origin sync: S - {Lmax}"
                if resync_possible(st):
                    dr = first_tick_lb(st.init, step_of(st), S)
                    lr_ = max(Lmax, SLOT * Nmax + HD - dr)
                    av2 = min(S - lr_, dr)
                    if av2 < avail:
                        avail, why = av2, f"hard resync can start a tick {dr} clocks after an edge"
            else:
                avail, why = o["d"], "first tick after the clock was (re)started"
            req = SLOT * j + 2 + HD
            site = sites.setdefault(pc, {"pc": pc, "loc": prog.loc(pc), "csr": CSRN.get(ins.csr), "slots_after_origin": 0,
                                         "required": 0, "available": None, "status": "ok", "origin": None, "why": ""})
            ok = avail is not None and avail >= req
            worse = site["origin"] is None or (not ok and site["status"] == "ok") or \
                    (ok == (site["status"] == "ok") and (avail is None or site["available"] is None
                                                        or avail - req < site["available"] - site["required"]))
            if worse:
                site.update(slots_after_origin=j, required=req, available=avail,
                            status="ok" if ok else ("unknown" if avail is None else "unproven"),
                            origin={"kind": o["kind"], "pc": o["pc"], "loc": prog.loc(o["pc"])}, why=why)
    timed = [sites[k] for k in sorted(sites)]
    # timed writes the dataflow reaches but no running-clock segment does: nothing to check
    seen_run = set(sites)
    for key, st in sorted(fl.IN.items(), key=lambda kv_: kv_[0][0]):
        ins = prog.fetch(key[0])
        if ins and ins.mn == "csrw" and CSRN.get(ins.csr) in TIMED and key[0] not in seen_run:
            seen_run.add(key[0])
            timed.append({"pc": key[0], "loc": prog.loc(key[0]), "csr": CSRN.get(ins.csr), "slots_after_origin": None,
                          "required": None, "available": None,
                          "status": "n/a", "origin": None,
                          "why": "not followed by a sync with the clock running (nothing is timed against)"})
    timed.sort(key=lambda s: s["pc"])

    # --- hazards
    hazards = []
    haz = {}
    for key, st in fl.IN.items():
        pc = key[0]
        ins = prog.fetch(pc)
        if ins is None or ins.mn not in ("csrr", "csrw"):
            continue
        name = CSRN.get(ins.csr)
        kind = ok = None
        if ins.mn == "csrw" and name in ("TXD", "TXN"):
            if name == "TXN" and kv(st.regs[ins.rd]) == 0:
                continue
            kind, ok = "tx-slot-full", st.txfree
            what = "write while the transmit holding slot may still be full (SUS bit 1 not shown clear)"
        elif ins.mn == "csrr" and name == "MBXI":
            kind, ok = "mailbox-in-empty", st.mbiok
            what = "read of the mailbox input without a dominating MBXS bit 0 test"
        elif ins.mn == "csrw" and name == "MBXO":
            kind, ok = "mailbox-out-overwrite", st.mbofree
            what = "write while the previous mailbox output may be unread (MBXS bit 1 not shown clear)"
        if kind is None:
            continue
        h = haz.setdefault((pc, kind), {"kind": kind, "pc": pc, "loc": prog.loc(pc), "csr": name, "status": "ok", "why": ""})
        if not ok:
            h["status"], h["why"] = "unproven", what
    hazards = [haz[k] for k in sorted(haz)]
    if any(i.mn == "csrw" and CSRN.get(i.csr) == "CRCIN" for i in prog.insns):
        hazards.append({"kind": "crc-read-distance", "pc": None, "loc": None, "csr": "CRCIN", "status": "ok",
                        "why": "structural: a thread's next instruction is 4 clocks after the CRCIN write, "
                               "when the third step has just stored the state (pw_core.v)"})

    # --- verdict
    statuses = [r["status"] for r in rows.values()]
    if not active:
        late = "vacuous"
    elif reasons or any(s != "ok" for s in statuses):
        order = ["violated", "unbounded", "unknown"]
        kinds = [k for k, _ in reasons] + [s for s in statuses if s != "ok"]
        late = next((k for k in order if k in kinds), "unknown")
    else:
        late = "proven"
    if any(f["level"] == "unknown" for f in findings):
        late = "unknown" if late in ("proven", "vacuous") else late
    tw = ("none" if not any(s["status"] != "n/a" for s in timed) else
          "proven" if all(s["status"] in ("ok", "n/a") for s in timed) else "unproven")
    return {
        "thread": tid,
        "entry": prog.entry,
        "entry_loc": prog.loc(prog.entry),
        "tick": {"declared": S_decl, "step_derived": S_step, "used": S, "source": src},
        "clocks_per_slot": SLOT,
        "host_traffic_slots": int(host_slots),
        "origins": [{"kind": o["kind"], "pc": o["pc"], "loc": prog.loc(o["pc"]), "d": o["d"],
                     "clock_stops": o["stopped"]} for o in origins],
        "segments": [rows[k] for k in sorted(rows, key=lambda k: (k[0], str(k[1]), -1 if k[2] is None else k[2]))],
        "data_access_pcs": sorted(dpcs),
        "lateness_bound": Lmax if active else None,
        "timed_writes": timed,
        "hazards": hazards,
        "findings": findings,
        "late_free": late,
        "timed_writes_verdict": tw,
        "reasons": [{"status": k, "msg": m} for k, m in dict.fromkeys(reasons)],
        "certified": late in ("proven", "vacuous") and tw in ("proven", "none"),
    }


# ----------------------------------------------------------- front end
DIRECTIVE = re.compile(r"^\s*[;#]\s*pwcheck:\s*(.*)$", re.I)


def parse_directives(src):
    d = {}
    for line in src.splitlines():
        m = DIRECTIVE.match(line)
        if not m:
            continue
        for tok in re.split(r"[\s,]+", m.group(1).strip()):
            if not tok:
                continue
            if "=" not in tok:
                raise ValueError(f"bad pwcheck directive '{tok}'")
            k, v = tok.split("=", 1)
            if k not in ("tick", "thread", "entry"):
                raise ValueError(f"unknown pwcheck directive '{k}'")
            d[k] = v
    return d


def check_source(src, defs=None, thread=None, tick=None, entry=None, base=0, name="<source>", host_traffic=0):
    """Assemble src and analyse it. Directives in the source fill what the arguments leave open."""
    dr = parse_directives(src)
    if tick is None and dr.get("tick") not in (None, "auto"):
        tick = float(dr["tick"])
    if thread is None:
        thread = int(dr.get("thread", "0"), 0)
    if entry is None:
        entry = dr.get("entry")
    info = {}
    words, syms = pwasm.assemble(src, defs, base, info)
    if entry is None:
        epc = base
    elif isinstance(entry, int):
        epc = entry
    elif entry in info["labels"]:
        epc = info["labels"][entry]
    else:
        epc = int(entry, 0)
    prog = Program(words, base, info["labels"], info["lines"], epc)
    res = analyse(prog, thread, tick, host_traffic)
    res["program"] = {
        "name": name, "base": base, "words": len(words),
        "sha256": hashlib.sha256(b"".join(w.to_bytes(2, "little") for w in words)).hexdigest(),
        "defs": dict(defs or {}),
    }
    res["_prog"] = prog
    return res


def certificate(results):
    threads = []
    for r in results:
        r = {k: v for k, v in r.items() if k != "_prog"}
        threads.append(r)
    return {
        "tool": "pwcheck", "version": VERSION,
        "claim": "For each thread listed as certified, under the stated assumptions the `late` flag cannot be set "
                 "by the program itself, and each timed write listed as ok lands on the tick of the next sync.",
        "assumptions": (host_assumptions(max(r.get("host_traffic_slots", 0) for r in threads))
                        if any(r.get("host_traffic_slots", 0) for r in threads) else ASSUMPTIONS),
        "certified": all(r["certified"] for r in threads),
        "threads": threads,
    }


def render(res, strict=False):
    p = res["_prog"]
    t = res["tick"]
    out = []
    w = out.append
    w(f"pwcheck: {res['program']['name']}  thread {res['thread']}  entry {res['entry_loc']}  "
      f"{res['program']['words']} words")
    if t["used"] is None:
        w("  tick period: unknown")
    else:
        w(f"  tick spacing used: {t['used']} clocks ({t['source']}"
          + (f"; declared {t['declared']}" if t["declared"] is not None else "")
          + (f"; STEP gives {t['step_derived']}" if t["step_derived"] is not None else "") + ")")
    if res.get("host_traffic_slots"):
        w(f"  host traffic: {res['host_traffic_slots']} lost slot(s) of 4 clocks budgeted per sync interval")
    w(f"  late flag: {res['late_free'].upper()}   timed writes: {res['timed_writes_verdict'].upper()}   "
      f"=> {'CERTIFIED' if res['certified'] else 'REJECTED'}")
    for r in res["reasons"]:
        w(f"    reason ({r['status']}): {r['msg']}")
    if res["segments"]:
        w("  schedule (instruction slots of 4 clocks between boundaries):")
        for r in res["segments"]:
            o, tm = r["origin"], r["terminal"]
            if tm is None:
                w(f"    after {o['kind']} {o['loc']}: {r['status'].upper()} - {r['why']}")
                continue
            if r["slots"] is not None and r["required"] is not None:
                extra = ("" if tm["kind"] == "sync" else " + 2") + (f" + {r['host_clocks']} host" if r.get("host_clocks") else "")
                w(f"    after {o['kind']} {o['loc']} -> {tm['kind']} {tm['loc']}: {r['slots']} slots = "
                  f"{r['clocks']}{extra} clk, budget {r['budget']}, margin {r['margin']}: {r['status'].upper()}")
            else:
                w(f"    after {o['kind']} {o['loc']} -> {tm['kind']} {tm['loc']}: {r['status'].upper()} - {r.get('why', '')}")
            if r["status"] != "ok" and r.get("path"):
                w("      witness: " + " ".join(f"{a:02x}" for a in r["path"]))
    if res["lateness_bound"] is not None:
        w(f"  consumption of a tick is at most {res['lateness_bound']} clocks after the tick")
    if res["timed_writes"]:
        w("  timed writes (TOUT/TOE must land before the tick that the next sync consumes):")
        for s in res["timed_writes"]:
            if s["status"] == "n/a":
                w(f"    {s['csr']} at {s['loc']}: n/a - {s['why']}")
            else:
                w(f"    {s['csr']} at {s['loc']}: slot {s['slots_after_origin']} after {s['origin']['kind']} "
                  f"{s['origin']['loc']}, needs {s['required']} clk, has {s['available']}: {s['status'].upper()}")
    bad = [h for h in res["hazards"] if h["status"] != "ok"]
    okh = [h for h in res["hazards"] if h["status"] == "ok"]
    if res["hazards"]:
        w(f"  hazards: {len(okh)} proven, {len(bad)} unproven" + ("" if strict else " (informational)"))
        for h in bad:
            w(f"    {h['kind']} at {h['loc']}: UNPROVEN - {h['why']}")
    for f in res["findings"]:
        w(f"  {f['level']}: {f['msg']}" + (f" at {f['loc']}" if "loc" in f else ""))
    return "\n".join(out)


def main(argv=None):
    ap = argparse.ArgumentParser(description="static worst-case timing certifier for Pinwheel firmware")
    ap.add_argument("source", nargs="?")
    ap.add_argument("-D", action="append", default=[])
    ap.add_argument("--tick", type=float, help="guaranteed minimum tick spacing in system clocks")
    ap.add_argument("--thread", type=int)
    ap.add_argument("--entry")
    ap.add_argument("--base", type=lambda x: int(x, 0), default=0)
    ap.add_argument("--config", help="JSON file describing several threads")
    ap.add_argument("--json", help="write the certificate here")
    ap.add_argument("--strict", action="store_true", help="also reject unproven hazards")
    ap.add_argument("--host-traffic", nargs="?", const=1, default=0, type=int, metavar="K",
                    help="budget K (default 1) slots of 4 clocks per sync interval for host RAMW/RAMR/WRI commands "
                         "(see docs/timing-check.md)")
    a = ap.parse_args(argv)
    jobs = []
    try:
        if a.config:
            cfg = json.load(open(a.config))
            root = os.path.dirname(os.path.abspath(a.config))
            for t in cfg["threads"]:
                path = os.path.join(root, t["source"])
                jobs.append(dict(src=open(path).read(), defs={k: int(v) for k, v in t.get("defs", {}).items()},
                                 thread=t.get("thread"), tick=t.get("tick"), entry=t.get("entry"),
                                 base=int(t.get("base", 0)), name=t["source"],
                                 host_traffic=int(t.get("host_traffic", a.host_traffic))))
        elif a.source:
            defs = {}
            for d in a.D:
                k, v = d.split("=", 1)
                defs[k] = int(v, 0)
            jobs.append(dict(src=open(a.source).read(), defs=defs, thread=a.thread, tick=a.tick,
                             entry=a.entry, base=a.base, name=a.source,
                             host_traffic=a.host_traffic))
        else:
            ap.error("give a source file or --config")
        results = [check_source(**j) for j in jobs]
    except (pwasm.AsmError, OSError, ValueError, KeyError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    for r in results:
        print(render(r, a.strict))
    cert = certificate(results)
    if a.json:
        with open(a.json, "w") as f:
            json.dump(cert, f, indent=1)
            f.write("\n")
    ok = cert["certified"] and not (a.strict and any(h["status"] != "ok" for r in results for h in r["hazards"]))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
