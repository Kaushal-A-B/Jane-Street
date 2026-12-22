#!/usr/bin/env python3
"""EM4305 check: new firmware (firmware.pws) sends EM4205/EM4305 reader-to-tag commands on P0 (the 125 kHz field itself, with
write gaps where it stops); sigrok's `em4305` decoder (independent code) must decode exactly the bits, command, address, data
bytes, password and parities that were sent.

The host builds each frame (leading 0, 3-bit command + parity, 4-bit address LSB first + two 0 bits + parity, four data bytes with
row parity, column-parity byte, stop 0), writes it to data memory ONE BIT PER WORD and sends the bit count through the mailbox.
The firmware knows nothing of commands; it plays: first field stop, then per bit a carrier burst (short = 0, long = 1) and a write
gap. Every expected value is computed here, from the frame definition.

    cd blind/em4305 && SIGROK_PREFIX=/tmp/sigrok/root python3 check.py            # scaled: tick 28 clocks (fast)
    ... check.py --realtime                                                       # true 125 kHz at 60 MHz (tick 240), slow

Decoder facts used (pd.py): a field stop > 40 fc starts a frame; a gap is > 12 fc of silence; the carrier time between two gaps is
a 0 if 15..27 fc, a 1 if > 32 fc (floor(T/32) ones, and an extra 0 is appended if the gap itself is 15..27 fc, so gaps must be
12..15 fc); 300 fc of uninterrupted carrier ends the frame, which is decoded only if it is 50 bits (Login/Disable/...) or 57 bits.
Bytes are decoded MSB first, the least significant byte of a 32-bit word first, the address LSB first.
"""
import collections
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
os.environ.setdefault("SIGROK_PREFIX", "/tmp/sigrok/root")
from harness import Bench, step_defs  # noqa: E402

REALTIME = "--realtime" in sys.argv
TICK = 240 if REALTIME else 28           # clocks per tick = half a carrier period
COIL = 125000
RATE = 60_000_000 if REALTIME else TICK * 2 * COIL      # decoder samples/s: one carrier period = 2*TICK samples
TAIL = 700                               # ticks of carrier after the last gap (decoder needs > 600 = 300 fc to end the frame)

# assemble-time constants (ticks; 1 fc = 2 ticks).  burst of m ticks = (m-1) ticks between first and last edge.
PROFILES = {
    "A": dict(SG=100, GPL=28, ZB=41, OB=81),    # field stop 50 fc, gap 14 fc, 0 = 20 fc of carrier, 1 = 40 fc
    "B": dict(SG=90, GPL=26, ZB=49, OB=71),     # field stop 45 fc, gap 13 fc, 0 = 24 fc, 1 = 35 fc
}
CMD = dict(login=1, write=2, read=4, disable=5, protect=6)
NAMES = {1: "Login", 2: "Write word", 4: "Read word", 5: "Disable", 6: "Protect"}


def par(bits):
    return sum(bits) & 1


def bits_msb(v, n):
    return [(v >> (n - 1 - i)) & 1 for i in range(n)]


def frame(cmd, addr=None, word=None):
    """cmd: 3-bit command; write-type frames carry addr + word (57 bits), login-type frames carry word only (50 bits),
    a frame with addr and no word is a read (12 bits, which the decoder does not decode into fields)."""
    c = bits_msb(cmd, 3)
    b = [0] + c + [par(c)]
    if addr is not None:
        a = [(addr >> i) & 1 for i in range(4)] + [0, 0]          # LSB first, then two zero bits
        b += a + [par(a)]
    if word is not None:
        by = [(word >> (8 * i)) & 0xFF for i in range(4)]            # least significant byte first
        for v in by:
            bb = bits_msb(v, 8)
            b += bb + [par(bb)]
        b += bits_msb(by[0] ^ by[1] ^ by[2] ^ by[3], 8) + [0]        # column parity byte, stop bit 0
    return dict(cmd=cmd, addr=addr, word=word, bits=b)


BR = {0: "RF/8", 1: "RF/16", 3: "RF/32", 4: "RF/40", 7: "RF/64"}
ENC = {1: "Manchester", 2: "Bi-phase"}


