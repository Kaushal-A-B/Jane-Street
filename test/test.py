import os
import random

import cocotb
from cocotb.triggers import ClockCycles, RisingEdge

import sigrok_util as sr
from pwtb import CLRLATE, Pw, step_defs, load_source, uart_decode  # sets up sys.path
import pwasm  # noqa: E402
from pwmodel import Thread  # noqa: E402


# Gate-level runs are slow, so they only run a subset.
GL = os.environ.get("GATES") == "yes"
skip_gl = {"skip": GL}


# ---------------------------------------------------------------- helpers
async def reset_and_start(dut):
    pw = Pw(dut)
    await pw.start()
    return pw


async def settle(pw, cycles):
    await ClockCycles(pw.dut.clk, cycles)


# ------------------------------------------------------------- host link
@cocotb.test()
async def test_host_link_and_basic_thread(dut):
    pw = await reset_and_start(dut)
    src = """
        li   r1, 0xBEEF
        csrr r2, TID
        halt
    """
    await pw.load_asm(2, src)
    await pw.run(0b0100)
    await pw.wait_halt(0b0100)
    assert await pw.reg(2, 1) == 0xBEEF
    assert await pw.reg(2, 2) == 2
    assert (await pw.pc(2)) & 0xFF == 4


# -------------------------------------------- random lockstep vs. model
ALU_FORMS = ["ldi", "ldh", "addi", "andi", "ori", "xori", "mov", "add", "sub",
             "and", "or", "xor", "shli", "shri", "tid"]
TESTS = ["tz", "tbit", "teq", "tltu", "teqi"]


def gen_program(rng, prefix):
    lines = []
    lab = [0]

    def rr(excl=()):
        return rng.choice([x for x in range(8) if x not in excl])

    def alu(excl=()):
        k = rng.choice(ALU_FORMS)
        d, s = rr(excl), rr()
        if k in ("ldi", "ldh", "andi", "ori", "xori"):
            return f"{k} r{d}, {rng.randrange(256)}"
        if k == "addi":
            return f"addi r{d}, {rng.randrange(-128, 128)}"
        if k in ("shli", "shri"):
            return f"{k} r{d}, {rng.randrange(16)}"
        if k == "tid":
            return f"csrr r{d}, TID"
        return f"{k} r{d}, r{s}"

    def test_instr():
        k = rng.choice(TESTS)
        a, b = rr(), rr()
        if k == "tz":
            return f"tz r{a}"
        if k == "tbit":
            return f"tbit r{a}, {rng.randrange(16)}"
        if k == "teqi":
            return f"teqi r{a}, {rng.randrange(256)}"
        return f"{k} r{a}, r{b}"

    for r in range(8):
        lines.append(f"ldi r{r}, {rng.randrange(256)}")
        if r < 4:
            lines.append(f"ldh r{r}, {rng.randrange(256)}")
    for _ in range(rng.randrange(6, 11)):
        c = rng.random()
        if c < 0.5:
            lines.append(alu())
        elif c < 0.7:
            lines.append(test_instr())
            lab[0] += 1
            lines.append(f"{rng.choice(['bt', 'bf'])} {prefix}f{lab[0]}")
            for _ in range(rng.randrange(1, 4)):
                lines.append(alu())
            lines.append(f"{prefix}f{lab[0]}:")
        elif c < 0.85:
            lines.append(f"ldi r7, {rng.randrange(1, 6)}")
            lab[0] += 1
            lines.append(f"{prefix}l{lab[0]}:")
            for _ in range(rng.randrange(1, 4)):
                lines.append(alu(excl=(7,)))
            lines.append(f"djnz r7, {prefix}l{lab[0]}")
        else:
            lines.append(f"call {prefix}sub")
    lines.append("halt")
    lines.append(f"{prefix}sub:")
    for _ in range(rng.randrange(1, 4)):
        lines.append(alu(excl=(7,)))
    lines.append("ret")
    return "\n".join(lines)


