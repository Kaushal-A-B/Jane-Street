#!/usr/bin/env python3
"""rc_encode (PT2262 / HX2262 / SC5262 remote-control encoder) check: new firmware.pws builds each frame (12 trits, four pulses per
trit, sync gap) from a 2-word payload in the mailbox; sigrok's `rc_encode` decoder (independent code) must decode exactly the trits
that were sent, and, with the decoder's `remote=maplin_l95ar` option, the address switches and the button.

    cd blind/rc_encode && SIGROK_PREFIX=/tmp/sigrok/root python3 check.py             # tick = 96 clocks (fast)
    ... check.py --realtime                                                          # T = 350 us at 60 MHz (21000 clocks), slow

Payload words (see the header of firmware.pws): word 0 = trits 0..5, word 1 = trits 6..11, two bits per trit (0 = '0', 1 = '1',
2 = 'f'), trit 0 in the low bits; word 2 = number of repeats. The trits are given here as strings like "01f1f0ff0101".
All expected values are computed below from those strings; the firmware knows nothing about them.
"""
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
os.environ.setdefault("SIGROK_PREFIX", "/tmp/sigrok/root")
from harness import Bench, step_defs, ROOT  # noqa: E402

REALTIME = "--realtime" in sys.argv
TICK = 21000 if REALTIME else int(os.environ.get("RC_TICK", 96))            # one tick = one oscillator period T of the encoder (21000 clocks = 350 us at 60 MHz)
RATE = 60_000_000 if REALTIME else round(TICK / 350e-6)   # decoder samples per second: the scenario in which a tick is 350 us
FRAME_TICKS = 12 * 8 + 32                    # 12 trits x 8 T, sync gap of 32 T
CODE = {"0": 0, "1": 1, "f": 2}


