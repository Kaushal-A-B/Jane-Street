#!/usr/bin/env python3
"""LPC (Low Pin Count bus) host on the Rotor chip, decoded by sigrok's `lpc` decoder and by an independent spec monitor.

    cd /srv/asic-comp/blind/lpc && SIGROK_PREFIX=/tmp/sigrok/root python3 check.py

Two runs of firmware.pws, both fed only through data memory (cycle list) and one mailbox word:

  A  "decoder profile" (header bit 3): the START nibble is repeated once with LFRAME# high. That is NOT LPC, but it is the only
     waveform sigrok's decoder reads right: it takes the START field from the first clock with LFRAME# high (one clock too late,
     the real START is the last clock with LFRAME# low). I/O and memory cycles, reads and writes. Reads decode in full.
     Writes decode only in part, because the decoder walks every cycle in read order (TAR, SYNC, DATA, TAR); see NOTES.md.
  B  "spec profile": the cycles as the Intel LPC specification 1.1 has them: START with LFRAME# low for one clock, CYCTYPE,
     ADDR, (data of a write), TAR, SYNC with wait states, (data of a read), TAR; I/O, memory and firmware-memory cycles; a
     SYNC error and a missing target (host abort). sigrok's decoder cannot read this waveform, so it is checked with
     an independent monitor written here from the specification, and with a target model that is itself a state machine of the spec.

Expected values are computed here, never in the firmware. The target model also checks the bus (no contention, TAR driven and
released the way the specification says).
"""
import os
import sys
import random

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
from harness import Bench, step_defs, ROOT  # noqa: E402

os.environ.setdefault("SIGROK_PREFIX", "/tmp/sigrok/root")
TICK = int(os.environ.get("LPC_TICK", 80))   # clocks per tick, two ticks per LCLK (certified by pwasm --check --tick 80; the env var is for experiments)
RATE = 60_000_000
F = 0xF
LCLK, LFRAME = 0, 1          # uo pins; LAD[3:0] = P8..P11


# ----------------------------------------------------------------------------------------------------------------- cycles
def header(c, skew):
    h = 0
    if c["kind"] == "mem":
        h |= 2
    if c["kind"] == "fw":
        h |= 4 | (c.get("idsel", 0) << 8)
    if c["write"]:
        h |= 1
    if skew:
        h |= 8
    return h


def load_list(b, cycles, skew):
    for i, c in enumerate(cycles):
        a = c["addr"]
        b.ram_write(4 * i + 0, header(c, skew))
        b.ram_write(4 * i + 1, a & 0xFFFF)
        b.ram_write(4 * i + 2, (a >> 16) & 0xFFFF)
        b.ram_write(4 * i + 3, c.get("data", 0) if c["write"] else 0)
    b.ram_write(4 * len(cycles), 0x8000)