@cocotb.test()
async def test_random_lockstep(dut):
    pw = await reset_and_start(dut)
    rng = random.Random(1234)
    for it in range(1 if GL else 6):
        progs, imem = {}, [0] * 160
        for t in range(4):
            while True:
                src = gen_program(rng, f"t{t}_")
                try:
                    words, _ = pwasm.assemble(src, base=40 * t)
                except pwasm.AsmError:
                    continue
                if len(words) <= 40:
                    break
            progs[t] = words
            for i, w in enumerate(words):
                imem[40 * t + i] = w
        await pw.frame(0x03, 0, 0)  # RUN none
        await pw.frame(0x04, 0, 0xF)  # PCRST all
        for t in range(4):
            await pw.write_prog(progs[t], 40 * t)
            await pw.frame(0x0C, t, 40 * t)
        await pw.run(0xF)
        await pw.wait_halt(0xF)
        for t in range(4):
            m = Thread(t, imem)
            m.pc = 40 * t
            assert m.run(), "model did not halt"
            for r in range(8):
                got = await pw.reg(t, r)
                assert got == m.r[r], (
                    f"iter {it} thread {t} r{r}: rtl {got:04x} model {m.r[r]:04x}")
            v = await pw.pc(t)
            assert v & 0xFF == m.pc and (v >> 8) & 1 == m.f, (
                f"iter {it} thread {t} pc/flag: rtl {v:03x} model {m.pc:02x}/{m.f}")
    dut._log.info("random lockstep passed")


# ------------------------------------------------------------------- UART
async def uart_send(pw, data, period):
    await pw.load_asm(0, load_source("uart_tx.pws"), step_defs(period))
    await pw.run(0b0001)
    for b in data:
        await pw.mbx_send(0, b)
        await settle(pw, period * 14)
    await settle(pw, period * 4)


@cocotb.test()
async def test_uart_tx_exact_timing(dut):
    pw = await reset_and_start(dut)
    data = [0x55, 0xA3, 0x00, 0xFF, 0x7E]
    period = 64
    await uart_send(pw, data, period)
    edges = pw.edges(0)
    frames = uart_decode(edges, period)
    pw.wave("uart_tx", "UART transmit: 55 A3 00 FF 7E, 8N1, 64 clocks per bit", [("TX  (P0)", "uo", 0)],
            limit=5 * 10 * 64 + 120, note="every edge is a multiple of 64 clocks from the start bit")
    assert [f[0] for f in frames] == data, f"decoded {[hex(f[0]) for f in frames]}"
    sr.check(dut, pw, "uart", [("uo", 0)], "uart:rx=0:baudrate=781250", "uart=rx-data", [f"{b:02X}" for b in data])
    # every edge is an exact multiple of the bit period from its frame start
    for _, start in frames:
        for c, _ in edges:
            if start <= c < start + period * 10:
                assert (c - start) % period == 0, f"edge off grid at {c - start}"
    assert (await pw.stat()) & 0xF0 == 0, "late flag set"


@cocotb.test(**skip_gl)
async def test_uart_tx_too_fast_sets_late(dut):
    pw = await reset_and_start(dut)
    await pw.load_asm(0, load_source("uart_tx.pws"), step_defs(20))
    await pw.run(0b0001)
    await pw.mbx_send(0, 0x55)
    await settle(pw, 600)
    assert (await pw.stat()) & 0x10, "a program that cannot keep up must report it"
    # the same program at a rate it can sustain does not
    await pw.frame(0x03, 0, 0)
    await pw.frame(0x04, 0, 0xF)
    await pw.frame(0x0B, 0, 0xF)
    await pw.load_asm(0, load_source("uart_tx.pws"), step_defs(24))
    await pw.run(0b0001)
    await pw.mbx_send(0, 0x55)
    await settle(pw, 600)
    assert (await pw.stat()) & 0xF0 == 0


@cocotb.test(**skip_gl)
async def test_uart_tx_fractional_baud(dut):
    pw = await reset_and_start(dut)
    period = 433.33333  # not an integer number of clocks
    data = [0x55, 0xA5, 0x3C]
    await pw.own_pins({})
    await pw.load_asm(0, load_source("uart_tx.pws"), step_defs(period))
    await pw.run(0b0001)
    for b in data:
        await pw.mbx_send(0, b)
        await settle(pw, int(period * 12))
    edges = pw.edges(0)
    frames = uart_decode(edges, period)
    assert [f[0] for f in frames] == data
    actual = (1 << 24) / round((1 << 24) / period)
    for _, start in frames:
        for c, _ in edges:
            if start <= c < start + period * 10:
                n = round((c - start) / actual)
                assert abs((c - start) - n * actual) <= 1.0, (
                    f"edge {c - start} vs ideal {n * actual:.2f}")


