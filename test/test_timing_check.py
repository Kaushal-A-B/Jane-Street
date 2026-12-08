"""RTL validation of tools/pwcheck.py.

The checker's claim is "late cannot be set" (and "timed writes land on the tick of the next
sync"). These tests run firmware in the RTL simulation at the edge of what the checker
accepts and check both directions:

  * a program certified at tick spacing P never raises late in the RTL, and does its job;
  * the same program 4 clocks below the smallest certified spacing is rejected by the checker
    and, where the stimulus drives the worst path, the RTL raises late.

Synthetic loops sweep the boundary clock by clock: with m slots between syncs the checker
accepts a spacing of 4m and above, and the RTL raises late below that.

The simulation is slow (about a thousand clocks a second), so a program is loaded once and a
change of tick spacing only rewrites the few words that hold STEP.
"""

import cocotb
from cocotb.triggers import ClockCycles

from pwtb import (Pw, load_source, uart_decode, WRI, RUN, PCRST, SETPC, CLRLATE, MBXR)  # sets up sys.path
import pwasm  # noqa: E402
import pwcheck  # noqa: E402


def step_floor(period):
    """Step for ticks at least `period` clocks apart (the spacing is `period` or one more)."""
    return (1 << 24) // period


def defs_for(period, extra=None):
    s = step_floor(period)
    d = {"STEP_LO": s & 0xFFFF, "STEP_HI": s >> 16}
    d.update(extra or {})
    return d


def min_certified(src, extra=None, thread=0, lo=4, hi=1024):
    """Smallest period (clocks) that pwcheck certifies for src, by bisection (monotone)."""
    def ok(p):
        return pwcheck.check_source(src, defs_for(p, extra), thread=thread)["certified"]
    assert ok(hi), "not certifiable even at the largest period"
    while lo < hi:
        mid = (lo + hi) // 2
        if ok(mid):
            hi = mid
        else:
            lo = mid + 1
    return lo


class Rig:
    """One program on one thread, reloadable with a different STEP."""

    def __init__(self, pw, thread):
        self.pw, self.thread, self.words = pw, thread, None

    async def install(self, src, defs):
        words, _ = pwasm.assemble(src, defs)
        for i, w in enumerate(words):
            if self.words is None or i >= len(self.words) or self.words[i] != w:
                await self.pw.frame(WRI, i, w)
        self.words = words

    async def start(self):
        pw = self.pw
        await pw.frame(RUN, 0, 0)
        await pw.frame(PCRST, 0, 0xF)
        await pw.frame(CLRLATE, 0, 0xF)
        while (await pw.stat()) & (0x1000 << self.thread):
            await pw.read(MBXR, self.thread)
        self.t0 = pw.cycle
        await pw.frame(SETPC, self.thread, 0)
        await pw.run(1 << self.thread)

    async def late(self):
        return (await self.pw.stat()) & (0x10 << self.thread)

    async def settle(self, n):
        await ClockCycles(self.pw.dut.clk, int(n))


# ------------------------------------------------------------ synthetic loops
def loop_source(m):
    """sync, m - 2 adds and a jump back: m slots per tick."""
    body = "\n".join(["        addi r0, 1"] * (m - 2))
    return f"""
        li   r1, STEP_LO
        csrw r1, STEPL
        ldi  r1, STEP_HI
        csrw r1, STEPH
        ldi  r6, T_RUN
        csrw r6, TCFG
loop:
        sync
{body}
        jmp  loop
"""


