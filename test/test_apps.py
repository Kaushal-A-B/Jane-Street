"""Real devices driven by the general-purpose host programs. Nothing here needs new hardware or a
new program: the SPI host and the I2C master are the same firmware, and the devices differ only in what
the host sends. The decoders that check the pins are sigrok's, not ours."""

import os

import cocotb
from cocotb.triggers import ClockCycles, RisingEdge

import sigrok_util as sr
from pwtb import Pw, step_defs, load_source  # sets up sys.path

GL = os.environ.get("GATES") == "yes"
skip_gl = {"skip": GL}


async def start(dut):
    pw = Pw(dut)
    await pw.start()
    return pw


async def settle(pw, cycles):
    await ClockCycles(pw.dut.clk, int(cycles))


# ---------------------------------------------------------------- SPI host
class SpiDevice:
    """A mode-aware SPI device on the chip's SPI pins (SCK uo1, MOSI uo2, CS uo3, MISO ui1).
    respond(rx, index) is called at the end of every byte (rx is None when chip select falls) and
    returns the byte to shift out next. Every received frame is kept in self.frames."""

    def __init__(self, pw, respond, cpol=0, cpha=0, cs_active_high=False):
        self.pw, self.respond, self.cpol, self.cpha = pw, respond, cpol, cpha
        self.cs_active_high = cs_active_high
        self.frames = []

    async def run(self):
        pw, dut = self.pw, self.pw.dut
        sck_p = cs_p = None
        out = 0
        nbits = 0
        rx = 0
        cur = None
        while True:
            await RisingEdge(dut.clk)
            uo = int(dut.uo_out.value)
            sck, mosi, cs = (uo >> 1) & 1, (uo >> 2) & 1, ((uo >> 3) & 1) ^ self.cs_active_high
            if cs_p is not None:
                if cs_p and not cs:  # selected
                    cur = []
                    self.frames.append(cur)
                    nbits, rx = 0, 0
                    out = self.respond(None, 0)
                    if not self.cpha:
                        pw.set_ui(1, (out >> 7) & 1)
                elif not cs_p and cs:
                    cur = None
                if not cs and cur is not None and sck != sck_p:
                    leading = sck != self.cpol
                    if leading != bool(self.cpha):      # CPHA 0 samples on the leading edge, CPHA 1 on the trailing one
                        rx = ((rx << 1) | mosi) & 0xFF
                        nbits += 1
                    if leading == bool(self.cpha) and nbits < 8:  # and shifts on the other one
                        pw.set_ui(1, (out >> (7 - nbits)) & 1)
                    if nbits == 8 and not leading:
                        cur.append(rx)
                        out = self.respond(rx, len(cur))
                        nbits, rx = 0, 0
                        if not self.cpha:
                            pw.set_ui(1, (out >> 7) & 1)
            sck_p, cs_p = sck, cs


async def spi_cmd(pw, c, d=0):
    await pw.mbx_send(2, (c << 8) | d)
    return await pw.mbx_recv(2)


async def spi_setup(dut, half=80):
    pw = await start(dut)
    defs = step_defs(half)
    defs["MISOPIN"] = 1
    await pw.own_pins({1: 2, 2: 2, 3: 2})
    await pw.load_asm(2, load_source("spi_host.pws"), defs)
    await pw.run(0b0100)
    await settle(pw, 300)
    return pw


SPI_PINS = [("uo", 1), ("uo", 2), ("ui", 1), ("uo", 3)]  # SCK, MOSI, MISO, CS


def spi_spec(cpol, cpha, tail=""):
    return f"spi:clk=0:mosi=1:miso=2:cs=3:cpol={cpol}:cpha={cpha}:cs_polarity=active-low{tail}"