@cocotb.test(**skip_gl)
async def test_uart_rx(dut):
    pw = await reset_and_start(dut)
    period = 64
    pw.set_ui(0, 1)  # RX idles high
    defs = step_defs(period)
    defs["RXPIN"] = 0
    await pw.load_asm(1, load_source("uart_rx.pws"), defs)
    await pw.run(0b0010)
    await settle(pw, 200)

    async def drive(byte, bit_clocks, stop=1):
        bits = [0] + [(byte >> i) & 1 for i in range(8)] + [stop]
        for b in bits:
            pw.set_ui(0, b)
            await ClockCycles(dut.clk, bit_clocks)
        pw.set_ui(0, 1)
        await ClockCycles(dut.clk, 20)

    # nominal and +/-3% baud error
    for byte, bc in [(0x55, 64), (0xA3, 62), (0x00, 66), (0xFF, 64), (0x7E, 62), (0x81, 66)]:
        await drive(byte, bc)
        got = await pw.mbx_recv(1)
        assert got == byte, f"sent {byte:02x} at {bc} clocks/bit, got {got:02x}"

    # a glitch shorter than half a bit must be ignored
    pw.set_ui(0, 0)
    await ClockCycles(dut.clk, 12)
    pw.set_ui(0, 1)
    await ClockCycles(dut.clk, 200)
    assert (await pw.stat()) & 0x2000 == 0, "glitch produced a byte"

    # a frame with a bad stop bit is dropped, the next good frame still works
    await drive(0x33, 64, stop=0)
    await ClockCycles(dut.clk, 3 * 64)
    assert (await pw.stat()) & 0x2000 == 0, "framing error was delivered"
    await drive(0x96, 64)
    assert await pw.mbx_recv(1) == 0x96


# -------------------------------------------------------------------- SPI
async def spi_slave(pw, reply, captured):
    dut = pw.dut
    uo = int(dut.uo_out.value)
    sck_p, cs_p = (uo >> 1) & 1, (uo >> 3) & 1
    shin = shout = 0
    nbits = 0
    queue = list(reply)
    while True:
        await RisingEdge(dut.clk)
        uo = int(dut.uo_out.value)
        sck, mosi, cs = (uo >> 1) & 1, (uo >> 2) & 1, (uo >> 3) & 1
        if cs_p and not cs:
            shout = queue.pop(0) if queue else 0
            nbits, shin = 0, 0
            pw.set_ui(1, (shout >> 7) & 1)
        if not cs:
            if sck and not sck_p:
                shin = ((shin << 1) | mosi) & 0xFF
                nbits += 1
            if not sck and sck_p:
                shout = (shout << 1) & 0xFF
                pw.set_ui(1, (shout >> 7) & 1)
        if cs and not cs_p and nbits == 8:
            captured.append(shin)
        sck_p, cs_p = sck, cs


@cocotb.test()
async def test_spi_master(dut):
    pw = await reset_and_start(dut)
    half = 80
    defs = step_defs(half)
    defs["MISOPIN"] = 1
    await pw.own_pins({1: 2, 2: 2, 3: 2})
    await pw.load_asm(2, load_source("spi_master.pws"), defs)
    reply = [0xA5, 0x3C, 0xC3, 0x00]
    captured = []
    await pw.run(0b0100)
    await settle(pw, 300)  # let the program drive CS high first
    cocotb.start_soon(spi_slave(pw, reply, captured))
    sent = [0x9C, 0x00, 0xFF, 0x42]
    got = []
    for b in sent:
        await pw.mbx_send(2, b)
        got.append(await pw.mbx_recv(2))
    assert captured == sent, f"slave saw {[hex(x) for x in captured]}"
    chans = [("uo", 1), ("uo", 2), ("ui", 1), ("uo", 3)]  # SCK, MOSI, MISO, CS
    spi = "spi:clk=0:mosi=1:miso=2:cs=3:cpol=0:cpha=0:cs_polarity=active-low"
    sr.check(dut, pw, "spi mosi", chans, spi, "spi=mosi-data", [f"{b:02X}" for b in sent])
    sr.check(dut, pw, "spi miso", chans, spi, "spi=miso-data", [f"{b:02X}" for b in reply])
    assert got == reply, f"master read {[hex(x) for x in got]}"
    pw.wave("spi_master", "SPI master, mode 0: bytes 9C 00 FF 42", [("CS  (P3)", "uo", 3), ("SCK (P1)", "uo", 1), ("MOSI (P2)", "uo", 2)],
            first=1, limit=4 * 16 * 160 + 4 * 400, note="SCK period 160 clocks")
    rises = [c for c, v in pw.edges(1) if v == 1]
    gaps = {b - a for a, b in zip(rises, rises[1:]) if b - a < 200}
    assert gaps == {2 * half}, f"SCK period varies: {gaps}"
    assert (await pw.stat()) & 0xF0 == 0, "late flag set"


