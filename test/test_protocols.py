"""More protocols the chip was not designed around: WS2812 LEDs, JTAG, PS/2.
Each one is firmware only."""

import os

import cocotb
from cocotb.triggers import ClockCycles, RisingEdge

from pwtb import Pw, step_defs, load_source  # sets up sys.path

GL = os.environ.get("GATES") == "yes"
skip_gl = {"skip": GL}


async def start(dut):
    pw = Pw(dut)
    await pw.start()
    return pw


async def settle(pw, cycles):
    await ClockCycles(pw.dut.clk, int(cycles))


# ------------------------------------------------------------------- WS2812
@cocotb.test(**skip_gl)
async def test_ws2812_strip(dut):
    pw = await start(dut)
    tick = 24  # 0.4 us at 60 MHz
    ws = step_defs(tick)
    ws["WSPIN"] = 0
    await pw.load_asm(0, load_source("ws2812.pws"), ws)
    await pw.run(0b0001)
    await settle(pw, 300)
    await pw.mbx_send(0, 1)
    await settle(pw, 72 * 72 + 130 * tick + 1500)

    edges = pw.edges(0)
    rises = [c for c, v in edges if v == 1]
    falls = [c for c, v in edges if v == 0]
    assert len(rises) == 72 and len(falls) == 72, (len(rises), len(falls))
    bits = []
    for r, f in zip(rises, falls):
        w = f - r
        assert w in (tick, 2 * tick), f"pulse width {w} clocks"
        bits.append(1 if w == 2 * tick else 0)
    for a, b in zip(rises, rises[1:]):
        assert b - a == 3 * tick, f"bit period {b - a}"
    data = [sum(bits[8 * i + k] << (7 - k) for k in range(8)) for i in range(9)]
    assert data == [0x80, 0x01, 0xA5, 0x00, 0xFF, 0x5A, 0x3C, 0xC3, 0x00], [hex(d) for d in data]
    # the line then stays low long enough to latch the LEDs (at least 50 us)
    assert pw.cycle - falls[-1] >= 3000


# --------------------------------------------------------------------- JTAG
NEXT = {
    "TLR": ("RTI", "TLR"), "RTI": ("RTI", "SELDR"), "SELDR": ("CAPDR", "SELIR"),
    "CAPDR": ("SHDR", "EX1DR"), "SHDR": ("SHDR", "EX1DR"), "EX1DR": ("PAUDR", "UPDR"),
    "PAUDR": ("PAUDR", "EX2DR"), "EX2DR": ("SHDR", "UPDR"), "UPDR": ("RTI", "SELDR"),
    "SELIR": ("CAPIR", "TLR"), "CAPIR": ("SHIR", "EX1IR"), "SHIR": ("SHIR", "EX1IR"),
    "EX1IR": ("PAIR", "UPIR"), "PAIR": ("PAIR", "EX2IR"), "EX2IR": ("SHIR", "UPIR"),
    "UPIR": ("RTI", "SELDR"),
}


async def jtag_tap(pw, idcode, log):
    """IEEE 1149.1 TAP with only an IDCODE register. TDO is input pin 0."""
    dut = pw.dut
    state, sr, tck_p = "EX2IR", 0, 0  # starts somewhere in the middle
    while True:
        await RisingEdge(dut.clk)
        uo = int(dut.uo_out.value)
        tck, tms, tdi = uo & 1, (uo >> 1) & 1, (uo >> 2) & 1
        if tck and not tck_p:
            if state == "SHDR":
                sr = ((sr >> 1) | (tdi << 31)) & 0xFFFFFFFF
            state = NEXT[state][tms]
            if state == "CAPDR":
                sr = idcode
            log.append(state)
        if not tck and tck_p:
            pw.set_ui(0, (sr & 1) if state == "SHDR" else 0)
        tck_p = tck


@cocotb.test(**skip_gl)
async def test_jtag_idcode(dut):
    pw = await start(dut)
    half = 80
    idcode = 0x2BA01477
    defs = step_defs(half)
    defs["TDOPIN"] = 0
    await pw.load_asm(0, load_source("jtag_master.pws"), defs)
    states = []
    cocotb.start_soon(jtag_tap(pw, idcode, states))
    await pw.run(0b0001)
    await settle(pw, 300)
    for _ in range(2):  # twice, the second time starting from Run-Test/Idle
        states.clear()
        await pw.mbx_send(0, 1)
        lo = await pw.mbx_recv(0)
        hi = await pw.mbx_recv(0)
        assert (hi << 16) | lo == idcode, f"read {(hi << 16) | lo:08x}"
        assert states.count("SHDR") == 32, "wrong number of shift clocks"
        assert states[3:5] == ["TLR"] * 2 and "TLR" in states[:4], "five TMS-high clocks must reach Test-Logic-Reset"
        assert states[5:9] == ["RTI", "SELDR", "CAPDR", "SHDR"]
        assert states[-3:] == ["EX1DR", "UPDR", "RTI"]
    assert (await pw.stat()) & 0xF0 == 0, "late flag set"


