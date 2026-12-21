#!/usr/bin/env python3
"""T55xx check: new firmware (firmware.pws) sends T55xx / ATA5577 reader-to-tag write commands on P0, sigrok's `t55xx` decoder
(independent code) must decode exactly the bits, opcode, password, lock, data and address that were sent.

The host builds each command (2-bit opcode only, 38-bit write, 70-bit write with password), writes it to data memory ONE BIT
PER WORD and sends the bit count through the mailbox. The firmware makes the 125 kHz field (one edge per tick = half a carrier
period), stops it for the gaps, and keeps it on for 0 (short) and 1 (long) bursts. Nothing about the expected result is in the
firmware; every expected value below is computed here from the command definition, and the check also verifies on the pins
(edge times, late flag) that the output is on the tick grid.

    cd blind/t55xx && SIGROK_PREFIX=/tmp/sigrok/root python3 check.py            # scaled: tick 28 clocks (fast)
    ... check.py --realtime                                                      # true 125 kHz at 60 MHz (tick 240), slow

Two timing profiles are run, because the decoder and the datasheet disagree on what is measured (see NOTES.md):
  default   gap 24 fc, 0 = 24 fc of carrier, 1 = 56 fc of carrier  (what the decoder's default options measure)
  datasheet gap 14 fc, 0 = 24 fc, 1 = 56 fc from gap start to gap start (the T5577 write timing), decoder options retuned
"""
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
os.environ.setdefault("SIGROK_PREFIX", "/tmp/sigrok/root")
from harness import Bench, step_defs  # noqa: E402

REALTIME = "--realtime" in sys.argv
TICK = 240 if REALTIME else 28           # clocks per tick = half a carrier period
COIL = 125000
RATE = 60_000_000 if REALTIME else TICK * 2 * COIL      # decoder samples/s: one carrier period = 2*TICK samples
TRAIL = 150                              # ticks of carrier after the last gap (the decoder needs > 128)

PROFILES = {
    "default": dict(G=47, ZB=49, OB=113, opts=""),
    "datasheet": dict(G=27, ZB=21, OB=85,
                      opts=":start_gap=8:w_gap=8:w_zero_min=6:w_zero_max=14:w_one_min=36:w_one_max=48"),
}


def bits(value, n):
    return [(value >> (n - 1 - i)) & 1 for i in range(n)]


def command(opcode, pwd=None, lock=None, data=None, addr=None):
    b = bits(opcode, 2)
    if pwd is not None:
        b += bits(pwd, 32)
    if data is not None:
        b += bits(lock, 1) + bits(data, 32) + bits(addr, 3)
    return dict(opcode=opcode, pwd=pwd, lock=lock, data=data, addr=addr, bits=b)


# T5577 config word 0x00148040: the expected bit-rate field is computed from the word below, not assumed
CONFIG = 0x00148040
RUN_A = [
    command(0b10, lock=0, data=0xDEADBEEF, addr=3),               # write block 3
    command(0b10, lock=0, data=CONFIG, addr=0),                   # write the configuration block
    command(0b11, lock=1, data=0x00000000, addr=7),               # page 1, lock, all zeros, block 7
    command(0b10, pwd=0x51243648, lock=1, data=0x0F1E2D3C, addr=5),   # password write (70 bits)
    command(0b00),                                                # opcode only (2 bits, reset)
    command(0b10, lock=0, data=0xFFFFFFFF, addr=6),               # all ones: the longest burst train
]
RUN_B = [
    command(0b10, lock=0, data=0x12345678, addr=1),
    command(0b10, pwd=0xA5C3F00F, lock=0, data=0x80000001, addr=2),
]

BR = ['RF/8', 'RF/16', 'RF/32', 'RF/40', 'RF/50', 'RF/64', 'RF/100', 'RF/128']   # T5577 data-rate table (datasheet)


def run(cmds, prof, mutate=None):
    p = PROFILES[prof]
    defs = dict(step_defs(TICK))
    defs.update(G=p["G"], ZB=p["ZB"] if mutate is None else mutate, OB=p["OB"], TRAIL=TRAIL)
    b = Bench()
    b.own_pins({0: 0})
    b.load(0, open(os.path.join(HERE, "firmware.pws")).read(), defs)
    b.start(0b0001)
    b.run(400 * TICK)                                         # idle carrier before the first command (the decoder measures from the
                                                              # first edge: this pre-roll must be longer than its 63 fc "one" window)
    for c in cmds:
        for i, v in enumerate(c["bits"]):
            b.ram_write(i, v)
        b.send(0, len(c["bits"]))
        n = 0
        while not (b.stat() >> 12) & 1:                        # wait until the firmware reports the command is out
            b.run(50 * TICK)
            n += 1
            assert n < 400, "firmware did not finish the command"
        assert b.recv(0) == 0
        b.run((TRAIL + 40) * TICK)                             # field stays on: trailing carrier, then idle carrier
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


