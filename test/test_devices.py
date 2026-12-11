"""A public random draw of sigrok decoders (tools/draw_protocols.py, seed fixed before the draw) gave twelve
protocols nobody planned for: iec, nunchuk, ds2408, parallel, ds243x, st7735, dcf77, flexray, mlx90614, cec,
eeprom93xx and stepper_motor. This file implements the ones that firmware on the existing engines can do, and
docs/decoders.md lists the ones that are not done and why. Every pin trace is decoded by sigrok."""

import os

import cocotb
from cocotb.triggers import ClockCycles

import sigrok_util as sr
from pwtb import Pw, step_defs, load_source  # sets up sys.path
from test_apps import (I2CDevice, I2C_PINS, SpiDevice, i2c_cmd, i2c_setup, settle, spi_cmd, spi_frame, start)

GL = os.environ.get("GATES") == "yes"
skip_gl = {"skip": GL}


# ----------------------------------------------------------------- I2C devices
async def i2c_read(pw, addr8, n):
    got = [await i2c_cmd(pw, 3) for _ in range(n - 1)] + [await i2c_cmd(pw, 4)]
    return got


@cocotb.test(**skip_gl)
async def test_wii_nunchuk(dut):
    pw = await i2c_setup(dut)
    mem = [0] * 256
    mem[0:6] = [0x7F, 0x80, 0x9A, 0x66, 0x88, 0b10110110]          # stick x, y, accel x, y, z (high bits), buttons + low bits
    dev = I2CDevice(pw, 0x52, 256, preset=mem)
    cocotb.start_soon(dev.run())
    mark = pw.cycle
    S, W, P = 1, 2, 5
    for reg, val in ((0xF0, 0x55), (0xFB, 0x00)):                  # unencrypted mode
        await i2c_cmd(pw, S)
        assert await i2c_cmd(pw, W, 0xA4) == 0
        assert await i2c_cmd(pw, W, reg) == 0
        assert await i2c_cmd(pw, W, val) == 0
        await i2c_cmd(pw, P)
    for _ in range(2):                                              # poll twice
        await i2c_cmd(pw, S)
        assert await i2c_cmd(pw, W, 0xA4) == 0
        assert await i2c_cmd(pw, W, 0x00) == 0
        await i2c_cmd(pw, P)
        await i2c_cmd(pw, S)
        assert await i2c_cmd(pw, W, 0xA5) == 0
        got = await i2c_read(pw, 0xA5, 6)
        await i2c_cmd(pw, P)
        assert got == mem[0:6], [hex(x) for x in got]
    sr.check(dut, pw, "nunchuk", I2C_PINS, "i2c:scl=0:sda=1,nunchuk", "nunchuk", start=mark - 100,
             strip=lambda g: [x for x in g if x.startswith(("Analog stick:", "Analog stick X", "Analog stick Y"))][:3],
             expect=["Analog stick X position: 0x7F", "Analog stick Y position: 0x80", "Analog stick: 127/128, accelerometer: 617/411/546, Z: pressed, C: not pressed"])


def crc8(data, poly=0x07):
    c = 0
    for b in data:
        c ^= b
        for _ in range(8):
            c = ((c << 1) ^ poly) & 0xFF if c & 0x80 else (c << 1) & 0xFF
    return c


