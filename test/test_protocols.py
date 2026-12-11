"""More protocols the chip was not designed around: WS2812 LEDs, JTAG, PS/2.
Each one is firmware only."""

import os
import re

import cocotb
from cocotb.triggers import ClockCycles, RisingEdge

import sigrok_util as sr
from pwtb import Pw, step_defs, load_source  # sets up sys.path

with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src", "pw_core.v")) as f:
    RAM_WORDS = int(re.search(r"localparam RAM_WORDS = (\d+);", f.read()).group(1))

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
    sr.check(dut, pw, "ws2812", [("uo", 0)], "rgb_led_ws281x:din=0", "rgb_led_ws281x", rate=60_000_000,
             strip=lambda g: [x for x in g if x.startswith("#")], expect=["#0180a5", "#ff005a", "#c33c00"])  # G, R, B order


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
    sr.check(dut, pw, "jtag", [("uo", 0), ("uo", 1), ("uo", 2), ("ui", 0)], "jtag:tck=0:tms=1:tdi=2:tdo=3", "jtag=bitstring-tdo",
             expect=["DR TDO: 00101011101000000001010001110111 (0x2ba01477), 32 bits"] * 2)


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
    pw.wave("modbus_rtu", "Modbus RTU request 01 03 00 00 00 0A + CRC C5 CD (8E1)", [("TX (P0)", "uo", 0)], limit=8 * 11 * 100 + 200)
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
    sr.check(dut, pw, "modbus", [("uo", 0)], "uart:tx=0:baudrate=19200:parity=even,modbus", "modbus", rate=1_920_000,
             expect=["Slave ID: 1", "Function 3: Read Holding Registers", "Start at address 0x0 / 30001", "Read 10 units of data",
                     "CRC correct", "Slave ID: 17", "Function 6: Write Single Register", "Address 0x1234 / 34660",
                     "Register Value 0xABCD / 43981", "CRC correct"])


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
    pw.wave("dshot", "DShot frame: throttle 1046, 16 bits of 8 ticks", [("ESC signal (P0)", "uo", 0)], limit=16 * 8 * 16 + 200)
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
    sr.check(dut, pw, "1wire", [("bus", 0)], "onewire_link:owr=0:overdrive=no,onewire_network", "onewire_network", rate=20_000_000,
             contains=["Reset/presence: true", "ROM command: 0x33 'Read ROM'", "ROM: 0x58160391227b4a28"])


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
    sr.check(dut, pw, "spiflash", [("ui", 2), ("ui", 3), ("uio", 0), ("ui", 4)], "spi:clk=0:mosi=1:miso=2:cs=3,spiflash", "spiflash",
             contains=["Manufacturer ID: 0xef", "Memory type: 0x40", "Device ID: 0x18"])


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
    sr.check(dut, pw, "lm75", [("bus", 0), ("bus", 1)], "i2c:scl=0:sda=1,lm75", "lm75",
             contains=["Temperature: 25.0 °C", "Temperature: 80.0 °C", "Temperature: 160.0 °C"])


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
    pw.wave("rc5_ir", "Philips RC5 remote, Manchester, 14 bits", [("IR (P0)", "uo", 0)], limit=14 * 2 * 40 + 200)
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
    sr.check(dut, pw, "rc5", [("uo", 0)], "ir_rc5:ir=0", "ir_rc5", rate=45_000,
             contains=["Address: 5 (Video cassette recorder 1)", "Command: 53 (Play)", "Address: 31 (Telephone)", "Command: 0 (0)"])


async def feed(pw, thr, word):
    """Send a mailbox word once the previous one has been taken (the mailbox holds one)."""
    for _ in range(2000):
        if not (await pw.stat()) & (0x100 << thr):
            break
    await pw.mbx_send(thr, word)


# ----------------------------------------------------------- shared decoders
def uart_chars(edges, period, nbits=8, stops=1):
    """Decode characters (start 0, nbits data LSB first, stop bits 1) from pin edges.
    Returns [(byte, stop_ok, start_cycle)]."""
    out, i = [], 0
    while i < len(edges):
        c, lvl = edges[i]
        if lvl == 0:
            bits = [level_at(edges, c + period * (k + 0.5)) for k in range(1 + nbits + stops)]
            byte = sum(bits[1 + k] << k for k in range(nbits))
            out.append((byte, all(bits[1 + nbits:]), c))
            end = c + period * (1 + nbits + stops)
            while i < len(edges) and edges[i][0] < end:
                i += 1
        else:
            i += 1
    return out


