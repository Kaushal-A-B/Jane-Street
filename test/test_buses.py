"""More protocols, each one firmware only: the clocked two-wire engine as ARM SWD, MDIO and Microwire,
and the programs written for I2S, Wiegand, PS/2 (as the keyboard), DALI and UART with any frame format.
The pins are checked with sigrok's decoders."""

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


# ------------------------------------------------- clocked two-wire engine
class TwoWireDevice:
    """A device on CLK (uo1) and DATA (P8, uio0). Subclasses fill in rise(bit, host_drives) and fall().
    self.drive is what the device puts on DATA for the next rising edge: None releases the line."""

    def __init__(self, pw):
        self.pw = pw
        self.drive = None
        self.rising = 0

    def rise(self, bit):
        pass

    def fall(self):
        pass

    async def run(self):
        pw, dut = self.pw, self.pw.dut
        clk_p = 0
        while True:
            await RisingEdge(dut.clk)
            clk = (int(dut.uo_out.value) >> 1) & 1
            host = bool(int(dut.uio_oe.value) & 1)
            hostbit = int(dut.uio_out.value) & 1
            level = hostbit if host else (1 if self.drive is None else self.drive)
            if clk and not clk_p:
                self.rising += 1
                self.rise(level)
            elif clk_p and not clk:
                self.fall()
            pw.set_uio(0, level)
            clk_p = clk


async def s2w(pw, thr, cmd, n, value=0):
    await pw.mbx_send(thr, (cmd << 8) | n)
    if cmd == 1:
        await pw.mbx_send(thr, value)
    return await pw.mbx_recv(thr, limit=2000)


async def s2w_setup(dut, tick=60, thr=1):
    pw = await start(dut)
    await pw.own_pins({1: thr, 8: thr})
    await pw.load_asm(thr, load_source("sync2wire.pws"), step_defs(tick))
    await pw.run(1 << thr)
    await settle(pw, 300)
    return pw


S2W_PINS = [("uo", 1), ("bus", 0)]


def parity(x):
    return bin(x).count("1") & 1


# ------------------------------------------------------------------- SWD
class SwdTarget(TwoWireDevice):
    """An ARM debug port: answers DPIDR and CTRL/STAT. The host sends a line reset and the JTAG to SWD switch first."""

    def __init__(self, pw, idcode=0x2BA01477):
        super().__init__(pw)
        self.idcode, self.ctrl = idcode, 0
        self.ones = 0
        self.window = []
        self.hist = []
        self.selected = False      # the JTAG to SWD switch sequence has been seen
        self.armed = False         # and a line reset after it
        self.state = "idle"        # idle, read, write
        self.plan = {}             # rising index -> bit driven by the device
        self.req = None
        self.wbits = []
        self.base = 0
        self.log = []

    def rise(self, bit):
        if self.state == "idle":
            self.window = (self.window + [bit])[-8:]
            self.hist = (self.hist + [bit])[-16:]
            self.ones = self.ones + 1 if bit else 0
            if self.ones >= 50 and self.selected:
                self.armed = True
            if len(self.hist) == 16 and sum(b << i for i, b in enumerate(self.hist)) == 0xE79E:
                self.selected, self.armed = True, False
            w = self.window
            if self.armed and len(w) == 8 and w[0] == 1 and w[6] == 0 and w[7] == 1 and parity(sum(w[1:5])) == w[5] and self.ones != 8:
                apndp, rnw, a2, a3 = w[1:5]
                addr = (a3 << 3) | (a2 << 2)
                self.req = (apndp, rnw, addr)
                self.base = self.rising
                self.window = []
                ack = [1, 0, 0]                      # OK, LSB first
                self.plan = {1: ack[0], 2: ack[1], 3: ack[2]}
                if rnw:
                    if apndp == 0 and addr == 0:
                        val = self.idcode
                    elif apndp == 0 and addr == 4:
                        val = self.ctrl | 0xA0000000
                    else:
                        val = 0
                    for k in range(32):
                        self.plan[4 + k] = (val >> k) & 1
                    self.plan[36] = parity(val)
                    self.state = "read"
                else:
                    self.state = "write"
                    self.wbits = []
                self.log.append(self.req)
        else:
            k = self.rising - self.base
            if self.state == "write" and 6 <= k <= 37:
                self.wbits.append(bit)
            if self.state == "write" and k == 38:
                val = sum(b << i for i, b in enumerate(self.wbits[:32]))
                if self.req[0] == 0 and self.req[2] == 4:
                    self.ctrl = val
                self.state = "idle"
            elif self.state == "read" and k == 37:
                self.state = "idle"

        if self.state in ("read", "write"):   # a target changes its output when the clock rises
            self.drive = self.plan.get(self.rising - self.base)
        else:
            self.drive = None