@cocotb.test()
async def test_loop_boundary_matches_rtl(dut):
    """Loops of 3 and 6 slots: certified exactly from 4m clocks, late in RTL just below."""
    pw = Pw(dut)
    await pw.start()
    rig = Rig(pw, 0)
    for m in (3, 6):
        src = loop_source(m)
        for period, want_ok in ((4 * m, True), (4 * m - 1, False), (4 * m - 4, False)):
            res = pwcheck.check_source(src, defs_for(period))
            assert res["certified"] == want_ok, (m, period, res["late_free"], res["reasons"])
            await rig.install(src, defs_for(period))
            await rig.start()
            await rig.settle(period * 50 + 100)
            late = await rig.late()
            if want_ok:
                assert late == 0, f"checker accepted m={m} at {period} clocks but the RTL raised late"
                assert await pw.reg(0, 0) > 20, "the loop did not run"
            else:
                assert late != 0, f"m={m} at {period} clocks should have raised late in the RTL"
        dut._log.info(f"loop of {m} slots: boundary {4 * m} clocks confirmed")


@cocotb.test()
async def test_loop_without_sync_is_unbounded_and_late(dut):
    src = """
        li   r1, STEP_LO
        csrw r1, STEPL
        ldi  r1, STEP_HI
        csrw r1, STEPH
        ldi  r6, T_RUN
        csrw r6, TCFG
loop:
        addi r0, 1
        jmp  loop
"""
    res = pwcheck.check_source(src, defs_for(400))
    assert not res["certified"] and res["late_free"] == "unbounded", res["late_free"]
    pw = Pw(dut)
    await pw.start()
    rig = Rig(pw, 0)
    await rig.install(src, defs_for(400))
    await rig.start()
    await rig.settle(400 * 4)
    assert await rig.late(), "a thread that never syncs must set late"


# ----------------------------------------------------------- real firmware
async def stim_uart_tx(rig, period):
    pw = rig.pw
    for b in (0x55, 0xA3, 0x00, 0xFF):
        await pw.mbx_send(0, b)
        await rig.settle(period * 14)


def check_uart_tx(rig, period):
    frames = uart_decode([e for e in rig.pw.edges(0) if e[0] >= rig.t0], period)
    assert [f[0] for f in frames] == [0x55, 0xA3, 0x00, 0xFF], [hex(f[0]) for f in frames]


async def stim_spi_master(rig, period):
    pw = rig.pw
    for b in (0xA5, 0x3C, 0xFF):
        await pw.mbx_send(0, b)
        await rig.settle(period * 20)


def check_spi_master(rig, period):
    sck = [e for e in rig.pw.edges(1) if e[0] >= rig.t0]
    assert len([1 for _, v in sck if v == 1]) == 24, "SCK should rise 8 times per byte"
    gaps = {b[0] - a[0] for a, b in zip(sck, sck[1:])}
    assert min(gaps) >= period, gaps


async def stim_uart_rx(rig, period):
    pw = rig.pw
    pw.set_ui(0, 1)
    await rig.settle(200)
    for byte in (0x55, 0xA3):
        for b in [0] + [(byte >> i) & 1 for i in range(8)] + [1]:
            pw.set_ui(0, b)
            await rig.settle(period)
        pw.set_ui(0, 1)
        await rig.settle(20)
        got = await pw.mbx_recv(rig.thread, limit=400)
        assert got == byte, f"received {got:02x}, sent {byte:02x}"


# name, extra defs, thread, stimulus, result check (or None), tick spacing for the "too slow" run
# (None: only check that the checker rejects four clocks below its bound). The checker needs
# 4n <= S for every segment, which is exact for a loop of one segment (uart_tx: 24) and
# conservative for spi_master, whose 13 and 3 slot segments alternate: it is certified from 54
# clocks, while 28 clocks (16 slots per two ticks, 32 clocks needed on average) raises late.
CASES = [
    ("uart_tx.pws", {}, 0, stim_uart_tx, check_uart_tx, 20),
    ("spi_master.pws", {"MISOPIN": 1}, 0, stim_spi_master, check_spi_master, 28),
    ("uart_rx.pws", {"RXPIN": 0}, 1, stim_uart_rx, None, None),
]


