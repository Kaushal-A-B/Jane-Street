"""sigrok `arm_etmv3` (ARM ETMv3 instruction-trace packets) with the chip playing a trace pin on P0.

Firmware: the existing programs/stream_tx.pws, unchanged (46 words), as in blind/arm_tpiu and blind/arm_itm.  The host builds ETMv3
packets from the packet definitions (ARM IHI 0014, ETMv3 signal protocol) and a UART bit stream of them (optionally wrapped in TPIU
formatter frames, trace source 16, mixed with bytes of another source), writes the bits to the data memory and starts the player with two
mailbox words.  sigrok decodes uart [-> arm_tpiu:stream=16] -> arm_etmv3.

The expected annotations are computed here from the packet *fields* (target address, state, exception number, atoms ...), never from the
bytes the encoder produced and never by the firmware: model() below.

    python3 check.py            -> PASS
    python3 check.py --selftest -> shows the check failing on a bad data memory word and on a wrong expectation
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "arm_tpiu"))
from swo_common import *   # noqa: E402,F401,F403

ETM_ID = 16
OTHER_ID = 2
CLASSES = {0: "trace", 1: "branch", 2: "exception", 3: "execution", 5: "pc"}
REASON = ("Periodic", "Tracing enabled", "After overflow", "Exit from debug")
EXC_NAME = {1: "IRQ1", 2: "IRQ2", 3: "IRQ3", 4: "IRQ4", 5: "IRQ5", 6: "IRQ6", 7: "IRQ7", 8: "IRQ0", 9: "UsageFault", 10: "NMI", 11: "SVC",
            12: "DebugMon", 13: "MemManage", 14: "PendSV", 15: "SysTick"}      # ETMv3 signal protocol, exception encoding table (low 4 bits)


# ------------------------------------------------------------------ ETMv3 packet encoders, written from the packet formats
class Pkt:
    def __init__(self, kind, data, **kw):
        self.kind, self.data, self.kw = kind, list(data), kw
        self.idx, self.play = [], None


def varint(v, nbytes=None):
    out = []
    while True:
        out.append(v & 0x7F)
        v >>= 7
        if not v and (nbytes is None or len(out) >= nbytes):
            break
    return [b | 0x80 for b in out[:-1]] + [out[-1]]


class Etm:
    """Keeps the 'last branch address' the packets are compressed against, and the instruction set state (as an ETM does)."""

    def __init__(self, enc):
        self.enc, self.last, self.state = enc, 0, "arm"

    @staticmethod
    def async_():
        return Pkt("async", [0, 0, 0, 0, 0x80])

    def isync(self, pc, state, reason, cyc=None, ns=0, hyp=0, alt=0):
        assert pc % 2 == 0
        info = (reason << 5) | (ns << 3) | (alt << 2) | (hyp << 1)
        a = pc | (1 if state == "thumb" else 0)
        body = [(info)] + [(a >> (8 * k)) & 0xFF for k in range(4)]
        data = ([0x08] if cyc is None else [0x70] + varint(cyc)) + body
        self.last, self.state = pc, state
        return Pkt("isync", data, pc=pc, state=state, reason=reason, cyc=cyc)

    @staticmethod
    def p1(e, n):
        assert 1 <= e <= 15 and n in (0, 1)
        return Pkt("p1", [0x80 | (n << 6) | (e << 2)], e=e, n=n)

    @staticmethod
    def p2(i1, i2):                       # 1 = condition failed (N)
        return Pkt("p2", [0x82 | (i1 << 3) | (i2 << 2)], i1=i1, i2=i2)

    @staticmethod
    def simple(kind, byte, **kw):
        return Pkt(kind, [byte], **kw)

    def branch(self, target, state=None, length=None, exc=None):
        """exc = dict(num=1..15, ns=0/1, cancel=0/1, altisa=0/1, resume=None/0..15).  The branch is compressed against self.last."""
        state = state or self.state
        assert target % 2 == 0 and (state == "thumb" or target % 4 == 0)
        shift = 1 if state == "arm" else 0
        V = (target >> shift) | 1                      # marker bit in bit 0; the packet carries address bits of V in 7-bit groups
        alt = self.enc == "alternative"
        # number of V bits a packet of L bytes carries; the other, higher bits are taken from the last branch address
        def known(L):
            return (7 * L - 1 if alt else 7 * L) if L < 5 else 32
        L = length
        if L is None:
            L = 5
            for k in range(1, 5):
                if (exc is not None and (not alt or k < 2)) or (state != self.state):
                    continue
                if (target >> (known(k) + shift)) == (self.last >> (known(k) + shift)):
                    L = k
                    break
        if L < 5:
            assert state == self.state, "state change needs the 5-byte form"
            assert (target >> (known(L) + shift)) == (self.last >> (known(L) + shift)), "address not compressible to %d bytes" % L
            assert not (exc is not None and (not alt or L < 2)), "exception info needs the alternative encoding and 2+ bytes (or 5 bytes)"
            bts = [(V >> (7 * k)) & 0x7F for k in range(L)]
            if exc is not None:
                bts[L - 1] = (bts[L - 1] & 0x3F) | 0x40       # top bit of the last address byte = exception info follows
            elif alt:
                bts[L - 1] &= 0x3F
        else:
            b4 = ((target >> 28) & 0xF) if state == "thumb" else ((target >> 29) & 0x7)
            b4 |= 0x10 if state == "thumb" else 0x08
            if exc is not None:
                b4 |= 0x40
            bts = [(V >> (7 * k)) & 0x7F for k in range(4)] + [b4]
        data = [b | 0x80 for b in bts[:-1]] + [bts[-1]]
        if exc is not None:
            assert 1 <= exc["num"] <= 15
            b0 = exc.get("ns", 0) | (exc["num"] << 1) | (exc.get("cancel", 0) << 5) | (exc.get("altisa", 0) << 6)
            if exc.get("resume") is not None:
                data += [b0 | 0x80, 0x40 | exc["resume"]]
            else:
                data += [b0]
        pk = Pkt("branch", data, target=target, state=state, exc=exc, length=L)
        self.last, self.state = target, state
        return pk


# ------------------------------------------------------------------ the model: expected annotations from the packet fields
def model(pkts, rel, tick):
    """[(ss, es, class number, text)] in the decoder's output order.  rel[play] = sample of the first start bit of that play."""
    out = []
    pc, state = 0, "arm"                     # the decoder's start values (nothing traced yet)
    for p in pkts:
        spans = [byte_span(rel[p.play], tick, i) for i in p.idx]
        ss, es = spans[0][0], spans[-1][1]
        step = 2 if state == "thumb" else 4
        kw = p.kw

        def insns(flags):                    # PC annotations of the instructions of a P-header (the decoder's own span rule)
            nonlocal pc
            tdelta = max(1, (es - ss) / len(flags))
            for i in range(len(flags)):
                out.append((ss + round(tdelta * i), ss + round(tdelta * (i + 1)), 5, "PC 0x%08x" % pc))
                pc += step

        if p.kind == "async":
            out.append((ss, es, 0, "Synchronization"))
        elif p.kind == "isync":
            if kw["reason"] == 0 and pc != kw["pc"]:
                out.append((ss, es, 0, "WARN: Unexpected PC change 0x%08x -> 0x%08x" % (pc, kw["pc"])))
            pc, state = kw["pc"], kw["state"]
            cyc = "" if kw["cyc"] is None else ", cyclecount %d" % kw["cyc"]
            out.append((ss, es, 0, "I-Sync: %s, PC 0x%08x, %s state%s" % (REASON[kw["reason"]], pc, state, cyc)))
        elif p.kind == "p1":
            insns([1] * kw["e"] + [0] * kw["n"])
            if kw["n"]:
                out.append((ss, es, 3, "%d instructions executed, %d skipped due to condition codes" % (kw["e"], kw["n"])))
            else:
                out.append((ss, es, 3, "%d instructions executed" % kw["e"]))
        elif p.kind == "p2":
            insns([1 - kw["i1"], 1 - kw["i2"]])
            t = ("executed", "skipped")
            out.append((ss, es, 3, "Instruction 1 %s, instruction 2 %s" % (t[kw["i1"]], t[kw["i2"]])))
        elif p.kind == "branch":
            txt = ""
            if kw["state"] != state:
                txt += ", to %s state" % kw["state"]
            cls = 1
            e = kw["exc"]
            if e:
                cls = 2
                if e.get("ns"):
                    txt += ", to non-secure state"
                txt += ", exception %s" % EXC_NAME[e["num"]]
                if e.get("cancel"):
                    txt += ", instr cancelled"
                if e.get("altisa"):
                    txt += ", to AltISA"
                if e.get("resume"):
                    txt += ", instr resume 0x%02x" % e["resume"]
            pc, state = kw["target"], kw["state"]
            out.append((ss, es, cls, "Branch to 0x%08x%s" % (pc, txt)))
        elif p.kind == "exc_entry":
            out.append((ss, es, 2, "Exception entry"))
        elif p.kind == "exc_exit":
            out.append((ss, es, 2, "Exception exit"))
        elif p.kind == "trigger":
            out.append((ss, es, 0, "Trigger event"))
        elif p.kind == "unhandled":          # one-byte packets the decoder only names
            out.append((ss, es, 0, "Unhandled %s: %02x" % (kw["name"], p.data[0])))
        else:
            raise AssertionError(p.kind)
    return out