# ------------------------------------------------------------------ DMX512
@cocotb.test(**skip_gl)
async def test_dmx512_packets(dut):
    pw = await start(dut)
    tick = 32                           # 4 us per bit on the real link (144 clocks)
    await pw.load_asm(0, load_source("dmx512.pws"), step_defs(tick))
    await pw.run(0b0001)
    await settle(pw, 300)
    packets = [[0, 255, 0x55, 1, 0xAA], [7] * 3 + [0xC3, 0x3C, 128, 64, 32, 16, 8, 4, 2, 1]]
    for levels in packets:
        await feed(pw, 0, len(levels))
        for lv in levels:
            await feed(pw, 0, lv)
        await settle(pw, 14 * tick * 4)
    pw.wave("dmx512", "DMX512 packet: break, mark after break, start code, 5 channels (8N2, 250 kbit/s)", [("DMX (P0)", "uo", 0)], limit=(24 + 4 + 6 * 11) * 32 * 2, first=1)
    edges = pw.edges(0)
    # a packet begins with a falling edge that follows a long high level
    falls = [c for c, v in edges if v == 0]
    rises = [c for c, v in edges if v == 1]
    breaks = []
    for f in falls:
        r = min((x for x in rises if x > f), default=None)
        if r is not None and r - f >= 20 * tick:
            breaks.append((f, r))
    assert len(breaks) == 2, breaks
    for (f, r), levels in zip(breaks, packets):
        assert r - f == 24 * tick, f"break lasts {(r - f) / tick} bit times"
        nxt = min(x for x in falls if x > r)
        assert nxt - r >= 3 * tick, f"mark after break {(nxt - r) / tick} bit times"
        chars = uart_chars([e for e in edges if e[0] >= r], tick, nbits=8, stops=2)
        got = [ch[0] for ch in chars][: len(levels) + 1]
        assert got == [0] + levels, [hex(g) for g in got]
        assert all(ch[1] for ch in chars[: len(levels) + 1]), "a slot lacks its two stop bits"
        starts = [ch[2] for ch in chars[: len(levels) + 1]]
        assert starts[0] - r >= 3 * tick
        for a, b in zip(starts, starts[1:]):
            assert b - a >= 11 * tick and (b - a) % tick == 0, f"slot spacing {(b - a) / tick}"
    assert (await pw.stat()) & 0xF0 == 0, "late flag set"
    brk = [c for c, v in pw.edges(0) if v == 0][0] - 4
    sr.check(dut, pw, "dmx512 frame", [("uo", 0)], "dmx512:dmx=0", "dmx512", rate=8_000_000, start=brk,
             contains=["Break", "MAB", "Start code", "0 / 0x0"])
    exp = []
    for p in packets:
        exp += ["00", "00"] + [f"{x:02X}" for x in p]  # the break reads as a framing error 00, then the start code, then the slots
    sr.check(dut, pw, "dmx512 slots", [("uo", 0)], "uart:rx=0:baudrate=250000:stop_bits=2.0", "uart=rx-data", rate=8_000_000, start=brk,
             expect=exp)