# ----------------------------------------------------------------------------------------------------------------- target
class Target:
    """An LPC target that follows the specification (it samples LAD at every rising LCLK and launches its own LAD for the next clock
    on the falling edge, like the chip: sigrok's decoder treats any change of LAD while LCLK is high as another rising edge,
    so a target that launches right after the rising edge, as real silicon does, makes it decode garbage) and resolves the bus
    (pull-ups: undriven LAD reads 1111)."""

    def __init__(self, skew=0, io=None, mem=None, fw=None, waits=None, err=(), absent=()):
        self.skew = skew
        self.space = {"io": dict(io or {}), "mem": dict(mem or {}), "fw": dict(fw or {})}
        self.waits = dict(waits or {})          # (kind, addr) -> list of SYNC values before ready
        self.err = set(err)
        self.absent = set(absent)
        self.st = "idle"
        self.drive = None
        self.pending = None
        self.prev_clk = 0
        self.log = []                           # one dict per cycle seen
        self.problems = []
        self.contention = 0
        self.edges = 0

    def bus(self, b):
        oe = [b.oe(8 + i) for i in range(4)]
        v = 0
        for i in range(4):
            if oe[i]:
                lvl = b.out(8 + i)
                if self.drive is not None:
                    self.contention += 1
            elif self.drive is not None:
                lvl = (self.drive >> i) & 1
            else:
                lvl = 1                         # pull-up
            v |= lvl << i
        return v, any(oe)

    def __call__(self, b, cycle):
        v, host_oe = self.bus(b)
        for i in range(4):
            b.set_pin(8 + i, (v >> i) & 1)
        clk = b.out(LCLK)
        if clk and not self.prev_clk:
            self.edges += 1
            self.pending = self.edge(b.out(LFRAME), v, host_oe)
        elif self.prev_clk and not clk:
            self.drive = self.pending           # launched on the falling edge, like the chip's own LAD
        self.prev_clk = clk

    # one rising LCLK: lf, lad as sampled; returns the nibble to drive from now on (sampled at the next edge), or None
    def edge(self, lf, lad, host_oe):
        st = self.st
        if st == "idle":
            if lf == 0:
                self.start, self.st = lad, "start"
            return None
        if st == "start":
            if lf == 0:
                self.start = lad
                return None
            if self.start == F:                 # abort
                self.log.append({"abort": True})
                self.st = "idle"
                return None
            if self.skew and not getattr(self, "skipped", False):
                self.skipped = True
                if lad != self.start:
                    self.problems.append("repeated START differs")
                return None
            self.skipped = False
            if self.start == 0:
                ct = {0: ("io", 0), 2: ("io", 1), 4: ("mem", 0), 6: ("mem", 1)}.get(lad)
                if ct is None:
                    self.problems.append("bad CYCTYPE %x" % lad)
                    self.st = "idle"
                    return None
                self.cur = {"kind": ct[0], "write": bool(ct[1])}
                self.n = {"io": 4, "mem": 8}[ct[0]]
            elif self.start in (0xD, 0xE):
                self.cur = {"kind": "fw", "write": self.start == 0xE, "idsel": lad}
                self.n = 7
            else:
                self.problems.append("bad START %x" % self.start)
                self.st = "idle"
                return None
            self.cur["addr"] = 0
            self.st = "addr"
            return None
        if st == "addr":
            self.cur["addr"] = (self.cur["addr"] << 4) | lad
            self.n -= 1
            if self.n == 0:
                self.st = "msize" if self.cur["kind"] == "fw" else ("wdata0" if self.cur["write"] else "tar1")
            return None
        if st == "msize":
            if lad != 0:
                self.problems.append("only MSIZE 0 (one byte) is modelled, got %x" % lad)
            self.st = "wdata0" if self.cur["write"] else "tar1"
            return None
        if st == "wdata0":
            self.cur["data"] = lad
            self.st = "wdata1"
            return None
        if st == "wdata1":
            self.cur["data"] |= lad << 4
            self.st = "tar1"
            return None
        if st == "tar1":                        # the host drives 1111
            if lad != F or not host_oe:
                self.problems.append("TAR 1 not driven 1111 by the host")
            self.st = "tar2"
            return None
        if st == "tar2":                        # nobody drives, pull-ups give 1111; the target starts SYNC now
            if lad != F or host_oe:
                self.problems.append("TAR 2 not released")
            c = self.cur
            key = (c["kind"], c["addr"])
            sp = self.space[c["kind"]]
            q = []
            if key in self.absent:
                self.st = "drive"
                self.queue = []
                self.cur["answered"] = False
                self.log.append(c)
                return None
            q += list(self.waits.get(key, []))
            if key in self.err:
                q += [0xA, F]
                c["error"] = True
            else:
                q.append(0)
                if c["write"]:
                    sp[c["addr"]] = c["data"]
                else:
                    d = sp.get(c["addr"], 0xFF)
                    c["data"] = d
                    q += [d & 15, d >> 4]
                q.append(F)
            c["answered"] = True
            c["waits"] = len(self.waits.get(key, []))
            self.log.append(c)
            self.queue = q
            self.st = "drive"
            return self.queue.pop(0)
        if st == "drive":
            if host_oe:
                self.problems.append("host drives LAD while the target does")
            if self.queue:
                return self.queue.pop(0)
            self.st = "idle"
            return None
        raise AssertionError(st)


# ----------------------------------------------------------------------------------------------------------------- run
def run_list(cycles, skew, **tkw):
    b = Bench()
    b.load(0, open(os.environ.get("LPC_FIRMWARE", os.path.join(HERE, "firmware.pws"))).read(), step_defs(TICK))
    tgt = Target(skew=skew, **tkw)
    b.chip.hooks.append(lambda chip: tgt(b, chip.cycle))
    b.start(0b0001)
    b.run(300)
    load_list(b, cycles, skew)
    b.send(0, len(cycles))
    for _ in range(400):
        b.run(4000)
        if b.stat() & 0x1000:
            break
    else:
        raise AssertionError("the firmware did not finish the list")
    assert b.recv(0) == 1
    res = [b.ram_read(4 * i + 3) for i in range(len(cycles))]
    b.run(2000)
    return b, tgt, res