# --------------------------------------------------- thread independence
BUSY = """
loop:
        addi r0, 1
        xori r1, 255
        csrr r2, PINS
        add  r3, r2
        jmp  loop
"""


async def uart_run(dut, others_busy):
    pw = await reset_and_start(dut)
    period = 100.7
    await pw.own_pins({})
    await pw.load_asm(0, load_source("uart_tx.pws"), step_defs(period))
    mask = 0b0001
    if others_busy:
        for t in (1, 2, 3):
            await pw.load_asm(t, BUSY, base=40 * t)
            mask |= 1 << t
    await pw.run(mask)
    for b in (0x55, 0xA5):
        await pw.mbx_send(0, b)
        await settle(pw, int(period * 12))
    edges = pw.edges(0)
    first = next(c for c, v in edges if v == 0)
    rel = [c - first for c, v in edges if c >= first]
    pw.stop()
    return rel


@cocotb.test(**skip_gl)
async def test_threads_do_not_disturb_each_other(dut):
    quiet = await uart_run(dut, False)
    busy = await uart_run(dut, True)
    assert quiet == busy, "edge timing changed when other threads ran"
    dut._log.info(f"{len(quiet)} edges identical with and without 3 busy threads")


# ------------------------------------------------------- deadline monitor
@cocotb.test()
async def test_late_flag(dut):
    pw = await reset_and_start(dut)
    src = """
        li   r1, STEP_LO
        csrw r1, STEPL
        ldi  r1, STEP_HI
        csrw r1, STEPH
        ldi  r6, T_RUN
        csrw r6, TCFG
loop:
        sync
        addi r0, 1
        addi r0, 1
        addi r0, 1
        addi r0, 1
        addi r0, 1
        addi r0, 1
        addi r0, 1
        addi r0, 1
        addi r0, 1
        jmp  loop
    """
    await pw.load_asm(3, src, step_defs(16))
    await pw.run(0b1000)
    await settle(pw, 600)
    st = await pw.stat()
    assert st & 0x80, f"thread 3 should report a missed deadline, stat={st:04x}"
    assert st & 0x70 == 0
    await pw.frame(0x03, 0, 0)  # halt all threads
    await pw.frame(0x04, 0, 0xF)  # reset thread state, stops the bit clocks
    await pw.frame(CLRLATE, 0, 0b1000)
    assert (await pw.stat()) & 0x80 == 0


@cocotb.test()
async def test_late_flag_is_cleared_only_by_its_own_clrlate(dut):
    """Found by mutation testing (tools/mutate.py): a mutant that cleared every thread's late flag on any host command
    survived. The thread here goes late once and then stops its own bit clock, so nothing sets the flag again."""
    pw = await reset_and_start(dut)
    src = """
        li   r1, STEP_LO
        csrw r1, STEPL
        ldi  r1, STEP_HI
        csrw r1, STEPH
        ldi  r6, T_RUN
        csrw r6, TCFG
        sync
""" + "        addi r0, 1\n" * 18 + """
        ldi  r6, 0
        csrw r6, TCFG           ; the bit clock stops, so the flag stays where it is
        halt
    """
    await pw.load_asm(3, src, step_defs(16))
    await pw.run(0b1000)
    await pw.wait_halt(0b1000)
    assert (await pw.stat()) & 0x80, "thread 3 should have gone late"
    assert (await pw.stat()) & 0x80, "reading STAT cleared the late flag"
    await pw.frame(CLRLATE, 0, 0b0111)
    assert (await pw.stat()) & 0x80, "CLRLATE for other threads cleared thread 3's late flag"
    await pw.frame(0x0A, 3, 0)                 # another host command (RDPC)
    assert (await pw.stat()) & 0x80, "another host command cleared the late flag"
    await pw.frame(CLRLATE, 0, 0b1000)
    assert (await pw.stat()) & 0x80 == 0, "CLRLATE did not clear it"


