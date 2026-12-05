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