@cocotb.test()
async def test_firmware_at_the_certified_edge(dut):
    """Certified at the smallest period: no late and the right output. Too slow: rejected by the
    checker, and late in the RTL."""
    pw = Pw(dut)
    await pw.start()
    for name, extra, thread, stim, verify, slow in CASES:
        src = load_source(name)
        pmin = min_certified(src, extra, thread)
        res = pwcheck.check_source(src, defs_for(pmin, extra), thread=thread)
        assert res["certified"] and res["tick"]["used"] == pmin, (name, res["tick"])
        rig = Rig(pw, thread)
        await rig.install(src, defs_for(pmin, extra))
        await rig.start()
        await rig.settle(300)
        await stim(rig, pmin)
        await rig.settle(200)
        assert await rig.late() == 0, f"{name} certified at {pmin} clocks but the RTL raised late"
        if verify:
            verify(rig, pmin)
        dut._log.info(f"{name}: certified from {pmin} clocks, no late in RTL")

        res = pwcheck.check_source(src, defs_for(pmin - 4, extra), thread=thread)
        assert not res["certified"], f"{name} must be rejected four clocks below its bound"
        if slow is None:
            continue
        res = pwcheck.check_source(src, defs_for(slow, extra), thread=thread)
        assert not res["certified"] and res["late_free"] == "violated", f"{name} must be rejected at {slow} clocks"
        await rig.install(src, defs_for(slow, extra))
        await rig.start()
        await rig.settle(300)
        await stim(rig, slow)
        await rig.settle(200)
        assert await rig.late(), f"{name} rejected at {slow} clocks but the RTL did not raise late"
        dut._log.info(f"{name}: rejected at {slow}, late in RTL")


# ---------------------------------------------------- timed write deadline
def toggle_source(init):
    """Toggle P0 through TOUT once per tick; the write is the last instruction before the sync."""
    return f"""
        li   r1, STEP_LO
        csrw r1, STEPL
        ldi  r1, STEP_HI
        csrw r1, STEPH
        li   r3, {init}
        csrw r3, INIT
        ldi  r2, 0
        ldi  r6, T_RUN
        csrw r6, TCFG
loop:
        xori r2, 1
        csrw r2, TOUT
        sync
        jmp  loop
"""


def regular(edges, period, n=24):
    """True when the first n edges are one tick apart: every written level took effect on
    the tick that was meant for it."""
    if len(edges) < n:
        return False
    return all(b[0] - a[0] == period for a, b in zip(edges[:n], edges[1:n]))


@cocotb.test()
async def test_timed_write_deadline_is_tight(dut):
    """The loop is 4 slots (16 clocks) with the TOUT write right before the sync. The checker
    proves the write lands on its tick from 18 clocks. At exactly 16 clocks it proves only that
    late stays clear, and the RTL shows why: for some alignments of the tick against the
    thread's slots the level appears a tick late and the square wave loses edges."""
    pw = Pw(dut)
    await pw.start()
    rig = Rig(pw, 0)
    inits = (0, 4096, 8192, 12288)   # one clock of phase each at a 16 clock tick
    verdicts = {}
    for period in (18, 16):
        for init in inits:
            src = toggle_source(init)
            d = defs_for(period)
            res = pwcheck.check_source(src, d)
            verdicts[period] = res
            await rig.install(src, d)
            await rig.start()
            await rig.settle(period * 36 + 200)
            assert await rig.late() == 0, "late is excluded at both periods"
            edges = [e for e in pw.edges(0) if e[0] >= rig.t0]
            if period == 18:
                assert res["certified"], res["reasons"]
                assert regular(edges, period), f"certified but the wave is irregular (init {init}): {edges[:8]}"
            else:
                assert res["late_free"] == "proven" and res["timed_writes_verdict"] == "unproven"
                if not regular(edges, period):
                    verdicts["missed"] = verdicts.get("missed", 0) + 1
    dut._log.info(f"at 16 clocks the write missed its tick in {verdicts.get('missed', 0)} of {len(inits)} alignments")
    assert verdicts.get("missed", 0) > 0, "the unproven case should be reachable in the RTL"