@cocotb.test(**skip_gl)
async def test_mlx90614_infrared_thermometer(dut):
    pw = await i2c_setup(dut)
    raw = 0x3A5F                                                    # 14943 * 0.02 K = 298.86 K = 25.71 C
    lo, hi = raw & 255, raw >> 8
    mem = [0] * 256
    mem[7:10] = [lo, hi, crc8([0xB4, 0x07, 0xB5, lo, hi])]         # object temperature 1 and its PEC
    dev = I2CDevice(pw, 0x5A, 256, preset=mem)
    cocotb.start_soon(dev.run())
    mark = pw.cycle
    S, W, P = 1, 2, 5
    await i2c_cmd(pw, S)
    assert await i2c_cmd(pw, W, 0xB4) == 0
    assert await i2c_cmd(pw, W, 0x07) == 0
    await i2c_cmd(pw, S)
    assert await i2c_cmd(pw, W, 0xB5) == 0
    got = await i2c_read(pw, 0xB5, 3)
    await i2c_cmd(pw, P)
    assert got == mem[7:10], got
    # sigrok's mlx90614 decoder is marked "quick hack" in its source and only accepts a sequence a real device never
    # produces, so the transaction is checked at the I2C layer; the PEC is the CRC-8 of the whole exchange
    sr.check(dut, pw, "mlx90614 (i2c layer)", I2C_PINS, "i2c:scl=0:sda=1", "i2c=address-write:address-read:data-write:data-read", start=mark - 100,
             strip=lambda g: [x for x in g if x not in ("Write", "Read")],
             expect=["Address write: 5A", "Data write: 07", "Address read: 5A", f"Data read: {lo:02X}", f"Data read: {hi:02X}",
                     f"Data read: {mem[9]:02X}"])


# ------------------------------------------------------------- SPI devices
async def spi_display_setup(dut, half=60, pins=None):
    pw = await start(dut)
    defs = step_defs(half)
    defs["MISOPIN"] = 1
    await pw.own_pins(pins or {1: 2, 2: 2, 3: 2, 4: 2})
    await pw.load_asm(2, load_source("spi_host.pws"), defs)
    await pw.run(0b0100)
    await settle(pw, 300)
    return pw


async def tft_send(pw, command, data=()):
    """one command byte with D/C low, then its data bytes with D/C high, in one chip select frame"""
    await spi_cmd(pw, 1)
    await spi_cmd(pw, 4, 0)
    await spi_cmd(pw, 2, command)
    await spi_cmd(pw, 4, 1)
    for b in data:
        await spi_cmd(pw, 2, b)
    await spi_cmd(pw, 3)


@cocotb.test(**skip_gl)
async def test_st7735_tft_initialisation_and_pixels(dut):
    pw = await spi_display_setup(dut)
    cocotb.start_soon(SpiDevice(pw, lambda rx, i: 0xFF).run())
    await spi_cmd(pw, 0, 0)
    mark = pw.cycle
    await tft_send(pw, 0x01)                                     # software reset
    await tft_send(pw, 0x11)                                     # sleep out
    await tft_send(pw, 0x3A, [0x05])                             # 16 bits per pixel
    await tft_send(pw, 0x36, [0xC8])                             # memory access control
    await tft_send(pw, 0x2A, [0x00, 0x00, 0x00, 0x7F])           # column address 0..127
    await tft_send(pw, 0x2B, [0x00, 0x00, 0x00, 0x9F])           # row address 0..159
    await tft_send(pw, 0x29)                                     # display on
    await tft_send(pw, 0x2C, [0xF8, 0x00, 0x07, 0xE0, 0x00, 0x1F, 0xFF, 0xFF])   # red, green, blue, white
    sr.check(dut, pw, "st7735", [("uo", 3), ("uo", 1), ("uo", 2), ("uo", 4)], "st7735", "st7735=description:data", start=mark - 100,
             contains=["SWRESET: Software reset", "SLPOUT: Sleep out & booster on", "COLMOD: Interface pixel format",
                       "MADCTL: Memory data address control", "CASET: Column address set", "RASET: Row address set",
                       "DISPON: Display on", "F8", "00", "07", "E0", "00", "1F", "FF", "FF"])


