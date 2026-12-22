#!/usr/bin/env python3
"""Renesas/Hitachi AUD trace port (AUDCK, nAUDSYNC, AUDATA[3:0]) from Pinwheel firmware, decoded by sigrok's `aud` decoder.

Run:  cd /srv/asic-comp/blind/aud && SIGROK_PREFIX=/tmp/sigrok/root python3 check.py [--fw FILE] [--tick N] [--selftest]

Firmware: firmware.pws (new). The host sends, per message, three mailbox words: command nibble + number of data nibbles, then the
32-bit value in two halves. The firmware clocks them out on AUDCK / nAUDSYNC / AUDATA. It does not know what the commands mean.

What this file does (expected values are computed here, never in the firmware):
  * the script is a list of ABSOLUTE branch-destination addresses. The host does what a trace unit does: it sends only the low
    nibbles that differ from the previous address (1, 2, 4 or 8 nibbles, command nibble 0x8..0xB), idle code 0x3 between and at the end.
    sigrok must decode exactly the absolute addresses, as '0x%08X', in order, with the sample positions of the command edges;
  * negative cases the decoder must ignore: a shift cut short (cmd 0xB, 3 nibbles), an undefined command (0x5 with data), idle codes;
    the address after them must still be relative to the last complete one (the decoder keeps the last annotated address);
  * independently of sigrok, a pin monitor in this file samples the bus at each AUDCK rising edge (including the exact clock cycle) and
    must see exactly the nibble/SYNC stream the script implies, and AUDCK must keep a constant half period within a message.
"""
import os
import random
import re
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
os.environ.setdefault("SIGROK_PREFIX", "/tmp/sigrok/root")
from harness import Bench, step_defs  # noqa: E402
import sigrok_util  # noqa: E402

TICK = 32                                # clocks per half AUDCK period (the smallest the certifier proves)
# wiring: P0 AUDCK, P1 nAUDSYNC, P2..P5 AUDATA0..AUDATA3
CK, SY, D0 = 0, 1, 2
# sigrok channel order in the capture file -> decoder channels audck, naudsync, audata3, audata2, audata1, audata0
CAPTURE = [("uo", 0), ("uo", 1), ("uo", 5), ("uo", 4), ("uo", 3), ("uo", 2)]
SPEC = "aud:audck=0:naudsync=1:audata3=2:audata2=3:audata1=4:audata0=5"

CMD_FOR_N = {1: 0x8, 2: 0x9, 4: 0xA, 8: 0xB}      # AUD address-length commands (1, 2, 4, 8 nibbles follow)
IDLE = 0x3


def script():
    """List of ('addr', absolute) | ('raw', cmd, count, value) | ('idle',). Written from the protocol, not from the firmware."""
    s = []
    rnd = random.Random(2027)
    addrs = [0x8C001000,                  # first: all 8 nibbles differ from the reset value 0
             0x8C001004, 0x8C001004,       # one nibble; and the same address again
             0x8C001010,                   # two nibbles
             0x8C00F234,                   # four nibbles
             0x8C0AF234 ^ 0x000F0000,      # nibble 4 changes: needs all eight
             0x00000000, 0xFFFFFFFF, 0xFFFFFF0F,
             0xA5A5A5A5, 0xA5A5A5A4, 0xA5A5A5B4]
    for a in addrs[:9]:
        s.append(("addr", a))
        s.append(("idle",))
    s.append(("raw", 0xB, 3, 0x00123456))   # shift cut short: the decoder must not announce it
    s.append(("idle",))
    s.append(("raw", 0x5, 2, 0x000000AB))   # undefined command nibble with data behind it
    s.append(("addr", addrs[9]))            # still relative to the last announced address
    s.append(("idle",))
    s.append(("addr", addrs[10]))
    s.append(("addr", addrs[11]))           # back to back, no idle between
    last = addrs[11]
    for _ in range(14):
        # random walk: change a random number of low nibbles
        k = rnd.choice((1, 2, 4, 8))
        last = (last & ~((1 << (4 * k)) - 1) & 0xFFFFFFFF) | rnd.getrandbits(4 * k)
        s.append(("addr", last))
        if rnd.random() < 0.4:
            s.append(("idle",))
    s.append(("idle",))                     # flush: the decoder only announces an address at the next SYNC-high edge
    return s