def swd_req(apndp, rnw, addr):
    a2, a3 = (addr >> 2) & 1, (addr >> 3) & 1
    p = parity(apndp + rnw + a2 + a3)
    return 1 | apndp << 1 | rnw << 2 | a2 << 3 | a3 << 4 | p << 5 | 1 << 7


async def swd_read(pw, thr, apndp, addr):
    await s2w(pw, thr, 1, 8, swd_req(apndp, 1, addr))
    ack = await s2w(pw, thr, 3, 3)
    lo = await s2w(pw, thr, 3, 16)
    hi = await s2w(pw, thr, 3, 16)
    par = await s2w(pw, thr, 3, 1)
    await s2w(pw, thr, 3, 1)                       # turnaround
    await s2w(pw, thr, 1, 8, 0)                    # idle
    val = hi << 16 | lo
    assert parity(val) == par, "parity from the target"
    return ack, val


async def swd_write(pw, thr, apndp, addr, val):
    await s2w(pw, thr, 1, 8, swd_req(apndp, 0, addr))
    ack = await s2w(pw, thr, 3, 3)
    await s2w(pw, thr, 3, 2)
    await s2w(pw, thr, 1, 16, val & 0xFFFF)
    await s2w(pw, thr, 1, 16, val >> 16)
    await s2w(pw, thr, 1, 1, parity(val))
    await s2w(pw, thr, 1, 8, 0)
    return ack


@cocotb.test(**skip_gl)
async def test_swd_debug_port_access(dut):
    thr = 1
    pw = await s2w_setup(dut, thr=thr)
    tgt = SwdTarget(pw)
    cocotb.start_soon(tgt.run())
    mark = pw.cycle
    for _ in range(4):
        await s2w(pw, thr, 1, 16, 0xFFFF)            # line reset: more than 50 clocks with the data high
    await s2w(pw, thr, 1, 16, 0xE79E)                # JTAG to SWD switch
    for _ in range(4):
        await s2w(pw, thr, 1, 16, 0xFFFF)
    await s2w(pw, thr, 1, 16, 0x0000)
    ack, idcode = await swd_read(pw, thr, 0, 0x0)
    assert ack == 1 and idcode == 0x2BA01477, (ack, hex(idcode))
    assert await swd_write(pw, thr, 0, 0x4, 0x50000000) == 1
    ack, val = await swd_read(pw, thr, 0, 0x4)
    assert ack == 1 and val == 0xF0000000, hex(val)
    assert tgt.log == [(0, 1, 0), (0, 0, 4), (0, 1, 4)], tgt.log
    sr.check(dut, pw, "swd", S2W_PINS, "swd:swclk=0:swdio=1", "swd", start=mark - 100,
             expect=["LINERESET", "JTAG->SWD", "LINERESET", "IDCODE", "OK", "0x2ba01477", "W CTRL/STAT", "OK", "0x50000000",
                     "R CTRL/STAT", "OK", "0xf0000000"])
    assert (await pw.stat()) & 0xF0 == 0, "late flag set"


