"""sigrok `arm_itm` (ARM ITM packets) stacked on `arm_tpiu` stacked on `uart`, with the chip playing the SWO pin of a Cortex-M on P0.

Firmware: the existing programs/stream_tx.pws, unchanged (see blind/arm_itm/NOTES.md).  The host builds, from the ARMv7-M packet formats, an
ITM message stream (text on ports 0 and 4, a 32-bit, a 16-bit and a 1-byte non-printable stimulus value, local timestamps in the 1-byte and
the extended form with tc 0/1/2, overflow, DWT event counters, exception trace enter/exit for SVCall and IRQ 5, a PC sample, a data-trace
watchpoint value, an ITM sync packet), wraps it in TPIU frames (source 1) mixed with bytes from source 2, and plays it as UART through the
data memory (blind/arm_tpiu/swo_common.py builds the bits).  sigrok decodes uart -> arm_tpiu -> arm_itm; the check compares, annotation
by annotation, the text and the exact start/end sample with a model written from the packet definitions (ARMv7-M ARM, Debug ITM and DWT),
once with all classes together (order) and once per annotation class (the class of each text).

    python3 check.py            -> PASS
    python3 check.py --selftest -> shows the check failing on a bad data memory word and on a wrong expectation
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "arm_tpiu"))
from swo_common import *   # noqa: E402,F401,F403

CLASSES = ["trace", "timestamp", "software", "dwt_event", "dwt_watchpoint", "dwt_exc", "dwt_pc", "mode_thread", "mode_irq", "mode_exc"]
TC_TEXT = {0: "(exact)", 1: "(timestamp delayed)", 2: "(event delayed)", 3: "(event and timestamp delayed)"}
DWT_BITS = [(0x20, "Cyc"), (0x10, "Fold"), (0x08, "LSU"), (0x04, "Sleep"), (0x02, "Exc"), (0x01, "CPI")]


def exc_name(num):
    return {1: "Reset", 2: "NMI", 3: "HardFault", 11: "SVCall", 14: "PendSV", 15: "SysTick"}.get(num, "IRQ %d" % (num - 16))


def model(plays, msgs, edges, start, tick):
    """Expected arm_itm annotations [(ss, es, class, text)] in output order, from the host's message list.

    Software text: printable single-byte packets of one port are joined into one string (the decoder's own heuristic, read in pd.py): it is
    printed when a later software packet that is not a single printable byte ends, or the next ITM byte starts, with the last text byte more
    than 16 byte durations (8 bits each) behind; nothing flushes it at the end of the capture, so the scenario ends with such a packet."""
    rel = [e - start for e in edges]
    bl = 8 * tick
    out = []
    pend = {}                          # port -> [ss, es, text] in order of first use (dict keeps the first position)
    ts_total = 0
    mode = None                        # (ss, name)
    prev_es = 0

    def flush(now_es):
        for port, pk in list(pend.items()):
            if pk is not None and now_es - pk[1] > 16 * bl:
                out.append((pk[0], pk[1], "software", '%d: "%s"' % (port, pk[2])))
                pend[port] = None

    for m in msgs:
        spans = [byte_span(rel[m.play], tick, i) for i in m.idx]
        ss, es = spans[0][0], spans[-1][1]
        if m.idx and prev_es and spans[0][0] - prev_es > 16 * bl:     # a pause before the first byte of a message
            flush(prev_es)
        if m.kind == "sync":
            for k in range(5):
                out.append((spans[k][0], spans[k][1], "trace", "Unhandled sync: 00"))
            out.append((spans[5][0], spans[5][1], "trace", "Unhandled sync: 00 00 00 00 00 80"))   # span of the last byte only
        elif m.kind == "text":
            port, ch = m.kw["port"], m.kw["ch"]
            if pend.get(port) is not None:
                pend[port][1] = es
                pend[port][2] += ch
            else:
                pend[port] = [ss, es, ch]
        elif m.kind == "val":
            flush(es)
            v, size = m.kw["value"], m.kw["size"]
            out.append((ss, es, "software", "%d: 0x%0*x" % (m.kw["port"], 2 * size, v)))
        elif m.kind == "ts":
            ts_total += m.kw["ts"]
            out.append((ss, es, "timestamp", "Timestamp: %d %s" % (ts_total, TC_TEXT[m.kw["tc"]])))
        elif m.kind == "overflow":
            out.append((ss, es, "trace", "Overflow"))
        elif m.kind == "dwt":
            out.append((ss, es, "dwt_event", "DWT events:" + "".join(" " + n for bit, n in DWT_BITS if m.kw["mask"] & bit)))
        elif m.kind == "exc":
            name = exc_name(m.kw["num"])
            if m.kw["event"] == 1:
                mode = (ss, name)
                out.append((ss, es, "dwt_exc", "Enter: " + name))
            else:
                cls = "mode_irq" if name.startswith("IRQ") else "mode_exc"
                out.append((mode[0], ss, cls, mode[1]))
                mode = None
                out.append((ss, es, "dwt_exc", "Exit: " + name))
        elif m.kind == "pc":
            out.append((ss, es, "dwt_pc", "PC: 0x%08x" % m.kw["pc"]))
        elif m.kind == "watch":
            out.append((ss, es, "dwt_watchpoint", "Watchpoint %d: %s data 0x%0*x"
                        % (m.kw["comp"], "Write" if m.kw["write"] else "Read", 2 * m.kw["size"], m.kw["value"])))
        else:
            raise AssertionError(m.kind)
        prev_es = es
    return out


def run_one(tick, mutate=None, wrong_expect=False):
    plays, msgs, s2 = build_scenario()
    if wrong_expect:
        msgs = [m for m in msgs if not (m.kind == "ts" and m.kw["ts"] == 5)]       # the model forgets one timestamp
    b, start, edges = play_all(plays, tick, mutate=mutate)
    exp = model(plays, msgs, edges, start, tick)
    # 1. everything at once: order, texts, sample spans
    out = sigrok(b, start, tick, "arm_tpiu,arm_itm", "arm_itm")
    got = [(ss, es, text) for ss, es, dec, _, text in out if dec == "arm_itm"]
    assert got == [(a, b_, t) for a, b_, c, t in exp], "arm_itm output differs:\n got %r\n exp %r" % (got, [(a, b_, t) for a, b_, c, t in exp])
    # 2. per class: the class each text is filed under
    seen = 0
    for cls in CLASSES:
        o = sigrok(b, start, tick, "arm_tpiu,arm_itm", "arm_itm=" + cls)
        g = [(ss, es, text) for ss, es, dec, _, text in o if dec == "arm_itm"]
        e = [(a, b_, t) for a, b_, c, t in exp if c == cls]
        assert g == e, "class %s differs:\n got %r\n exp %r" % (cls, g, e)
        seen += len(g)
    assert seen == len(exp), "annotations in classes the model does not know"
    return exp, b


def main():
    if "--selftest" in sys.argv:
        for what, kw in (("a bit flipped in the data memory", dict(mutate="ram")), ("a message missing in the model", dict(wrong_expect=True))):
            try:
                run_one(12, **kw)
            except AssertionError as e:
                print("selftest: caught (%s): %s" % (what, str(e).splitlines()[0]))
            else:
                raise SystemExit("selftest FAILED: %s was not caught" % what)
        print("selftest OK")
        return
    for tick in (12, 6, 60):
        exp, b = run_one(tick)
        print("tick %d (%d baud): %d annotations match in text, class and sample span; late flag 0" % (tick, CLOCK // tick, len(exp)))
    print("texts:", [t for _, _, c, t in exp])
    print("PASS")


if __name__ == "__main__":
    main()