# -------------------------------------------------------------------- I2C
class I2CSlave:
    """Behavioural I2C device: write sets a register pointer then data,
    read returns mem[ptr++]. Optionally stretches SCL after each byte."""

    def __init__(self, addr7=0x21, stretch=0):
        self.addr7, self.stretch = addr7, stretch
        self.mem = [0x10, 0x20, 0x30, 0x40, 0, 0, 0, 0]
        self.ptr = 0
        self.sda_low = False
        self.scl_hold_until = 0
        self.state, self.cnt, self.sh = "idle", 0, 0
        self.master_ack = False
        self.byte_log = []

    def start(self):
        self.state, self.cnt, self.sh, self.sda_low = "addr", 0, 0, False

    def stop(self):
        self.state, self.sda_low = "idle", False

    def rise(self, sda):
        self.cnt += 1
        if self.state in ("addr", "reg", "data") and self.cnt <= 8:
            self.sh = ((self.sh << 1) | sda) & 0xFF
        if self.state == "tx" and self.cnt == 9:
            self.master_ack = (sda == 0)

    def drive_bit(self, byte, i):
        self.sda_low = not ((byte >> (7 - i)) & 1)

    def fall(self, cyc):
        st = self.state
        if st in ("addr", "reg", "data"):
            if self.cnt == 8:
                self.byte_log.append((st, self.sh))
                ok = True
                if st == "addr":
                    ok = (self.sh >> 1) == self.addr7
                    self.rw = self.sh & 1
                elif st == "reg":
                    self.ptr = self.sh & 7
                else:
                    self.mem[self.ptr & 7] = self.sh
                    self.ptr += 1
                self.sda_low = ok
                self.ok = ok
                if self.stretch:
                    self.scl_hold_until = cyc + self.stretch
            elif self.cnt == 9:
                self.sda_low = False
                self.cnt = 0
                if not self.ok:
                    self.state = "idle"
                elif st == "addr":
                    if self.rw:
                        self.state = "tx"
                        self.drive_bit(self.mem[self.ptr & 7], 0)
                    else:
                        self.state = "reg"
                elif st == "reg":
                    self.state = "data"
        elif st == "tx":
            if 1 <= self.cnt <= 7:
                self.drive_bit(self.mem[self.ptr & 7], self.cnt)
            elif self.cnt == 8:
                self.sda_low = False
            elif self.cnt == 9:
                self.cnt = 0
                if self.master_ack:
                    self.ptr += 1
                    self.drive_bit(self.mem[self.ptr & 7], 0)
                else:
                    self.state = "idle"


async def i2c_bus(pw, slave):
    dut = pw.dut
    scl_p = sda_p = 1
    cyc = 0
    while True:
        await RisingEdge(dut.clk)
        cyc += 1
        oe = int(dut.uio_oe.value)
        out = int(dut.uio_out.value)
        low = oe & ~out
        scl = 0 if ((low & 1) or cyc < slave.scl_hold_until) else 1
        sda = 0 if ((low >> 1) & 1 or slave.sda_low) else 1
        if scl and scl_p:
            if sda_p and not sda:
                slave.start()
            elif not sda_p and sda:
                slave.stop()
        if scl and not scl_p:
            slave.rise(sda)
        if not scl and scl_p:
            slave.fall(cyc)
        pw.set_uio(0, scl)
        pw.set_uio(1, sda)
        scl_p, sda_p = scl, sda


async def i2c_cmd(pw, c, d=0):
    await pw.mbx_send(3, (c << 8) | d)
    return await pw.mbx_recv(3)