# -------------------------------------------------------------------- MIDI
@cocotb.test(**skip_gl)
async def test_midi_running_status(dut):
    pw = await start(dut)
    period = 200
    await pw.load_asm(0, load_source("midi_out.pws"), step_defs(period))
    await pw.run(0b0001)
    await settle(pw, 300)
    words = [0x903C, 0x64,           # note on, channel 1, middle C
             0x903E, 0x64,           # same status: sent without it
             0x9040, 0x00,           # note on with velocity 0 is a note off
             0xC005,                 # program change has one data byte
             0xC006,                 # and runs on the same status
             0x913C, 0x64,           # a different channel needs its status
             0x0000,                 # forget the running status
             0x913C, 0x64,           # so it is sent again
             0xE000 | 0x55, 0x2A]    # pitch bend, channel 1
    for w in words:
        await feed(pw, 0, w)
        await settle(pw, 12 * period)
    await settle(pw, 40 * period)
    pw.wave("midi_out", "MIDI with running status: 90 3C 64, then 3E 64 (status left out)", [("MIDI OUT (P0)", "uo", 0)], limit=12 * 10 * 200, note="31.25 kbit/s")
    chars = uart_chars(pw.edges(0), period)
    got = [c[0] for c in chars]
    want = [0x90, 0x3C, 0x64, 0x3E, 0x64, 0x40, 0x00, 0xC0, 0x05, 0x06,
            0x91, 0x3C, 0x64, 0x91, 0x3C, 0x64, 0xE0, 0x55, 0x2A]
    assert got == want, [hex(g) for g in got]
    assert all(c[1] for c in chars), "a character has no stop bit"
    # inside a message the characters follow each other without a gap
    back = [b[2] - a[2] for a, b in zip(chars[:3], chars[1:3])]
    assert back == [10 * period] * 2, back
    assert (await pw.stat()) & 0xF0 == 0, "late flag set"
    sr.check(dut, pw, "midi", [("uo", 0)], "uart:rx=0:baudrate=31250,midi", "midi", rate=6_250_000,
             expect=["Channel 1: note on (note = 60 'C4', velocity = 100)", "Channel 1: note on (note = 62 'D4', velocity = 100)",
                     "Channel 1: note off (note = 64 'E4', velocity = 0)",
                     "Channel 1: program change to instrument 6 (assuming Electric Piano 2)",
                     "Channel 1: program change to instrument 7 (assuming Harpsichord)",
                     "Channel 2: note on (note = 60 'C4', velocity = 100)", "Channel 2: note on (note = 60 'C4', velocity = 100)",
                     "Channel 1: pitch bend change 0x55 0x2a (5461)"])


# --------------------------------------------------------------------- LIN
def lin_pid(i):
    b = lambda n: (i >> n) & 1
    p0 = b(0) ^ b(1) ^ b(2) ^ b(4)
    p1 = 1 ^ (b(1) ^ b(3) ^ b(4) ^ b(5))
    return i | p0 << 6 | p1 << 7


def lin_checksum(data, pid=None):
    s = 0 if pid is None else pid
    for d in data:
        s += d
        if s > 255:
            s -= 255
    return (~s) & 0xFF


def test_lin_model_matches_the_standard():
    # protected identifiers and the checksum example from the LIN specification
    assert [lin_pid(i) for i in (0x00, 0x01, 0x3C, 0x3D, 0x3E, 0x3F)] == \
        [0x80, 0xC1, 0x3C, 0x7D, 0xFE, 0xBF]
    assert lin_checksum([0x55, 0x93, 0xE5], 0x4A) == 0xE6


@cocotb.test(**skip_gl)
async def test_lin_master_frames(dut):
    test_lin_model_matches_the_standard()
    pw = await start(dut)
    tick = 32
    await pw.load_asm(0, load_source("lin_master.pws"), step_defs(tick))
    await pw.run(0b0001)
    await settle(pw, 300)
    frames = [(0x0A, [0x55, 0x93, 0xE5]),
              (0x10, [1, 2, 3, 4]),
              (0x3C, [0xFF, 0x00, 0xFF, 0x80, 0x01, 0x02, 0x03, 0x04]),
              (0x04, [0xFF, 0xFF]),
              (0x21, [])]
    for ident, data in frames:
        await feed(pw, 0, ident | len(data) << 8)
        for d in data:
            await feed(pw, 0, d)
        await settle(pw, (13 + 1 + 10 * (3 + len(data))) * tick + 400)
    pw.wave("lin_master", "LIN header and response: id 0x0A, data 55 93 E5, checksum 66", [("LIN (P0)", "uo", 0)], limit=(13 + 2 + 6 * 10) * 32 * 3, first=1)
    edges = pw.edges(0)
    falls = [c for c, v in edges if v == 0]
    rises = [c for c, v in edges if v == 1]
    breaks = []
    for f in falls:
        r = min((x for x in rises if x > f), default=None)
        if r is not None and r - f >= 10 * tick:
            breaks.append((f, r))
    assert len(breaks) == len(frames), breaks
    for (f, r), (ident, data) in zip(breaks, frames):
        assert r - f == 13 * tick, f"break lasts {(r - f) / tick} bit times"
        chars = uart_chars([e for e in edges if e[0] >= r], tick)
        n = 2 + len(data) + (1 if data else 0)
        got = [c[0] for c in chars][:n]
        pid = lin_pid(ident)
        want = [0x55, pid] + data
        if data:
            want.append(lin_checksum(data, pid if ident < 0x3C else None))
        assert got == want, f"id {ident:#x}: {[hex(g) for g in got]} != {[hex(w) for w in want]}"
        assert chars[0][2] - r >= tick, "no break delimiter"
        starts = [c[2] for c in chars[:n]]
        assert starts[1] - starts[0] == 10 * tick, "sync byte and identifier have a gap"
        # the host is slower than the bus, so data bytes may wait, but only whole bit times
        assert all((b - a) % tick == 0 and b - a >= 10 * tick for a, b in zip(starts, starts[1:]))
    assert (await pw.stat()) & 0xF0 == 0, "late flag set"
    sr.check(dut, pw, "lin header", [("uo", 0)], "uart:rx=0:baudrate=19200,lin", "lin", rate=614_400,
             strip=lambda g: [x for x in g if x != "Error"],
             expect=[x for ident, _ in frames for x in ("Break condition", "Sync", f"ID: {ident:02X} Parity: {lin_pid(ident) >> 6} (ok)")])
    exp = []
    for ident, data in frames:
        exp += ["00", "55", f"{lin_pid(ident):02X}"] + [f"{d:02X}" for d in data] + ([f"{lin_checksum(data, lin_pid(ident) if ident < 0x3C else None):02X}"] if data else [])
    sr.check(dut, pw, "lin bytes", [("uo", 0)], "uart:rx=0:baudrate=19200", "uart=rx-data", rate=614_400, expect=exp)


