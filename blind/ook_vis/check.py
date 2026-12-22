"""sigrok `ook_vis` (OOK visualisation) stacked on `ook`, with the chip playing the demodulated data line on P0.

Firmware: the existing programs/stream_tx.pws, unchanged (see NOTES.md). The host builds each frame as a level stream (one level per
tick), writes it to the data memory as 16-bit chunks and starts the player with two mailbox words. The chip knows nothing about OOK.

What ook_vis needs from the stack: its input is the PYTHON output of `ook` (a list of [ss, es, bit] per packet, bit in '0','1','E'),
so `ook` must sit underneath and must close the packet (5 pulse lengths of idle).  ook_vis itself shows, per packet:
  * `field`  annotations: the whole bit string cut into nibbles/bytes from the first decoded bit (hex or BCD, optionally bit-reversed),
  * `level2` annotations: "Preamble" (the run of the first bit value, or the alternating 1010 pattern), "Sync" (synclen bits, shifted by
             syncoffset), then the rest cut into nibbles/bytes,
  * `ref` annotations: compare mode ("show numbers" = trace number, or "N" = overlay the bits of trace N on every trace).
Everything is checked through sigrok: texts AND sample positions.  Expected values come from this file: (a) a model of the display
rules written from reading ook_vis/pd.py, applied to the bits the host SENT (the ook layer is asserted to have decoded exactly these
bits, plus the one known trailing idle bit), and (b) independently of that model, the payload bytes the host meant to send must be
the ones read back from the Byte-Hex level-2 row.

Shared with blind/ook and blind/ook_oregon: the firmware, the bench, and the `ook` decoder underneath.  NOT shared: nothing is
checked here through ook_oregon; the ook_vis output classes, its eight display modes, its compare option, its preamble heuristics
(1111 under Manchester, 1010 under NRZ) are what this file asserts.

    python3 check.py            -> PASS
    python3 check.py --selftest -> shows the check failing on wrong data memory / wrong option / wrong expectation
"""
import os
import re
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
os.environ.setdefault("SIGROK_PREFIX", "/tmp/sigrok/root")
from harness import Bench, step_defs, ROOT  # noqa: E402
import sigrok_util  # noqa: E402

GAP = 40                         # quiet ticks after a frame (ook closes a packet after 5 pulse lengths)
IDLE_TICKS = 8


# ---------------------------------------------------------------- host side: frames
def byte_bits(x, n=8):
    return [(x >> k) & 1 for k in range(n - 1, -1, -1)]


def frame(enc, pre, sync, payload):
    """Returns (sent bits, levels). enc 'man': Manchester, bit b = levels [1-b, b] (decoder run with invert=yes), line idles high.
    enc 'nrz': one level per bit, invert=no, line idles high.  Trailer: Manchester a 0 bit; NRZ the idle level then its opposite."""
    bits = list(pre) + [b for x in sync for b in byte_bits(x)] + [b for x in payload for b in byte_bits(x)]
    if enc == "man":
        bits += [0]
        lv = [y for b in bits for y in (1 - b, b)]
    else:
        bits += [1, 0]
        run, prev = 0, None                       # ook times out after 5 equal pulse lengths
        for b in bits:
            run = run + 1 if b == prev else 1
            prev = b
            assert run <= 4, "NRZ run too long for the ook decoder"
        lv = list(bits)
    return bits, lv + [1] * GAP


def pack(lv):
    chunks = [sum(b << k for k, b in enumerate(lv[i:i + 16])) for i in range(0, len(lv), 16)]
    return chunks, len(lv) - 16 * (len(chunks) - 1)


def play(levels_list, tick, mutate=None):
    b = Bench()
    b.own_pins({0: 0})
    b.load(0, open(os.path.join(ROOT, "programs", "stream_tx.pws")).read(), step_defs(tick))
    b.start(0b0001)
    b.run(300)
    start = None
    for fi, lv in enumerate(levels_list):
        chunks, last = pack(lv)
        assert len(chunks) < 150
        if mutate == "ram" and fi == 1:
            chunks[2] ^= 0x0100                    # one bit wrong in the data memory
        for k, w in enumerate(chunks):             # the payload reaches the pins through the data memory...
            b.ram_write(k, w)
        if start is None:
            start = b.cycle - 50
        b.send(0, len(chunks))                     # ...and the player starts on two mailbox words
        b.send(0, last)
        assert b.recv(0, limit=2_000_000) == 0, "player did not finish"
        b.run(IDLE_TICKS * tick)
    assert (b.stat() >> 4) & 0xF == 0, "late flag set: a tick deadline was missed"
    return b, start