@cocotb.test(**skip_gl)
async def test_spi_host_all_four_modes(dut):
    pw = await spi_setup(dut)
    tx = [0xA5, 0x3C, 0x00, 0xFF, 0x81, 0x7E]
    reply = [0x5A, 0xC3, 0xFF, 0x00, 0x18, 0xE7]
    for mode in range(4):
        cpol, cpha = mode >> 1, mode & 1
        dev = SpiDevice(pw, lambda rx, i: reply[i % len(reply)], cpol, cpha)
        task = cocotb.start_soon(dev.run())
        await spi_cmd(pw, 0, mode)
        mark = pw.cycle
        await spi_cmd(pw, 1)
        got = [await spi_cmd(pw, 2, b) for b in tx]
        await spi_cmd(pw, 3)
        task.cancel()
        assert dev.frames[-1] == tx, f"mode {mode}: device saw {[hex(x) for x in dev.frames[-1]]}"
        assert got == reply, f"mode {mode}: host read {[hex(x) for x in got]}"
        sr.check(dut, pw, f"spi mode {mode} mosi", SPI_PINS, spi_spec(cpol, cpha), "spi=mosi-data",
                 [f"{b:02X}" for b in tx], start=mark - 100)
        sr.check(dut, pw, f"spi mode {mode} miso", SPI_PINS, spi_spec(cpol, cpha), "spi=miso-data",
                 [f"{b:02X}" for b in reply], start=mark - 100)
    assert (await pw.stat()) & 0xF0 == 0, "late flag set"


async def spi_frame(pw, data, keep=False):
    await spi_cmd(pw, 1)
    got = [await spi_cmd(pw, 2, b) for b in data]
    if not keep:
        await spi_cmd(pw, 3)
    return got


# ---------------------------------------------------------------- SD card
class SdCard:
    """An SD card in SPI mode, just enough to be initialised and to return one block."""

    def __init__(self):
        self.cmd = []
        self.q = []
        self.acmd = False
        self.tries = 0
        self.log = []

    def respond(self, rx, i):
        if rx is None:
            self.cmd = []
            return 0xFF
        if self.q:
            return self.q.pop(0)
        if not self.cmd and rx & 0xC0 != 0x40:
            return 0xFF
        self.cmd.append(rx)
        if len(self.cmd) < 6:
            return 0xFF
        idx, arg = self.cmd[0] & 0x3F, int.from_bytes(bytes(self.cmd[1:5]), "big")
        self.cmd = []
        self.log.append((idx, arg))
        if idx == 0:
            r = [0x01]
        elif idx == 8:
            r = [0x01, 0x00, 0x00, 0x01, 0xAA]
        elif idx == 55:
            self.acmd = True
            r = [0x01]
        elif idx == 41 and self.acmd:
            self.tries += 1
            r = [0x00 if self.tries >= 2 else 0x01]
        elif idx == 58:
            r = [0x00, 0xC0, 0xFF, 0x80, 0x00]
        elif idx == 17:
            r = [0x00, 0xFF, 0xFE] + [(arg + k) & 0xFF for k in range(512)] + [0xAB, 0xCD]
        else:
            r = [0x04]
        if idx != 55:
            self.acmd = False
        self.q = [0xFF] + r
        return 0xFF


def sd_cmd(idx, arg, crc):
    return [0x40 | idx] + list(arg.to_bytes(4, "big")) + [crc]


async def sd_send(pw, idx, arg, crc, nresp=1):
    got = await spi_frame(pw, sd_cmd(idx, arg, crc) + [0xFF] * (nresp + 3), keep=False)
    got = got[6:]
    first = next((k for k, b in enumerate(got) if b != 0xFF), len(got))
    return got[first:]


@cocotb.test(**skip_gl)
async def test_sd_card_initialisation(dut):
    pw = await spi_setup(dut, half=60)
    card = SdCard()
    cocotb.start_soon(SpiDevice(pw, card.respond).run())
    await spi_cmd(pw, 0, 0)
    mark = pw.cycle
    for _ in range(10):                      # at least 74 clocks with chip select high
        await spi_cmd(pw, 2, 0xFF)
    r = await sd_send(pw, 0, 0, 0x95)
    assert r[0] == 0x01, r
    r = await sd_send(pw, 8, 0x1AA, 0x87, 5)
    assert r[:5] == [0x01, 0x00, 0x00, 0x01, 0xAA], r
    for _ in range(5):
        await sd_send(pw, 55, 0, 0x65)
        r = await sd_send(pw, 41, 0x40000000, 0x77)
        if r[0] == 0x00:
            break
    assert card.tries >= 2
    await sd_send(pw, 58, 0, 0xFD, 5)
    assert [c for c, _ in card.log][:4] == [0, 8, 55, 41]
    sr.check(dut, pw, "sd card", SPI_PINS, spi_spec(0, 0, ",sdcard_spi"), "sdcard_spi", start=mark - 100,
             contains=["Command: CMD0 (GO_IDLE_STATE)", "CRC7: 0x4a", "R1: 0x01", "CMD8: 48 00 00 01 aa 87", "Command: CMD55 (APP_CMD)",
                       "Command: ACMD41 (SD_SEND_OP_COND)", "Argument: 0x40000000", "R1: 0x00", "Command: CMD58 (READ_OCR)"])


