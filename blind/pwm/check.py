#!/usr/bin/env python3
"""pwm (sigrok pulse-width modulation decoder) check: new firmware.pws plays a table of (period, high) pairs from data memory as
back-to-back PWM periods on P0; sigrok's `pwm` decoder (independent code) must report exactly the duty cycle and the period of
every period of the table, in both polarities.

    cd blind/pwm && SIGROK_PREFIX=/tmp/sigrok/root python3 check.py             # tick = 48 clocks (fast), 1 tick = 10 us in the scenario
    ... check.py --realtime                                                     # tick = 600 clocks at 60 MHz = 10 us, real time

The table (host side: ram_write) and the entry count (mailbox) are the whole payload. Expected values are computed here from the table
and the tick length; the firmware computes nothing of the sort. The decoder measures rising edge to rising edge (active-high) or
falling edge to falling edge (active-low); it reports a period only when the next edge of the same kind arrives, so the firmware ends
every run with one extra 1-tick pulse (see firmware.pws). The expected lists below include that rule explicitly.
"""
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
os.environ.setdefault("SIGROK_PREFIX", "/tmp/sigrok/root")
from harness import Bench, step_defs  # noqa: E402

REALTIME = "--realtime" in sys.argv
TICK = 600 if REALTIME else int(os.environ.get("PWM_TICK", 48))             # clocks per PWM tick
TICK_S = 10e-6                              # the scenario: one tick is 10 us (PWM frequency = 1 / (period * 10 us))
RATE = round(TICK / TICK_S)                 # decoder samples per second: 60 MHz real time for TICK = 600
FW = os.environ.get("PWM_FW", os.path.join(HERE, "firmware.pws"))
CLOSING = 1                                 # width in ticks of the closing pulse the firmware adds


def run(table):
    """Play the table (list of (period, high) in ticks). Returns (bench, start cycle, end cycle)."""
    assert 1 <= len(table) <= 128 and all(2 <= p and 1 <= h <= p - 1 for p, h in table), "table outside the firmware's contract"
    b = Bench()
    b.own_pins({0: 0})
    b.load(0, open(FW).read(), step_defs(TICK))
    b.start(0b0001)
    b.run(300)
    for i, (period, high) in enumerate(table):
        b.ram_write(2 * i, period)
        b.ram_write(2 * i + 1, high)
    c0 = b.cycle
    b.send(0, len(table))
    b.run((sum(p for p, _ in table) + 12) * TICK)
    assert b.recv(0) == 0, "firmware did not report the end of the run"
    assert (b.stat() >> 4) & 0xF == 0, "late flag set"
    c1 = b.cycle
    b.run(3 * TICK)
    return b, c0, c1 + 2 * TICK


def edges(b, c0, c1):
    out, last = [], b.trace[0][2] & 1
    for rec in b.trace:
        lvl = rec[2] & 1
        if lvl != last:
            if c0 <= rec[0] <= c1:
                out.append((rec[0], lvl))
            last = lvl
    return out


def check_grid(b, c0, c1, table):
    """Independent of sigrok: every edge sits on the tick grid, the widths are the table's, in ticks, to +-1 clock."""
    e = edges(b, c0, c1)
    want = []
    for p, h in table:
        want += [h, p - h]
    want += [CLOSING]
    got = []
    for (t0, l0), (t1, l1) in zip(e, e[1:]):
        k = round((t1 - t0) / TICK)          # tolerance: the 24-bit step is rounded, <= 1 ppm drift
        assert abs((t1 - t0) - k * TICK) <= 1 + k * TICK * 2e-6, \
             f"edge spacing {t1 - t0} is not a whole number of ticks of {TICK}"
        got.append(k)
    assert e[0][1] == 1 and len(e) == 2 * len(table) + 2, f"{len(e)} edges"
    assert got == want, f"pin widths {got} != table {want}"


def parse(lines):
    duty, per = [], []
    for ln in lines:
        m = re.match(r"^pwm-(\d+): (.*)$", ln.strip())
        assert m, f"unparsed sigrok line {ln!r}"
        v = m.group(2)
        if v.endswith("%"):
            duty.append(float(v[:-1]))
        else:
            mm = re.match(r"^([\d.]+) (s|ms|μs|ns)$", v)
            assert mm, f"unparsed period {v!r}"
            per.append(float(mm.group(1)) * {"s": 1, "ms": 1e-3, "μs": 1e-6, "ns": 1e-9}[mm.group(2)])
    return duty, per