# ------------------------------------------------------------------ scenarios
def s1_thumb_alt():
    """Thumb state, the decoder's default (alternative) branch encoding, through TPIU (source 16) with bytes of source 2 mixed in.
    Branch address compression 1, 2, 3, 4 and 5 bytes, atoms, exception branches, exception entry/exit, trigger, periodic I-sync."""
    E = Etm("alternative")
    pl1 = [E.async_(), E.isync(0x08000100, "thumb", 1), E.p1(3, 0)]
    pl1 += [E.branch(0x08000118)]                                     # 1 byte
    pl1 += [E.p1(2, 1), E.branch(0x08000A40)]                         # 2 bytes
    pl1 += [E.p2(0, 1), E.branch(0x080FF000)]                         # 3 bytes
    pl1 += [E.p1(15, 0), E.branch(0x08A00200)]                        # 4 bytes
    pl1 += [E.p2(1, 1), E.branch(0x20000400)]                         # 5 bytes (high bits changed)
    pl2 = [E.async_(), E.isync(0x08001000, "thumb", 2)]
    pl2 += [E.p1(1, 0), E.branch(0x08001040, exc=dict(num=15))]       # exception branch, 2 bytes: SysTick
    pl2 += [E.simple("exc_entry", 0x7E), E.p1(4, 1)]
    pl2 += [E.branch(0x08001050, exc=dict(num=3, cancel=1))]          # IRQ3, instruction cancelled (2 bytes)
    pl2 += [E.branch(0x08F00000, exc=dict(num=11, ns=1, altisa=1, resume=8))]    # 4 bytes + 2 exception bytes: SVC
    pl2 += [E.branch(0x20002000, exc=dict(num=1, ns=1))]              # 5 bytes + 1 exception byte: IRQ1
    pl2 += [E.simple("exc_exit", 0x76), E.p1(5, 0), E.simple("trigger", 0x0C)]
    pl2 += [E.branch(0x20002040, length=2)]
    pl2 += [E.p1(2, 0)]
    pl2 += [E.isync(0x20002044, "thumb", 0)]                       # periodic: the PC the trace model predicts (2 x 2 bytes later)
    return [pl1, pl2], True, "alternative"