# ------------------------------------------------------------------ NEC IR
@cocotb.test(**skip_gl)
async def test_nec_ir_frames(dut):
    pw = await start(dut)
    tick = 40                           # 562.5 us on the real remote
    await pw.load_asm(0, load_source("nec_ir.pws"), step_defs(tick))
    await pw.run(0b0001)
    await settle(pw, 300)
    codes = [(0x00, 0xAD), (0xF7, 0x08), (0x5A, 0xC3)]
    for a, c in codes:
        await feed(pw, 0, a << 8 | c)
        await settle(pw, 90 * tick)
    await feed(pw, 0, 0xFFFF)        # repeat code
    await settle(pw, 40 * tick)
    edges = pw.edges(0)
    rises = [c for c, v in edges if v == 1]
    falls = [c for c, v in edges if v == 0]
    per_frame = 1 + 32 + 1
    assert len(rises) == 3 * per_frame + 2, len(rises)
    for f, (a, c) in enumerate(codes):
        r = rises[f * per_frame:(f + 1) * per_frame]
        fall = min(x for x in falls if x > r[0])
        assert fall - r[0] == 16 * tick, "leading burst is not 9 ms"
        assert r[1] - r[0] == 24 * tick, "leading space is not 4.5 ms"
        word = 0
        for i in range(32):
            d = r[2 + i] - r[1 + i]
            assert d in (2 * tick, 4 * tick), f"bit {i} lasts {d / tick} ticks"
            word |= (1 if d == 4 * tick else 0) << i
        assert word & 0xFF == a and (word >> 8) & 0xFF == a ^ 0xFF, hex(word)
        assert (word >> 16) & 0xFF == c and (word >> 24) & 0xFF == c ^ 0xFF, hex(word)
        assert min(x for x in falls if x > r[33]) - r[33] == tick, "closing burst is not one tick"
    pw.wave("nec_ir", "NEC remote: address 00, command AD (9 ms burst, 4.5 ms space, 32 bits)", [("IR (P0)", "uo", 0)], limit=(24 + 32 * 4 + 2) * 40 + 200)
    rep = rises[3 * per_frame:]
    assert rep[1] - rep[0] == 20 * tick, "repeat code spacing"
    assert (await pw.stat()) & 0xF0 == 0, "late flag set"
    sr.check(dut, pw, "nec", [("uo", 0)], "ir_nec:ir=0:polarity=active-high", "ir_nec", rate=71_111,
             contains=["Address: 0x00", "Address#: 0xFF", "Command: 0xAD", "Command#: 0x52", "Address: 0xF7", "Address#: 0x08",
                       "Repeat code"])


# ---------------------------------------------------------------------- CAN
def can_crc15(bits):
    """The CAN CRC as the standard writes it: 15-bit shift register, MSB first, x15+x14+x10+x8+x7+x4+x3+1."""
    crc = 0
    for b in bits:
        top = ((crc >> 14) & 1) ^ b
        crc = (crc << 1) & 0x7FFF
        if top:
            crc ^= 0x4599
    return crc