# ---------------------------------------------------------------- MAX7219
@cocotb.test(**skip_gl)
async def test_max7219_display_driver(dut):
    pw = await spi_setup(dut)
    cocotb.start_soon(SpiDevice(pw, lambda rx, i: 0xFF).run())
    await spi_cmd(pw, 0, 0)
    mark = pw.cycle
    regs = [(0x0C, 0x01), (0x09, 0xFF), (0x0B, 0x03), (0x0A, 0x08), (0x01, 0x01), (0x02, 0x02), (0x03, 0x8F), (0x04, 0x0A)]
    for reg, val in regs:
        await spi_frame(pw, [reg, val])
    sr.check(dut, pw, "max7219 bytes", SPI_PINS, spi_spec(0, 0), "spi=mosi-data",
             [f"{x:02X}" for r in regs for x in r], start=mark - 100)
    sr.check(dut, pw, "max7219", SPI_PINS, spi_spec(0, 0, ",max7219"), "max7219", start=mark - 100,
             expect=["Shutdown: off", "Decode: 0b11111111", "Scan limit: 4", "Intensity: 8", "Digit 1: 01", "Digit 2: 02",
                     "Digit 3: 8F", "Digit 4: 0A"])


# ------------------------------------------------- WS2801 and APA102 strips
@cocotb.test(**skip_gl)
async def test_ws2801_and_apa102_led_strips(dut):
    pw = await spi_setup(dut, half=60)
    cocotb.start_soon(SpiDevice(pw, lambda rx, i: 0xFF).run())
    await spi_cmd(pw, 0, 0)
    mark = pw.cycle
    rgb = [(0x30, 0x20, 0x10), (0xFF, 0x00, 0x80), (0x01, 0x02, 0x03), (0xAA, 0x55, 0xCC)]
    await spi_frame(pw, [x for px in rgb for x in px])  # WS2801: three bytes per LED, red first
    sr.check(dut, pw, "ws2801", SPI_PINS, spi_spec(0, 0, ",rgb_led_spi"), "rgb_led_spi", start=mark - 100,
             expect=[f"#{r:02x}{g:02x}{b:02x}" for r, g, b in rgb])
    # APA102 is plain SPI too: 32 zero bits, then per LED 0xE0 | brightness, blue, green, red, then 32 one bits
    mark = pw.cycle
    leds = [(0x1F, 0x10, 0x20, 0x30), (0x0A, 0xFF, 0x00, 0x80), (0x1F, 0x01, 0x02, 0x03)]
    frame = [0] * 4 + [x for br, bl, g, r in leds for x in (0xE0 | br, bl, g, r)] + [0xFF] * 4
    await spi_frame(pw, frame)
    sr.check(dut, pw, "apa102 bytes", SPI_PINS, spi_spec(0, 0), "spi=mosi-data", [f"{x:02X}" for x in frame], start=mark - 100)
    assert (await pw.stat()) & 0xF0 == 0, "late flag set"