def s2_arm_original():
    """ARM state and the 'original' branch encoding, raw UART (no TPIU).  ARM word-aligned compressed branches, a state change to Thumb
    with exception info in the 5-byte form, and a 5-byte branch inside Thumb."""
    E = Etm("original")
    pl = [E.async_(), E.isync(0x00008000, "arm", 1, ns=1), E.p1(4, 1)]
    pl += [E.branch(0x00008060), E.p2(1, 0)]                          # 1 byte, ARM
    pl += [E.branch(0x00009A00), E.p1(7, 0)]                          # 2 bytes
    pl += [E.branch(0x00123400), E.p1(1, 1)]                          # 3 bytes
    pl += [E.branch(0x02345600), E.p1(9, 1)]                          # 4 bytes (needs bits 22..28 to change: 28 bits - 4 bytes)
    pl += [E.branch(0x08000200, "thumb")]                              # 5 bytes, ARM -> Thumb
    pl += [E.p1(3, 0), E.branch(0x08000230)]                          # thumb, 1 byte
    pl += [E.branch(0x080F0000, exc=dict(num=14, resume=4), state="thumb")]    # 5 bytes + 2 exception bytes: PendSV, resume 2
    pl += [E.branch(0x080F0100), E.simple("exc_exit", 0x76)]          # thumb, 2 bytes
    pl += [E.branch(0xC0000000, exc=dict(num=10))]                    # 5 bytes + 1 exception byte: NMI
    pl += [E.p2(0, 0), E.simple("trigger", 0x0C)]
    return [pl], False, "original"


