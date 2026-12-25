"""Test bench helpers for the Pinwheel chip: host link driver, pin monitor,
program loading, and small behavioural models of UART/SPI/I2C devices."""

import json
import os
import sys

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import ClockCycles, RisingEdge

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "tools"))
import pwasm  # noqa: E402

PROG_DIR = os.path.join(HERE, "..", "programs")

SCK, MOSI, CSN = 5, 6, 7
HALF = 6  # clocks per half SCK period on the host link (chip needs at least 5)

# host commands
WRI, RUN, PCRST, PINOWN, MBXW, MBXR, STAT, RDREG, RDPC, CLRLATE, SETPC = (
    0x01, 0x03, 0x04, 0x05, 0x06, 0x07, 0x08, 0x09, 0x0A, 0x0B, 0x0C)


def step_for(period_clocks):
    """Bit-clock step for a tick every period_clocks system clocks."""
    return round((1 << 24) / period_clocks)


def step_defs(period_clocks):
    s = step_for(period_clocks)
    return {"STEP_LO": s & 0xFFFF, "STEP_HI": s >> 16}


def load_source(name):
    with open(os.path.join(PROG_DIR, name)) as f:
        return f.read()


def ival(sig, seen=None):
    """Integer value of a signal. In RTL simulation this is int(); in a gate-level run a pin may read X or Z, which become 0
    and are recorded in seen (a dict signal-name -> bit mask) so that a test can say which bits were undefined."""
    v = sig.value
    try:
        return int(v)
    except ValueError:
        text = str(v)
        bad = 0
        out = 0
        for i, ch in enumerate(reversed(text)):
            if ch == "1":
                out |= 1 << i
            elif ch != "0":
                bad |= 1 << i
        if seen is not None:
            seen[sig._name] = seen.get(sig._name, 0) | bad
        return out