def encode(script_):
    """-> (messages, expected_annotations, expected_nibble_stream)
    messages: (cmd, count, value) one per mailbox triple. stream: (sync, nibble) per AUDCK rising edge."""
    msgs, ann, stream = [], [], []
    prev = 0                                # the decoder starts from 0
    for item in script_:
        if item[0] == "idle":
            cmd, n, val = IDLE, 0, 0
        elif item[0] == "raw":
            _, cmd, n, val = item
        else:
            a = item[1]
            diff = a ^ prev
            n = next(k for k in (1, 2, 4, 8) if diff >> (4 * k) == 0)
            cmd, val = CMD_FOR_N[n], a & ((1 << (4 * n)) - 1) if n < 8 else a
            ann.append("0x%08X" % a)
            prev = a
        msgs.append((cmd, n, val))
        stream.append((1, cmd))
        stream += [(0, (val >> (4 * i)) & 15) for i in range(n)]
    return msgs, ann, stream


def run_chip(fw, msgs, tick):
    b = Bench()
    b.own_pins({0: 0, 1: 0, 2: 0, 3: 0, 4: 0, 5: 0})
    b.load(0, open(fw).read(), step_defs(tick))
    b.start(0b0001)
    b.run(300)
    start = b.cycle
    for cmd, n, val in msgs:
        b.send(0, cmd | (n << 4))
        b.send(0, val & 0xFFFF)
        b.send(0, (val >> 16) & 0xFFFF)
        assert b.recv(0, limit=2_000_000) == 0, "firmware did not finish a message"
        b.run(3 * tick)
    b.run(8 * tick)
    assert (b.stat() >> 4) & 0xF == 0, "late flag set: a tick deadline was missed"
    return b, start


def monitor(b, start):
    """Independent pin monitor from the recorded trace: at every AUDCK rising edge note (cycle, sync, nibble). Also checks that
    AUDCK is a clean square wave (constant half period) while a message runs, and that the bus is stable around the rising edge."""
    tr = [t for t in b.trace if t[0] >= start]
    prev = None
    edges = []
    for cyc, ui, uo, uio_in, uio_out, oe in tr:
        ck = uo & 1
        if prev is not None and prev[1] == 0 and ck == 1:
            edges.append((cyc, (uo >> SY) & 1, (uo >> D0) & 15, prev[2]))
        prev = (cyc, ck, uo)
    # bus stable: the value one trace record before the edge (clock low, same record sequence) equals the value at the edge
    out = []
    for cyc, sy, nib, uo_before in edges:
        assert (uo_before >> SY) & 1 == sy and (uo_before >> D0) & 15 == nib, "SYNC/AUDATA changed together with the rising edge of AUDCK"
        out.append((cyc, sy, nib))
    return out


def sigrok(b, start, rate):
    data = sigrok_util.samples(b, CAPTURE, start, None)
    with tempfile.NamedTemporaryFile(suffix=".bin", delete=False) as fh:
        fh.write(data)
        name = fh.name
    try:
        cmd = ["sigrok-cli", "-I", f"binary:numchannels=6:samplerate={rate}", "-i", name, "-P", SPEC, "-A", "aud",
               "--protocol-decoder-samplenum"]
        r = subprocess.run(cmd, capture_output=True, text=True, env=sigrok_util._env(), timeout=900)
    finally:
        os.unlink(name)
    assert r.returncode == 0, r.stderr[:300]
    res = []
    for l in r.stdout.splitlines():
        m = re.match(r"(\d+)-(\d+) aud-\d+: (.*)$", l)
        assert m, "unparsed sigrok line %r" % l
        res.append((int(m.group(1)), int(m.group(2)), m.group(3)))
    return res


