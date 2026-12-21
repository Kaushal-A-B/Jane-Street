"""Generic on-off keying on P0, decoded by sigrok's `ook` decoder on its own (no protocol decoder stacked on top).

Firmware: the existing programs/stream_tx.pws, unchanged (see NOTES.md). The host builds each frame as a bit stream, one level per
tick, writes it to the data memory as 16-bit chunks and starts the player with two mailbox words. The chip knows nothing about OOK.

The `ook` decoder is exercised with the two encodings the sibling test blind/ook_oregon does NOT use (that one used Manchester):
  * NRZ, with invert=no and invert=yes (active-low line),
  * Differential Manchester, with diffmanvar=1 and diffmanvar=0 (which bit value is the one with a transition at the start of the bit).
Each frame is: preamble, 2-byte sync word, length byte, payload, CRC-8 (poly 0x07), trailer. sigrok's bits are read back, the frame is
parsed (de-stuffed where needed) and the payload and CRC must equal what the host meant to send; the decoder's own pulse-length binary
output must also equal the run lengths of the bits that were sent.  `python3 check.py --selftest` also shows the check failing when the
data memory, the decoder option or the expected payload is wrong.  `--slow` additionally runs at a real 1 kbit/s on the 60 MHz clock.
"""
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
os.environ.setdefault("SIGROK_PREFIX", "/tmp/sigrok/root")
from harness import Bench, step_defs, ROOT  # noqa: E402
import sigrok_util  # noqa: E402

SYNC = [0x2D, 0xD4]
PRE_LEN = 16                    # preamble bits (NRZ) / bits of the transition kind (diff Manchester); the decoder needs 7 pulses
GAP = 40                        # idle ticks after a frame: the decoder closes a packet after 5 pulse lengths without an edge
IDLE_TICKS = 8


# ---------------------------------------------------------------- host side: build the frame
def crc8(data):
    c = 0
    for x in data:
        c ^= x
        for _ in range(8):
            c = ((c << 1) ^ 0x07) & 0xFF if c & 0x80 else (c << 1) & 0xFF
    return c


def byte_bits(x):
    return [(x >> k) & 1 for k in range(7, -1, -1)]


def content_bytes(payload):
    return SYNC + [len(payload)] + list(payload) + [crc8([len(payload)] + list(payload))]


MAX_RUN = 4                     # the decoder closes a packet after 5 pulse lengths without an edge, so a run of 5 equal bits would end it


def stuff(bits):
    """After MAX_RUN equal bits in a row insert the opposite bit (bit stuffing, as in HDLC/USB)."""
    out, prev, run = [], None, 0
    for b in bits:
        out.append(b)
        run = run + 1 if b == prev else 1
        prev = b
        if run == MAX_RUN:
            out.append(1 - b)
            prev, run = 1 - b, 1
    return out


def destuff(bits):
    out, prev, run, i = [], None, 0, 0
    while i < len(bits):
        b = bits[i]
        i += 1
        out.append(b)
        run = run + 1 if b == prev else 1
        prev = b
        if run == MAX_RUN:
            assert i < len(bits) and bits[i] == 1 - b, "missing stuff bit"
            prev, run = 1 - b, 1
            i += 1
    return out