# --------------------------------------------------------------------- PS/2
async def ps2_send(pw, byte, parity_ok=True, stop=1, half=300):
    ones = bin(byte).count("1")
    parity = (ones + 1) & 1  # odd parity
    if not parity_ok:
        parity ^= 1
    bits = [0] + [(byte >> i) & 1 for i in range(8)] + [parity, stop]
    pw.set_ui(1, 1)
    pw.set_ui(2, 1)
    await ClockCycles(pw.dut.clk, half)
    for b in bits:
        pw.set_ui(2, b)
        await ClockCycles(pw.dut.clk, half // 2)
        pw.set_ui(1, 0)
        await ClockCycles(pw.dut.clk, half)
        pw.set_ui(1, 1)
        await ClockCycles(pw.dut.clk, half // 2)
    pw.set_ui(2, 1)
    await ClockCycles(pw.dut.clk, half)


@cocotb.test(**skip_gl)
async def test_ps2_receive(dut):
    pw = await start(dut)
    pw.set_ui(1, 1)
    pw.set_ui(2, 1)
    await pw.load_asm(2, load_source("ps2_rx.pws"))
    await pw.run(0b0100)
    await settle(pw, 300)
    for byte in [0x1C, 0xF0, 0x1C, 0xAA, 0x00, 0xFF, 0x5A]:
        await ps2_send(pw, byte)
        r = await pw.mbx_recv(2)
        assert r == 0x100 | byte, f"sent {byte:02x}, got {r:03x}"
    await ps2_send(pw, 0x33, parity_ok=False)
    r = await pw.mbx_recv(2)
    assert r == 0x033, f"parity error not flagged: {r:03x}"
    await ps2_send(pw, 0x44, stop=0)
    r = await pw.mbx_recv(2)
    assert r == 0x044, f"missing stop bit not flagged: {r:03x}"
    await ps2_send(pw, 0x99)
    assert await pw.mbx_recv(2) == 0x199


# ------------------------------------------------------------ Modbus RTU
def level_at(edges, t, initial=0):
    level = initial
    for c, v in edges:
        if c <= t:
            level = v
    return level


def uart_frames_8e1(edges, period):
    """Decode 11-bit characters (start, 8 data, even parity, stop) from pin edges.
    Returns [(byte, parity_ok, stop_ok, start_cycle)]."""
    out, i = [], 0
    while i < len(edges):
        c, lvl = edges[i]
        if lvl == 0:
            bits = [level_at(edges, c + period * (k + 0.5)) for k in range(11)]
            byte = sum(bits[1 + k] << k for k in range(8))
            out.append((byte, sum(bits[1:10]) % 2 == 0, bits[10] == 1, c))
            end = c + period * 11
            while i < len(edges) and edges[i][0] < end:
                i += 1
        else:
            i += 1
    return out


@cocotb.test(**skip_gl)
async def test_modbus_rtu_request(dut):
    pw = await start(dut)
    period = 100
    await pw.load_asm(0, load_source("modbus_rtu.pws"), step_defs(period))
    await pw.run(0b0001)
    await settle(pw, 300)
    # read 10 holding registers from unit 1: the standard's own example frame
    await pw.mbx_send(0, 0x0103)
    await pw.mbx_send(0, 0x0000)
    await pw.mbx_send(0, 0x000A)
    await settle(pw, 11 * 8 * period + 40 * period + 2000)
    chars = uart_frames_8e1(pw.edges(0), period)
    assert [c[0] for c in chars] == [0x01, 0x03, 0x00, 0x00, 0x00, 0x0A, 0xC5, 0xCD], \
        [hex(c[0]) for c in chars]
    assert all(c[1] for c in chars), "a character has the wrong parity"
    assert all(c[2] for c in chars), "a character has no stop bit"
    gaps = [b[3] - a[3] for a, b in zip(chars, chars[1:])]
    assert gaps == [11 * period] * 7, f"characters are not back to back: {gaps}"
    # a second frame with a different unit, function and values
    await pw.mbx_send(0, 0x1106)
    await pw.mbx_send(0, 0x1234)
    await pw.mbx_send(0, 0xABCD)
    await settle(pw, 11 * 8 * period + 40 * period + 2000)
    chars = uart_frames_8e1(pw.edges(0), period)
    second = [c for c in chars if c[3] > chars[7][3] + 11 * period * 3]
    body = [0x11, 0x06, 0x12, 0x34, 0xAB, 0xCD]
    crc = 0xFFFF
    for b in body:
        crc ^= b
        for _ in range(8):
            crc = (crc >> 1) ^ 0xA001 if crc & 1 else crc >> 1
    assert [c[0] for c in second] == body + [crc & 255, crc >> 8], [hex(c[0]) for c in second]
    # the line stays silent for at least 3.5 characters between the two frames
    assert second[0][3] - chars[7][3] >= (11 + 39) * period
    assert (await pw.stat()) & 0xF0 == 0, "late flag set"


# ------------------------------------------------------------------- DShot
def dshot_crc(v):
    return (v ^ (v >> 4) ^ (v >> 8)) & 0xF


@cocotb.test(**skip_gl)
async def test_dshot_frames(dut):
    pw = await start(dut)
    tick = 16  # about DShot300 at 36 MHz (15 clocks); DShot600 would be 7.5
    ds = step_defs(tick)
    ds["DSPIN"] = 0
    await pw.load_asm(0, load_source("dshot.pws"), ds)
    await pw.run(0b0001)
    await settle(pw, 300)
    sent = [(1046 << 1) | 0, (2047 << 1) | 1, (48 << 1) | 0]
    for v in sent:
        await pw.mbx_send(0, v)
        await settle(pw, (16 + 5) * 8 * tick + 600)
    edges = pw.edges(0)
    rises = [c for c, v in edges if v == 1]
    falls = [c for c, v in edges if v == 0]
    assert len(rises) == 48 and len(falls) == 48, (len(rises), len(falls))
    frames = []
    for f in range(3):
        word = 0
        for i in range(16):
            r, fl = rises[16 * f + i], falls[16 * f + i]
            assert fl - r in (3 * tick, 6 * tick), f"pulse of {fl - r} clocks"
            word = (word << 1) | (1 if fl - r == 6 * tick else 0)
            if i:
                assert r - rises[16 * f + i - 1] == 8 * tick, "bit period is not exact"
        frames.append(word)
    for word, v in zip(frames, sent):
        assert word >> 4 == v, f"{word:04x} {v:03x}"
        assert word & 0xF == dshot_crc(v), f"checksum {word & 0xF:x}"
    assert (await pw.stat()) & 0xF0 == 0, "late flag set"


# ------------------------------------------------------------------ 1-Wire
def dallas_crc8(data):
    """Reflected CRC-8 of Dallas/Maxim 1-Wire (x^8 + x^5 + x^4 + 1), start 0."""
    crc = 0
    for byte in data:
        for k in range(8):
            mix = (crc ^ (byte >> k)) & 1
            crc >>= 1
            if mix:
                crc ^= 0x8C
    return crc


class OneWireSlave:
    """A device that answers a reset and, after the Read ROM command (0x33), sends its
    64-bit ROM code. All its times are in microseconds, scaled by `us` clocks."""

    def __init__(self, us, rom):
        self.us, self.rom = us, rom
        self.m_low = False
        self.m_fall = self.m_rise = 0
        self.slave_low_until = 0
        self.present_at = None
        self.state = "idle"       # idle, command, send
        self.cmd, self.ncmd = 0, 0
        self.sample_at = None
        self.sent = 0
        self.low_log = []         # (what, duration in clocks) of the master's low pulses
        self.rx_bits = []

    def bus_low(self, cyc):
        return self.m_low or cyc < self.slave_low_until

    def clock(self, cyc, master_low):
        us = self.us
        if master_low and not self.m_low:                     # master pulls low
            self.m_fall = cyc
            if self.state == "send":
                bit = (self.rom[self.sent // 8] >> (self.sent % 8)) & 1
                self.sent += 1
                if self.sent == 64:
                    self.state = "idle"
                if bit == 0:
                    self.slave_low_until = cyc + 35 * us
            elif self.state == "command":
                self.sample_at = cyc + 30 * us
        if self.m_low and not master_low:                     # master releases
            self.m_rise = cyc
            width = cyc - self.m_fall
            self.low_log.append(width)
            if width >= 400 * us:                             # reset pulse
                self.present_at = cyc + 30 * us
                self.state, self.cmd, self.ncmd, self.sent = "command", 0, 0, 0
        self.m_low = master_low
        if self.present_at is not None and cyc == self.present_at:
            self.slave_low_until = cyc + 120 * us
            self.present_at = None
        if self.sample_at is not None and cyc == self.sample_at:
            bit = 0 if master_low else 1
            self.rx_bits.append(bit)
            self.cmd |= bit << self.ncmd
            self.ncmd += 1
            self.sample_at = None
            if self.ncmd == 8:
                self.state = "send" if self.cmd == 0x33 else "idle"


async def onewire_bus(pw, slave):
    dut = pw.dut
    cyc = 0
    while True:
        await RisingEdge(dut.clk)
        cyc += 1
        master_low = bool(int(dut.uio_oe.value) & ~int(dut.uio_out.value) & 1)
        slave.clock(cyc, master_low)
        pw.set_uio(0, 0 if slave.bus_low(cyc) else 1)


async def ow_cmd(pw, c, d=0):
    await pw.mbx_send(3, (c << 8) | d)
    return await pw.mbx_recv(3, limit=4000)


@cocotb.test(**skip_gl)
async def test_onewire_read_rom(dut):
    pw = await start(dut)
    tick = 60                      # one tick is 3 us, so 1 us is 20 clocks here (108 on the chip at 36 MHz)
    us = tick // 3
    rom_body = [0x28, 0x4A, 0x7B, 0x22, 0x91, 0x03, 0x16]
    rom = rom_body + [dallas_crc8(rom_body)]
    await pw.own_pins({8: 3})
    await pw.load_asm(3, load_source("onewire_master.pws"), step_defs(tick))
    slave = OneWireSlave(us, rom)
    cocotb.start_soon(onewire_bus(pw, slave))
    await pw.run(0b1000)
    await settle(pw, 200)
    assert await ow_cmd(pw, 1) == 1, "no presence pulse seen"
    await ow_cmd(pw, 4)
    await ow_cmd(pw, 2, 0x33)
    got = [await ow_cmd(pw, 3) for _ in range(8)]
    assert got == rom, [hex(g) for g in got]
    assert await ow_cmd(pw, 5) == 0, "the CRC of a valid ROM code must come out as 0"
    # every low pulse of the master has the exact length of the standard's timing
    t = slave.low_log
    assert t[0] == 160 * tick, f"reset pulse {t[0] / tick} ticks"
    cmd_bits = [0x33 >> k & 1 for k in range(8)]
    assert t[1:9] == [(2 if b else 20) * tick for b in cmd_bits], [x / tick for x in t[1:9]]
    assert all(x == 2 * tick for x in t[9:]) and len(t[9:]) == 64, "read slots"
    assert slave.sent == 64
    assert (await pw.stat()) & 0xF0 == 0, "late flag set"


class EmptyBus:
    """A bus with only the pull-up resistor."""
    def __init__(self):
        self.m_low = False

    def bus_low(self, cyc):
        return self.m_low

    def clock(self, cyc, master_low):
        self.m_low = master_low


@cocotb.test(**skip_gl)
async def test_onewire_no_device(dut):
    pw = await start(dut)
    tick = 60
    await pw.own_pins({8: 3})
    await pw.load_asm(3, load_source("onewire_master.pws"), step_defs(tick))
    cocotb.start_soon(onewire_bus(pw, EmptyBus()))
    await pw.run(0b1000)
    await settle(pw, 200)
    assert await ow_cmd(pw, 1) == 0, "presence reported on an empty bus"


# ------------------------------------------------- SPI flash device emulation
async def spi_master_xfer(pw, tx, nrx, half=100, abort_after=None):
    """Mode 0 master on ui[2] SCK, ui[3] MOSI, ui[4] CS. Sends the bytes in tx, then
    clocks nrx more bytes. Returns the MISO bytes seen during the whole transfer, and
    whether the chip drove MISO (uio_oe[0]) in every bit of it."""
    dut = pw.dut
    clk = dut.clk
    pw.set_ui(4, 0)
    await ClockCycles(clk, half)
    seen, driven = [], True
    nbits = 8 * (len(tx) + nrx)
    if abort_after is not None:
        nbits = abort_after
    byte = 0
    for i in range(nbits):
        out = tx[i // 8] if i // 8 < len(tx) else 0
        pw.set_ui(3, (out >> (7 - i % 8)) & 1)
        await ClockCycles(clk, half)
        pw.set_ui(2, 1)
        await ClockCycles(clk, 2)       # let the chip's output settle before sampling
        oe = int(dut.uio_oe.value) & 1
        driven = driven and bool(oe)
        bit = (int(dut.uio_out.value) & 1) if oe else 1
        byte = (byte << 1) | bit
        await ClockCycles(clk, half - 2)
        pw.set_ui(2, 0)
        if i % 8 == 7:
            seen.append(byte)
            byte = 0
    await ClockCycles(clk, half)
    pw.set_ui(4, 1)
    await ClockCycles(clk, half)
    return seen, driven


def flash_byte(addr16):
    return ((addr16 & 255) ^ (addr16 >> 8) ^ 0xA5) & 255


@cocotb.test(**skip_gl)
async def test_spi_flash_emulation(dut):
    pw = await start(dut)
    await pw.own_pins({8: 1})
    await pw.load_asm(1, load_source("spi_flash_slave.pws"))
    await pw.run(0b0010)
    await settle(pw, 300)
    pw.set_ui(4, 1)                      # CS high, SCK low
    await settle(pw, 100)
    assert (int(dut.uio_oe.value) & 1) == 0, "MISO is driven while CS is high"

    seen, driven = await spi_master_xfer(pw, [0x55], 2)          # unknown command
    assert seen[1:] == [0, 0], seen
    seen, driven = await spi_master_xfer(pw, [0x9F], 4)
    assert seen[1:] == [0xEF, 0x40, 0x18, 0x00], [hex(b) for b in seen]
    assert driven, "MISO was released while CS was low"
    assert (int(dut.uio_oe.value) & 1) == 0, "MISO is driven after CS rose"
    seen, driven = await spi_master_xfer(pw, [0x05], 3)
    assert seen[1:] == [0, 0, 0], seen
    seen, driven = await spi_master_xfer(pw, [0x03, 0x01, 0x23, 0xFE], 6)
    expect = [flash_byte((0x23FE + i) & 0xFFFF) for i in range(6)]
    assert seen[4:] == expect, ([hex(b) for b in seen[4:]], [hex(b) for b in expect])
    # a command cut short by CS rising must not leave the chip confused
    await spi_master_xfer(pw, [0x03, 0x00, 0x10], 0, abort_after=21)
    seen, driven = await spi_master_xfer(pw, [0x9F], 3)
    assert seen[1:] == [0xEF, 0x40, 0x18], [hex(b) for b in seen]
    assert (await pw.stat()) & 0xF0 == 0, "late flag set"


# ------------------------------------------------ I2C temperature sensor device
class I2CHost:
    """A bus master written for the test. SCL and SDA are open drain: a line is low when
    the host or the chip pulls it low, and the chip's pull is read from uio_oe/uio_out."""

    def __init__(self, pw, q=100):
        self.pw, self.q = pw, q
        self.scl = self.sda = 1
        self.chip_sda_low = False
        self.errors = []
        cocotb.start_soon(self._drive())

    async def _drive(self):
        dut = self.pw.dut
        while True:
            await RisingEdge(dut.clk)
            oe = int(dut.uio_oe.value)
            out = int(dut.uio_out.value)
            self.chip_sda_low = bool((oe & ~out) >> 1 & 1)
            if (oe & ~out) & 1:
                self.errors.append("the chip pulled SCL low")
            self.pw.set_uio(0, self.scl)
            self.pw.set_uio(1, 0 if (not self.sda or self.chip_sda_low) else 1)

    async def wait(self, n=1):
        await ClockCycles(self.pw.dut.clk, self.q * n)

    async def start(self):
        self.sda = 1
        self.scl = 1
        await self.wait()
        self.sda = 0
        await self.wait()
        self.scl = 0
        await self.wait()

    async def stop(self):
        self.sda = 0
        await self.wait()
        self.scl = 1
        await self.wait()
        self.sda = 1
        await self.wait(2)

    async def write_byte(self, value):
        for i in range(8):
            self.sda = (value >> (7 - i)) & 1
            await self.wait()
            self.scl = 1
            await self.wait(2)
            self.scl = 0
            await self.wait()
        self.sda = 1                  # release for the acknowledge
        await self.wait()
        self.scl = 1
        await self.wait()
        ack = self.chip_sda_low       # an acknowledge is the chip pulling SDA low
        await self.wait()
        self.scl = 0
        await self.wait()
        return ack

    async def read_byte(self, ack):
        self.sda = 1
        value = 0
        for i in range(8):
            await self.wait()
            self.scl = 1
            await self.wait()
            value = (value << 1) | (0 if self.chip_sda_low else 1)
            await self.wait()
            self.scl = 0
            await self.wait()
        self.sda = 0 if ack else 1
        await self.wait()
        self.scl = 1
        await self.wait(2)
        self.scl = 0
        await self.wait()
        self.sda = 1
        return value


async def sensor_read(host, reg=None, n=2, addr=0x48, stop=True):
    if reg is not None:
        await host.start()
        assert await host.write_byte(addr << 1), "address not acknowledged"
        assert await host.write_byte(reg), "pointer not acknowledged"
    await host.start()
    assert await host.write_byte((addr << 1) | 1), "read address not acknowledged"
    data = []
    for i in range(n):
        data.append(await host.read_byte(ack=(i != n - 1)))
    if stop:
        await host.stop()
    return data


@cocotb.test(**skip_gl)
async def test_i2c_sensor_emulation(dut):
    pw = await start(dut)
    await pw.own_pins({8: 2, 9: 2})
    await pw.load_asm(2, load_source("i2c_sensor_slave.pws"))
    await pw.run(0b0100)
    await settle(pw, 300)
    host = I2CHost(pw)
    await settle(pw, 100)

    # temperature register: 25.0 C, and it moves by 1/16 degree after each complete read
    assert await sensor_read(host, reg=0) == [0x19, 0x00]
    assert await sensor_read(host, reg=0) == [0x19, 0x10]
    # limits are fixed
    assert await sensor_read(host, reg=2) == [0x4B, 0x00]
    assert await sensor_read(host, reg=3) == [0x50, 0x00]
    # config starts at 0x60A0 and can be written
    assert await sensor_read(host, reg=1) == [0x60, 0xA0]
    await host.start()
    assert await host.write_byte(0x48 << 1)
    assert await host.write_byte(0x01)
    assert await host.write_byte(0x12)
    assert await host.write_byte(0x34)
    await host.stop()
    assert await sensor_read(host, reg=1) == [0x12, 0x34]
    # a write to a read-only register is acknowledged and changes nothing
    await host.start()
    assert await host.write_byte(0x48 << 1)
    assert await host.write_byte(0x02)
    assert await host.write_byte(0xFF)
    assert await host.write_byte(0xFF)
    await host.stop()
    assert await sensor_read(host, reg=2) == [0x4B, 0x00]
    # the pointer stays, so a plain read repeats the same register
    assert await sensor_read(host, reg=None) == [0x4B, 0x00]
    # a device with another address is not acknowledged and the chip stays off the bus
    await host.start()
    assert not await host.write_byte(0x49 << 1), "wrong address was acknowledged"
    await host.stop()
    assert await sensor_read(host, reg=0) == [0x19, 0x20]
    assert not host.errors, host.errors
    assert (await pw.stat()) & 0xF0 == 0, "late flag set"


# ----------------------------------------------------------------- RC5 (IR)
@cocotb.test(**skip_gl)
async def test_rc5_manchester_frames(dut):
    pw = await start(dut)
    tick = 40                       # half a bit; 889 us on the real remote
    await pw.load_asm(0, load_source("rc5_ir.pws"), step_defs(tick))
    await pw.run(0b0001)
    await settle(pw, 300)
    frames = [0b11_0_00101_110101, 0b11_1_11111_000000, 0b10_0_01010_101010]
    for fr in frames:
        await pw.mbx_send(0, fr)
        await settle(pw, 40 * tick)
    edges = pw.edges(0)
    # find each frame by its first rising edge (S1 = 1 starts low then goes high)
    starts = []
    for c, v in edges:
        if v == 1 and (not starts or c > starts[-1] + 33 * tick):
            starts.append(c - 0)
    assert len(starts) == 3, starts
    for fr, t0 in zip(frames, starts):
        # the first half of S1 is low, so the frame begins one tick before its first rise
        base = t0 - tick
        word = 0
        for i in range(14):
            first = level_at(edges, base + (2 * i + 0.5) * tick)
            second = level_at(edges, base + (2 * i + 1.5) * tick)
            assert first != second, f"bit {i} has no transition in the middle"
            word = (word << 1) | (1 if second == 1 else 0)
        assert word == fr, f"{word:014b} != {fr:014b}"
    assert (await pw.stat()) & 0xF0 == 0, "late flag set"