def can_frame_bits(ident, data, rtr=False, dlc=None):
    """Stuffed region of a classic CAN frame, destuffed, as a bit list (SOF .. CRC)."""
    dlc = len(data) if dlc is None else dlc
    bits = [0] + [(ident >> i) & 1 for i in range(10, -1, -1)]
    bits += [1 if rtr else 0, 0, 0] + [(dlc >> i) & 1 for i in range(3, -1, -1)]
    if not rtr:
        for byte in data:
            bits += [(byte >> i) & 1 for i in range(7, -1, -1)]
    crc = can_crc15(bits)
    return bits + [(crc >> i) & 1 for i in range(14, -1, -1)]


def can_destuff(raw, count):
    """Remove stuff bits from the front of raw until count real bits are out.
    Returns (bits, number of raw bits used, stuff errors)."""
    out, run, last, i, errs = [], 0, None, 0, 0
    while len(out) < count:
        b = raw[i]
        i += 1
        if run == 5:
            if b == last:
                errs += 1
            last, run = b, 1
            continue
        out.append(b)
        run = run + 1 if b == last else 1
        last = b
    # a run of five at the very end of the stuffed region is still followed by a stuff bit
    if run == 5:
        if raw[i] == last:
            errs += 1
        i += 1
    return out, i, errs