def decode(b, prof):
    spec = f"t55xx:coilfreq={COIL}" + PROFILES[prof]["opts"]
    ann = "t55xx=bit_value:write_mode_exit:opcode:lock:data:password:address"
    lines = b.decode([("uo", 0)], spec, ann, rate=RATE)
    return [ln.split(": ", 1)[1].strip() for ln in lines]


def decode_info(b, prof):
    """The decoder's 'bitrate' row (config fields, EM4100 nibbles, block-7 password): decoded separately because its texts
    ('1', 'F', ...) would be confused with the bit values."""
    spec = f"t55xx:coilfreq={COIL}" + PROFILES[prof]["opts"]
    lines = b.decode([("uo", 0)], spec, "t55xx=bitrate", rate=RATE)
    return [ln.split(": ", 1)[1].strip() for ln in lines]


def parse(texts):
    """Group the decoder's annotations into commands: the bit values up to 'Write mode exit', then its field annotations."""
    cmds, cur, fields = [], [], None
    for t in texts:
        if t in ("0", "1"):
            cur.append(int(t))
        elif t == "Write mode exit":
            fields = dict(bits=cur, extra=[])
            cmds.append(fields)
            cur = []
        elif fields is not None:
            m = re.fullmatch(r"(Opcode|Lock|Data|Password|Addr): ([0-9A-F]+)", t)
            assert m, f"unexpected annotation {t!r}"
            fields[m.group(1)] = m.group(2)
    return cmds


def expect_fields(c):
    f = dict(Opcode="%d%d" % (c["opcode"] >> 1, c["opcode"] & 1))
    if c["pwd"] is not None:
        f["Password"] = "%X" % c["pwd"]
    if c["data"] is not None:
        f["Lock"] = "%X" % c["lock"]
        f["Data"] = "%X" % c["data"]
        f["Addr"] = "%X" % c["addr"]
    return f


def compare(cmds, got, label):
    assert len(got) == len(cmds), f"{label}: sigrok saw {len(got)} commands, {len(cmds)} were sent"
    for n, (c, g) in enumerate(zip(cmds, got)):
        assert g["bits"] == c["bits"], f"{label} cmd {n}: bits {g['bits']} != sent {c['bits']}"
        for k, v in expect_fields(c).items():
            assert g.get(k) == v, f"{label} cmd {n}: {k} decoded {g.get(k)} != sent {v}"
        have = {k for k in ("Opcode", "Password", "Lock", "Data", "Addr") if k in g}
        assert have == set(expect_fields(c)), f"{label} cmd {n}: fields {have} vs {set(expect_fields(c))}"
        print(f"  {label} cmd {n}: {len(c['bits']):2d} bits  " + "  ".join(f"{k}={v}" for k, v in expect_fields(c).items()))


if __name__ == "__main__":
    total = 0
    runs = [("default", RUN_A)] if REALTIME else [("default", RUN_A), ("datasheet", RUN_B)]
    if REALTIME:
        runs = [("default", [RUN_A[0]])]
    for prof, cmds in runs:
        b = run(cmds, prof)
        edge_grid(b)
        got = parse(decode(b, prof))
        print(f"profile {prof}: {len(cmds)} commands, {sum(len(c['bits']) for c in cmds)} bits, "
              f"{b.cycle} clocks; sigrok decoded {len(got)} commands")
        compare(cmds, got, prof)
        info = decode_info(b, prof)
        for c in cmds:      # block 0 = configuration: the decoder names the data rate and modulation; block 7 = password
            if c["data"] is not None and c["addr"] == 0:
                br = BR[(c["data"] >> (31 - 13)) & 7]
                assert "Data Bit Rate: " + br in info, f"bit rate {br} not reported: {info}"
                print(f"  config block {c['data']:08X}: sigrok reports Data Bit Rate {br} (expected from the word)")
            if c["data"] is not None and c["addr"] == 7 and c["pwd"] is None:
                assert "Password: %X" % c["data"] in info
        total += len(cmds)
    if not REALTIME:
        # negative control: a 0 burst of 60 ticks (30 fc is the limit of the decoder's zero window, 30 -> 31 fc is out): every 0 bit is lost
        b = run([RUN_B[0]], "default", mutate=64)
        got = parse(decode(b, "default"))
        assert not got or got[0]["bits"] != RUN_B[0]["bits"], "negative control: a broken zero burst still decoded as sent"
        print("negative control: zero bursts of 32 fc (outside the decoder's window) are not decoded as sent:",
              f"{len(got[0]['bits']) if got else 0} bits seen of {len(RUN_B[0]['bits'])}")
    print(f"PASS: {total} T55xx commands decoded by sigrok t55xx exactly as sent (new firmware, {TICK}-clock tick)")