class Microwire93C46:
    """A 93C46 EEPROM (64 words of 16 bits) on the chip's SPI pins with an active high chip select: CS uo3, SK uo1, DI uo2,
    DO ui1. The device samples DI on the rising clock and changes DO just after it, as a real one does."""

    def __init__(self, pw):
        self.pw = pw
        self.mem = [0xFFFF] * 64
        self.we = False
        self.log = []

    async def run(self):
        from cocotb.triggers import RisingEdge
        pw, dut = self.pw, self.pw.dut
        cs_p = sk_p = 0
        bits, mode, out, idx, cmd = [], "cmd", [], 0, None
        while True:
            await RisingEdge(dut.clk)
            uo = int(dut.uo_out.value)
            sk, di, cs = (uo >> 1) & 1, (uo >> 2) & 1, (uo >> 3) & 1
            if cs and not cs_p:
                bits, mode, out, idx, cmd = [], "cmd", [], 0, None
                pw.set_ui(1, 0)
            if cs and sk and not sk_p:                    # rising clock
                if mode == "cmd":
                    if bits or di:                        # leading zeros before the start bit are ignored
                        bits.append(di)
                    if len(bits) == 9:
                        op, addr = bits[1] << 1 | bits[2], int("".join(map(str, bits[3:9])), 2)
                        cmd = (op, addr)
                        if op == 2:
                            out = [0] + [(self.mem[addr] >> (15 - k)) & 1 for k in range(16)]
                            mode = "out"
                        elif op == 1:
                            mode, bits = "wdata", []
                        else:
                            if addr >> 4 == 3:
                                self.we = True
                            elif addr >> 4 == 0:
                                self.we = False
                            mode = "done"
                        self.log.append(cmd)
                elif mode == "wdata":
                    bits.append(di)
                    if len(bits) == 16:
                        if self.we:
                            self.mem[cmd[1]] = int("".join(map(str, bits)), 2)
                        mode = "done"
                if mode == "out":                         # the device changes DO just after the rising clock
                    pw.set_ui(1, out[idx] if idx < len(out) else 0)
                    idx += 1
            cs_p, sk_p = cs, sk


async def mw_send(pw, nbits, value):
    await spi_cmd(pw, 5, nbits)
    return await spi_cmd(pw, 2, value)


async def mw_command(pw, op, addr):
    await spi_cmd(pw, 1)
    await mw_send(pw, 1, 1)                                         # start bit
    await mw_send(pw, 2, op)
    await mw_send(pw, 6, addr)


@cocotb.test(**skip_gl)
async def test_microwire_eeprom_93c46(dut):
    pw = await spi_display_setup(dut, pins={1: 2, 2: 2, 3: 2})
    ee = Microwire93C46(pw)
    cocotb.start_soon(ee.run())
    await spi_cmd(pw, 0, 4)                                        # SPI mode 0, chip select active high
    mark = pw.cycle
    await mw_command(pw, 0, 0x30)                                  # EWEN
    await spi_cmd(pw, 3)
    for addr, val in ((5, 0xBEEF), (6, 0x1234)):                   # WRITE
        await mw_command(pw, 1, addr)
        await mw_send(pw, 8, val >> 8)
        await mw_send(pw, 8, val & 255)
        await spi_cmd(pw, 3)
        await ClockCycles(dut.clk, 400)
    await mw_command(pw, 2, 5)                                     # READ address 5
    await mw_send(pw, 1, 0)                                        # the dummy zero bit
    hi = await mw_send(pw, 8, 0)
    lo = await mw_send(pw, 8, 0)
    await spi_cmd(pw, 3)
    assert ee.mem[5] == 0xBEEF and ee.mem[6] == 0x1234, [hex(x) for x in ee.mem[:8]]
    assert (hi, lo) == (0xBE, 0xEF), (hex(hi), hex(lo))
    sr.check(dut, pw, "93c46", [("uo", 3), ("uo", 1), ("uo", 2), ("ui", 1)], "microwire,eeprom93xx:addresssize=6", "eeprom93xx",
             start=mark - 100,
             # the host samples DO on the rising clock, one clock before the device changes it, so a read costs a 17th clock
             # that sigrok's decoder reports as "Not enough word bits"; everything before it is exact
             contains=["Write enable", "Write word", "Address: 0x0005", "Data: 0xbeef", "Write word", "Address: 0x0006",
                       "Data: 0x1234", "Read word", "Address: 0x0005", "Data: 0xbeef"])


