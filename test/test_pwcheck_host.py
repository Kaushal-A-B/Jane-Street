"""The certificate of tools/pwcheck.py against host memory traffic.

The checker's schedule says each instruction takes one 4-clock slot of its thread. That is only
true while the host leaves the memory ports alone: the data memory and the program memory have
one port each, and a host RAMW or RAMR (data) or WRI (program) takes the port for a clock. The
thread whose data access (csrr/csrw of DATA or DATAN), or whose instruction fetch for WRI, falls in
that clock repeats the instruction in its next slot, 4 clocks late (src/pw_core.v, docs/isa.md).
A loop certified with zero margin cannot win the 4 clocks back, so every lost slot adds 4 clocks of
lag for good and enough of them set `late`. Host commands that take no slot (STAT, RDREG, RDPC,
MBXW, MBXR) do nothing to the thread's schedule.

  * the checker: zero margin is certified by default, rejected with `host_traffic=1`, and a loop
    with one slot of margin is certified with it;
  * the cycle model (tools/pwsim.py) with host commands at the closest spacing the link allows
    (124 clocks): RAMW, RAMR and WRI set `late` in the zero-margin loop, the other commands do not,
    and the loop with one slot of margin stays clear;
  * the RTL: the same, with real SPI frames.
"""

import os
import random

import cocotb
from cocotb.triggers import ClockCycles

from pwtb import Pw, RUN, PCRST, SETPC, CLRLATE, STAT, WRI  # sets up sys.path
import pwasm  # noqa: E402
import pwcheck  # noqa: E402
import pwsim  # noqa: E402

GL = os.environ.get("GATES") == "yes"
skip_gl = {"skip": GL}

RAMW, RAMR = 0x0D, 0x0E
RDREG, RDPC, MBXW = 0x09, 0x0A, 0x06
LATE0 = 0x10                    # STAT bit: thread 0 has set `late`


def loop_source(m):
    """sync, m - 2 data reads and a jump back: m slots per tick, and a data access in every slot
    but two. DATAN does not move the data pointer."""
    body = "\n".join(["        csrr r3, DATAN"] * (m - 2))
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


def defs_for(period):
    s = (1 << 24) // period
    return {"STEP_LO": s & 0xFFFF, "STEP_HI": s >> 16}


M = 3                           # slots per tick of the loop
ZERO = 4 * M                    # tick spacing with zero margin: 12 clocks
SPARE = ZERO + 4                # one slot of margin: 16 clocks
SRC = loop_source(M)


def verdict(period, host=0):
    return pwcheck.check_source(SRC, defs_for(period), host_traffic=host)


# ----------------------------------------------------------------- the checker (no simulator)
@cocotb.test(**skip_gl)
async def test_checker_verdicts(dut):
    """Zero margin is certified only without host traffic; a slot of margin survives one lost slot."""
    r0 = verdict(ZERO)
    assert r0["certified"], r0["reasons"]
    assert min(s["margin"] for s in r0["segments"] if s["slots"] == M) == 0, "the loop should have zero margin"
    r1 = verdict(ZERO, 1)
    assert not r1["certified"] and r1["late_free"] == "violated", r1["late_free"]
    r2 = verdict(SPARE, 1)
    assert r2["certified"], r2["reasons"]
    assert r2["host_traffic_slots"] == 1
    assert not verdict(SPARE - 1, 1)["certified"], "a spacing of 15 has less than one slot of margin"
    assert not verdict(SPARE, 2)["certified"], "two lost slots per interval do not fit in one slot of margin"
    assert verdict(SPARE, 0)["certified"] and verdict(SPARE, 0)["host_traffic_slots"] == 0
    cert = pwcheck.certificate([r0])
    assert any("no data-memory access (RAMW, RAMR)" in a for a in cert["assumptions"]), cert["assumptions"]
    cert = pwcheck.certificate([r2])
    assert not any("no data-memory access" in a for a in cert["assumptions"])
    assert any("at most 1 slot" in a for a in cert["assumptions"]), cert["assumptions"]


# ----------------------------------------------------------------- the cycle model
def model_late(period, cmd, addr_of, rng, clocks=40000, wdata=0):
    """Run the loop in the cycle model with one host command of kind `cmd` about every 124..131
    clocks (the closest two commands can be on the SPI link); clocks until `late`, or None."""
    chip = pwsim.Chip()
    host = pwsim.Host(chip, link=False)
    host.load_asm(0, SRC, defs_for(period))
    host.ram_write(0, 0)
    host.run(1)
    chip.step(400)
    assert not chip.lanes[0].late
    t = 0
    while t < clocks:
        chip.inject(cmd, addr_of(t), wdata)
        gap = 124 + rng.randrange(8)
        chip.step(gap)
        t += gap
        if chip.lanes[0].late:
            return t
    return None