def expect(f):
    """The annotations the decoder must emit after 'Write mode exit', as a multiset, computed from the frame definition."""
    c = f["cmd"]
    if f["word"] is None:
        return collections.Counter()
    e = collections.Counter()
    e["Logic zero"] += 1
    e["Command"] += 1
    e[NAMES[c]] += 1
    e["Row parity OK"] += 1 + (1 if f["addr"] is not None else 0) + 4
    e["Column parity OK"] += 1
    e["Stop bit"] += 1
    e["Data"] += 1 if f["addr"] is not None else 0
    e["Password" if f["addr"] is None else "Address"] += 1
    for i in range(4):
        e["Data: %X" % ((f["word"] >> (8 * i)) & 0xFF)] += 1
    if f["addr"] is not None:
        e["Addr: %d" % f["addr"]] += 1
        e["Zero bits"] += 1
        if f["addr"] == 2:
            e["Write password: %X" % f["word"]] += 1
        if f["addr"] == 4:                                           # configuration word: decoder's field layout
            s, w = f["bits"], f["word"]
            lo = w & 0xFF
            e["Data rate: " + BR[(lo >> 3) & 7]] += 1
            e["Encoder: " + ENC[((lo >> 1) & 1) | ((lo & 1) << 1)]] += 1
            # the rest of the layout is read from the transmitted stream positions (idx = 12 + offset), not from the word
            e["Zero bits"] += 4
            e["Delayed on: No delay"] += 1
            e["Last default read word: %d" % ((s[27] << 3) | (s[28] << 2) | (s[30] << 1) | s[31])] += 1
            e["Read login: %d" % s[32]] += 1
            e["Write login: %d" % s[34]] += 1
            e["Disable: %d" % s[37]] += 1
            e["Reader talk first: %d" % s[39]] += 1
            e["Pigeon mode: %d" % s[41]] += 1
            e["Reserved"] += 1
    else:
        if c == 1:
            e["Login password: %X" % f["word"]] += 1
    return +e


RUN_A = [
    frame(CMD["write"], 3, 0xDEADBEEF),
    frame(CMD["login"], None, 0x12345678),
    frame(CMD["write"], 4, 0x0004403A),              # configuration word
    frame(CMD["write"], 2, 0xA5C3F00F),              # write the password word
    frame(CMD["login"], None, 0x00000000),
    frame(CMD["write"], 15, 0xFFFFFFFF),             # all ones: the longest carrier trains
    frame(CMD["read"], 9),                           # 12 bits: no fields decoded, bits only
    frame(CMD["disable"], None, 0xCAFE0001),
    frame(CMD["protect"], 7, 0x80000001),
]
RUN_B = [
    frame(CMD["write"], 1, 0x0F1E2D3C),
    frame(CMD["login"], None, 0xFEDCBA98),
    frame(CMD["write"], 12, 0x01020408),
]


def run(cmds, prof, mutate=None, flip=None):
    defs = dict(step_defs(TICK))
    defs.update(PROFILES[prof])
    if mutate:
        defs.update(mutate)
    b = Bench()
    b.own_pins({0: 0})
    b.load(0, open(os.path.join(HERE, "firmware.pws")).read(), defs)
    b.start(0b0001)
    b.run(900 * TICK)                         # idle carrier first (> 300 fc, so the decoder is out of any start-up state)
    for k, c in enumerate(cmds):
        bits = list(c["bits"])
        if flip is not None and flip[0] == k:
            bits[flip[1]] ^= 1                # negative control: corrupt one transmitted bit, parity left as it was
        for i, v in enumerate(bits):
            b.ram_write(i, v)
        b.send(0, len(bits))
        n = 0
        while not (b.stat() >> 12) & 1:       # the firmware reports the frame is out
            b.run(50 * TICK)
            n += 1
            assert n < 600, "firmware did not finish the command"
        assert b.recv(0) == 0
        b.run(TAIL * TICK)                    # field stays on (the tag would answer here)
    assert (b.stat() >> 4) & 0xF == 0, "late flag set"
    return b