def sigrok(b, start, rate, popts, ann):
    """Run sigrok-cli. Returns [(ss, es, text)] in output order."""
    data = sigrok_util.samples(b, [("uo", 0)], start, None)
    with tempfile.NamedTemporaryFile(suffix=".bin", delete=False) as fh:
        fh.write(data)
        name = fh.name
    try:
        cmd = ["sigrok-cli", "-I", f"binary:numchannels=1:samplerate={rate}", "-i", name, "-P", popts, "-A", ann,
               "--protocol-decoder-samplenum"]
        r = subprocess.run(cmd, capture_output=True, text=True, env=sigrok_util._env(), timeout=900)
    finally:
        os.unlink(name)
    assert r.returncode == 0, r.stderr[:300]
    out = []
    for l in r.stdout.splitlines():
        m = re.match(r"(\d+)-(\d+) [\w-]+: (.*)$", l)
        assert m, "unparsed sigrok line %r" % l
        out.append((int(m.group(1)), int(m.group(2)), m.group(3)))
    return out


# ---------------------------------------------------------------- the model of ook_vis (from reading pd.py)
def bcd2int(b):
    return (b & 0x0F) + ((b >> 4) * 10)


def group_text(bits, displayas):
    s = "".join(map(str, bits))
    if "rev" in displayas:
        s = s[::-1]
    v = int(s, 2)
    return hex(v)[2:] if "Hex" in displayas else str(bcd2int(v))