def s3_cyc_and_odd():
    """Direct UART, default encoding: I-sync with cycle count (1, 2, 3-byte counts), all four reasons, a periodic I-sync that does not match
    the traced PC (the decoder's warning), and one-byte packets the decoder does not interpret (it only names them)."""
    E = Etm("alternative")
    pl = [E.async_(), E.isync(0x20000000, "thumb", 1, cyc=5), E.p1(2, 0)]
    pl += [E.isync(0x20000004, "thumb", 0, cyc=300)]                  # periodic and as predicted: 2 insns x 2 bytes
    pl += [E.p1(1, 1), E.isync(0x20001000, "arm", 2, cyc=70000, ns=1, hyp=1, alt=1)]          # 3-byte count; PC mismatch is fine (reason 2)
    pl += [E.p1(2, 0), E.isync(0x20001010, "thumb", 0)]               # periodic, but 2 x 4 bytes were traced: the decoder warns
    pl += [E.isync(0x20001010, "thumb", 3), E.branch(0x20001020)]
    pl += [E.simple("unhandled", 0x66, name="ignore"), E.simple("unhandled", 0x6A, name="value_not_traced"),
           E.simple("unhandled", 0x62, name="data_suppressed"), E.simple("unhandled", 0x50, name="store_failed")]
    pl += [E.p1(6, 0)]
    return [pl], False, "alternative"


def build(plays_spec, tpiu):
    """Returns (Play objects, packets).  With tpiu, bytes of another source are mixed in between packets (a few bytes at a time, well inside
    the decoder's gap limit)."""
    plays, pkts = [], []
    for pi, pl in enumerate(plays_spec):
        p = Play()
        items, tags = [], []
        for k, pk in enumerate(pl):
            for byte in pk.data:
                items.append((ETM_ID, byte))
                tags.append(pk)
            if tpiu and k % 3 == 1:
                for byte in (0xA0 + k, 0x5A, 0x33):
                    items.append((OTHER_ID, byte))
                    tags.append(None)
        if tpiu:
            p.sync()
            n0 = len(p.items)
            p.group(items)
            idxs = [i for _, _, i in p.items[n0:]]
        else:
            n0 = len(p.bytes)
            p.raw([b_ for _, b_ in items])
            idxs = list(range(n0, n0 + len(items)))
        for pk, idx in zip(tags, idxs):
            if pk is not None:
                pk.idx.append(idx)
                pk.play = pi
        for pk in pl:
            pkts.append(pk)
        plays.append(p)
    return plays, pkts