# ---------------------------------------------------------------- SPI flash
@cocotb.test(**skip_gl)
async def test_spi_flash_read_by_the_host(dut):
    pw = await spi_setup(dut, half=60)
    state = {"cmd": None}

    def flash(rx, i):
        if rx is None:
            return 0xFF
        if i == 1:
            state["cmd"] = rx
        if state["cmd"] == 0x9F:
            return {1: 0xEF, 2: 0x40, 3: 0x18}.get(i, 0x00)
        if state["cmd"] == 0x03 and i >= 4:
            return (0x30 + i) & 0xFF
        return 0x00
    cocotb.start_soon(SpiDevice(pw, flash).run())
    await spi_cmd(pw, 0, 0)
    mark = pw.cycle
    jedec = await spi_frame(pw, [0x9F, 0, 0, 0])
    assert jedec[1:] == [0xEF, 0x40, 0x18], jedec
    data = await spi_frame(pw, [0x03, 0x00, 0x12, 0x34] + [0] * 4)
    assert data[4:] == [0x34 + k for k in range(4)], data
    sr.check(dut, pw, "spi flash master", SPI_PINS, spi_spec(0, 0, ",spiflash"), "spiflash", start=mark - 100,
             contains=["Command: Read identification (RDID)", "Manufacturer ID: 0xef", "Memory type: 0x40", "Device ID: 0x18",
                       "Command: Read data (READ)", "Address: 0x001234", "Read data (addr 0x001234, 4 bytes): 34 35 36 37"])


# --------------------------------------------------------------------- I2C
class I2CDevice:
    """An I2C device with a byte-addressed memory (a 24Cxx EEPROM or a DS1307 RTC register file).
    The bus levels are open drain: the chip pulls SCL/SDA low through its output enable."""

    def __init__(self, pw, addr7, size, preset=None):
        self.pw, self.addr7, self.size = pw, addr7, size
        self.mem = list(preset or [0xFF] * size)
        self.ptr = 0
        self.log = []

    async def run(self):
        pw, dut = self.pw, self.pw.dut
        scl_p = sda_p = 1
        sda_dev = 1          # level the device drives on SDA (1 = released)
        state, cnt, sh = "idle", 0, 0
        rw = 0
        got_ptr = False
        tx_byte = 0
        while True:
            await RisingEdge(dut.clk)
            oe, out = int(dut.uio_oe.value), int(dut.uio_out.value)
            low = oe & ~out
            scl = 0 if low & 1 else 1
            sda = 0 if ((low >> 1) & 1 or not sda_dev) else 1
            if scl and scl_p and sda_p != sda:
                if not sda:             # START
                    state, cnt, sh, sda_dev, got_ptr = "addr", 0, 0, 1, False
                else:                   # STOP
                    state, sda_dev = "idle", 1
            elif scl and not scl_p:     # rising edge: master data is valid
                if state in ("addr", "ptr", "wdata") and cnt < 8:
                    sh = ((sh << 1) | sda) & 0xFF
                    cnt += 1
                elif state == "rdata" and cnt < 8:
                    cnt += 1
                elif cnt == 8:          # acknowledge bit
                    cnt = 9
                    if state == "rdata":
                        master_ack = sda == 0
                        if master_ack:
                            self.ptr = (self.ptr + 1) % self.size
                        else:
                            state = "idle"
            elif not scl and scl_p:     # falling edge: change our output
                if state in ("addr", "ptr", "wdata") and cnt == 8:
                    ok = True
                    if state == "addr":
                        ok = (sh >> 1) == self.addr7
                        rw = sh & 1
                        self.log.append(("addr", sh))
                    elif state == "ptr":
                        self.ptr = sh % self.size
                        got_ptr = True
                    else:
                        self.mem[self.ptr] = sh
                        self.ptr = (self.ptr + 1) % self.size
                    sda_dev = 0 if ok else 1       # ACK
                    if not ok:
                        state = "idle"
                elif cnt == 9:
                    sda_dev = 1
                    cnt = 0
                    if state == "addr":
                        state = "rdata" if rw else "ptr"
                        if rw:
                            tx_byte = self.mem[self.ptr]
                            sda_dev = (tx_byte >> 7) & 1
                            cnt = 0
                    elif state == "ptr":
                        state = "wdata"
                    elif state == "rdata":
                        tx_byte = self.mem[self.ptr]
                        sda_dev = (tx_byte >> 7) & 1
                elif state == "rdata" and 1 <= cnt <= 7:
                    sda_dev = (tx_byte >> (7 - cnt)) & 1
                elif state == "rdata" and cnt == 8:
                    sda_dev = 1
            pw.set_uio(0, scl)
            pw.set_uio(1, sda)
            scl_p, sda_p = scl, sda