def words(trits):
    assert len(trits) == 12 and set(trits) <= set("01f")
    w = [0, 0]
    for i, t in enumerate(trits):
        w[i // 6] |= CODE[t] << (2 * (i % 6))
    return w


def run(payloads, repeat):
    """Send each payload (a trit string) `repeat` times through the mailbox, return the bench."""
    b = Bench()
    b.own_pins({0: 0})
    b.load(0, open(os.path.join(HERE, "firmware.pws")).read(), step_defs(TICK))
    b.start(0b0001)
    b.run(300)
    for p in payloads:
        w0, w1 = words(p)
        b.send(0, w0)
        b.send(0, w1)
        b.send(0, repeat)
        b.run(repeat * FRAME_TICKS * TICK + 20 * TICK)
        assert b.recv(0) == 0, "firmware did not report the end of the transmission"
        b.run(4 * TICK)
    assert (b.stat() >> 4) & 0xF == 0, "late flag set"
    # every edge of P0 must sit on the tick grid: the spacing is a whole number of ticks (+- 1 clock)
    edges, last = [], b.trace[0][2] & 1
    for rec in b.trace:
        if (rec[2] & 1) != last:
            edges.append(rec[0])
            last = rec[2] & 1
    widths = set()
    for e0, e1 in zip(edges, edges[1:]):
        if e1 - e0 > 40 * TICK:          # the line idles low between two transmissions: not part of a frame
            continue
        k = round((e1 - e0) / TICK)
        widths.add(k)
        assert k >= 1 and abs((e1 - e0) - k * TICK) <= max(1, k * TICK // 1000), f"edge spacing {e1 - e0} not a multiple of the tick {TICK}"
    # and the pulse widths are exactly 1 or 3 ticks (data) or 31 (sync gap), never anything else
    assert widths <= {1, 3, 31}, f"unexpected pulse widths {sorted(widths)}"
    return b


def decode(b, opt=""):
    spec = "rc_encode" + (":" + opt if opt else "")
    lines = b.decode([("uo", 0)], spec, "rc_encode=bit-0:bit-1:bit-f:bit-U:bit-sync:pin:code-word-addr:code-word-data", rate=RATE)
    out = []
    for ln in lines:
        m = re.match(r"^rc_encode-(\d+): (.*)$", ln.strip())
        assert m, f"unparsed sigrok line {ln!r}"
        out.append((0, 0, m.group(2)))
    return out


def trits_of(ann):
    """Bit annotations ('0', '1', 'f', 'U') and sync markers in order, from the decoder's lines."""
    return [t for _, _, t in ann if t in ("0", "1", "f", "U", "Sync")]


def expected_stream(payloads, repeat):
    out = []
    for p in payloads:
        for _ in range(repeat):
            out += list(p) + ["Sync"]
    return out


def maplin_expect(trits):
    """What the decoder's maplin_l95ar model says (its source, pd.py decode_model): address pin k 'on' when trit k is '0';
    button A/B/C/D when trit 11 is '0' and trit 6 / 7 / 9 / 8 is '0'."""
    addr = "Addr" + "".join(" %d:%s" % (i + 1, "on" if trits[i] == "0" else "off") for i in range(6))
    btn = "Button"
    if trits[6] == "0" and trits[11] == "0":
        btn += " A ON/OFF"
    elif trits[7] == "0" and trits[11] == "0":
        btn += " B ON/OFF"
    elif trits[9] == "0" and trits[11] == "0":
        btn += " C ON/OFF"
    elif trits[8] == "0" and trits[11] == "0":
        btn += " D ON/OFF"
    else:
        btn += " Unknown"
    return addr, btn


def check_plain(payloads, repeat, label):
    b = run(payloads, repeat)
    got = trits_of(decode(b))
    want = expected_stream(payloads, repeat)
    print(f"{label}: sent {payloads} x{repeat}; sigrok decoded {len(got)} items ({got.count('Sync')} sync)")
    assert "U" not in got, "sigrok found an undecodable bit"
    assert got == want, f"sigrok {''.join(g if g != 'Sync' else '|' for g in got)} != sent {''.join(g if g != 'Sync' else '|' for g in want)}"
    return len(payloads) * repeat


def check_maplin(payloads, repeat, label):
    b = run(payloads, repeat)
    ann = decode(b, "remote=maplin_l95ar")
    assert trits_of(ann) == expected_stream(payloads, repeat), "bit stream differs with the maplin option"
    addrs = [t for _, _, t in ann if t.startswith("Addr")]
    btns = [t for _, _, t in ann if t.startswith("Button")]
    want_a, want_b = [], []
    for p in payloads:
        a, bt = maplin_expect(p)
        want_a += [a] * repeat
        want_b += [bt] * repeat
    print(f"{label}: {addrs[0]} / {btns[0]} ...")
    assert addrs == want_a, f"address words {addrs} != {want_a}"
    assert btns == want_b, f"button words {btns} != {want_b}"
    return len(payloads) * repeat


if __name__ == "__main__":
    n = 0
    if REALTIME:
        n += check_plain(["01f1f0ff0101"], 1, "realtime T=350us")
    else:
        # run 1: different 12-trit words with all three symbols, each repeated 4 times as a held key does
        n += check_plain(["01f1f0ff0101", "ffffffffffff", "000000000000", "111111111111", "1f0f1f0f1f0f"], 4, "run 1")
        # run 2: another set, one frame each (back to back words)
        n += check_plain(["0ff1ff011f00", "f0f0f0f0f0f0", "10101010101f"], 1, "run 2")
        # run 3: the decoder's Maplin L95AR model: six address switches, then the button (A6..A11 with floating unused pins)
        n += check_maplin(["01001f" + "0ffff0", "ffffff" + "f0fff0", "0f0f0f" + "fff0f0", "1010f0" + "ff0ff0", "000000" + "ffffff"], 2, "run 3 (maplin: buttons A, B, C, D, none)")
        # negative control: the comparison must notice a wrong payload (one trit flipped in what is sent, not in what is expected)
        b = run(["01f1f0ff0101"], 1)
        got = trits_of(decode(b))
        assert got != expected_stream(["01f1f0ff0100"], 1), "negative control: a wrong expectation was accepted"
        print("negative control: a different expected word is rejected by the comparison")
    print(f"PASS: {n} rc_encode frames decoded by sigrok exactly as sent (new firmware.pws, trits from the mailbox)")