@cocotb.test(**skip_gl)
async def test_can_transmit_frames(dut):
    pw = await start(dut)
    bit = 72                            # 500 kbit/s at a 36 MHz clock
    await pw.load_asm(0, load_source("can_tx.pws"), step_defs(bit))
    await pw.run(0b0001)
    await settle(pw, 400)
    frames = [(0x123, [0xDE, 0xAD, 0xBE], False), (0x7FF, [0xFF] * 8, False),
              (0x000, [], False), (0x555, [], True), (0x0F0, [0x00] * 8, False),
              (0x2A5, [1, 2, 3, 4, 5, 6, 7, 8], False)]
    for ident, data, rtr in frames:
        mark = len(pw.log)
        for i, byte in enumerate(data):
            await pw.frame(0x0D, i, byte)
        dlc = len(data) if not (rtr and not data) else 4
        word = ident | (dlc << 11) | (rtr << 15)
        await pw.mbx_send(0, word)
        await settle(pw, (19 + 8 * len(data) + 15 + 14 + 40) * bit)
        log = pw.log[mark:]
        edges = []
        prev = 1
        for rec in log:
            v = rec[1] & 1
            if v != prev:
                edges.append((rec[0], v))
                prev = v
        sof = next(c for c, v in edges if v == 0)
        n_bits = 19 + (0 if rtr else 8 * len(data)) + 15
        raw = [level_at(edges, sof + (k + 0.5) * bit, initial=1) for k in range(n_bits + n_bits // 4 + 30)]
        want = can_frame_bits(ident, data, rtr, dlc)
        got, used, errs = can_destuff(raw, len(want))
        if ident == 0x123:
            pw.wave("can_tx", "CAN frame ID 0x123, data DE AD BE: bit stuffing and CRC-15 by hardware", [("CAN_TX (P0)", "uo", 0)], start=sof - 20, limit=(25 + 24 + 15 + 14) * bit + 200, note="500 kbit/s, 14-bit tail is not stuffed")
        assert errs == 0, f"stuffing errors in frame {ident:#x}"
        assert got == want, f"frame {ident:#x}:\n{got}\n{want}"
        tail = raw[used:used + 14]
        assert tail == [1] * 14, f"frame {ident:#x} tail {tail}"
        # nothing is sent after the end of the frame, and the frame started exactly on a bit grid
        assert all(v == 1 for c, v in edges if c > sof + (used + 14) * bit), "line moves after the frame"
        assert all((c - sof) % bit == 0 for c, v in edges), "an edge is off the bit grid"
    assert (await pw.stat()) & 0xF0 == 0, "late flag set"
    exp = []
    for ident, data, rtr in frames:
        dlc = len(data) if not (rtr and not data) else 4
        exp += [f"Identifier: {ident} ({ident:#x})", f"Remote transmission request: {'remote' if rtr else 'data'} frame",
                f"Data length code: {dlc}"]
        exp += [] if rtr else [f"Data byte {i}: {b:#04x}" for i, b in enumerate(data)]
        if not rtr:  # sigrok does not know remote frames have no data field, so it misreads their CRC
            exp += [f"CRC-15 sequence: {can_crc15(can_frame_bits(ident, data, rtr, dlc)[:-15]):#06x}"]

    def drop_remote_data(g):  # sigrok decodes a remote frame's CRC field as data bytes
        out, skip = [], False
        for x in g:
            if x.startswith("Identifier"):
                skip = False
            if x.startswith("Remote") and "remote frame" in x:
                skip = True
            if skip and x.startswith(("Data byte", "CRC-15")):
                continue
            out.append(x)
        return out
    sr.check(dut, pw, "can", [("uo", 0)], "can:can_rx=0:nominal_bitrate=500000", "can=id:rtr:dlc:data:crc-sequence", rate=36_000_000,
             strip=drop_remote_data, expect=exp)


# --------------------------------------------------------------------- HDLC
def fcs16_x25(data):
    """CRC-16/X.25 as an HDLC frame check sequence: reflected 0x8408, start 0xFFFF, inverted."""
    crc = 0xFFFF
    for b in data:
        crc ^= b
        for _ in range(8):
            crc = (crc >> 1) ^ 0x8408 if crc & 1 else crc >> 1
    return crc ^ 0xFFFF


def hdlc_unframe(raw):
    """Find the first flag in a raw bit list, destuff until the next flag, return the bytes."""
    flag = [0, 1, 1, 1, 1, 1, 1, 0]
    start = next(i for i in range(len(raw) - 8) if raw[i:i + 8] == flag) + 8
    out, ones = [], 0
    i = start
    while True:
        b = raw[i]
        i += 1
        if ones == 5:
            if b == 0:                  # a stuffed bit
                ones = 0
                continue
            break                       # six 1s in a row: the closing flag
        out.append(b)
        ones = ones + 1 if b else 0
    out = out[:-6]                      # the closing flag: a 0 and the first five 1s
    assert len(out) % 8 == 0, f"{len(out)} bits"
    return [sum(out[8 * k + j] << j for j in range(8)) for k in range(len(out) // 8)], i


def test_hdlc_model():
    assert fcs16_x25(b"123456789") == 0x906E


@cocotb.test(**skip_gl)
async def test_hdlc_frames(dut):
    test_hdlc_model()
    pw = await start(dut)
    bit = 40
    await pw.load_asm(0, load_source("hdlc_tx.pws"), step_defs(bit))
    await pw.run(0b0001)
    await settle(pw, 400)
    import random
    rnd = random.Random(11)
    payloads = [list(b"123456789"), [0x7E] * 4, [0xFF] * 10, [0x00], [0x7D, 0x7E, 0x7F, 0xFC, 0xF8],
                [rnd.getrandbits(8) for _ in range(min(40, RAM_WORDS))], [rnd.getrandbits(8) for _ in range(min(200, RAM_WORDS))]]
    for payload in payloads:
        mark = len(pw.log)
        for i, byte in enumerate(payload):
            await pw.frame(0x0D, i, byte)
        await pw.mbx_send(0, len(payload))
        await settle(pw, (8 + 8 * (len(payload) + 2) * 6 // 5 + 12 + 30) * bit)
        edges, prev = [], 1
        for rec in pw.log[mark:]:
            v = rec[1] & 1
            if v != prev:
                edges.append((rec[0], v))
                prev = v
        t0 = next(c for c, v in edges if v == 0)
        n = (8 * (len(payload) + 2) * 6 // 5 + 30)
        raw = [level_at(edges, t0 + (k + 0.5) * bit, initial=1) for k in range(n)]
        if len(payload) == 9:
            pw.wave("hdlc_tx", "HDLC frame '123456789' with FCS 906E: flags, stuffing, CRC-16/X.25", [("HDLC TX (P0)", "uo", 0)], start=t0 - 20, limit=(8 + 88 + 8 + 4) * bit)
        got, used = hdlc_unframe(raw)
        fcs = fcs16_x25(payload)
        assert got == payload + [fcs & 255, fcs >> 8], \
            f"{len(payload)} bytes: {[hex(g) for g in got[-4:]]} vs fcs {fcs:04x}"
        assert all(v == 1 for c, v in edges if c > t0 + (used + 9) * bit), "line moves after the frame"
        assert all((c - t0) % bit == 0 for c, v in edges), "an edge is off the bit grid"
    assert (await pw.stat()) & 0xF0 == 0, "late flag set"