async def i2c_cmd(pw, c, d=0):
    await pw.mbx_send(3, (c << 8) | d)
    return await pw.mbx_recv(3)


async def i2c_setup(dut, tick=125):
    pw = await start(dut)
    await pw.own_pins({8: 3, 9: 3})
    await pw.load_asm(3, load_source("i2c_master.pws"), step_defs(tick))
    await pw.run(0b1000)
    await settle(pw, 200)
    return pw


I2C_PINS = [("bus", 0), ("bus", 1)]


@cocotb.test(**skip_gl)
async def test_i2c_eeprom_page_write_and_sequential_read(dut):
    pw = await i2c_setup(dut)
    dev = I2CDevice(pw, 0x50, 256)
    cocotb.start_soon(dev.run())
    mark = pw.cycle
    S, W, RA, RN, P = 1, 2, 3, 4, 5
    data = [0xDE, 0xAD, 0xBE, 0xEF, 0x01, 0x23]
    await i2c_cmd(pw, S)
    assert await i2c_cmd(pw, W, 0xA0) == 0     # 24C02 at 0x50, write
    assert await i2c_cmd(pw, W, 0x10) == 0     # word address
    for b in data:
        assert await i2c_cmd(pw, W, b) == 0
    await i2c_cmd(pw, P)
    assert dev.mem[0x10:0x16] == data, dev.mem[0x10:0x16]
    await i2c_cmd(pw, S)                       # random read: set the address, repeated start, read
    assert await i2c_cmd(pw, W, 0xA0) == 0
    assert await i2c_cmd(pw, W, 0x12) == 0
    await i2c_cmd(pw, S)
    assert await i2c_cmd(pw, W, 0xA1) == 0
    got = [await i2c_cmd(pw, RA) for _ in range(3)] + [await i2c_cmd(pw, RN)]
    await i2c_cmd(pw, P)
    assert got == data[2:6], [hex(x) for x in got]
    sr.check(dut, pw, "24c02", I2C_PINS, "i2c:scl=0:sda=1,eeprom24xx", "eeprom24xx", start=mark - 100,
             contains=["Page write (addr=10, 6 bytes): DE AD BE EF 01 23", "Sequential random read (addr=12, 4 bytes): BE EF 01 23"])


@cocotb.test(**skip_gl)
async def test_ds1307_clock_set_and_read(dut):
    pw = await i2c_setup(dut)
    dev = I2CDevice(pw, 0x68, 64, preset=[0] * 64)
    cocotb.start_soon(dev.run())
    mark = pw.cycle
    S, W, RA, RN, P = 1, 2, 3, 4, 5
    regs = [0x30, 0x59, 0x23, 0x05, 0x31, 0x12, 0x26]    # 23:59:30 Thursday 31 Dec 2026, BCD
    await i2c_cmd(pw, S)
    assert await i2c_cmd(pw, W, 0xD0) == 0
    assert await i2c_cmd(pw, W, 0x00) == 0
    for b in regs:
        assert await i2c_cmd(pw, W, b) == 0
    await i2c_cmd(pw, P)
    assert dev.mem[:7] == regs
    await i2c_cmd(pw, S)
    assert await i2c_cmd(pw, W, 0xD0) == 0
    assert await i2c_cmd(pw, W, 0x00) == 0
    await i2c_cmd(pw, S)
    assert await i2c_cmd(pw, W, 0xD1) == 0
    got = [await i2c_cmd(pw, RA) for _ in range(6)] + [await i2c_cmd(pw, RN)]
    await i2c_cmd(pw, P)
    assert got == regs, [hex(x) for x in got]
    sr.check(dut, pw, "ds1307", I2C_PINS, "i2c:scl=0:sda=1,ds1307", "ds1307", start=mark - 100,
             contains=["Written date/time: Thursday, 31.12.2026 23:59:30", "Read date/time: Thursday, 31.12.2026 23:59:30"])