# ------------------------------------------------------------------ MDIO
class MdioPhy(TwoWireDevice):
    """An Ethernet PHY on the management bus (IEEE 802.3 clause 22). The PHY changes its output when MDC falls."""

    def __init__(self, pw, addr=3):
        super().__init__(pw)
        self.addr = addr
        self.regs = {2: 0x0022, 3: 0x1622, 0: 0x1140, 1: 0x796D, 4: 0x01E1}
        self.state = "idle"
        self.ones = 0
        self.hdr = []
        self.base = 0
        self.wbits = []
        self.plan = {}
        self.log = []

    def rise(self, bit):
        if self.state == "idle":
            if bit:
                self.ones += 1
            elif self.ones >= 32:
                self.state, self.hdr = "hdr", [0]
                self.ones = 0
            else:
                self.ones = 0
        elif self.state == "hdr":
            self.hdr.append(bit)
            if len(self.hdr) == 14:
                h = self.hdr
                op = h[2] << 1 | h[3]
                phy = int("".join(map(str, h[4:9])), 2)
                reg = int("".join(map(str, h[9:14])), 2)
                self.base = self.rising
                self.wbits = []
                mine = phy == self.addr
                if op == 2 and mine:                  # read
                    val = self.regs.get(reg, 0)
                    self.plan = {2: 0}
                    for k in range(16):
                        self.plan[3 + k] = (val >> (15 - k)) & 1
                    self.state = "read"
                    self.log.append(("read", phy, reg, val))
                elif op == 1:
                    self.state = "write"
                    self.log.append(("write?", phy, reg))
                    self.cur = (phy, reg, mine)
                else:
                    self.state = "idle"
        elif self.state == "write":
            k = self.rising - self.base
            if 3 <= k <= 18:
                self.wbits.append(bit)
            if k == 18:
                val = int("".join(map(str, self.wbits)), 2)
                if self.cur[2]:
                    self.regs[self.cur[1]] = val
                self.log[-1] = ("write", self.cur[0], self.cur[1], val)
                self.state = "idle"
        elif self.state == "read" and self.rising - self.base == 18:
            self.state = "idle"

    def fall(self):
        if self.state == "read":
            self.drive = self.plan.get(self.rising - self.base + 1)
        else:
            self.drive = None


def rev(value, n):
    return int(format(value, f"0{n}b")[::-1], 2)


async def mdio_frame(pw, thr, op, phy, reg, data=None):
    for _ in range(2):
        await s2w(pw, thr, 1, 16, 0xFFFF)                       # preamble, 32 ones
    hdr = (0b01 << 12) | (op << 10) | (phy << 5) | reg
    await s2w(pw, thr, 1, 14, rev(hdr, 14))
    if op == 2:
        ta = await s2w(pw, thr, 2, 2)                           # turnaround: the PHY drives 0 in the second bit
        val = rev(await s2w(pw, thr, 2, 16), 16)
        return ta, val
    await s2w(pw, thr, 1, 2, rev(0b10, 2))
    await s2w(pw, thr, 1, 16, rev(data, 16))
    return None


@cocotb.test(**skip_gl)
async def test_mdio_phy_registers(dut):
    thr = 1
    pw = await s2w_setup(dut, thr=thr)
    phy = MdioPhy(pw)
    cocotb.start_soon(phy.run())
    mark = pw.cycle
    ta, hi = await mdio_frame(pw, thr, 2, 3, 2)
    ta, lo = await mdio_frame(pw, thr, 2, 3, 3)
    assert (hi, lo) == (0x0022, 0x1622), (hex(hi), hex(lo))
    assert ta >> 1 == 0, "the PHY must drive the second turnaround bit low"
    await mdio_frame(pw, thr, 1, 3, 4, 0x0DE1)
    ta, back = await mdio_frame(pw, thr, 2, 3, 4)
    assert back == 0x0DE1 and phy.regs[4] == 0x0DE1
    ta, bmsr = await mdio_frame(pw, thr, 2, 3, 1)
    assert bmsr == 0x796D
    sr.check(dut, pw, "mdio", S2W_PINS, "mdio:mdc=0:mdio=1", "mdio", start=mark - 100,
             strip=lambda g: [x for x in g if x.startswith(("READ", "WRITE"))],
             expect=["READ:  0022 PHYAD: 03 REGAD: 02", "READ:  1622 PHYAD: 03 REGAD: 03", "WRITE: 0DE1 PHYAD: 03 REGAD: 04",
                     "READ:  0DE1 PHYAD: 03 REGAD: 04", "READ:  796D PHYAD: 03 REGAD: 01"])
    assert (await pw.stat()) & 0xF0 == 0, "late flag set"


