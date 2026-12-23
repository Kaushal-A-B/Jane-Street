"""Z80 bus on the chip, decoded by sigrok's `z80` decoder.

firmware.pws makes the chip the CPU side of a Z80 bus: it fetches opcodes from a memory that is a Python model on the pins, follows PC,
keeps A, and drives memory and I/O cycles and an interrupt-acknowledge cycle. Nothing is replayed: which address the chip puts on the
bus next depends on what the memory answered (JP, operands), and what it writes is what it read or computed (INC A, IN, LD A,(nn)).

Pins (see the header of firmware.pws): P8..P15 carry AD0..AD7 time-multiplexed, P0..P4 are /M1 /RD /WR /MREQ /IORQ, P5 and P6 are the strobes of two
external 8-bit latches that rebuild A0..A15. The latches and the memory/IO are modelled here (class Board). The decoder's 16 address
channels are the latch outputs; its data channels are the resolved bus (P8..P15 as driven by the chip or by the memory).

Expected values are computed here by an independent model of the Z80 subset (assemble(), run_reference()), not by the firmware.

    cd /srv/asic-comp/blind/z80 && SIGROK_PREFIX=/tmp/sigrok/root python3 check.py
"""
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
os.environ.setdefault("SIGROK_PREFIX", "/tmp/sigrok/root")
from harness import Bench  # noqa: E402
import sigrok_util  # noqa: E402

RATE = 60_000_000


# ------------------------------------------------------------------------------------------ reference model of the subset
def hexw(n, width=2):
    """Assembler syntax as the decoder prints it: hex digits in capitals, a lower-case h, a leading 0 if the first digit is a letter."""
    s = "%0*X" % (width, n)
    return ("0" + s if s[0] in "ABCDEF" else s) + "h"


def assemble(prog):
    """prog: list of (address, mnemonic, operand). Returns {address: byte}."""
    mem = {}
    for addr, mn, arg in prog:
        if mn == "NOP":
            b = [0x00]
        elif mn == "HALT":
            b = [0x76]
        elif mn == "INC A":
            b = [0x3C]
        elif mn == "LD A,n":
            b = [0x3E, arg]
        elif mn == "OUT (n),A":
            b = [0xD3, arg]
        elif mn == "IN A,(n)":
            b = [0xDB, arg]
        elif mn == "LD (nn),A":
            b = [0x32, arg & 255, arg >> 8]
        elif mn == "LD A,(nn)":
            b = [0x3A, arg & 255, arg >> 8]
        elif mn == "JP nn":
            b = [0xC3, arg & 255, arg >> 8]
        else:
            raise ValueError(mn)
        for i, v in enumerate(b):
            assert addr + i not in mem
            mem[addr + i] = v
    return mem


TEXT = {"NOP": "NOP", "HALT": "HALT", "INC A": "INC A"}


def run_reference(mem, ram, io_in, vec, start, intack):
    """Execute the program the way a Z80 would. Returns (cycles, instructions, rops, wops, A).
    cycles: (kind, address, data) with kind in F (opcode fetch), R, W (memory), IR, IW (I/O), IA (interrupt acknowledge).
    ram: dict address -> byte (updated: memory written by the program is what a later LD A,(nn) must read)."""
    cyc, ins, rop, wop = [], [], [], []
    pc, a = start, 0
    if intack:
        cyc.append(("IA", pc, vec))
    while True:
        op = mem[pc]
        cyc.append(("F", pc, op))
        pc += 1

        def imm():
            nonlocal pc
            v = mem[pc]
            cyc.append(("R", pc, v))
            pc += 1
            return v
        if op == 0x00:
            ins.append("NOP")
        elif op == 0x3C:
            a = (a + 1) & 255
            ins.append("INC A")
        elif op == 0x76:
            ins.append("HALT")
            return cyc, ins, rop, wop, a
        elif op == 0x3E:
            n = imm()
            a = n
            ins.append("LD A,%s" % hexw(n))
        elif op == 0xD3:
            n = imm()
            cyc.append(("IW", (a << 8) | n, a))
            ins.append("OUT (%s),A" % hexw(n))
            wop.append("%02X" % a)
        elif op == 0xDB:
            n = imm()
            v = io_in((a << 8) | n)
            cyc.append(("IR", (a << 8) | n, v))
            ins.append("IN A,(%s)" % hexw(n))
            rop.append("%02X" % v)
            a = v
        elif op in (0x32, 0x3A, 0xC3):
            lo = imm()
            hi = imm()
            nn = lo | hi << 8
            h = hexw(nn, 4)
            if op == 0x32:
                cyc.append(("W", nn, a))
                ram[nn] = a
                ins.append("LD (%s),A" % h)
                wop.append("%02X" % a)
            elif op == 0x3A:
                v = ram[nn] if nn in ram else mem[nn]
                cyc.append(("R", nn, v))
                ins.append("LD A,(%s)" % h)
                rop.append("%02X" % v)
                a = v
            else:
                ins.append("JP %s" % h)
                pc = nn
        else:
            raise ValueError("opcode %02X" % op)


