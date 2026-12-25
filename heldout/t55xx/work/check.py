#!/usr/bin/env python3
"""Held-out check: the Rotor chip sends T55xx write commands (reader -> tag, 125 kHz field on P0) and sigrok's t55xx
decoder must decode exactly the opcode / password / lock / data / address that the host put in the mailbox / data memory.
Expected values are computed here from the integers, never in the firmware.  Run: SIGROK_PREFIX=/tmp/sigrok/root python3 check.py"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "blind"))
from harness import Bench, step_defs   # noqa: E402

CLOCK = 60_000_000          # the chip's clock; the capture is in real time at 60 MHz
TICK = 240                  # clocks per tick = 4 us = half a 125 kHz field cycle (2^24/240 is not an integer: spacing 239..241)


# ---- the payloads (host side): each is a list of bits in the order they go on the wire
def bits_of(v, n):
    return [(v >> (n - 1 - i)) & 1 for i in range(n)]


def write_cmd(addr, data, lock=0, password=None):
    if password is None:
        return bits_of(0b10, 2) + [lock] + bits_of(data, 32) + bits_of(addr, 3)
    return bits_of(0b10, 2) + bits_of(password, 32) + [lock] + bits_of(data, 32) + bits_of(addr, 3)


# config word: safer key 0x5, bit rate RF/32 (2), modulation Manchester (mod1=1 -> bits 15,16 = 01), PSK-CF RF/4 (1),
# AOR 1, max block 6, PWD 1, ST 0, POR delay 1.  Bit i of the 32-bit word counted from the first bit sent (MSB).
def config_word():
    b = [0] * 32
    def put(i, n, v):
        b[i:i + n] = bits_of(v, n)
    put(0, 4, 0x5); put(11, 3, 2); put(15, 2, 1); put(17, 3, 0); put(20, 2, 1)
    put(22, 1, 1); put(24, 3, 6); put(27, 1, 1); put(28, 1, 0); put(31, 1, 1)
    return int("".join(map(str, b)), 2)


COMMANDS = [
    ("reset (opcode 11)", bits_of(0b11, 2)),
    ("write page 1 addr 3, no password", write_cmd(3, 0xDEADBEEF)),
    ("write config addr 0", write_cmd(0, config_word(), lock=0)),
    ("write block addr 7 with password, lock set", write_cmd(7, 0x12345678, lock=1, password=0xA5C3F00D)),
    ("write addr 1 (EM4100 half)", write_cmd(1, 0xFF8_0_93_5A, lock=0)),
]


# ---- what sigrok must print, built from the integers (independent of the firmware and of the decoder source)
def num(bits):
    return int("".join(map(str, bits)), 2)


def expected_lines(bits):
    out = [str(b) for b in bits]
    out.append("Write mode exit")
    n = len(bits)
    out.append("Opcode: %d%d" % (bits[0], bits[1]))
    if n == 2:
        return out
    if n == 70:
        pw, rest = bits[2:34], bits[34:]
        out.append("Password: %X" % num(pw))
        lock, data, addr = rest[0], rest[1:33], num(rest[33:36])
        out.append("Lock: %X" % lock)
        out.append("Data: %X" % num(data))
        out.append("Addr: %X" % addr)
    else:
        lock, data, addr = bits[2], bits[3:35], num(bits[35:38])
        out.append("Lock: %X" % lock)
        out.append("Data: %X" % num(data))
        out.append("Addr: %X" % addr)
    if addr == 0:
        d = data
        out.append("Safer Key: %X" % num(d[0:4]))
        out.append("Data Bit Rate: " + ["RF/8", "RF/16", "RF/32", "RF/40", "RF/50", "RF/64", "RF/100", "RF/128"][num(d[11:14])])
        m1 = num(d[15:17]); m2 = num(d[17:20])
        out.append("Modulation: " + (["Direct", "PSK1", "PSK2", "PSK3", "FSK1", "FSK2", "FSK1a", "FSK2a"][m2] if m1 == 0
                                     else ["Direct", "Manchester", "Biphase", "Reserved"][m1]))
        out.append("PSK-CF: " + ["RF/2", "RF/4", "RF/8", "Reserved"][num(d[20:22])])
        out.append("AOR: %d" % d[22])
        out.append("Max-Block: %d" % num(d[24:27]))
        out.append("PWD: %d" % d[27])
        out.append("ST-sequence terminator: %d" % d[28])
        out.append("POR delay: %d" % d[31])
    if addr == 7:
        out.append("Password: %X" % num(data))
    if addr == 1:
        out.append("EM4100 header")
        for s in (9, 14, 19, 24):
            out.append("%X" % num(data[s:s + 4]))
        out.append("Partial nibble")
    return out


def main():
    src = open(os.path.join(HERE, "firmware.pws")).read()
    b = Bench()
    b.load(0, src, step_defs(TICK))
    b.start(0b0001)
    b.run(400)
    exp = []
    for name, bits in COMMANDS:
        n = len(bits)
        padded = bits + [0] * (-n % 16)
        for i in range(0, len(padded), 16):
            b.ram_write(i // 16, num(padded[i:i + 16]))     # the payload goes in through data memory
        b.send(0, n)                                         # and the length through the mailbox
        for _ in range(200):                                 # wait for the program's "done" word
            b.run(50_000)
            if (b.stat() >> 12) & 1:
                break
        else:
            raise AssertionError("firmware never answered for " + name)
        assert b.recv(0) == 1
        b.run(20_000)                                        # idle (line low) between commands
        exp += expected_lines(bits)
        print("sent:", name, "(%d bits)" % n, flush=True)
    st = b.stat()
    assert (st >> 4) & 1 == 0, "late flag set: the firmware missed a tick (stat=%#x)" % st

    # the pin really is a 4 us-half-period carrier: every edge inside a burst is 239..241 clocks after the one before
    edges = [(c, uo & 1) for c, ui, uo, a, bb, cc in b.trace]
    edges = [(c, v) for (c, v), (_, p) in zip(edges, [(0, -1)] + edges) if v != p]
    gaps = [edges[i + 1][0] - edges[i][0] for i in range(len(edges) - 1)]
    carrier = [g for g in gaps if g < 1000]
    assert carrier and all(239 <= g <= 241 for g in carrier), "carrier half period off: %s" % sorted(set(carrier))[:8]

    lines = b.decode([("uo", 0)], "t55xx", "t55xx=bit_value:write_mode_exit:opcode:lock:data:password:address:bitrate",
                     rate=CLOCK, start=0)
    got = [l.split(": ", 1)[1] for l in lines]
    assert got == exp, "sigrok decoded:\n%s\nexpected:\n%s" % (got, exp)
    print("sigrok decoded %d annotations, all as expected" % len(got))
    print("PASS")


if __name__ == "__main__":
    main()