@cocotb.test(**skip_gl)
async def test_parallel_bus_writes(dut):
    pw = await start(dut)
    await pw.own_pins({1: 1, 8: 1, 9: 1, 10: 1, 11: 1, 12: 1, 13: 1, 14: 1, 15: 1})
    await pw.load_asm(1, load_source("parallel_tx.pws"), step_defs(32))
    await pw.run(0b0010)
    await settle(pw, 300)
    mark = pw.cycle
    data = [0x00, 0xFF, 0xA5, 0x5A, 0x01, 0x80, 0x3C, 0xC3]
    for b in data:
        await pw.mbx_send(1, b)
        await settle(pw, 6 * 32)
    chans = [("uo", 1)] + [("uio", k) for k in range(8)]
    sr.check(dut, pw, "parallel", chans, "parallel:clk=0:d0=1:d1=2:d2=3:d3=4:d4=5:d5=6:d6=7:d7=8", "parallel=items", start=mark - 100,
             expect=[f"{b:02x}" for b in data[:-1]])      # sigrok reports a word when the next strobe arrives
    assert (await pw.stat()) & 0xF0 == 0, "late flag set"


# -------------------------------------------- waveform tables from the host
async def play_table(pw, thr, runs, idle_levels=0):
    """Write (levels, ticks) entries into the data memory through the host link and play them with replay.pws."""
    for k, (lv, ticks) in enumerate(runs):
        await pw.ram_write(2 * k, lv)
        await pw.ram_write(2 * k + 1, ticks)
    await pw.mbx_send(thr, len(runs))
    return await pw.mbx_recv(thr, limit=100000)