KINDS = {
    # name: (command, address)
    "RAMW": (RAMW, lambda t: t % 200),
    "RAMR": (RAMR, lambda t: t % 200),
    "WRI":  (WRI, lambda t: 150 + t % 8),          # program words the loop does not use
}
HARMLESS = {
    "STAT": (STAT, lambda t: 0),
    "RDREG": (RDREG, lambda t: 3),
    "RDPC": (RDPC, lambda t: 0),
    "MBXW": (MBXW, lambda t: 1),                   # another thread's mailbox
}


@cocotb.test(**skip_gl)
async def test_model_zero_margin_goes_late_with_host_memory_commands(dut):
    rng = random.Random(7)
    for name, (cmd, addr) in KINDS.items():
        t = model_late(ZERO, cmd, addr, rng)
        assert t is not None, f"{name}: the zero-margin loop certified at {ZERO} clocks never set late"
        dut._log.info(f"model: host {name} every ~128 clocks sets late after {t} clocks (zero margin)")
    for name, (cmd, addr) in HARMLESS.items():
        assert model_late(ZERO, cmd, addr, rng, 20000) is None, f"{name} should not touch the thread"


@cocotb.test(**skip_gl)
async def test_model_one_slot_of_margin_survives_host_memory_commands(dut):
    """Certified with host_traffic=1: no `late` at the fastest host command rate."""
    assert verdict(SPARE, 1)["certified"]
    rng = random.Random(8)
    for name, (cmd, addr) in KINDS.items():
        assert model_late(SPARE, cmd, addr, rng, 60000) is None, f"{name}: late in a loop certified for host traffic"


# ----------------------------------------------------------------- the RTL
async def start_loop(pw, words):
    """Load the loop on thread 0 (the data memory is defined first: it starts undefined) and start it."""
    await pw.frame(RUN, 0, 0)
    for i, w in enumerate(words):
        await pw.frame(WRI, i, w)
    await pw.frame(RAMW, 0, 0)
    await pw.frame(PCRST, 0, 0xF)
    await pw.frame(CLRLATE, 0, 0xF)
    await pw.frame(SETPC, 0, 0)
    await pw.frame(RUN, 0, 1)
    await ClockCycles(pw.dut.clk, 300)


async def hammer(pw, kind, n):
    """n host frames of one kind, each shifted one more clock than the one before (so that they
    meet every phase of the thread's 4-clock slot)."""
    cmd, addr = {**KINDS, **HARMLESS}[kind]
    for i in range(n):
        await pw.frame(cmd, addr(i), 0)
        await ClockCycles(pw.dut.clk, i % 4)


async def late_after(pw, period, kind, n):
    words, _ = pwasm.assemble(SRC, defs_for(period))
    await start_loop(pw, words)
    assert not (await pw.stat()) & LATE0, "late before any host traffic"
    await hammer(pw, kind, n)
    return bool((await pw.stat()) & LATE0)


@cocotb.test(**skip_gl)
async def test_rtl_zero_margin_goes_late_with_host_memory_commands(dut):
    """RAMW, RAMR and WRI make a thread certified with zero margin set `late`; STAT does not."""
    pw = Pw(dut)
    await pw.start()
    assert verdict(ZERO)["certified"]
    for kind in ("STAT", "RAMW", "RAMR", "WRI"):
        late = await late_after(pw, ZERO, kind, 30)
        dut._log.info(f"RTL: zero margin, 30 host {kind} frames: late = {late}")
        assert late == (kind != "STAT"), f"{kind}: late = {late}"


@cocotb.test(**skip_gl)
async def test_rtl_one_slot_of_margin_survives_host_memory_commands(dut):
    """The same loop certified with host_traffic=1 (spacing 16) stays clear under all three."""
    pw = Pw(dut)
    await pw.start()
    assert verdict(SPARE, 1)["certified"]
    for kind in ("RAMW", "RAMR", "WRI"):
        late = await late_after(pw, SPARE, kind, 30)
        assert not late, f"{kind}: late in a loop certified for host traffic"
