"""Data memory (RAM_WORDS words, read from src/pw_core.v) reached through DADDR, DATA (auto-increment)
and DATAN, and by the host with RAMW (0x0D) and RAMR (0x0E). Addresses above 255 use the page
register RAMP (0x0F) when the RAM is larger than one page."""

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
        await pw.ram_write(3 + i, w)
    src = ["ldi r1, 3", "csrw r1, DADDR"]
    for i in range(8):
        src += ["csrr r%d, DATA" % (i % 8)]
    src += ["csrr r1, DADDR", "halt"]
    await run_prog(pw, 0, "\n".join(src))
    got = [await pw.reg(0, i) for i in (0, 2, 3, 4, 5, 6, 7)]
    assert got == [words[0], words[2], words[3], words[4], words[5], words[6], words[7]], got


@cocotb.test(**skip_gl)
async def test_program_write_host_read(dut):
    """A thread fills every word with the pointer wrapping, reads them all back and sums them,
    the host reads words across every page."""
    pw = await start(dut)
    vals = [(0x1357 + i * 0x1D) & 0xFFFF for i in range(RAM_WORDS)]
    hi, lo = RAM_WORDS >> 8, RAM_WORDS & 255
    src = f"""
        ldi  r1, 0
        csrw r1, DADDR
        ldi  r2, {lo}
        ldh  r2, {hi}
        ldi  r3, 0x57
        ldh  r3, 0x13
fill:
        csrw r3, DATA
        addi r3, 0x1D
        djnz r2, fill
        csrr r4, DADDR
        ldi  r2, {lo}
        ldh  r2, {hi}
        ldi  r5, 0
sum:
        csrr r3, DATA
        add  r5, r3
        djnz r2, sum
        halt
"""
    await pw.frame(0x03, 0, 0)
    await pw.load_asm(0, src)
    await pw.run(1)
    await pw.wait_halt(1, limit=2000)
    assert await pw.reg(0, 4) == 0, "the pointer wraps from the last word to 0"
    assert await pw.reg(0, 5) == sum(vals) & 0xFFFF
    rnd = random.Random(5)
    probe = [a for a in (0, 1, 255, 256, 257, 511, 512) if a < RAM_WORDS] + [RAM_WORDS - 1]
    probe += [rnd.randrange(RAM_WORDS) for _ in range(24)]
    for a in probe:
        assert await pw.ram_read(a) == vals[a], f"word {a}"


@cocotb.test(**skip_gl)
async def test_host_writes_all_pages(dut):
    """RAMP selects the page: words written through every page are distinct and read back."""
    pw = await start(dut)
    rnd = random.Random(8)
    addrs = [a for a in (0, 1, 255, 256, 511, 512, 767, 768) if a < RAM_WORDS] + [RAM_WORDS - 1]
    addrs += [rnd.randrange(RAM_WORDS) for _ in range(12)]
    want = {}
    for a in addrs:
        want[a] = rnd.getrandbits(16)
        await pw.ram_write(a, want[a])
    for a in addrs:
        assert await pw.ram_read(a) == want[a], f"word {a}"
    top = RAM_WORDS - 2
    await pw.ram_write(top, 0xABCD)
    await pw.ram_write(top + 1, 0x1234)
    await pw.load_asm(0, f"ldi r1, {top & 255}\nldh r1, {top >> 8}\ncsrw r1, DADDR\ncsrr r2, DATA\ncsrr r3, DATA\nhalt")
    await pw.run(1)
    await pw.wait_halt(1, limit=400)
    assert [await pw.reg(0, 2), await pw.reg(0, 3)] == [0xABCD, 0x1234], "a thread reaches the top page"


@cocotb.test()
async def test_pointer_modes_and_thread_isolation(dut):
    """DATAN does not move the pointer, each thread has its own pointer, the memory is shared."""
    pw = await start(dut)
    for a in range(0, 24):
        await pw.ram_write(a, 0x5000 + a)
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
    assert await pw.ram_read(12) == 0x55
    assert await pw.ram_read(11) == 0x500B


@cocotb.test(**skip_gl)
async def test_four_threads_write_and_read_together(dut):
    """All four threads stream writes and then reads at full rate into their own quarter of the RAM."""
    pw = await start(dut)
    quarter = RAM_WORDS // 4
    sh = quarter.bit_length() - 1
    blk = min(128, quarter)
    src = f"""
        csrr r7, TID
        shli r7, {sh}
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
            assert await pw.ram_read(quarter * t + i) == (t << 12) | i


@cocotb.test(**skip_gl)
async def test_host_access_while_threads_stream(dut):
    """Host RAM accesses take the port from running threads for a clock: the threads repeat the
    dropped access, so neither side loses or corrupts a word."""
    pw = await start(dut)
    quarter = RAM_WORDS // 4
    sh = quarter.bit_length() - 1
    blk = min(96, quarter // 2)          # the other half of the last quarter is the host's
    src = f"""
        csrr r7, TID
        shli r7, {sh}
        csrw r7, DADDR
        csrr r6, TID
        shli r6, 12
        ldi  r4, 6
again:
        csrw r7, DADDR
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
        ldi  r5, 0
check:
        csrr r3, DATA
        add  r5, r3
        djnz r2, check
        djnz r4, again
        halt
"""
    await pw.frame(0x03, 0, 0)
    await pw.load_asm(0, src)
    for t in range(1, 4):
        await pw.frame(0x0C, t, 0)
    await pw.run(0xF)
    # the host keeps hammering the top words (beyond the threads' words) meanwhile
    rnd = random.Random(3)
    seen = {}
    hbase, hspan = 3 * quarter + blk, quarter - blk
    for _ in range(40):
        a = hbase + rnd.randrange(hspan)
        v = rnd.getrandbits(16)
        await pw.ram_write(a, v)
        seen[a] = v
        b = rnd.choice(list(seen))
        assert await pw.ram_read(b) == seen[b], f"host word {b}"
    await pw.wait_halt(0xF, limit=3000)
    for t in range(4):
        want = sum((t << 12) | i for i in range(blk)) & 0xFFFF
        assert await pw.reg(t, 5) == want, f"thread {t}"


@cocotb.test(**skip_gl)
async def test_program_write_while_another_thread_runs(dut):
    """The host rewrites program memory used by a halted thread while another thread keeps
    running: the running thread still computes the right answer."""
    pw = await start(dut)
    runner = """
        ldi r0, 0
        ldi r2, 200
l:      addi r0, 3
        djnz r2, l
        halt
"""
    await pw.frame(0x03, 0, 0)
    await pw.load_asm(0, runner, base=0)
    await pw.run(1)
    for i in range(30):
        await pw.frame(0x01, 200 + i, 0xF800)        # WRI of halts beyond the program
        await pw.frame(0x01, 230 + i, 0x0000)
    await pw.wait_halt(1, limit=800)
    assert await pw.reg(0, 0) == 600
    await pw.load_asm(1, "ldi r1, 77\nhalt", base=100)
    await pw.run(2)
    await pw.wait_halt(2, limit=200)
    assert await pw.reg(1, 1) == 77