# -------------------------------------------------------------------- I2S
@cocotb.test(**skip_gl)
async def test_i2s_audio_frames(dut):
    pw = await start(dut)
    await pw.load_asm(0, load_source("i2s_tx.pws"), step_defs(68))
    await pw.run(0b0001)
    await settle(pw, 300)
    mark = pw.cycle
    pairs = [(0x1234, 0xABCD), (0x0001, 0x8000), (0x7FFF, 0xFFFF), (0x0000, 0x5A5A)]
    for left, right in pairs:
        await pw.mbx_send(0, left)
        await pw.mbx_send(0, right)
        await settle(pw, 36 * 136 + 800)
    # the decoder reports a channel when the next word-select edge arrives, so the last one stays pending
    sr.check(dut, pw, "i2s", [("uo", 1), ("uo", 2), ("uo", 3)], "i2s:sck=0:ws=1:sd=2", "i2s", start=mark - 100,
             expect=["Left channel: 00001234", "Right channel: 0000abcd", "Left channel: 00000001", "Right channel: 00008000",
                     "Left channel: 00007fff", "Right channel: 0000ffff", "Left channel: 00000000"])
    assert (await pw.stat()) & 0xF0 == 0, "late flag set"


# --------------------------------------------------------------- Wiegand
@cocotb.test(**skip_gl)
async def test_wiegand_card_reader(dut):
    pw = await start(dut)
    tick = 200                                   # the pulse; 60 us on the real reader
    defs = step_defs(tick)
    defs["GAP"] = 15
    await pw.load_asm(0, load_source("wiegand_tx.pws"), defs)
    await pw.run(0b0001)
    await settle(pw, 300)
    mark = pw.cycle
    # standard 26 bit format: even parity, 8 bit facility code, 16 bit card number, odd parity
    facility, card = 0x2A, 0x1234
    body = facility << 16 | card
    bits = [bin(body >> 12 & 0xFFF).count("1") & 1] + [int(c) for c in format(body, "024b")]
    first = bin(body >> 12).count("1") & 1
    last = (bin(body & 0xFFF).count("1") & 1) ^ 1
    word = first << 25 | body << 1 | last
    await pw.mbx_send(0, 26)
    await pw.mbx_send(0, word >> 16)
    await pw.mbx_send(0, word & 0xFFFF)
    await settle(pw, 26 * 17 * tick + 2000)
    d0 = [c for c, v in pw.edges(1) if v == 0]
    d1 = [c for c, v in pw.edges(2) if v == 0]
    assert len(d0) + len(d1) == 26, (len(d0), len(d1))
    got = 0
    for c in sorted(d0 + d1):
        got = got << 1 | (1 if c in d1 else 0)
    assert got == word, f"{got:07x} {word:07x}"
    # the decoder reports a bit when the next pulse arrives, so the last one stays pending
    sr.check(dut, pw, "wiegand", [("uo", 1), ("uo", 2)], "wiegand:d0=0:d1=1", "wiegand", rate=int(tick / 60e-6), start=mark - 100,
             expect=[format(word, "026b")[i] for i in range(25)])
    assert (await pw.stat()) & 0xF0 == 0, "late flag set"


# ------------------------------------------------------ PS/2 (the keyboard)
@cocotb.test(**skip_gl)
async def test_ps2_keyboard_sends_scan_codes(dut):
    pw = await start(dut)
    tick = 200                                   # a half clock period, 30 us on a real keyboard
    await pw.load_asm(0, load_source("ps2_keyboard.pws"), step_defs(tick))
    await pw.run(0b0001)
    await settle(pw, 300)
    mark = pw.cycle
    codes = [0x1C, 0xF0, 0x1C, 0x5A, 0xE0, 0x75, 0x00, 0xFF]
    for c in codes:
        await pw.mbx_send(0, c)
        await settle(pw, 12 * 2 * tick + 600)
    # sigrok's PS/2 decoder needs one more falling clock edge after the stop bit to close a frame, which a real
    # keyboard does not send, so each frame is decoded alone with one extra clock pulse appended
    falls = [c for c, v in pw.edges(1) if v == 0]
    assert len(falls) == 11 * len(codes)
    pulse = bytes([0b10]) * tick + bytes([0b11]) * tick        # CLK low then high, DATA high
    for k, code in enumerate(codes):
        f = falls[11 * k: 11 * k + 11]
        sr.check(dut, pw, f"ps2 {code:02x}", [("uo", 1), ("uo", 2)], "ps2:clk=0:data=1", "ps2=word:parity-ok:parity-err",
                 rate=int(tick / 30e-6), start=f[0] - tick - 20, end=f[-1] + tick + tick // 2, extra=pulse,
                 strip=lambda g: [x for x in g if x.startswith(("Data", "Parity"))],
                 expect=[f"Data: {code:02x}", "Parity OK"])
    assert (await pw.stat()) & 0xF0 == 0, "late flag set"