# ------------------------------------------------------------------------------------------ the board around the chip
class Board:
    """Memory (ROM + RAM), an I/O port decoder, an interrupting device and the two address latches, on the chip's pins."""
    HOLD = 2          # clocks the memory keeps the data on the bus after /RD rises (output hold time)

    def __init__(self, rom, io_in, vec):
        self.rom, self.ram, self.io_in, self.vec = rom, {}, io_in, vec
        self.lo = self.hi = 0
        self.prev = {}
        self.latch_log = [(0, 0)]           # (cycle, A0..A15)
        self.writes = []                    # ("W" or "IW", address, data) seen on /WR rising
        self.drive, self.drive_t = None, -10
        self.t_enable = 10 ** 12                # set after the firmware has started

    def chipbus(self, b):
        v = 0
        for k in range(8):
            v |= (b.out(8 + k) if b.oe(8 + k) else 1) << k      # a pin the chip does not drive floats high (pull-up)
        return v

    def __call__(self, b, cyc):
        if cyc < self.t_enable:                  # reset: the chip's pins are not yet in their idle state; the board ignores them
            for k in range(8):
                b.set_pin(8 + k, 1)
            return
        m1, rd, wr, mreq, iorq, alel, aleh = (b.out(p) for p in range(7))
        pv = self.prev
        bus = self.chipbus(b)
        chip_drives = any(b.oe(8 + k) for k in range(8))
        if pv.get("alel", 0) and not alel:
            self.lo = bus
        if pv.get("aleh", 0) and not aleh:
            self.hi = bus
        addr = self.hi << 8 | self.lo
        if self.latch_log[-1][1] != addr:
            self.latch_log.append((cyc, addr))
        val = None
        if iorq == 0 and m1 == 0:
            val = self.vec                                      # interrupt acknowledge: the device puts its vector byte
        elif rd == 0 and mreq == 0:
            val = self.ram[addr] if addr in self.ram else self.rom.get(addr, 0xFF)
        elif rd == 0 and iorq == 0:
            val = self.io_in(addr)
        if val is not None:
            self.drive, self.drive_t = val, cyc
        elif cyc - self.drive_t > self.HOLD:
            self.drive = None
        if pv.get("wr", 1) == 0 and wr == 1:                    # the memory latches the data when /WR rises
            if pv.get("mreq", 1) == 0:
                self.ram[pv["addr"]] = pv["bus"]
                self.writes.append(("W", pv["addr"], pv["bus"]))
            elif pv.get("iorq", 1) == 0:
                self.writes.append(("IW", pv["addr"], pv["bus"]))
        # the resolved bus level, as a pin sees it
        if chip_drives:
            level = bus
        elif self.drive is not None:
            level = self.drive
        else:
            level = 0xFF
        for k in range(8):
            b.set_pin(8 + k, (level >> k) & 1)
        self.prev = dict(alel=alel, aleh=aleh, wr=wr, mreq=mreq, iorq=iorq, addr=addr, bus=bus)


def samples(b, board, start, end):
    """One sample per clock; bit k = decoder channel k: D0..D7 (resolved bus), /M1 /RD /WR /MREQ /IORQ, A0..A15 (latch outputs)."""
    tr, lg = b.trace, board.latch_log
    cuts = sorted({c for c, *_ in tr} | {c for c, _ in lg} | {start, end})
    out = bytearray()
    ti = li = 0
    for i, c in enumerate(cuts):
        if c < start or c >= end:
            continue
        while ti + 1 < len(tr) and tr[ti + 1][0] <= c:
            ti += 1
        while li + 1 < len(lg) and lg[li + 1][0] <= c:
            li += 1
        _, ui, uo, uio_in, uio_out, oe = tr[ti]
        v = uio_in & 0xFF | (uo & 0x1F) << 8 | lg[li][1] << 13
        nxt = min(cuts[i + 1], end) if i + 1 < len(cuts) else end
        out += v.to_bytes(4, "little") * (nxt - c)
    return bytes(out)


CH = "d0=0:d1=1:d2=2:d3=3:d4=4:d5=5:d6=6:d7=7:m1=8:rd=9:wr=10:mreq=11:iorq=12:" + ":".join("a%d=%d" % (i, 13 + i) for i in range(16))


def sigrok(data, ann):
    with tempfile.NamedTemporaryFile(suffix=".bin", delete=False) as f:
        f.write(data)
        name = f.name
    try:
        r = subprocess.run(["sigrok-cli", "-I", "binary:numchannels=29:samplerate=%d" % RATE, "-i", name, "-P", "z80:" + CH, "-A", "z80=" + ann],
                           capture_output=True, text=True, env=sigrok_util._env(), timeout=600)
    finally:
        os.unlink(name)
    assert r.returncode == 0, r.stderr[:300]
    return [l.split(": ", 1)[1] if ": " in l else l for l in r.stdout.splitlines() if l.strip()]