# ----------------------------------------------------------------------------------------------------------------- monitor
def edges_from_trace(b):
    """(cycle, LFRAME#, LAD) at every rising LCLK of the recorded pins."""
    out = []
    prev = None
    for cyc, ui, uo, uio_in, uio_out, oe in b.trace:
        clk = uo & 1
        if prev == 0 and clk == 1:
            out.append((cyc, (uo >> 1) & 1, uio_in & 15, oe & 15))
        prev = clk
    return out


def monitor(b, skew):
    """The specification, applied to what the pins did: returns the list of cycles with every field, and raises on a violation."""
    ed = edges_from_trace(b)
    # clock regularity: inside a burst of edges the period is exactly two ticks
    per = [ed[i + 1][0] - ed[i][0] for i in range(len(ed) - 1)]
    inside = [p for p in per if p < 4 * TICK]
    assert inside and all(p == 2 * TICK for p in inside), "LCLK period is not exactly two ticks: %r" % sorted(set(inside))
    cycles = []
    i = 0
    n = len(ed)
    while i < n:
        cyc, lf, lad, oe = ed[i]
        if lf == 1:
            i += 1
            continue
        while i < n and ed[i][1] == 0:                    # START: the last clock with LFRAME# low
            start = ed[i][2]
            assert ed[i][3] == 15, "host does not drive LAD in START"
            i += 1
        if start == F:                                     # abort
            cycles.append({"abort": True})
            i += 1                                         # the clock after: LAD 1111, LFRAME# high
            continue
        if skew:
            assert ed[i][2] == start and ed[i][1] == 1
            i += 1
        c = {"start": start}
        ct = ed[i][2]
        i += 1
        if start == 0:
            kind, wr = {0: ("io", 0), 2: ("io", 1), 4: ("mem", 0), 6: ("mem", 1)}[ct]
            na = 4 if kind == "io" else 8
        else:
            assert start in (0xD, 0xE)
            kind, wr, na = "fw", start == 0xE, 7
            c["idsel"] = ct
        addr = 0
        for _ in range(na):
            addr = (addr << 4) | ed[i][2]
            assert ed[i][3] == 15
            i += 1
        if kind == "fw":
            assert ed[i][2] == 0, "MSIZE"
            i += 1
        c.update(kind=kind, write=bool(wr), addr=addr)
        if wr:
            lo, hi = ed[i][2], ed[i + 1][2]
            assert ed[i][3] == 15 and ed[i + 1][3] == 15
            c["data"] = lo | (hi << 4)
            i += 2
        assert ed[i][2] == F and ed[i][3] == 15, "TAR 1 must be driven 1111 by the host"
        assert ed[i + 1][2] == F and ed[i + 1][3] == 0, "TAR 2 must be released (pull-ups)"
        i += 2
        syncs = []
        while True:
            s = ed[i][2]
            assert ed[i][3] == 0, "host must not drive in SYNC"
            syncs.append(s)
            i += 1
            if s == 0 or s == 0xA or len(syncs) >= 15:
                break
        c["syncs"] = syncs
        if syncs[-1] == 0 and not wr:
            c["data"] = ed[i][2] | (ed[i + 1][2] << 4)
            i += 2
        if syncs[-1] in (0, 0xA):
            assert ed[i][2] == F and ed[i][3] == 0           # TAR 1: the target drives 1111
            assert ed[i + 1][2] == F                         # TAR 2: pull-ups
            i += 2
        else:                                                # no target: the host aborts with START 1111
            assert ed[i][1] == 0 and ed[i][2] == F and ed[i][3] == 15
            cycles.append(c)
            c["noresp"] = True
            i += 1
            cycles.append({"abort": True})
            i += 1
            continue
        cycles.append(c)
    return cycles


# ----------------------------------------------------------------------------------------------------------------- expectations
def expect_results(cycles, tgt, res):
    """What the result word of every cycle must be, from the cycle list and the target's configuration (independent of the firmware)."""
    for c, r in zip(cycles, res):
        key = (c["kind"], c["addr"])
        w = len(tgt.waits.get(key, []))
        if key in tgt.absent:
            assert (r >> 8) & 15 == F and (r >> 12) == 15 and (r & 255) == 0, "no-target result %04x" % r
        elif key in tgt.err:
            assert (r >> 8) & 15 == 0xA and (r >> 12) == w and (r & 255) == 0, "error result %04x" % r
        else:
            assert (r >> 8) & 15 == 0 and (r >> 12) == w, "result %04x (waits %d)" % (r, w)
            if not c["write"]:
                assert (r & 255) == c["expect_read"], "read data %04x, wanted %02x" % (r, c["expect_read"])
            else:
                assert (r & 255) == 0