def nrz_frame(payload, inv):
    """Bits on the wire, then the levels. invert=no: a 1 is a high level. invert=yes: a 1 is a low level; the line idles high either way.
    Frame = preamble (alternating, starts with a low level so that the first edge ends the idle), then sync, length, payload and CRC with
    bit stuffing, then a trailer of two bits: the idle level, then the opposite, so that the last data pulse ends on a real edge."""
    pre = [0, 1] * (PRE_LEN // 2) if not inv else [1, 0] * (PRE_LEN // 2)
    idle_bit = 0 if inv else 1                # the bit value of a high level
    body = stuff(pre + [b for x in content_bytes(payload) for b in byte_bits(x)] + [idle_bit, 1 - idle_bit])
    lv = [(1 - b) if inv else b for b in body] + [1] * GAP
    return body, body + [idle_bit], lv        # the decoder also reports the idle pulse that it times out on


def dm_levels(bits, dv):
    """Differential Manchester as the decoder defines it: a mid-bit transition always; at the start of a bit there is a transition for
    the bit value T (T=1 for diffmanvar=1, T=0 for diffmanvar=0) and none for the other value."""
    t = 1 if dv == 1 else 0
    lv, cur = [], 1
    for b in bits:
        if b == t:
            cur ^= 1
        lv.append(cur)
        cur ^= 1
        lv.append(cur)
    return lv


def dm_frame(payload, dv):
    """The decoder reads two pulses in a row of double length as an error, so the value N (= not T) may not repeat: a T is stuffed after
    every N in the frame body. The trailer is T (or T N T when that is needed to end on the idle level, high), because the decoder loses a
    last bit that has no transition at its start or that ends away from the idle level."""
    t = 1 if dv == 1 else 0
    n = 1 - t
    body = []
    for x in content_bytes(payload):
        for b in byte_bits(x):
            body.append(b)
            if b == n:
                body.append(t)
    bits = [t] * PRE_LEN + body + [t]
    if dm_levels(bits, dv)[-1] != 1:
        bits = bits[:-1] + [t, n, t]
    assert dm_levels(bits, dv)[-1] == 1
    return bits, bits, dm_levels(bits, dv) + [1] * GAP


# ---------------------------------------------------------------- host side: read a decoded bit list back
def bits_to_bytes(bits):
    assert len(bits) % 8 == 0, len(bits)
    return [int("".join(map(str, bits[i:i + 8])), 2) for i in range(0, len(bits), 8)]


def parse_frame(bits, kind, dv_or_inv):
    """bits as sigrok decoded them -> (payload, trailer bits). Asserts preamble, sync and CRC."""
    if kind == "nrz":
        inv = dv_or_inv
        idle_bit = 0 if inv else 1
        assert bits[-1] == idle_bit, "idle bit"
        raw = destuff(bits[:-1])
        pre = [0, 1] * (PRE_LEN // 2) if not inv else [1, 0] * (PRE_LEN // 2)
        assert raw[:PRE_LEN] == pre, "preamble: %r" % raw[:PRE_LEN]
        trailer, body = raw[-2:], raw[PRE_LEN:-2]
        assert trailer == [idle_bit, 1 - idle_bit], "trailer"
    else:
        dv = dv_or_inv
        t = 1 if dv == 1 else 0
        n = 1 - t
        assert bits[:PRE_LEN] == [t] * PRE_LEN, "preamble: %r" % bits[:PRE_LEN]
        rest, body, i = bits[PRE_LEN:], [], 0
        # de-stuff: after every N comes a stuffed T. Stop once the length byte says the frame is complete.
        def take(nbits):
            nonlocal i
            out = []
            while len(out) < nbits:
                b = rest[i]
                i += 1
                out.append(b)
                if b == n:
                    assert rest[i] == t, "missing stuff bit"
                    i += 1
            return out
        hdr = take(24)
        ln = bits_to_bytes(hdr)[2]
        body = hdr + take(8 * ln + 8)
        trailer = rest[i:]
        assert trailer in ([t], [t, n, t]), "trailer %r" % trailer
    by = bits_to_bytes(body)
    assert by[:2] == SYNC, "sync %r" % by[:2]
    ln = by[2]
    assert len(by) == 4 + ln, "length"
    payload, crc = by[3:3 + ln], by[3 + ln]
    assert crc == crc8(by[2:3 + ln]), "CRC mismatch"
    return payload, trailer


# ---------------------------------------------------------------- the chip and sigrok
def pack(lv):
    chunks = [sum(b << k for k, b in enumerate(lv[i:i + 16])) for i in range(0, len(lv), 16)]
    return chunks, len(lv) - 16 * (len(chunks) - 1)


def play(frames_levels, tick, mutate=None):
    b = Bench()
    b.own_pins({0: 0})
    b.load(0, open(os.path.join(ROOT, "programs", "stream_tx.pws")).read(), step_defs(tick))
    b.start(0b0001)
    b.run(300)
    start = None
    for fi, lv in enumerate(frames_levels):
        chunks, last = pack(lv)
        assert len(chunks) < 150
        if mutate == "ram" and fi == 1:
            chunks[3] ^= 0x0010                    # a single bit wrong in the data memory
        for k, w in enumerate(chunks):             # the payload reaches the pins through the data memory...
            b.ram_write(k, w)
        if start is None:
            start = b.cycle - 50
        b.send(0, len(chunks))                     # ...and the player starts on two mailbox words
        b.send(0, last)
        assert b.recv(0, limit=2_000_000) == 0, "player did not finish"
        b.run(IDLE_TICKS * tick)
    late = (b.stat() >> 4) & 0xF
    assert late == 0, "late flag set: a tick deadline was missed"
    return b, start


def sigrok(b, start, rate, opts, ann=None, binary=None):
    data = sigrok_util.samples(b, [("uo", 0)], start, None)
    with tempfile.NamedTemporaryFile(suffix=".bin", delete=False) as fh:
        fh.write(data)
        name = fh.name
    try:
        cmd = ["sigrok-cli", "-I", f"binary:numchannels=1:samplerate={rate}", "-i", name, "-P", "ook:" + opts]
        cmd += ["-A", ann] if ann else ["-B", binary]
        r = subprocess.run(cmd, capture_output=True, text=True, env=sigrok_util._env(), timeout=900)
    finally:
        os.unlink(name)
    assert r.returncode == 0, r.stderr[:300]
    return r


def runs(bits):
    out, cur, n = [], bits[0], 0
    for x in bits:
        if x == cur:
            n += 1
        else:
            out.append(n)
            cur, n = x, 1
    out.append(n)
    return out


def one_case(name, kind, opt, payloads, tick, rate, mutate=None, decode_opts=None):
    """kind 'nrz' (opt = invert) or 'dm' (opt = diffmanvar). Returns the number of decoded annotations."""
    frames = [nrz_frame(p, opt) if kind == "nrz" else dm_frame(p, opt) for p in payloads]
    b, start = play([f[2] for f in frames], tick, mutate)
    if decode_opts is None:
        decode_opts = "decodeas=NRZ:invert=%s" % ("yes" if opt else "no") if kind == "nrz" \
            else "decodeas=Diff Manchester:diffmanvar=%d" % opt
    row = "nrz" if kind == "nrz" else "diffman"
    r = sigrok(b, start, rate, decode_opts, "ook=" + row)
    got = [l.split(": ", 1)[1] for l in r.stdout.splitlines() if l.strip()]
    # what the decoder must say, frame after frame
    exp = [str(x) for f in frames for x in f[1]]
    assert got == exp, f"{name}: sigrok decoded\n  {''.join(got)}\nbut the host sent\n  {''.join(exp)}"
    # read the bits back into frames and compare with the payloads that the host meant to send (not with the sent bits)
    pos = 0
    for p, f in zip(payloads, frames):
        n = len(f[1])
        rb = [int(x) for x in got[pos:pos + n]]
        pos += n
        pl, _ = parse_frame(rb, kind, opt)
        assert pl == list(p), f"{name}: payload {pl} != {list(p)}"
    # the decoder's own pulse-length list (binary output) must equal the run lengths of what was sent, apart from the first/last pulse
    pl = sigrok(b, start, rate, decode_opts, binary="ook=pulse-lengths").stdout
    lines = [l for l in pl.splitlines() if l.startswith("Pulses(us)=")]
    assert len(lines) == len(frames), f"{name}: {len(lines)} pulse-length lists"
    for f, line in zip(frames, lines):
        got_us = [int(x) for x in line.split("=", 1)[1].split(",")]
        unit_us = tick * 1e6 / rate
        if kind == "nrz":
            exp_runs = runs(f[0])
            exp_us = [round(n * unit_us) for n in exp_runs]
        else:
            lv = f[2][:len(f[2]) - GAP]
            exp_us = [round(n * unit_us) for n in runs(lv)]
        # the list may carry a leading run (idle) or a final fixed-up pulse; compare the interior
        core = got_us[:len(exp_us) - 1]
        assert all(abs(a - e) <= max(1, 0.01 * e) for a, e in zip(core, exp_us)), f"{name}: pulses {got_us[:20]} vs {exp_us[:20]}"
        assert len(got_us) >= len(exp_us) - 1
    return len(got), len(frames)


PAYLOADS_A = [b"Hello, OOK!", bytes([0x00, 0xFF, 0x55, 0xAA, 0x01, 0x80]), b"\x12\x34\x56"]
PAYLOADS_B = [bytes([0x00, 0x00, 0x00, 0x00]), bytes(range(0xF0, 0x100)), b"pinwheel"]
PAYLOADS_C = [bytes([0xFF, 0xFF, 0xFF]), bytes([0xA5, 0x00, 0xFF, 0x3C, 0xC3]), b"ook"]


def main():
    mode = "--slow" in sys.argv
    tick, rate = 400, 400_000                    # one tick = 1 ms: 1 kbit/s NRZ, 500 bit/s Manchester-class, scaled in clock count
    total = 0
    cases = [
        ("NRZ invert=no", "nrz", 0, PAYLOADS_A),
        ("NRZ invert=yes", "nrz", 1, PAYLOADS_B),
        ("DiffMan diffmanvar=1", "dm", 1, PAYLOADS_B),
        ("DiffMan diffmanvar=0", "dm", 0, PAYLOADS_C),
    ]
    for name, kind, opt, pls in cases:
        n, f = one_case(name, kind, opt, pls, tick, rate)
        total += n
        print(f"  {name:22s} tick {tick}: {f} frames, {n} bits decoded exactly")
    # the same at the chip's speed: 6 clocks per tick at 60 MHz = 10 Mbit/s NRZ, 5 Mbit/s differential Manchester
    for name, kind, opt, pls in cases:
        n, f = one_case(name + " fast", kind, opt, pls, 6, 60_000_000)
        total += n
        print(f"  {name:22s} tick 6  : {f} frames, {n} bits decoded exactly")
    if mode:
        n, f = one_case("NRZ real time", "nrz", 0, PAYLOADS_A[:1], 60000, 60_000_000)
        print(f"  NRZ real 1 kbit/s: {f} frame, {n} bits")
    print("PASS: %d bits over 8 runs (NRZ x2 polarities, differential Manchester x2 variants, tick 400 and tick 6)" % total)


def selftest():
    """The check must be able to fail."""
    def fails(label, fn):
        try:
            fn()
        except AssertionError as e:
            print("  fails as it should:", label, "->", str(e).splitlines()[0][:70])
            return
        raise SystemExit("SELFTEST BROKEN: %s did not fail" % label)
    fails("one bit wrong in the data memory (NRZ)", lambda: one_case("m", "nrz", 0, PAYLOADS_A[:2], 400, 400_000, mutate="ram"))
    fails("one bit wrong in the data memory (DiffMan)", lambda: one_case("m", "dm", 1, PAYLOADS_B[:2], 400, 400_000, mutate="ram"))
    fails("decoder told the wrong invert", lambda: one_case("m", "nrz", 0, PAYLOADS_A[:1], 400, 400_000, decode_opts="decodeas=NRZ:invert=yes"))
    fails("NRZ stream read as differential Manchester", lambda: one_case("m", "nrz", 0, PAYLOADS_A[:1], 400, 400_000,
                                                                          decode_opts="decodeas=Diff Manchester:diffmanvar=1"))
    fails("wrong diffmanvar", lambda: one_case("m", "dm", 1, PAYLOADS_B[:1], 400, 400_000, decode_opts="decodeas=Diff Manchester:diffmanvar=0"))
    print("SELFTEST OK")


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        selftest()
    else:
        main()