# ------------------------------------------------------------------------------------------ the test
def main():
    # three programs, three different payloads. IO reads return a function of the full 16-bit port address (what a decoded device would do)
    def io_in(addr):
        return (addr * 7 + (addr >> 8) + 0x31) & 0xFF

    VEC = 0xFF                                                      # the interrupting device's vector byte (RST 38H); not executed

    P1 = assemble([
        (0x0000, "LD A,n", 0x5A), (0x0002, "LD (nn),A", 0x8000), (0x0005, "INC A", None), (0x0006, "LD (nn),A", 0x8001),
        (0x0009, "OUT (n),A", 0x10), (0x000B, "IN A,(n)", 0x22), (0x000D, "LD (nn),A", 0x8002), (0x0010, "LD A,(nn)", 0x8000),
        (0x0013, "HALT", None)])
    P2 = assemble([
        (0x0100, "NOP", None), (0x0101, "LD A,n", 0xC3), (0x0103, "OUT (n),A", 0xFE), (0x0105, "JP nn", 0x0110),
        (0x0108, "LD A,n", 0x99), (0x0110, "LD A,(nn)", 0x8002), (0x0113, "OUT (n),A", 0x7F), (0x0115, "IN A,(n)", 0xA0),
        (0x0117, "LD (nn),A", 0x9000), (0x011A, "HALT", None)])
    P3 = assemble([
        (0x0200, "LD A,n", 0xFE), (0x0202, "INC A", None), (0x0203, "INC A", None), (0x0204, "LD (nn),A", 0x8000),
        (0x0207, "LD A,(nn)", 0x8001), (0x020A, "INC A", None), (0x020B, "OUT (n),A", 0x01), (0x020D, "HALT", None)])
    rom = {}
    for p in (P1, P2, P3):
        rom.update(p)

    runs = [(0x0000, False), (0x0100, True), (0x0200, False)]       # (start PC, interrupt acknowledge first)
    # reference execution; RAM carries over between runs (the board keeps it)
    ref_ram = {}
    ref = []
    for start, ia in runs:
        ref.append(run_reference(rom, ref_ram, io_in, VEC, start, ia))

    board = Board(rom, io_in, VEC)
    b = Bench()
    b.own_pins({})
    b.load(0, open(os.environ.get("Z80_FW", os.path.join(HERE, "firmware.pws"))).read(), {})
    b.chip.hooks.append(lambda chip: board(b, chip.cycle))      # the board is on the pins also while a host frame is clocked
    b.start(0b0001)
    board.t_enable = b.t_start + 150                           # the firmware sets the idle levels in its first 20 instructions
    b.run(300)
    got_a = []
    for start, ia in runs:
        b.send(0, start | (0x8000 if ia else 0))
        for _ in range(400):
            b.run(100)
            if b.stat() & 0x1000:
                break
        else:
            raise AssertionError("the chip never reached HALT")
        got_a.append(b.recv(0))
        b.run(200)
    t0 = b.t_start + 150
    data = samples(b, board, t0, b.cycle)

    # ---- what sigrok decoded vs what the reference model says
    cycles = [c for r in ref for c in r[0]]
    # the decoder prints a cycle's address when the next cycle begins and its data when the next cycle ends, so the last cycle is missing
    exp_addr = ["%04X" % a for _, a, _ in cycles[:-1]]
    cls = {"MEMRD": ("F", "R"), "MEMWR": ("W",), "IORD": ("IR", "IA"), "IOWR": ("IW",)}
    got_addr = sigrok(data, "addr")
    if os.environ.get("Z80_DEBUG"):
        for n in ("memrd", "memwr", "iord", "iowr", "instr", "rop", "wop"):
            print(n, sigrok(data, n))
        print("cycles", cycles)
    assert got_addr == exp_addr, "address bus:\n got %s\n exp %s" % (got_addr, exp_addr)
    for name, kinds in cls.items():
        exp = ["%02X" % d for k, _, d in cycles[:-1] if k in kinds]
        got = sigrok(data, name.lower())
        assert got == exp, "%s:\n got %s\n exp %s" % (name, got, exp)
    exp_ins = [t for r in ref for t in r[1]][:-1]            # the decoder handles a cycle when the next one ends: the final HALT is not printed
    got_ins = sigrok(data, "instr")
    assert got_ins == exp_ins, "instructions:\n got %s\n exp %s" % (got_ins, exp_ins)
    exp_rop = [t for r in ref for t in r[2]]
    exp_wop = [t for r in ref for t in r[3]]
    assert sigrok(data, "rop") == exp_rop, (sigrok(data, "rop"), exp_rop)
    assert sigrok(data, "wop") == exp_wop, (sigrok(data, "wop"), exp_wop)
    assert sigrok(data, "warn") == [], sigrok(data, "warn")
    # the chip's accumulator at HALT (through the mailbox) and what the board's memory saw written
    assert got_a == [r[4] for r in ref], (got_a, [r[4] for r in ref])
    exp_w = [(k, a, d) for k, a, d in cycles if k in ("W", "IW")]
    assert board.writes == exp_w, (board.writes, exp_w)
    kinds = {k: sum(1 for c in cycles if c[0] == k) for k in ("F", "R", "W", "IR", "IW", "IA")}
    print("cycles", kinds, "instructions", len(exp_ins), "A at HALT", ["%02X" % a for a in got_a])
    print("PASS")


if __name__ == "__main__":
    main()