async def i2c_session(pw):
    """write 2 bytes to regs 1,2 then read them back with a repeated START"""
    S, W_, RA, RN, P = 1, 2, 3, 4, 5
    acks = []
    await i2c_cmd(pw, S)
    acks.append(await i2c_cmd(pw, W_, 0x42))
    acks.append(await i2c_cmd(pw, W_, 0x01))
    acks.append(await i2c_cmd(pw, W_, 0xAB))
    acks.append(await i2c_cmd(pw, W_, 0xCD))
    await i2c_cmd(pw, P)
    await i2c_cmd(pw, S)
    acks.append(await i2c_cmd(pw, W_, 0x42))
    acks.append(await i2c_cmd(pw, W_, 0x01))
    await i2c_cmd(pw, S)  # repeated start
    acks.append(await i2c_cmd(pw, W_, 0x43))
    r1 = await i2c_cmd(pw, RA)
    r2 = await i2c_cmd(pw, RN)
    await i2c_cmd(pw, P)
    return acks, r1, r2


@cocotb.test(**skip_gl)
async def test_i2c_master(dut):
    pw = await reset_and_start(dut)
    tick = 125  # quarter period: 100 kHz at 50 MHz
    await pw.own_pins({8: 3, 9: 3})
    await pw.load_asm(3, load_source("i2c_master.pws"), step_defs(tick))
    slave = I2CSlave()
    cocotb.start_soon(i2c_bus(pw, slave))
    await pw.run(0b1000)
    await settle(pw, 200)
    acks, r1, r2 = await i2c_session(pw)
    assert acks == [0] * 7, f"acks {acks}"
    assert slave.mem[1:3] == [0xAB, 0xCD], f"slave memory {slave.mem}"
    assert (r1, r2) == (0xAB, 0xCD), f"read back {r1:02x} {r2:02x}"
    sr.check(dut, pw, "i2c", [("bus", 0), ("bus", 1)], "i2c:scl=0:sda=1",
             "i2c=address-write:address-read:data-write:data-read",
             strip=lambda g: [x for x in g if x not in ("Write", "Read")],
             expect=["Address write: 21", "Data write: 01", "Data write: AB", "Data write: CD",
              "Address write: 21", "Data write: 01", "Address read: 21", "Data read: AB", "Data read: CD"])
    # address that nobody owns is not acknowledged
    await i2c_cmd(pw, 1)
    nack = await i2c_cmd(pw, 2, 0x50)
    await i2c_cmd(pw, 5)
    assert nack == 1, "wrong address was acknowledged"
    # SCL release edges are exactly four ticks apart inside a byte
    pw.wave("i2c_master", "I2C master, 100 kHz: write 2 bytes, read them back", [("SCL (P8)", "oe", 0, True), ("SDA (P9)", "oe", 1, True)],
            limit=30000, note="open drain: the line is low while the output enable is on")
    rel = [c for c, v in pw.edges(0, "oe") if v == 0]
    gaps = [b - a for a, b in zip(rel, rel[1:])]
    assert gaps.count(4 * tick) >= 40, f"SCL period not exact: {sorted(set(gaps))}"
    assert (await pw.stat()) & 0xF0 == 0, "late flag set"


@cocotb.test(**skip_gl)
async def test_i2c_clock_stretching(dut):
    pw = await reset_and_start(dut)
    await pw.own_pins({8: 3, 9: 3})
    await pw.load_asm(3, load_source("i2c_master.pws"), step_defs(125))
    slave = I2CSlave(stretch=700)
    cocotb.start_soon(i2c_bus(pw, slave))
    await pw.run(0b1000)
    await settle(pw, 200)
    acks, r1, r2 = await i2c_session(pw)
    assert acks == [0] * 7 and (r1, r2) == (0xAB, 0xCD), f"{acks} {r1:02x} {r2:02x}"
    assert slave.mem[1:3] == [0xAB, 0xCD]
    assert (await pw.stat()) & 0xF0 == 0, "late flag set while stretching"


