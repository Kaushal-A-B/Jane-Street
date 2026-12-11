"""Record and replay: protocols the chip has no program for. A real device's waveform is recorded on the
input pins into the data memory by capture.pws, then played back on the output pins by replay.pws, and
sigrok decodes the replay. Neither program knows anything about the protocol."""

import os

import cocotb
from cocotb.triggers import ClockCycles

import sigrok_util as sr
from pwtb import Pw, step_defs, load_source  # sets up sys.path

GL = os.environ.get("GATES") == "yes"
skip_gl = {"skip": GL}
TICK = 64                    # clocks per sample / per replay tick


def merge(levels):
    """[0,0,1,...] one entry per tick -> [(level, ticks)]"""
    out = []
    for v in levels:
        if out and out[-1][0] == v:
            out[-1][1] += 1
        else:
            out.append([v, 1])
    return [tuple(x) for x in out]


def wave_nec(addr, cmd, u=10):
    runs = [(1, 16 * u), (0, 8 * u)]
    for byte in (addr, addr ^ 0xFF, cmd, cmd ^ 0xFF):
        for i in range(8):
            runs += [(1, u), (0, u if (byte >> i) & 1 == 0 else 3 * u)]
    runs += [(1, u), (0, 40)]
    return 0, runs


def wave_uart(text, bit=4):
    levels = [1] * 12
    for ch in text:
        b = ord(ch)
        levels += [0] * bit + sum(([(b >> i) & 1] * bit for i in range(8)), []) + [1] * bit + [1] * 6
    levels += [1] * 14
    return 1, merge(levels)


def wave_rc5(word, half=8):
    levels = [0] * 12
    for i in range(13, -1, -1):
        bit = (word >> i) & 1
        levels += ([0] * half + [1] * half) if bit else ([1] * half + [0] * half)
    levels += [0] * 30
    return 0, merge(levels)


async def drive(pw, idle, runs):
    for lvl, ticks in runs:
        pw.set_ui(0, lvl)
        await ClockCycles(pw.dut.clk, ticks * TICK)
    pw.set_ui(0, idle)


async def record_and_replay(dut, name, idle, runs, spec, ann, expect, rate, **kw):
    pw = Pw(dut)
    await pw.start()
    pw.set_ui(0, idle)
    await pw.own_pins({0: 2})
    await pw.load_asm(1, load_source("capture.pws"), step_defs(TICK), base=0)
    await pw.load_asm(2, load_source("replay.pws"), step_defs(TICK), base=40)
    await pw.run(0b0010)
    await ClockCycles(dut.clk, 300)
    merged = runs[0][0] == idle                        # a first run at the idle level is no change
    n = len(runs) + (0 if merged else 1)               # every other run starts with a change; one more ends the last one
    want = runs[1:] if merged else runs
    assert n <= 127
    await pw.mbx_send(1, n)
    await ClockCycles(dut.clk, 3 * TICK)
    await drive(pw, idle, runs)
    pw.set_ui(0, 1 - idle)                             # one more change, so that the last run is recorded
    await ClockCycles(dut.clk, 2 * TICK)
    pw.set_ui(0, idle)
    got = await pw.mbx_recv(1, limit=1000)
    assert got == n, (got, n)
    # the recording, read back through the host link, is the stimulus run by run
    words = [await pw.ram_read(a) for a in range(2 * n)]
    rec = [(words[2 * i], words[2 * i + 1]) for i in range(n)]
    for (_, cnt), (_, want_cnt) in zip(rec[1:], want):
        assert cnt == want_cnt, f"{cnt} ticks recorded for a run of {want_cnt}"
    assert [r[0] & 1 for r in rec[1:]] == [r[0] for r in want], "levels"
    # play it back on pin P0 and let sigrok decode what comes out
    await pw.run(0b0100)
    mark = pw.cycle
    await pw.mbx_send(2, n)
    start = None
    edges = []
    await ClockCycles(dut.clk, sum(c for _, c in rec) * TICK + 20 * TICK)
    assert await pw.mbx_recv(2, limit=1000) == 0
    edges = [c for c, _ in pw.edges(0) if c > mark]
    start = (edges[0] + 2) if kw.get("from_first_edge") else mark + 600
    sr.check(dut, pw, name, [("uo", 0)], spec, ann, rate=rate, start=start, contains=expect)
    # and the replay has the recorded timing to the clock
    out = [(c, v) for c, v in pw.edges(0) if c > mark]
    gaps = [b[0] - a[0] for a, b in zip(out, out[1:])]
    assert all(g % TICK == 0 for g in gaps), "replay edges are on the tick grid"
    assert (await pw.stat()) & 0xF0 == 0, "late flag set"


@cocotb.test(**skip_gl)
async def test_record_and_replay_nec(dut):
    idle, runs = wave_nec(0x00, 0xAD)
    await record_and_replay(dut, "replayed nec", idle, runs, "ir_nec:ir=0:polarity=active-high", "ir_nec",
                            ["Address: 0x00", "Address#: 0xFF", "Command: 0xAD", "Command#: 0x52"], rate=int(TICK / 56.25e-6))


@cocotb.test(**skip_gl)
async def test_record_and_replay_uart(dut):
    idle, runs = wave_uart("Hi!")
    await record_and_replay(dut, "replayed uart", idle, runs, "uart:rx=0:baudrate=9600", "uart=rx-data",
                            ["48", "69", "21"], rate=TICK * 4 * 9600, from_first_edge=True)


@cocotb.test(**skip_gl)
async def test_record_and_replay_rc5(dut):
    idle, runs = wave_rc5(0b11_0_00101_110101)
    await record_and_replay(dut, "replayed rc5", idle, runs, "ir_rc5:ir=0", "ir_rc5",
                            ["Address: 5 (Video cassette recorder 1)", "Command: 53 (Play)"], rate=int(TICK * 8 / 889e-6))