def dcf77_bits(minute, hour, day, weekday, month, year2):
    def bcd(v, weights):
        out = []
        for w in weights:
            out.append(1 if v >= w else 0)
            v -= w if v >= w else 0
        return out[::-1]
    bits = [0] * 20 + [1]
    bits[17] = 0                                                  # CET (bit 18 set below)
    bits[18] = 1                                                  # not summer time
    m = [(minute // 10 >> i) & 1 for i in range(3)]
    bits += [(minute % 10 >> i) & 1 for i in range(4)] + m
    bits += [sum(bits[21:28]) & 1]
    bits += [(hour % 10 >> i) & 1 for i in range(4)] + [(hour // 10 >> i) & 1 for i in range(2)]
    bits += [sum(bits[29:35]) & 1]
    bits += [(day % 10 >> i) & 1 for i in range(4)] + [(day // 10 >> i) & 1 for i in range(2)]
    bits += [(weekday >> i) & 1 for i in range(3)]
    bits += [(month % 10 >> i) & 1 for i in range(4)] + [(month // 10) & 1]
    bits += [(year2 % 10 >> i) & 1 for i in range(4)] + [(year2 // 10 >> i) & 1 for i in range(4)]
    bits += [sum(bits[36:58]) & 1]
    assert len(bits) == 59
    return bits


@cocotb.test(**skip_gl)
async def test_dcf77_time_signal(dut):
    pw = await start(dut)
    tick = 64                                                     # 10 ms in this test: 100 ticks make a second
    await pw.own_pins({1: 2})
    await pw.load_asm(2, load_source("replay.pws"), step_defs(tick), base=0)
    await pw.run(0b0100)
    await settle(pw, 300)
    bits = dcf77_bits(minute=59, hour=23, day=31, weekday=4, month=12, year2=26)   # 23:59, Thursday 31 December 2026
    runs = [(2, 10), (0, 190)]                                    # a pulse, then two seconds to the next one: the minute marker
    for b in bits:
        runs += [(2, 10 if b == 0 else 20), (0, 90 if b == 0 else 80)]   # a high pulse of 100 or 200 ms every second
    assert len(runs) * 2 <= 256, "the table has to fit in the data memory"
    mark = pw.cycle
    assert await play_table(pw, 2, runs) == 0
    sr.check(dut, pw, "dcf77", [("uo", 1)], "dcf77:data=0", "dcf77=minute:hour:day:month:year:day-of-week:warnings",
             rate=int(tick / 0.01), start=mark,
             expect=["Minutes: 59", "Hours: 23", "Day: 31", "Day of week: 4 (Thursday)", "Month: 12 (December)", "Year: 26"])


@cocotb.test(**skip_gl)
async def test_stepper_motor_ramp_and_reversal(dut):
    pw = await start(dut)
    tick = 64                                                     # 0.1 ms in this test
    await pw.own_pins({1: 2, 2: 2})
    await pw.load_asm(2, load_source("replay.pws"), step_defs(tick), base=0)
    await pw.run(0b0100)
    await settle(pw, 300)
    # STEP is P1 (value 2), DIR is P2 (value 4). An acceleration ramp forward, then the same ramp backwards.
    runs = [(0, 30)]
    periods = [200 - 15 * k for k in range(11)]                   # 20 ms down to 5 ms between steps
    for d in periods:
        runs += [(2, 10), (0, d - 10)]
    runs += [(4, 40)]                                             # direction changes while the step line is quiet
    for d in periods[::-1][:6]:
        runs += [(6, 10), (4, d - 10)]
    runs += [(4, 40)]
    mark = pw.cycle
    assert await play_table(pw, 2, runs) == 0
    sr.check(dut, pw, "stepper", [("uo", 1), ("uo", 2)], "stepper_motor:step=0:dir=1", "stepper_motor=speed:position",
             rate=int(tick / 0.0001), start=mark,
             contains=[f"{round(10000 / d)} steps/s" for d in periods[:10]] + ["-11 steps", "-10 steps", "-9 steps"])


# ----------------------------------------------------------------- 1-Wire devices
from test_protocols import onewire_bus, ow_cmd, dallas_crc8, OneWireSlave  # noqa: E402


class OneWireDevice(OneWireSlave):
    """A 1-Wire device that follows ROM commands and then a function command through a handler. handler(bytes_so_far)
    returns None to keep listening, or an iterable of bytes that the device then sends, one per read slot."""

    def __init__(self, us, rom, handler):
        super().__init__(us, rom)
        self.handler = handler
        self.got = []
        self.queue = []
        self.rom_done = False
        self.sample_at = None

    def clock(self, cyc, master_low):
        us = self.us
        if master_low and not self.m_low:
            self.m_fall = cyc
            if self.state == "send":
                if not self.queue:
                    nxt = next(self.stream, None)
                    self.queue = [(nxt >> k) & 1 for k in range(8)] if nxt is not None else []
                    if not self.queue:
                        self.state = "command"
                if self.state == "send":
                    bit = self.queue.pop(0)
                    if bit == 0:
                        self.slave_low_until = cyc + 35 * us
            if self.state == "command":
                self.sample_at = cyc + 30 * us
        if self.m_low and not master_low:
            width = cyc - self.m_fall
            self.low_log.append(width)
            if width >= 400 * us:
                self.present_at = cyc + 30 * us
                self.state, self.cmd, self.ncmd = "command", 0, 0
                self.got, self.queue, self.rom_done = [], [], False
        self.m_low = master_low
        if self.present_at is not None and cyc == self.present_at:
            self.slave_low_until = cyc + 120 * us
            self.present_at = None
        if self.sample_at is not None and cyc == self.sample_at:
            self.sample_at = None
            bit = 0 if master_low else 1
            self.cmd |= bit << self.ncmd
            self.ncmd += 1
            if self.ncmd == 8:
                byte, self.cmd, self.ncmd = self.cmd, 0, 0
                self.got.append(byte)
                out = self.handler(self.got)
                if out is not None:
                    self.stream = iter(out)
                    self.queue = []
                    self.state = "send"


async def ow_session(dut, handler, rom_body=(0x29, 0x11, 0x22, 0x33, 0x44, 0x55, 0x66)):
    pw = await start(dut)
    tick = 60
    us = tick // 3
    rom = list(rom_body) + [dallas_crc8(list(rom_body))]
    await pw.own_pins({8: 3})
    await pw.load_asm(3, load_source("onewire_master.pws"), step_defs(tick))
    dev = OneWireDevice(us, rom, handler)
    cocotb.start_soon(onewire_bus(pw, dev))
    await pw.run(0b1000)
    await settle(pw, 200)
    return pw, dev, us


@cocotb.test(**skip_gl)
async def test_ds2408_eight_channel_switch(dut):
    pins = [0xA5, 0x5A, 0xFF, 0x00]

    def handler(got):
        if got[0] == 0xCC and len(got) == 2 and got[1] == 0xF5:      # Skip ROM, Channel Access Read
            return iter(pins * 4)
        return None
    pw, dev, us = await ow_session(dut, handler)
    mark = pw.cycle
    assert await ow_cmd(pw, 1) == 1
    await ow_cmd(pw, 2, 0xCC)
    await ow_cmd(pw, 2, 0xF5)
    got = [await ow_cmd(pw, 3) for _ in range(4)]
    assert got == pins, [hex(x) for x in got]
    sr.check(dut, pw, "ds2408", [("bus", 0)], "onewire_link:owr=0:overdrive=no,onewire_network,ds2408", "ds2408", rate=us * 1_000_000,
             start=mark - 100,
             contains=["Reset/presence: true", "Channel Access Read (0xf5)", "PIO sample: 0x5a",
                       "PIO sample: 0xff", "PIO sample: 0x00"])   # the decoder uses the first byte only to mark where the samples begin


@cocotb.test(**skip_gl)
async def test_ds2433_eeprom_read_memory(dut):
    mem = [(0x40 + 3 * k) & 255 for k in range(256)]

    def handler(got):
        if len(got) == 4 and got[0] == 0xCC and got[1] == 0xF0:     # Skip ROM, Read Memory, address low and high
            return iter(mem[got[2]:])
        return None
    pw, dev, us = await ow_session(dut, handler)
    mark = pw.cycle
    assert await ow_cmd(pw, 1) == 1
    await ow_cmd(pw, 2, 0xCC)
    await ow_cmd(pw, 2, 0xF0)
    await ow_cmd(pw, 2, 0x10)
    await ow_cmd(pw, 2, 0x00)
    got = [await ow_cmd(pw, 3) for _ in range(6)]
    assert got == mem[0x10:0x16], [hex(x) for x in got]
    sr.check(dut, pw, "ds2433", [("bus", 0)], "onewire_link:owr=0:overdrive=no,onewire_network,ds243x", "ds243x", rate=us * 1_000_000,
             start=mark - 100,
             contains=["Reset/presence: true", "Function command: Read memory (0xf0)", "Target address: 0x0010"] +
                      [f"Data: 0x{x:02x}" for x in mem[0x10:0x16]])


# ----------------------------------------------------------------------- HDMI-CEC
@cocotb.test(**skip_gl)
async def test_hdmi_cec_messages(dut):
    pw = await start(dut)
    tick = 80                                                      # 0.1 ms
    await pw.own_pins({8: 3})
    await pw.load_asm(3, load_source("cec_tx.pws"), step_defs(tick))
    await pw.run(0b1000)
    await settle(pw, 300)
    ack_hold = 15 * tick                                           # a follower holds the ACK bit low for 1.5 ms

    async def follower():
        from cocotb.triggers import RisingEdge
        cyc, last_fall, falls, hold_until = 0, -10**9, 0, 0
        low_p = False
        while True:
            await RisingEdge(dut.clk)
            cyc += 1
            chip_low = bool(int(dut.uio_oe.value) & ~int(dut.uio_out.value) & 1)
            if chip_low and not low_p:
                if cyc - last_fall > 100 * tick:
                    falls = 0                                      # a new frame: this fall is the start bit
                if falls >= 1 and (falls - 1) % 10 == 9:
                    hold_until = cyc + ack_hold                    # the ACK bit: acknowledge it
                falls += 1
                last_fall = cyc
            low_p = chip_low
            pw.set_uio(0, 0 if (chip_low or cyc < hold_until) else 1)
    cocotb.start_soon(follower())
    await settle(pw, 10)
    mark = pw.cycle

    async def send(byte, eom, first):
        await pw.mbx_send(3, (0x8000 if first else 0) | (0x100 if eom else 0) | byte)
        return await pw.mbx_recv(3, limit=4000)

    assert await send(0x04, 0, True) == 0, "header not acknowledged"
    assert await send(0x04, 1, False) == 0, "opcode not acknowledged"        # <Image View On> to the playback device
    await settle(pw, 100 * tick)
    assert await send(0x40, 0, True) == 0
    assert await send(0x46, 1, False) == 0                                    # <Give OSD Name>
    sr.check(dut, pw, "cec", [("bus", 0)], "cec:cec=0", "cec=frames:bytes:warnings:ack:nack", rate=int(tick / 0.0001), start=mark - 100,
             expect=["0x04", "ACK", "0x04", "ACK", "04:04", "0x40", "ACK", "0x46"])   # a frame closes when the next one starts


# --------------------------------------------------------- FlexRay at 10 Mbit/s
def crc_msb(data, nbits, poly, width, init):
    reg = init
    for i in range(nbits - 1, -1, -1):
        bit = ((reg >> (width - 1)) & 1) ^ ((data >> i) & 1)
        reg = (reg << 1) & ((1 << width) - 1)
        if bit:
            reg ^= poly
    return reg


def flexray_bits(frame_id, payload, cycle, sync=0, startup=0):
    """The bits of one static-segment frame on channel A: TSS, FSS, header, payload and CRC with a byte start sequence
    before every byte, and the frame end sequence."""
    length = len(payload) // 2                                  # in 16-bit words
    hcrc = crc_msb(sync << 19 | startup << 18 | frame_id << 7 | length, 20, 0x385, 11, 0x1A)
    header = (0 << 39 | 0 << 38 | 1 << 37 | sync << 36 | startup << 35 | frame_id << 24 | length << 17 | hcrc << 6 | cycle)
    body = list(header.to_bytes(5, "big")) + list(payload)
    crc = crc_msb(int.from_bytes(bytes(body), "big"), 8 * len(body), 0x5D6DCB, 24, 0xFEDCBA)
    body += list(crc.to_bytes(3, "big"))
    bits = [0] * 5 + [1]                                        # transmission start, frame start
    for byte in body:
        bits += [1, 0] + [(byte >> k) & 1 for k in range(7, -1, -1)]
    return bits + [0, 1], hcrc, crc


@cocotb.test(**skip_gl)
async def test_flexray_static_frame(dut):
    pw = await start(dut)
    await pw.load_asm(0, load_source("stream_tx.pws"), step_defs(6), base=0)
    await pw.run(0b0001)
    await settle(pw, 300)
    bits, hcrc, crc = flexray_bits(frame_id=5, payload=[0xDE, 0xAD, 0xBE, 0xEF], cycle=7)
    chunks = [sum(b << k for k, b in enumerate(bits[i:i + 16])) for i in range(0, len(bits), 16)]
    last = len(bits) - 16 * (len(chunks) - 1)
    for k, w in enumerate(chunks):
        await pw.ram_write(k, w)
    mark = pw.cycle
    await pw.mbx_send(0, len(chunks))
    await pw.mbx_send(0, last)
    assert await pw.mbx_recv(0, limit=5000) == 0
    sr.check(dut, pw, "flexray", [("uo", 0)], "flexray:channel_type=A:bitrate=10000000", "flexray", rate=60_000_000, start=mark - 50,
             contains=["Null frame indicator: data frame", "Frame ID: 5", "Payload length: 2", f"Header CRC: 0x{hcrc:X} (OK)", "Cycle: 7",
                       "Data byte 0: 0xde", "Data byte 1: 0xad", "Data byte 2: 0xbe", "Data byte 3: 0xef",
                       f"Frame CRC: 0x{crc:X} (OK)"])
    assert (await pw.stat()) & 0xF0 == 0, "late flag set"


# ----------------------------------------------------------- Commodore IEC bus
class IecListener:
    """A listener on the IEC bus (the disk drive side): holds DATA low until ready, releases it, reads 8 bits on the
    CLK pulses, acknowledges with DATA low, and answers EOI with a low pulse of DATA."""

    def __init__(self, pw, tick):
        self.pw, self.tick = pw, tick
        self.got = []          # (byte, atn, eoi)

    async def run(self):
        from cocotb.triggers import RisingEdge
        pw, dut, T = self.pw, self.pw.dut, self.tick
        low = True                           # the listener starts out holding DATA low
        state, timer, bits, nb, eoi, clk_p = "wait_clk_high", 0, 0, 0, False, 0
        low_until = 0
        cyc = 0
        while True:
            await RisingEdge(dut.clk)
            cyc += 1
            uo = int(dut.uo_out.value)
            atn, clk = 1 - ((uo >> 1) & 1), (uo >> 2) & 1            # ATN is active low
            chip_low = bool(int(dut.uio_oe.value) & ~int(dut.uio_out.value) & 1)
            data = 0 if (chip_low or low) else 1
            if state == "wait_clk_high":
                if clk and not clk_p:
                    state, timer, eoi = "ready", cyc + 2 * T, False
            elif state == "ready":
                if cyc >= timer:
                    low = False                                      # ready for data
                    state, timer = "wait_clk_low", cyc + 12 * T
            elif state == "wait_clk_low":
                if not clk:
                    state, bits, nb = "bits", 0, 0
                elif cyc >= timer and not eoi:                       # CLK still high 240 us later: EOI, answer with DATA low
                    eoi, low, low_until = True, True, cyc + 3 * T
                elif eoi and low and cyc >= low_until:
                    low = False
            elif state == "bits":
                if clk and not clk_p:
                    bits |= (0 if chip_low else 1) << nb
                elif clk_p and not clk:
                    nb += 1
                    if nb == 8:
                        self.got.append((bits, bool(atn), eoi))
                        low, state = True, "wait_clk_high"           # acknowledge
            clk_p = clk
            self.state_dbg = (state, nb, low, chip_low, clk, atn)
            pw.set_uio(0, 0 if (chip_low or low) else 1)


@cocotb.test(**skip_gl)
async def test_commodore_iec_bus(dut):
    pw = await start(dut)
    tick = 64                                                      # 20 us on the real bus
    await pw.own_pins({1: 3, 2: 3, 8: 3})
    await pw.load_asm(3, load_source("iec_tx.pws"), step_defs(tick))
    lis = IecListener(pw, tick)
    cocotb.start_soon(lis.run())
    await pw.run(0b1000)
    await settle(pw, 300)
    mark = pw.cycle
    msg = [(0x28, 1, 0), (0xF0, 1, 0)] + [(ord(c), 0, 0) for c in "HELLO"[:-1]] + [(ord("O"), 0, 1), (0x3F, 1, 0)]
    for byte, atn, eoi in msg:
        await pw.mbx_send(3, byte | atn << 8 | eoi << 9)
        try:
            assert await pw.mbx_recv(3, limit=300) == 0
        except AssertionError:
            raise AssertionError(f"byte {byte:#x} not acknowledged: listener saw {[hex(g[0]) for g in lis.got]}, state {getattr(lis, 'state_dbg', None)}")
    assert lis.got == [(b, bool(a), bool(e)) for b, a, e in msg], [(hex(b), a, e) for b, a, e in lis.got]
    sr.check(dut, pw, "iec", [("bus", 0), ("uo", 2), ("uo", 1), ("one", 0)], "iec:data=0:clk=1:atn=2:srq=3", "iec", start=mark - 100,
             contains=["28", "L8", "F0", "O0", "48", "H", "45", "E", "4C", "L", "4C", "L", "4F", "O", "EOI", "3F", "UNL"])
    assert (await pw.stat()) & 0xF0 == 0, "late flag set"
