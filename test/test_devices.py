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