def sigrok_expected(cycles):
    """What sigrok's lpc decoder must print for run A (decoder profile), derived from the decoder's own state machine
    for the field order it uses (START, CT, ADDR, TAR, TAR, SYNC, DATA, DATA-as-byte, TAR, TAR)."""
    out = []
    bits = lambda n: format(n, "04b")
    for c in cycles:
        out.append("Start of cycle for a target")
        out.append("Cycle type: " + {("io", 0): "I/O read", ("io", 1): "I/O write", ("mem", 0): "Memory read", ("mem", 1): "Memory write"}[(c["kind"], c["write"])])
        out.append(("Address: 0x%04x" if c["kind"] == "io" else "Address: 0x%08x") % c["addr"])
        if not c["write"]:
            d = c["expect_read"]
            out += ["TAR, cycle 0: 1111", "TAR, cycle 1: 1111", "SYNC, cycle 0: 0000", "DATA: 0x%02x" % d, "TAR, cycle 0: 1111", "TAR, cycle 1: 1111"]
        else:
            # on the wire: data lo, data hi, TAR 1111, TAR 1111, SYNC 0000, TAR 1111, TAR 1111. The decoder reads TAR, TAR, SYNC, DATA, DATA, TAR, TAR:
            lo, hi = c["data"] & 15, c["data"] >> 4
            out.append("TAR, cycle 0: " + bits(lo))
            if lo != F:
                out.append("TAR, cycle 0: %s (expected 1111)" % bits(lo))
            out.append("TAR, cycle 1: " + bits(hi))
            if hi != F:
                out.append("TAR, cycle 1: %s (expected 1111)" % bits(hi))
            out += ["SYNC, cycle 0: 1111 (reserved value)", "SYNC, cycle 0: 1111",
                    "DATA: 0x0f",                               # wire TAR 2 = 1111 (low), wire SYNC = 0000 (high)
                    "TAR, cycle 0: 1111", "TAR, cycle 1: 1111"]
    return out


def fail_if(cond, msg):
    if cond:
        raise AssertionError(msg)