# ------------------------------------------------------ UART, any frame
@cocotb.test(**skip_gl)
async def test_uart_any_frame_format(dut):
    pw = await start(dut)
    period = 64                                  # 781250 baud at the 50 MHz of the bench
    await pw.load_asm(0, load_source("uart_cfg.pws"), step_defs(period))
    await pw.run(0b0001)
    await settle(pw, 300)
    formats = [  # (data bits, parity, two stop bits), parity: 0 none, 1 even, 2 odd, 3 mark
        (8, 0, 0, [0x55, 0xA3, 0x00, 0xFF]),
        (7, 1, 0, [0x41, 0x7F, 0x00, 0x2A]),
        (8, 2, 1, [0x12, 0xFE, 0x80, 0x01]),
        (5, 0, 0, [0x15, 0x0A, 0x1F, 0x00]),
        (9, 0, 0, [0x1A5, 0x1FF, 0x100, 0x000]),
        (8, 3, 0, [0x3C, 0xC3, 0xFF]),
        (6, 1, 1, [0x2D, 0x3F, 0x01]),
    ]
    sigrok_parity = {0: "none", 1: "even", 2: "odd", 3: "one"}
    for n, par, two, chars in formats:
        await pw.mbx_send(0, 0x8000 | n | par << 4 | two << 6)
        await settle(pw, 200)
        mark = pw.cycle
        for c in chars:
            await pw.mbx_send(0, c)
            await settle(pw, (1 + n + (par > 0) + 1 + two) * period + 500)
        spec = f"uart:rx=0:baudrate=781250:data_bits={n}:parity={sigrok_parity[par]}:stop_bits={2.0 if two else 1.0}"
        width = (n + 3) // 4
        sr.check(dut, pw, f"uart {n}{'NEOM'[par]}{1 + two}", [("uo", 0)], spec, "uart=rx-data:rx-parity-err:rx-warnings",
                 [f"{c:0{width}X}" for c in chars], start=mark - 50)
    assert (await pw.stat()) & 0xF0 == 0, "late flag set"


# ------------------------------------------------------------------ DALI
@cocotb.test(**skip_gl)
async def test_dali_forward_frames(dut):
    pw = await start(dut)
    half = 100                                   # half a bit; 417 us on the real bus
    await pw.load_asm(0, load_source("dali_tx.pws"), step_defs(half))
    await pw.run(0b0001)
    await settle(pw, 300)
    mark = pw.cycle
    cmds = [(0x01, 0xFE), (0xA3, 0x5A), (0xFF, 0x00), (0x80, 0x81)]
    for a, d in cmds + [(0x20, 0x00)]:           # one frame more: sigrok closes a frame at the start of the next one
        await pw.mbx_send(0, a << 8 | d)
        await settle(pw, (2 * 17 + 8 + 6) * half + 1500)
    raw = lambda g: [x for x in g if x.startswith("Raw data")]
    sr.check(dut, pw, "dali bytes", [("uo", 1)], "dali:dali=0", "dali", rate=int(half / 416.7e-6), start=mark - 100, strip=raw,
             contains=[f"Raw data: {x:02X}" for a, d in cmds for x in (a, d)])
    sr.check(dut, pw, "dali meaning", [("uo", 1)], "dali:dali=0", "dali", rate=int(half / 416.7e-6), start=mark - 100,
             contains=["Command: 254 (Application Specific Command 254)", "Extended Command: A3 (DTR = DATA)", "BROADCAST",
                       "Command: 0 (Immediate Off)"])
    assert (await pw.stat()) & 0xF0 == 0, "late flag set"