def run_one(name, ticks, mutate=None, wrong_expect=False):
    fn = {"s1": s1_thumb_alt, "s2": s2_arm_original, "s3": s3_cyc_and_odd}[name]
    spec, tpiu, enc = fn()
    plays, pkts = build(spec, tpiu)
    b, start, edges = play_all(plays, ticks, mutate=mutate)
    rel = [e - start for e in edges]
    exp = model(pkts, rel, ticks)
    if wrong_expect:
        exp = [x for x in exp if x[3] != "Trigger event"] if any(x[3] == "Trigger event" for x in exp) else exp[:-1]
    chain = ("arm_tpiu:stream=%d," % ETM_ID if tpiu else "") + "arm_etmv3:branch_enc=" + enc
    out = sigrok(b, start, ticks, chain, "arm_etmv3")
    got = [(ss, es, text) for ss, es, dec, _, text in out if dec == "arm_etmv3"]
    assert got == [(a, b_, t) for a, b_, c, t in exp], "arm_etmv3 output differs (first difference below):\n%s" % first_diff(got, [(a, b_, t) for a, b_, c, t in exp])
    seen = 0
    for c, cname in CLASSES.items():          # per class: the class each text is filed under
        o = sigrok(b, start, ticks, chain, "arm_etmv3=" + cname)
        g = [(ss, es, text) for ss, es, dec, _, text in o if dec == "arm_etmv3"]
        e = [(a, b_, t) for a, b_, cc, t in exp if cc == c]
        assert g == e, "class %s differs:\n%s" % (cname, first_diff(g, e))
        seen += len(g)
    assert seen == len(exp), "annotations in classes the model does not know"
    return exp, b, pkts


def first_diff(got, exp):
    for i in range(max(len(got), len(exp))):
        g = got[i] if i < len(got) else None
        e = exp[i] if i < len(exp) else None
        if g != e:
            return " at annotation %d (got %d, expected %d):\n got %r\n exp %r" % (i, len(got), len(exp), g, e)
    return ""


def quirk_probe():
    """Documents (and asserts) what the decoder does with a 5-byte branch that switches to ARM state: it keeps the state marker bit 31 of
    the address and prints a 33-bit value.  Not part of the PASS claim on branches; the real address would be 0x00008040."""
    E = Etm("alternative")
    pl = [E.async_(), E.isync(0x08000000, "thumb", 1), E.branch(0x00008040, "arm")]
    plays, pkts = build([pl], False)
    b, start, edges = play_all(plays, 12)
    out = sigrok(b, start, 12, "arm_etmv3", "arm_etmv3")
    last = [t for _, _, dec, c, t in out if dec == "arm_etmv3"][-1]
    assert last == "Branch to 0x100008040, to arm state", last
    # second quirk: with two exception bytes the low two bits of 'resume' leak into the exception number (resume 9, SVC -> "IRQ126")
    E = Etm("alternative")
    pl = [E.async_(), E.isync(0x08000000, "thumb", 1), E.branch(0x08000040, exc=dict(num=11, resume=9))]
    plays, pkts = build([pl], False)
    b, start, edges = play_all(plays, 12)
    out = sigrok(b, start, 12, "arm_etmv3", "arm_etmv3")
    last2 = [t for _, _, dec, c, t in out if dec == "arm_etmv3"][-1]
    assert last2 == "Branch to 0x08000040, exception IRQ126, instr resume 0x09", last2
    return last + " | " + last2


def main():
    if "--selftest" in sys.argv:
        for what, kw in (("a bit flipped in the data memory", dict(mutate="ram")), ("a packet missing in the model", dict(wrong_expect=True))):
            try:
                run_one("s1", 12, **kw)
            except AssertionError as e:
                print("selftest: caught (%s): %s" % (what, str(e).splitlines()[0]))
            else:
                raise SystemExit("selftest FAILED: %s was not caught" % what)
        print("selftest OK")
        return
    total = 0
    for name, ticks in (("s1", 12), ("s2", 12), ("s3", 12), ("s1", 6), ("s2", 60), ("s3", 6)):
        exp, b, pkts = run_one(name, ticks)
        total += len(exp)
        kinds = {}
        for p in pkts:
            kinds[p.kind] = kinds.get(p.kind, 0) + 1
        lens = sorted({p.kw["length"] for p in pkts if p.kind == "branch"})
        print("%s tick %2d (%d baud): %d annotations exact in text, class and sample span; packets %s; branch lengths %s; late flag 0"
              % (name, ticks, CLOCK // ticks, len(exp), dict(sorted(kinds.items())), lens))
    print("quirk (documented, not part of PASS):", quirk_probe())
    print("PASS (%d annotations)" % total)


if __name__ == "__main__":
    main()
