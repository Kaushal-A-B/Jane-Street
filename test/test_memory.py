"""Data memory: 128 words reached through DADDR, DATA (auto-increment) and DATAN, and by the
host with RAMW (0x0D) and RAMR (0x0E)."""

import os
import random
import re

import cocotb
from cocotb.triggers import ClockCycles

from pwtb import Pw, step_defs  # sets up sys.path

with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src", "pw_core.v")) as f:
    RAM_WORDS = int(re.search(r"localparam RAM_WORDS = (\d+);", f.read()).group(1))

GL = os.environ.get("GATES") == "yes"
skip_gl = {"skip": GL}
RAMW, RAMR = 0x0D, 0x0E


async def start(dut):
    pw = Pw(dut)
    await pw.start()
    return pw


async def run_prog(pw, thr, src):
    await pw.frame(0x03, 0, 0)
    await pw.load_asm(thr, src)
    await pw.run(1 << thr)
    await pw.wait_halt(1 << thr, limit=800)


@cocotb.test()
async def test_host_write_program_read(dut):
    """The host fills memory, a thread reads it back with the auto-increment pointer."""
    pw = await start(dut)
    words = [(0x1111 * (i % 15)) ^ (i * 77) & 0xFFFF for i in range(8)]
    for i, w in enumerate(words):
        await pw.frame(RAMW, 3 + i, w)
    src = ["ldi r1, 3", "csrw r1, DADDR"]
    for i in range(8):
        src += ["csrr r%d, DATA" % (i % 8)]
    src += ["csrr r1, DADDR", "halt"]
    await run_prog(pw, 0, "\n".join(src))
    got = [await pw.reg(0, i) for i in (0, 2, 3, 4, 5, 6, 7)]
    assert got == [words[0], words[2], words[3], words[4], words[5], words[6], words[7]], got


@cocotb.test(**skip_gl)
async def test_program_write_host_read(dut):
    """A thread writes every word with the pointer wrapping, the host reads all of them."""
    pw = await start(dut)
    rnd = random.Random(5)
    vals = [rnd.getrandbits(16) for _ in range(RAM_WORDS)]
    src = ["ldi r1, 0", "csrw r1, DADDR"]
    # fill from the mailbox so that the program stays short: the host sends one word at a time
    src += [f"ldi r2, {RAM_WORDS}", "loop:", "csrr r0, MBXS", "tbit r0, 0", "bf loop",
            "csrr r3, MBXI", "csrw r3, DATA", "djnz r2, loop", "csrr r4, DADDR", "halt"]
    await pw.frame(0x03, 0, 0)
    await pw.load_asm(0, "\n".join(src))
    await pw.run(1)
    for v in vals:
        for _ in range(500):
            if not (await pw.stat()) & 0x100:
                break
        await pw.mbx_send(0, v)
    await pw.wait_halt(1, limit=800)
    assert await pw.reg(0, 4) == 0, "the pointer wraps from the last word to 0"
    got = [await pw.read(RAMR, a) for a in range(RAM_WORDS)]
    assert got == vals


@cocotb.test()
async def test_pointer_modes_and_thread_isolation(dut):
    """DATAN does not move the pointer, each thread has its own pointer, the memory is shared."""
    pw = await start(dut)
    for a in range(0, 24):
        await pw.frame(RAMW, a, 0x5000 + a)
    t0 = ["ldi r1, 10", "csrw r1, DADDR", "csrr r2, DATAN", "csrr r3, DATAN", "csrr r4, DATA",
          "csrr r5, DATA", "csrr r6, DADDR", "ldi r7, 0x55", "csrw r7, DATAN", "csrr r0, DATAN", "halt"]
    t1 = ["ldi r1, 20", "csrw r1, DADDR", "csrr r2, DATA", "csrr r3, DATA", "csrr r6, DADDR", "halt"]
    await pw.frame(0x03, 0, 0)
    await pw.load_asm(0, "\n".join(t0), base=0)
    await pw.load_asm(1, "\n".join(t1), base=32)
    await pw.run(0b0011)
    await pw.wait_halt(0b0011, limit=800)
    assert [await pw.reg(0, i) for i in (2, 3, 4, 5, 6)] == [0x500A, 0x500A, 0x500A, 0x500B, 12]
    assert await pw.reg(0, 0) == 0x55, "a write with DATAN is read back by DATAN"
    assert [await pw.reg(1, i) for i in (2, 3, 6)] == [0x5014, 0x5015, 22]
    assert await pw.read(RAMR, 12) == 0x55
    assert await pw.read(RAMR, 11) == 0x500B


@cocotb.test(**skip_gl)
async def test_four_threads_write_and_read_together(dut):
    """All four threads stream writes and then reads at full rate into their own quarter."""
    pw = await start(dut)
    blk = RAM_WORDS // 4
    src = f"""
        csrr r7, TID
        shli r7, {blk.bit_length() - 1}
        csrw r7, DADDR
        csrr r6, TID
        shli r6, 12
        ldi  r2, {blk}
        ldi  r1, 0
fill:
        mov  r3, r6
        or   r3, r1
        csrw r3, DATA
        addi r1, 1
        djnz r2, fill
        csrw r7, DADDR
        ldi  r2, {blk}
        ldi  r1, 0
        ldi  r5, 0
check:
        csrr r3, DATA
        add  r5, r3
        djnz r2, check
        halt
"""
    await pw.frame(0x03, 0, 0)
    await pw.load_asm(0, src)
    for t in range(1, 4):
        await pw.frame(0x0C, t, 0)          # SETPC: same program, other threads
    await pw.run(0xF)
    await pw.wait_halt(0xF, limit=1500)
    for t in range(4):
        want = sum((t << 12) | i for i in range(blk)) & 0xFFFF
        assert await pw.reg(t, 5) == want, f"thread {t}"
        for i in (0, 1, blk // 2, blk - 1):
            assert await pw.read(RAMR, blk * t + i) == (t << 12) | i