# --------------------------------------- everything at once, one per thread
@cocotb.test(**skip_gl)
async def test_four_protocols_at_once(dut):
    pw = await reset_and_start(dut)
    pw.set_ui(0, 1)
    period = 64
    await pw.own_pins({1: 2, 2: 2, 3: 2, 4: 3})
    rx = step_defs(period)
    rx["RXPIN"] = 0
    spi = step_defs(80)
    spi["MISOPIN"] = 1
    ws = step_defs(24)
    ws["WSPIN"] = 4
    await pw.load_asm(0, load_source("uart_tx.pws"), step_defs(period), base=0)
    await pw.load_asm(1, load_source("uart_rx.pws"), rx, base=27)
    await pw.load_asm(2, load_source("spi_master.pws"), spi, base=61)
    await pw.load_asm(3, load_source("ws2812.pws"), ws, base=99)
    captured = []
    await pw.run(0b1111)
    await settle(pw, 300)
    cocotb.start_soon(spi_slave(pw, [0x6D], captured))

    async def feed_rx(byte):
        for b in [0] + [(byte >> i) & 1 for i in range(8)] + [1]:
            pw.set_ui(0, b)
            await ClockCycles(dut.clk, period)
        pw.set_ui(0, 1)

    # start UART TX, UART RX, SPI and the LED strip at the same moment
    await pw.mbx_send(0, 0x5A)
    cocotb.start_soon(feed_rx(0xC3))
    await pw.mbx_send(2, 0x9C)
    await pw.mbx_send(3, 1)
    await settle(pw, 72 * 72 + 130 * 24 + 1500)

    assert await pw.mbx_recv(1) == 0xC3, "UART RX byte wrong"
    assert await pw.mbx_recv(2) == 0x6D, "SPI reply wrong"
    assert captured == [0x9C], f"SPI slave saw {captured}"
    edges = pw.edges(0)
    frames = uart_decode(edges, period)
    assert [f[0] for f in frames] == [0x5A], f"UART TX sent {frames}"
    start = frames[0][1]
    for c, _ in edges:
        if start <= c < start + period * 10:
            assert (c - start) % period == 0, "UART TX edge moved under load"
    pw.wave("four_at_once", "Four protocols at once: UART, SPI, LED strip, each on its own thread",
            [("UART TX (P0)", "uo", 0), ("SPI CS (P3)", "uo", 3), ("SPI SCK (P1)", "uo", 1), ("SPI MOSI (P2)", "uo", 2),
             ("WS2812 (P4)", "uo", 4)], limit=6500, note="the UART edges are the same as when it runs alone")
    led = pw.edges(4)
    rises = [c for c, v in led if v == 1]
    falls = [c for c, v in led if v == 0]
    assert len(rises) == 72, f"LED strip sent {len(rises)} bits"
    assert all(b - a == 72 for a, b in zip(rises, rises[1:])), "LED bit period moved under load"
    assert all(f - r in (24, 48) for r, f in zip(rises, falls)), "LED pulse width moved under load"
    assert (await pw.stat()) & 0xF0 == 0, "a thread missed a deadline"


# ------------------------------------- rewriting TCFG while the bit clock runs must not restart its phase
@cocotb.test(**skip_gl)
async def test_tcfg_rewrite_keeps_the_phase(dut):
    """Found by mutation testing: nothing wrote TCFG while the bit clock was running, so reloading the phase on every
    write looked the same as reloading it only when the clock is started."""
    pw = await reset_and_start(dut)
    period = 70
    src = """
        li   r1, STEP_LO
        csrw r1, STEPL
        ldi  r1, STEP_HI
        csrw r1, STEPH
        li   r1, 0x4000
        csrw r1, INIT            ; a phase that is not the reset value
        ldi  r2, T_RUN
        csrw r2, TCFG
        ldi  r4, 0
        ldi  r5, 12
tick:
        xori r4, 1
        csrw r4, TOUT            ; every tick toggles P0
        sync
        ldi  r3, 6
        teq  r5, r3
        bf   noset
        csrw r2, TCFG            ; the same value again, in the middle of the run
noset:
        djnz r5, tick
        ldi  r2, 0
        csrw r2, TCFG
        halt
"""
    await pw.load_asm(0, src, step_defs(period))
    await pw.run(0b0001)
    await pw.wait_halt(0b0001)
    edges = [c for c, _ in pw.edges(0)]
    gaps = [b - a for a, b in zip(edges[1:], edges[2:])]
    assert set(gaps) == {period}, f"the tick grid moved when TCFG was rewritten: {sorted(set(gaps))}"
    assert (await pw.stat()) & 0xF0 == 0, "late flag set"