# ----------------------------------------------------------------------------------------------------------------- main
def main():
    # ---------------- run A: decoder profile, sigrok
    A = [
        dict(kind="io", write=True, addr=0x0080, data=0x5A),
        dict(kind="io", write=False, addr=0x03F8, expect_read=0xA7),
        dict(kind="mem", write=True, addr=0xFED40008, data=0xC3),
        dict(kind="mem", write=False, addr=0x1234ABCD, expect_read=0x3C),
        dict(kind="mem", write=False, addr=0xFED40008, expect_read=0xC3),      # reads back what the chip wrote
        dict(kind="io", write=False, addr=0x0080, expect_read=0x5A),
        dict(kind="mem", write=True, addr=0x000B8000, data=0x96),
    ]
    b, tgt, res = run_list(A, skew=1, io={0x03F8: 0xA7}, mem={0x1234ABCD: 0x3C})
    assert not tgt.problems, tgt.problems
    assert tgt.contention == 0
    expect_results(A, tgt, res)
    # the target model saw the cycles the host listed
    seen = [(c["kind"], c["write"], c["addr"], c["data"]) for c in tgt.log]
    want = [(c["kind"], c["write"], c["addr"], c["data"] if c["write"] else c["expect_read"]) for c in A]
    assert seen == want, (seen, want)
    assert tgt.space["io"][0x80] == 0x5A and tgt.space["mem"][0xFED40008] == 0xC3 and tgt.space["mem"][0xB8000] == 0x96
    mon = monitor(b, 1)
    assert [(c["kind"], c["write"], c["addr"], c["data"]) for c in mon] == want, mon
    lines = b.decode([("uo", LFRAME), ("uo", LCLK), ("bus", 0), ("bus", 1), ("bus", 2), ("bus", 3)],
                     "lpc:lframe=0:lclk=1:lad0=2:lad1=3:lad2=4:lad3=5",
                     "lpc=start:cycle-type:addr:tar1:sync:data:tar2:warnings", RATE)
    got = [l.split(": ", 1)[1] for l in lines]
    exp = sigrok_expected(A)
    assert got == exp, "sigrok decoded\n%s\nexpected\n%s" % ("\n".join(got), "\n".join(exp))
    print("run A (decoder profile): sigrok decodes %d cycles, %d annotations, exactly as expected" % (len(A), len(got)))
    print("   reads decoded in full: %s" % ", ".join("%s 0x%x -> 0x%02x" % (c["kind"], c["addr"], c["expect_read"]) for c in A if not c["write"]))
    print("   writes: START, CYCTYPE, ADDR and the data nibbles (in the decoder's TAR fields) as expected: %s" %
          ", ".join("%s 0x%x <- 0x%02x" % (c["kind"], c["addr"], c["data"]) for c in A if c["write"]))
    print("   late flag: %s" % bool(b.stat() & 0x100))
    assert not (b.stat() & 0x100), "late"

    # ---------------- run B: the specification
    rnd = random.Random(7)
    B = [
        dict(kind="io", write=True, addr=0x0080, data=0x5A),
        dict(kind="io", write=False, addr=0x03F8, expect_read=0xA7),
        dict(kind="mem", write=True, addr=0xFED40008, data=0xC3),
        dict(kind="mem", write=False, addr=0xFED40008, expect_read=0xC3),
        dict(kind="mem", write=False, addr=0xFFF80000, expect_read=0x3C),          # three wait clocks
        dict(kind="fw", write=False, addr=0x0ABCDEF, idsel=0, expect_read=0xE9),
        dict(kind="fw", write=True, addr=0x1234567, idsel=3, data=0x81),
        dict(kind="fw", write=False, addr=0x1234567, idsel=3, expect_read=0x81),
        dict(kind="io", write=False, addr=0x0CF8, expect_read=0xFF),                # error SYNC
        dict(kind="mem", write=False, addr=0x00000100, expect_read=0xFF),           # nobody answers: the host aborts
        dict(kind="io", write=True, addr=0xFFFF, data=0x00),
        dict(kind="io", write=False, addr=0xFFFF, expect_read=0x00),
    ]
    for _ in range(4):                                                              # random payloads and addresses
        a = rnd.randrange(0x10000)
        d = rnd.randrange(256)
        B.append(dict(kind="io", write=True, addr=a, data=d))
        B.append(dict(kind="io", write=False, addr=a, expect_read=d))
        a = rnd.randrange(1 << 32)
        d = rnd.randrange(256)
        B.append(dict(kind="mem", write=True, addr=a, data=d))
        B.append(dict(kind="mem", write=False, addr=a, expect_read=d))
    b, tgt, res = run_list(B, skew=0, io={0x03F8: 0xA7}, mem={0xFFF80000: 0x3C}, fw={0x0ABCDEF: 0xE9},
                           waits={("mem", 0xFFF80000): [5, 5, 6], ("fw", 0x0ABCDEF): [6]},
                           err={("io", 0x0CF8)}, absent={("mem", 0x100)})
    assert not tgt.problems, tgt.problems
    assert tgt.contention == 0
    expect_results(B, tgt, res)
    mon = monitor(b, 0)
    # compare the monitor (what the pins did) and the target model (what the target understood) with the list
    wire = [c for c in mon if not c.get("abort")]
    assert len(wire) == len(B)
    for c, m in zip(B, wire):
        assert (m["kind"], m["write"], m["addr"]) == (c["kind"], c["write"], c["addr"]), (c, m)
        if c["kind"] == "fw":
            assert m["idsel"] == c.get("idsel", 0)
        key = (c["kind"], c["addr"])
        if key in tgt.absent:
            assert m.get("noresp") and m["syncs"] == [F] * 15
        elif key in tgt.err:
            assert m["syncs"][-1] == 0xA
        else:
            assert m["syncs"] == tgt.waits.get(key, []) + [0], m["syncs"]
            assert m["data"] == (c["data"] if c["write"] else c["expect_read"]), (c, m)
    assert sum(1 for c in mon if c.get("abort")) == 1
    assert sum(1 for c in tgt.log if c.get("abort")) == 1
    assert tgt.space["fw"][0x1234567] == 0x81
    kinds = sorted({(c["kind"], "write" if c["write"] else "read") for c in B})
    print("run B (specification): %d cycles, kinds %s; wait states, a SYNC error, a host abort; monitor, target model and results agree" % (len(B), kinds))
    print("   LCLK period exactly %d clocks (two ticks of %d); late flag: %s" % (2 * TICK, TICK, bool(b.stat() & 0x100)))
    assert not (b.stat() & 0x100), "late"
    print("PASS")


if __name__ == "__main__":
    main()