def model_fields_l2(bits, displayas, synclen, syncoffset):
    """(fields, level2) as lists of (first bit, one past last bit, text) over the decoded bit list."""
    g = 4 if "Nibble" in displayas else 8
    fields = [(i * g, i * g + g, group_text(bits[i * g:i * g + g], displayas)) for i in range(len(bits) // g)]
    l2 = []
    if len(bits) > 1:
        if bits[0] == bits[1]:                                   # 1111 preamble: the run of the first value
            pre_end = next(i for i in range(len(bits)) if bits[i] != bits[0])
        else:                                                    # 1010 preamble: until a bit repeats its predecessor
            pre_end = next(i for i in range(1, len(bits)) if bits[i] == bits[i - 1])
        pe = pre_end + syncoffset - 1                            # index of the last preamble bit
        l2.append((0, pe + 1, "Preamble"))
        pos = pe
        if len(bits) > pos + synclen:
            l2.append((pos + 1, pos + synclen + 1, "Sync"))
            pos += synclen + 1
        rest = bits[pos:]
        for i in range(len(rest) // g):
            l2.append((pos + i * g, pos + i * g + g, group_text(rest[i * g:i * g + g], displayas)))
    return fields, l2


def model_ref(traces, spans, ref):
    """Compare mode, in the order that ook_vis emits it. traces: bit lists, spans: per trace [(ss, es)]. ref: 'show numbers' or N."""
    out = []

    def show(t, r):
        for i in range(min(len(traces[r]), len(traces[t]))):
            out.append((spans[t][i][0], spans[t][i][1], str(traces[r][i])))
    for t in range(len(traces)):
        if ref == "show numbers":
            out.append((spans[t][0][0], spans[t][-1][1], str(t + 1)))
        elif t + 1 >= ref:
            show(t, ref - 1)
            if t + 1 == ref:
                for i in range(ref - 1):
                    show(i, ref - 1)
    return out


# ---------------------------------------------------------------- one capture, many ook_vis option sets
def split(lst, sizes):
    out, p = [], 0
    for n in sizes:
        out.append(lst[p:p + n])
        p += n
    assert p == len(lst), "got %d annotations, expected %d" % (len(lst), p)
    return out


def vis_case(name, cap, displayas, synclen=4, syncoffset=0, check_payload=False, ref="off"):
    b, start, rate, enc, invert, frames, payloads = cap
    popts = "ook:invert=%s:decodeas=%s,ook_vis:displayas=%s:synclen=%d:syncoffset=%d:refsample=%s" % (
        invert, "Manchester" if enc == "man" else "NRZ", displayas, synclen, syncoffset, ref)
    row = "1111:1010" if enc == "man" else "nrz"
    # the ook layer underneath, in the same capture: its bits and their spans
    ookann = sigrok(b, start, rate, "ook:invert=%s:decodeas=%s" % (invert, "Manchester" if enc == "man" else "NRZ"), "ook=" + row)
    sent = [f[0] for f in frames]
    # one extra decoded bit per packet: the idle level that closes it (a 1 for both encodings here)
    sizes = [len(s) + 1 for s in sent]
    ook_f = split(ookann, sizes)
    traces, spans = [], []
    for s, o in zip(sent, ook_f):
        got = [int(t) for _, _, t in o]
        assert got[:-1] == s, "%s: ook layer decoded %s, host sent %s" % (name, "".join(map(str, got)), "".join(map(str, s)))
        assert got[-1] == 1, "trailing idle bit is not 1"
        traces.append(got)
        spans.append([(x[0], x[1]) for x in o])
        # independent timing: every bit lasts one bit time (a Manchester bit = 2 ticks, an NRZ bit = 1 tick), they are contiguous
        w = [x[1] - x[0] for x in o[:-1]]
        bt = sum(w) / len(w)
        assert all(abs(x - bt) <= 0.03 * bt for x in w), "%s: uneven bit widths" % name
        assert all(o[i][1] == o[i + 1][0] for i in range(len(o) - 2)), "%s: bits not contiguous" % name
    # the stack under test
    if ref == "off":
        ann = sigrok(b, start, rate, popts, "ook_vis=field:level2")
    else:
        ann = sigrok(b, start, rate, popts, "ook_vis=ref")
    if ref != "off":
        exp = model_ref(traces, spans, ref if ref == "show numbers" else int(ref))
        assert ann == exp, "%s: compare rows\n got %s\n exp %s" % (name, ann[:12], exp[:12])
        return len(ann)
    exp_fl = []
    for t, s in zip(traces, spans):
        f, l2 = model_fields_l2(t, displayas, synclen, syncoffset)
        exp_fl.append(([(s[a][0], s[e - 1][1], tx) for a, e, tx in f], [(s[a][0], s[e - 1][1], tx) for a, e, tx in l2]))
    sizes = [len(f) + len(l) for f, l in exp_fl]
    got_f = split(ann, sizes)
    for k, (g, (ef, el)) in enumerate(zip(got_f, exp_fl)):
        assert g == ef + el, "%s frame %d:\n got %s\n exp %s" % (name, k, g, ef + el)
        if check_payload:                       # independent of the model: the bytes read back are the bytes the host meant to send
            l2 = g[len(ef):]
            assert [t for _, _, t in l2[:2]] == ["Preamble", "Sync"], l2[:2]
            data = bytes(int(t, 16) for _, _, t in l2[2:])
            assert "rev" in displayas or data == bytes(payloads[k]), "%s: payload %s != %s" % (name, data.hex(), bytes(payloads[k]).hex())
            if "rev" in displayas:
                assert bytes(int(format(x, "08b")[::-1], 2) for x in data) == bytes(payloads[k])
    return len(ann)


def capture(enc, frame_specs, tick, rate, mutate=None):
    frames = [frame(enc, *fs) for fs in frame_specs]
    b, start = play([f[1] for f in frames], tick, mutate)
    return (b, start, rate, enc, "yes" if enc == "man" else "no", frames, [fs[2] for fs in frame_specs])


SYNC = [0x2D]
SYNC_N = [0xD4]
MAN = [([1] * 16, SYNC, b"Pinwheel"),
       ([1] * 24, SYNC, bytes([0x00, 0xFF, 0x5A, 0xC3, 0x01, 0x80])),
       ([1] * 16, SYNC, bytes([0x20, 0x26, 0x12, 0x22, 0x23, 0x59]))]          # real BCD: a date and time
NRZ = [([0, 1] * 8, SYNC_N, bytes([0x5A, 0xA5, 0x3C, 0xC3, 0x69, 0x96])),
       ([0, 1] * 8, SYNC_N, bytes([0x52, 0x34, 0x56, 0x78, 0x61])),
       ([0, 1] * 12, SYNC_N, bytes([0x99, 0x19, 0x42]))]


def main():
    tick, rate = 400, 819200                         # Manchester: one tick = half bit; the decoder rate makes a bit 976 us
    cap = capture("man", MAN, tick, rate)
    total = 0
    man_cases = [
        ("Byte - Hex", dict(displayas="Byte - Hex", synclen=8, check_payload=True)),
        ("Nibble - Hex", dict(displayas="Nibble - Hex", synclen=8, check_payload=False)),
        ("Byte - Hex rev", dict(displayas="Byte - Hex rev", synclen=8, check_payload=True)),
        ("Nibble - Hex rev", dict(displayas="Nibble - Hex rev", synclen=8)),
        ("Byte - BCD", dict(displayas="Byte - BCD", synclen=8)),
        ("Nibble - BCD", dict(displayas="Nibble - BCD", synclen=8)),
        ("Byte - BCD rev", dict(displayas="Byte - BCD rev", synclen=8)),
        ("Nibble - BCD rev", dict(displayas="Nibble - BCD rev", synclen=8)),
        ("defaults (Nibble Hex, sync 4)", dict(displayas="Nibble - Hex")),
        ("sync 4 offset +1", dict(displayas="Nibble - Hex", synclen=4, syncoffset=1)),
        ("sync 8 offset -1", dict(displayas="Byte - Hex", synclen=8, syncoffset=-1)),
        ("compare: show numbers", dict(displayas="Nibble - Hex", ref="show numbers")),
        ("compare: against trace 2", dict(displayas="Nibble - Hex", ref="2")),
        ("compare: against trace 3", dict(displayas="Nibble - Hex", ref="3")),
    ]
    for nm, kw in man_cases:
        n = vis_case("Manchester/" + nm, cap, **kw)
        total += n
        print("  Manchester 1111 preamble, %-30s %4d annotations exact" % (nm, n))
    capn = capture("nrz", NRZ, 400, 400_000)
    for nm, kw in [("Byte - Hex", dict(displayas="Byte - Hex", synclen=8, check_payload=True)),
                   ("Nibble - BCD", dict(displayas="Nibble - BCD", synclen=8)),
                   ("compare: against trace 1", dict(displayas="Nibble - Hex", ref="1"))]:
        n = vis_case("NRZ/" + nm, capn, **kw)
        total += n
        print("  NRZ 1010 preamble,       %-30s %4d annotations exact" % (nm, n))
    # the chip's speed: 6 clocks per tick on the 60 MHz clock (5 Mbit/s Manchester)
    capf = capture("man", MAN, 6, 60_000_000)
    for nm, kw in [("Byte - Hex", dict(displayas="Byte - Hex", synclen=8, check_payload=True))]:
        n = vis_case("fast/" + nm, capf, **kw)
        total += n
        print("  Manchester at tick 6 (60 MHz), %-24s %4d annotations exact" % (nm, n))
    print("PASS: %d ook_vis annotations decoded exactly (Manchester + NRZ, all 8 display modes, sync options, compare, tick 400 and 6)" % total)


def selftest():
    def fails(label, fn):
        try:
            fn()
        except AssertionError as e:
            print("  fails as it should:", label, "->", str(e).splitlines()[0][:80])
            return
        raise SystemExit("SELFTEST BROKEN: %s did not fail" % label)
    ok = capture("man", MAN[:2], 400, 819200)
    bad = capture("man", MAN[:2], 400, 819200, mutate="ram")
    fails("one bit wrong in the data memory", lambda: vis_case("m", bad, "Byte - Hex", synclen=8, check_payload=True))
    # the model told a different option than the decoder ran with
    real = vis_case.__globals__["model_fields_l2"]

    def wrong_opt():
        vis_case.__globals__["model_fields_l2"] = lambda bits, d, s, o: real(bits, "Nibble - BCD" if d == "Byte - Hex" else d, s, o)
        try:
            vis_case("m", ok, "Byte - Hex", synclen=8)
        finally:
            vis_case.__globals__["model_fields_l2"] = real
    fails("expected display mode differs from the decoder option", wrong_opt)
    # a different payload expected than the one sent
    ok2 = list(ok)
    ok2[6] = [b"Pinwheel", bytes([0x00, 0xFF, 0x5A, 0xC3, 0x01, 0x81])]
    fails("expected payload differs from the one sent", lambda: vis_case("m", tuple(ok2), "Byte - Hex", synclen=8, check_payload=True))
    print("SELFTEST OK")


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        selftest()
    else:
        main()