def edge_grid(b):
    """Every edge of P0 must be a whole number of ticks (+-1 clock) after the previous edge."""
    edges, last = [], None
    for rec in b.trace:
        v = rec[2] & 1
        if last is not None and v != last:
            edges.append(rec[0])
        last = v
    assert len(edges) > 100
    for e0, e1 in zip(edges, edges[1:]):
        k = round((e1 - e0) / TICK)
        assert k >= 1 and abs((e1 - e0) - k * TICK) <= 1, f"edge spacing {e1 - e0} is not a multiple of the tick {TICK}"
    return edges


def decode(b):
    spec = f"em4305:coilfreq={COIL}"
    ann = "em4305=bit_value:first_field_stop:write_gap:write_mode_exit:bit:opcode:lock:data:password:address:bitrate"
    lines = b.decode([("uo", 0)], spec, ann, rate=RATE)
    return [ln.split(": ", 1)[1].strip() for ln in lines]


def parse(texts):
    """Frames: bit values after 'First field stop' up to 'Write mode exit'; then the field annotations up to the next stop."""
    frames, cur, fields = [], None, None
    for t in texts:
        if t == "First field stop":
            cur, fields = [], None
        elif t == "Write mode exit":
            fields = collections.Counter()
            frames.append(dict(bits=cur or [], fields=fields))
            cur = None
        elif cur is not None and t in ("0", "1"):
            cur.append(int(t))
        elif fields is not None:
            fields[t] += 1
        elif cur is not None:
            raise AssertionError(f"unexpected annotation inside a frame: {t!r}")
    return frames


def compare(cmds, got, label):
    got = [g for g in got if g["bits"]]                           # an empty frame would be a decoder start-up artefact
    assert len(got) == len(cmds), f"{label}: sigrok saw {len(got)} frames, {len(cmds)} were sent"
    for n, (c, g) in enumerate(zip(cmds, got)):
        assert g["bits"] == c["bits"], f"{label} frame {n}: bits {g['bits']} != sent {c['bits']}"
        e = expect(c)
        assert g["fields"] == e, f"{label} frame {n}: fields differ\n  missing {dict(e - g['fields'])}\n  extra {dict(g['fields'] - e)}"
        what = NAMES[c["cmd"]] + ("" if c["addr"] is None else " addr %d" % c["addr"]) + ("" if c["word"] is None else " %08X" % c["word"])
        print(f"  {label} frame {n}: {len(c['bits']):2d} bits  {what}  ({sum(e.values())} annotations match)")


if __name__ == "__main__":
    total = 0
    runs = [("A", [RUN_A[0]])] if REALTIME else [("A", RUN_A), ("B", RUN_B)]
    for prof, cmds in runs:
        b = run(cmds, prof)
        edge_grid(b)
        got = parse(decode(b))
        print(f"profile {prof} {PROFILES[prof]}: {len(cmds)} frames, {sum(len(c['bits']) for c in cmds)} bits, "
              f"{b.cycle} clocks; sigrok decoded {len(got)} frames")
        compare(cmds, got, prof)
        total += len(cmds)
    if not REALTIME:
        # negative control 1: one data bit (bit 15) flipped on the wire, parity bits untouched: sigrok must see the bit and flag the parity
        c = RUN_B[0]
        b = run([c], "B", flip=(0, 15))
        g = [x for x in parse(decode(b)) if x["bits"]][0]
        assert g["bits"] == [x ^ (i == 15) for i, x in enumerate(c["bits"])], "the flipped bit was not seen as flipped"
        assert g["fields"]["Row parity failed"] == 1 and g["fields"]["Column parity failed"] == 1, g["fields"]
        print("negative control 1: a bit flipped on the pins is decoded as flipped; sigrok reports Row and Column parity failed")
        # negative control 2: a write gap of 10 fc (< 12 fc) is no gap for the decoder: nothing is decoded as sent
        b = run([c], "B", mutate=dict(GPL=20))
        g = [x for x in parse(decode(b)) if x["bits"]]
        assert not g or g[0]["bits"] != c["bits"], "negative control 2: a 10 fc gap still decoded as sent"
        print("negative control 2: gaps of 10 fc are not decoded as sent:", f"{len(g[0]['bits']) if g else 0} bits seen of {len(c['bits'])}")
    print(f"PASS: {total} EM4305 frames decoded by sigrok em4305 exactly as sent (new firmware, {TICK}-clock tick)")