class Pw:
    def __init__(self, dut):
        self.dut = dut
        self.xseen = {}
        self.ui = 1 << CSN
        self.uio = 0
        self.cycle = 0
        self.log = []  # (cycle, uo_out, uio_out, uio_oe) on every change
        self.trace = []  # (cycle, ui_in, uo_out, uio_in, uio_out, uio_oe) on every change, for sigrok

    async def start(self):
        dut = self.dut
        self.tasks = [cocotb.start_soon(Clock(dut.clk, 20, unit="ns").start())]
        dut.ena.value = 1
        dut.ui_in.value = self.ui
        dut.uio_in.value = self.uio
        dut.rst_n.value = 0
        await ClockCycles(dut.clk, 10)
        dut.rst_n.value = 1
        await ClockCycles(dut.clk, 5)
        self.tasks.append(cocotb.start_soon(self._monitor()))

    def stop(self):
        for t in self.tasks:
            t.cancel()

    async def _monitor(self):
        last = None
        last_full = None
        dut = self.dut
        while True:
            await RisingEdge(dut.clk)
            self.cycle += 1
            before = dict(self.xseen)
            xnow = {}
            cur = (ival(dut.uo_out, self.xseen), ival(dut.uio_out, self.xseen), ival(dut.uio_oe, self.xseen))
            for name in ("uo_out", "uio_out", "uio_oe"):
                v = getattr(dut, name).value
                if not v.is_resolvable:
                    bad = sum(1 << i for i, ch in enumerate(reversed(str(v))) if ch not in "01")
                    spans = self.__dict__.setdefault("xspans", {})
                    lst = spans.setdefault(name, [])
                    if lst and lst[-1][1] == self.cycle - 1 and lst[-1][2] == bad:
                        lst[-1][1] = self.cycle
                    else:
                        lst.append([self.cycle, self.cycle, bad])
            if self.xseen != before:
                self.xfirst = getattr(self, "xfirst", {})
                for k, v in self.xseen.items():
                    if v and before.get(k, 0) != v:
                        self.xfirst.setdefault(k, []).append((self.cycle, hex(v ^ before.get(k, 0))))
            if cur != last:
                self.log.append((self.cycle,) + cur)
                last = cur
            full = (int(dut.ui_in.value), cur[0], int(dut.uio_in.value), cur[1], cur[2])
            if full != last_full:
                self.trace.append((self.cycle,) + full)
                last_full = full

    def wave(self, name, title, traces, start=None, end=None, limit=20000, note="", first=0):
        """Save pin waveforms for docs/waves when the WAVES environment variable names a
        directory. traces: list of (label, which, bit); which is "uo", "uio" or "oe".
        With no start, the window begins a little before the first edge of the first trace
        (counting from the first-th edge) and lasts limit clocks at most."""
        out = os.environ.get("WAVES")
        if not out:
            return
        idx = {"uo": 1, "uio": 2, "oe": 3}

        def level(which, bit, c):
            v = 0
            for rec in self.log:
                if rec[0] > c:
                    break
                v = (rec[idx[which]] >> bit) & 1
            return v

        traces = [t if len(t) == 4 else tuple(t) + (False,) for t in traces]

        if start is None:
            e = self.edges(traces[0][2], traces[0][1])
            if not e:
                return
            start = max(e[min(first, len(e) - 1)][0] - 20, 0)
        if end is None:
            end = start + limit
        data = []
        for label, which, bit, inv in traces:
            ed = [[c, v ^ inv] for c, v in self.edges(bit, which) if start <= c <= end]
            data.append({"label": label, "init": level(which, bit, start) ^ inv, "edges": ed})
        os.makedirs(out, exist_ok=True)
        with open(os.path.join(out, name + ".json"), "w") as f:
            json.dump({"title": title, "note": note, "start": start, "end": end, "traces": data}, f)

    # ------------------------------------------------------------ raw pins
    def set_ui(self, bit, val):
        self.ui = (self.ui & ~(1 << bit)) | (val << bit)
        self.dut.ui_in.value = self.ui

    def set_uio(self, bit, val):
        self.uio = (self.uio & ~(1 << bit)) | (val << bit)
        self.dut.uio_in.value = self.uio

    def miso(self):
        return (ival(self.dut.uo_out, self.xseen) >> 7) & 1

    # ----------------------------------------------------------- host link
    async def frame(self, cmd, addr=0, wdata=0):
        word = (cmd << 24) | (addr << 16) | (wdata & 0xFFFF)
        clk = self.dut.clk
        self.set_ui(CSN, 0)
        await ClockCycles(clk, 4)
        rx = 0
        for i in range(32):
            self.set_ui(MOSI, (word >> (31 - i)) & 1)
            self.set_ui(SCK, 0)
            await ClockCycles(clk, HALF)
            rx = (rx << 1) | self.miso()
            self.set_ui(SCK, 1)
            await ClockCycles(clk, HALF)
        self.set_ui(SCK, 0)
        await ClockCycles(clk, 4)
        self.set_ui(CSN, 1)
        await ClockCycles(clk, 8)
        return rx

    async def read(self, cmd, addr=0):
        await self.frame(cmd, addr)
        rx = await self.frame(0x00)
        return rx >> 16

    async def ram_page(self, page):
        if getattr(self, "_page", 0) != page:
            await self.frame(0x0F, 0, page)      # RAMP: upper address bits of RAMW / RAMR
            self._page = page

    async def ram_write(self, addr, val):
        await self.ram_page(addr >> 8)
        await self.frame(0x0D, addr & 255, val)

    async def ram_read(self, addr):
        await self.ram_page(addr >> 8)
        return await self.read(0x0E, addr & 255)

    async def write_prog(self, words, base=0):
        for i, w in enumerate(words):
            await self.frame(WRI, base + i, w)

    async def run(self, mask):
        await self.frame(RUN, 0, mask)
        self.t_run = self.cycle  # when the threads started, so a decoder can skip the reset glitch before

    async def stat(self):
        return await self.read(STAT)

    async def wait_halt(self, mask, limit=200):
        for _ in range(limit):
            if (await self.stat()) & mask == 0:
                return
        raise AssertionError("threads did not halt")

    async def reg(self, thr, r):
        return await self.read(RDREG, (thr << 3) | r)

    async def pc(self, thr):
        return await self.read(RDPC, thr)

    async def mbx_send(self, thr, value):
        await self.frame(MBXW, thr, value)

    async def mbx_recv(self, thr, limit=400):
        for _ in range(limit):
            if (await self.stat()) & (0x1000 << thr):
                return await self.read(MBXR, thr)
        raise AssertionError("no mailbox data")

    async def own_pins(self, owners):
        """owners: dict pin -> thread; unlisted pins stay with thread 0."""
        lo = hi = 0
        for pin, t in owners.items():
            if pin < 8:
                lo |= t << (2 * pin)
            else:
                hi |= t << (2 * (pin - 8))
        await self.frame(PINOWN, 0, lo)
        await self.frame(PINOWN, 1, hi)

    async def load_asm(self, thr, src, defs=None, base=0, start=True):
        words, syms = pwasm.assemble(src, defs, base)
        await self.write_prog(words[:], base)
        await self.frame(SETPC, thr, base)
        return syms

    # --------------------------------------------------------- pin analysis
    def edges(self, bit, which="uo"):
        """Cycle numbers at which output bit changes, with new value."""
        idx = {"uo": 1, "uio": 2, "oe": 3}[which]
        out, prev = [], None
        for rec in self.log:
            v = (rec[idx] >> bit) & 1
            if prev is not None and v != prev:
                out.append((rec[0], v))
            prev = v
        return out


def uart_decode(edges, period, nbits=8):
    """Decode 8N1 frames from edges [(cycle, level)] at a fixed bit period.
    Returns a list of (byte, start_cycle)."""
    frames = []
    i = 0
    while i < len(edges):
        c, lvl = edges[i]
        if lvl == 0:
            val = 0
            for b in range(nbits):
                t = c + period * (b + 1) + period / 2
                level = 1
                for cc, ll in edges:
                    if cc <= t:
                        level = ll
                val |= level << b
            frames.append((val, c))
            end = c + period * (nbits + 1)
            while i < len(edges) and edges[i][0] < end:
                i += 1
        else:
            i += 1
    return frames