def main():
    fw = os.path.join(HERE, "firmware.pws")
    tick = TICK
    a = sys.argv[1:]
    if "--fw" in a:
        fw = a[a.index("--fw") + 1]
    if "--tick" in a:
        tick = int(a[a.index("--tick") + 1])
    sc = script()
    msgs, exp_ann, exp_stream = encode(sc)
    b, start = run_chip(fw, msgs, tick)
    rate = 60_000_000                                     # one sample per chip clock, real time at 60 MHz
    # --- 1. the pins, without sigrok
    mon = monitor(b, start)
    got_stream = [(sy, nib) for _, sy, nib in mon]
    assert got_stream == exp_stream, "pin monitor: nibble stream differs\n got %r\n exp %r" % (got_stream[:20], exp_stream[:20])
    gaps = [mon[i + 1][0] - mon[i][0] for i in range(len(mon) - 1)]
    inside = [g for g in gaps if g < 4 * tick]
    assert inside and all(g == 2 * tick for g in inside), "AUDCK period is not constant inside a message: %r" % sorted(set(inside))
    # --- 2. sigrok
    res = sigrok(b, start, rate)
    got = [t for _, _, t in res]
    assert got == exp_ann, "sigrok aud: expected %d addresses, decoded %d\n exp %r\n got %r" % (len(exp_ann), len(got), exp_ann, got)
    # positions: an annotation starts at the rising AUDCK edge of its command nibble, and ends at the next SYNC-high edge
    cmd_edges = [(c - start, sy, nib) for c, sy, nib in mon]
    idx = 0
    starts = []
    for i, (c, sy, nib) in enumerate(cmd_edges):
        if sy == 1 and nib in (0x8, 0x9, 0xA, 0xB):
            nxt = next(k for k in range(i + 1, len(cmd_edges)) if cmd_edges[k][1] == 1)
            n = {8: 1, 9: 2, 0xA: 4, 0xB: 8}[nib]
            if nxt - i - 1 == n:                          # a complete shift
                starts.append((c, cmd_edges[nxt][0]))
    assert len(starts) == len(res)
    for (ss, es), (s2, e2, t) in zip(starts, res):
        assert (ss, es) == (s2, e2), "annotation %s spans %d-%d, expected %d-%d" % (t, s2, e2, ss, es)
    n_alt = sum(1 for m in msgs if m[1] == 0)
    print("messages %d (addresses %d, idle %d, ignored %d), AUDCK edges %d, annotations %d, clocks %d, tick %d"
          % (len(msgs), len(exp_ann), n_alt, len(msgs) - len(exp_ann) - n_alt, len(mon), len(res), b.cycle, tick))
    print("PASS")


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        # run the check against mutated copies of the firmware; each must fail
        src = open(os.path.join(HERE, "firmware.pws")).read()
        muts = {
            "first nibble sent high nibble first": src.replace("        csrw r5, TOUT\n        shri r2, 4\n", "        csrw r5, TOUT\n        shli r2, 4\n"),
            "SYNC low on the command": src.replace("        ori  r5, 2\n", "        ori  r5, 0\n"),
            "no carry from the high word": src.replace("        shli r0, 12\n", "        shli r0, 11\n"),
        }
        for name, s in muts.items():
            assert s != src, name
            p = os.path.join(tempfile.gettempdir(), "aud_mut.pws")
            open(p, "w").write(s)
            r = subprocess.run([sys.executable, __file__, "--fw", p], capture_output=True, text=True)
            print("mutant %-40s -> %s" % (name, "FAILS (good)" if r.returncode else "PASSES (bad!)"))
            assert r.returncode, name
        print("selftest ok")
    else:
        main()
