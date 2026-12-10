"""Tests of the cycle model itself (tools/pwsim.py), with no simulator: run with
`pytest test/test_pwsim.py`.  The comparison with the RTL is in test_model_match.py."""

import json
import os
import random
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "tools"))

import pwsim  # noqa: E402
from pwsim import Chip, Host, step_defs  # noqa: E402

PROG = os.path.join(HERE, "..", "programs")


def prog(name, defs=None, base=0):
    return pwsim.assemble_file(os.path.join(PROG, name), defs, base)[0]


def strip_miso(changes):
    out, last = [], None
    for c, uo, uio, oe in changes:
        cur = (uo & 0x7F, uio, oe)
        if cur != last:
            out.append([c, *cur])
            last = cur
    return out


def uart_bytes(trace, period, start=1):
    """Decode 8N1 characters from the P0 edges of a trace."""
    edges = trace.edges(0)
    out, i = [], 0
    while i < len(edges):
        c, lvl = edges[i]
        if lvl == 0:
            val = 0
            for b in range(8):
                t = c + period * (b + 1) + period / 2
                level = 1
                for cc, ll in edges:
                    if cc <= t:
                        level = ll
                val |= level << b
            out.append(val)
            while i < len(edges) and edges[i][0] < c + period * 9:
                i += 1
        else:
            i += 1
    return out


def test_uart_transmit_decodes():
    chip = Chip()
    host = Host(chip, link=False)
    host.write_prog(prog("uart_tx.pws", step_defs(64)))
    host.setpc(0, 0)
    host.run(1)
    chip.step(300)
    for b in (0x55, 0xA3, 0x00, 0xFF):
        host.mbx_send(0, b)
        chip.step(64 * 14)
    assert uart_bytes(chip.trace, 64) == [0x55, 0xA3, 0x00, 0xFF]
    assert host.stat() & 0xF0 == 0


def test_host_link_modes_agree():
    """The command-level host and the bit-level SPI link give the same chip."""
    def session(link):
        chip = Chip()
        host = Host(chip, link=link)
        host.own_pins({1: 2, 2: 2, 3: 2})
        host.load_asm(0, open(os.path.join(PROG, "uart_tx.pws")).read(), step_defs(64))
        host.load_asm(2, open(os.path.join(PROG, "spi_master.pws")).read(),
                      dict(step_defs(80), MISOPIN=1), base=40)
        host.run(0b0101)
        chip.step(300)
        host.mbx_send(0, 0x5A)
        host.mbx_send(2, 0x9C)
        got = host.mbx_recv(2)
        reg = host.reg(0, 3)
        host.ram_write(5, 0xBEEF)
        ram = host.ram_read(5)
        chip.step(2000)
        return chip, (got, reg, ram, host.stat(), host.pc(0))

    a, ra = session(True)
    b, rb = session(False)
    assert ra == rb and ra[2] == 0xBEEF
    assert a.cycle == b.cycle
    assert strip_miso(a.trace.changes) == strip_miso(b.trace.changes)
    sa, sb = a.arch_state(), b.arch_state()
    for st in (sa, sb):        # the link wiggles P5..P7, which a tick may sample
        for lane in st["lanes"]:
            lane["smp"] &= ~0xE0
    assert sa == sb


def test_idle_skip_is_exact():
    """idle() jumps over quiet clocks without changing anything a program can see."""
    def go(skip):
        chip = Chip()
        host = Host(chip, link=False)
        host.write_prog(prog("uart_tx.pws", step_defs(50)))
        host.setpc(0, 0)
        host.run(1)
        for b in (1, 2, 3):
            (chip.idle if skip else chip.step)(400)
            host.mbx_send(0, b)
        (chip.idle if skip else chip.step)(3000)
        host.run(0)
        (chip.idle if skip else chip.step)(5000)
        host.run(1)
        (chip.idle if skip else chip.step)(2000)
        return chip

    a, b = go(True), go(False)
    assert a.trace.changes == b.trace.changes and a.cycle == b.cycle
    assert a.arch_state() == b.arch_state()


def test_trace_json_format():
    chip = Chip(clock_hz=50_000_000)
    host = Host(chip, link=False)
    host.write_prog(prog("uart_tx.pws", step_defs(64)))
    host.setpc(0, 0)
    host.run(1)
    chip.step(300)
    d = json.loads(chip.trace.to_json())
    assert set(d) == {"clock_hz", "changes"} and d["clock_hz"] == 50_000_000
    assert d["changes"][0][0] == 1
    assert all(len(c) == 4 for c in d["changes"])
    assert [c[0] for c in d["changes"]] == sorted(c[0] for c in d["changes"])


def test_parameterised_memories():
    """A 1024 word data memory with a 10 bit pointer."""
    chip = Chip(imem_words=256, ram_words=1024, daddr_bits=10)
    host = Host(chip, link=False)
    src = """
        li   r1, 1000
        csrw r1, DADDR
        li   r2, 0x1234
        csrw r2, DATA        ; word 1000, pointer 1001
        csrw r2, DATA
        csrr r3, DADDR
        li   r1, 1000
        csrw r1, DADDR
        csrr r4, DATA
        csrr r5, DATA
        li   r1, 1023
        csrw r1, DADDR
        csrw r2, DATA        ; word 1023, pointer wraps to 0
        csrr r6, DADDR
        halt
    """
    host.load_asm(0, src)
    host.run(1)
    host.wait_halt(1)
    assert host.reg(0, 3) == 1002
    assert host.reg(0, 4) == 0x1234 and host.reg(0, 5) == 0x1234
    assert host.reg(0, 6) == 0
    assert chip.ram[1023] == 0x1234


def test_random_programs_run_without_exceptions():
    """Garbage in, deterministic garbage out: the model must never crash or hang."""
    rng = random.Random(3)
    for _ in range(20):
        chip = Chip()
        chip.load([rng.getrandbits(16) & 0x7FFF for _ in range(chip.imem_words)])
        for t in chip.threads:
            t.run = 1
            t.pc = rng.randrange(chip.imem_words)
        for _ in range(3000):
            if rng.random() < 0.01:
                chip.ui_in = (chip.ui_in & 0xE0) | rng.getrandbits(5)
            chip.step(1)
        assert chip.cycle == 3000


def test_undefined_memory_is_reported():
    chip = Chip()
    host = Host(chip, link=False)
    host.load_asm(0, "csrr r0, DATA\nhalt")
    host.run(1)
    host.wait_halt(1)
    assert chip.undefined_ram_reads == 1
    assert chip.undefined_fetches == 0


def test_wave_dict_is_drawable():
    import waves
    chip = Chip()
    host = Host(chip, link=False)
    host.write_prog(prog("uart_tx.pws", step_defs(64)))
    host.setpc(0, 0)
    host.run(1)
    chip.step(300)
    host.mbx_send(0, 0x55)
    chip.step(1000)
    d = chip.trace.wave("UART 55", [("TX (P0)", "uo", 0)], limit=700, first=1)
    assert d["traces"][0]["init"] == 1 and len(d["traces"][0]["edges"]) >= 8
    svg = waves.render(d, chip.clock_hz)
    assert svg.startswith("<svg") and "UART 55" in svg