def decode(b, c0, c1, polarity):
    lines = b.decode([("uo", 0)], f"pwm:polarity={polarity}", "pwm=duty-cycle:period", rate=RATE, start=c0, end=c1)
    return parse(lines)


def expect_high(table):
    """Active-high: periods run rising edge to rising edge, one per table entry (the closing rising edge ends the last one)."""
    return [100.0 * h / p for p, h in table], [p * TICK_S for p, h in table]


def expect_low(table):
    """Active-low: periods run falling edge to falling edge; the duty is the low time (fall to the next rise), the period
    runs to the next fall: low_i + high_(i+1), the last one ending with the closing pulse."""
    d, pr = [], []
    for i, (p, h) in enumerate(table):
        nxt_h = table[i + 1][1] if i + 1 < len(table) else CLOSING
        low = p - h
        d.append(100.0 * low / (low + nxt_h))
        pr.append((low + nxt_h) * TICK_S)
    return d, pr


def compare(got, want, what):
    gd, gp = got
    wd, wp = want
    assert len(gd) == len(wd) and len(gp) == len(wp), f"{what}: sigrok gave {len(gd)} duty / {len(gp)} period values, expected {len(wd)}"
    for i, (a, w) in enumerate(zip(gd, wd)):
        assert abs(a - w) < 0.01, f"{what}: entry {i}: duty {a}% != {w}%"
    for i, (a, w) in enumerate(zip(gp, wp)):
        # the decoder prints one decimal (microseconds or milliseconds); compare at that resolution
        assert abs(a - w) <= max(0.06e-6 if w < 1e-3 else 0.06e-3, 1e-9), f"{what}: entry {i}: period {a} s != {w} s"


def check(table, label):
    b, c0, c1 = run(table)
    check_grid(b, c0, c1, table)
    got_h = decode(b, c0, c1, "active-high")
    compare(got_h, expect_high(table), label + " active-high")
    got_l = decode(b, c0, c1, "active-low")
    compare(got_l, expect_low(table), label + " active-low")
    print(f"{label}: {len(table)} periods; sigrok active-high duty {[round(x, 3) for x in got_h[0][:9]]}{' ...' if len(table) > 9 else ''} %, "
          f"period {[round(x * 1e6) for x in got_h[1][:9]]}{' ...' if len(table) > 9 else ''} us")
    return got_h


if __name__ == "__main__":
    n = 0
    # run 1: fixed 1 kHz PWM (100 ticks of 10 us) at five duty cycles, one period each, then the extremes of duty (1 and 99 ticks)
    t1 = [(100, 50), (100, 25), (100, 75), (100, 10), (100, 90), (100, 1), (100, 99)]
    n += len(check(t1, "run 1 (1 kHz, seven duties)")[0])
    # run 2: a servo sweep: 20 ms period (2000 ticks), pulse 1.0 .. 2.0 ms in 0.25 ms steps
    t2 = [(2000, h) for h in (100, 125, 150, 175, 200, 150, 100)]
    n += len(check(t2, "run 2 (servo, 50 Hz, 1.0-2.0 ms)")[0])
    # run 3: the period itself changes from period to period (frequency sweep with the duty held at 1/3 and a 2-tick period)
    t3 = [(2, 1), (3, 1), (6, 2), (12, 4), (30, 10), (60, 20), (300, 100), (999, 333), (7, 3)]
    n += len(check(t3, "run 3 (frequency sweep)")[0])
    # run 4: one single period, a 128-entry ramp (the longest table that fits: 256 words of data memory)
    t4 = [(64, 1 + (i * 62) // 127) for i in range(128)]
    n += len(check(t4, "run 4 (128-entry ramp, the full table)")[0])
    # negative control: a different expectation must be rejected by the comparison
    b, c0, c1 = run(t1)
    got = decode(b, c0, c1, "active-high")
    try:
        compare(got, expect_high([(100, 50), (100, 25), (100, 75), (100, 10), (100, 90), (100, 1), (100, 98)]), "negative control")
    except AssertionError:
        print("negative control: a table that differs in one duty tick is rejected by the comparison")
    else:
        raise AssertionError("negative control: a wrong expectation was accepted")
    print(f"PASS: {n} PWM periods decoded by sigrok (duty cycle and period, both polarities) exactly as the table says "
          f"(new firmware.pws, table from data memory, tick {TICK} clocks = 10 us at {RATE / 1e6:g} MHz sample rate)")
