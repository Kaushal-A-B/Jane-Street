"""CFP MSA management registers over MDIO (clause 45) on Pinwheel, decoded by sigrok `cfp` stacked on `mdio`.

No new firmware: the unchanged programs/sync2wire.pws (clocked two-wire engine, as for MDIO and SWD) runs on thread 1,
MDC = P1 (push-pull output), MDIO = P8 (bidirectional). The host sequences clause-45 frames from mailbox words:
preamble (2 x 16 ones), 14 header bits (ST=00, OP, PRTAD, DEVAD), then for ADDRESS / WRITE the host sends TA=10 and 16
data bits, for READ / READ-INC the host releases the line and the module drives TA bit 2 and 16 data bits.
A Python CFP module model sits on MDC/MDIO (per-clock hook) and holds a register map, so reads return real contents.

The `cfp` decoder labels every clause-45 READ of address 0x8000..0xA0FF by the register block it falls in (NVR 1 .. Mod-VR1,
MLG-VR1), and prints the module identifier for a read of 0x8000. It ignores writes and address frames.
Expected values are computed here from the intended operations (the block table below is written from the CFP MSA
register-block layout, not imported), never in the firmware.

Run:  cd /srv/asic-comp/blind/cfp && SIGROK_PREFIX=/tmp/sigrok/root python3 check.py
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
from harness import Bench, step_defs, ROOT  # noqa: E402

THR = 1
MDC, MDIO = 1, 8               # chip pins: MDC = P1 (uo bit 1), MDIO = P8 (uio bit 0)
TICK = int(os.environ.get("TICK", "60"))     # clocks per half MDC period (60 -> 500 kHz at 60 MHz)
RATE = 60_000_000
DEVAD_PMD = 1                  # CFP management registers sit in MMD 1 (PMA/PMD) on the MDIO bus
OP_ADDR, OP_WRITE, OP_READINC, OP_READ = 0, 1, 2, 3

# CFP MSA register blocks (address range, label as printed by the decoder). Written from the MSA layout.
BLOCKS = [
    (0x8000, 0x807F, "CFP NVR 1: Basic ID register"),
    (0x8080, 0x80FF, "CFP NVR 2: Extended ID register"),
    (0x8100, 0x817F, "CFP NVR 3: Network lane specific register"),
    (0x8180, 0x81FF, "CFP NVR 4"),
    (0x8400, 0x847F, "Vendor NVR 1: Vendor data register"),
    (0x8480, 0x84FF, "Vendor NVR 2: Vendor data register"),
    (0x8800, 0x887F, "User NVR 1: User data register"),
    (0x8880, 0x88FF, "User NVR 2: User data register"),
    (0xA000, 0xA07F, "CFP Module VR 1: CFP Module level control and DDM register"),
    (0xA080, 0xA0FF, "MLG VR 1: MLG Management Interface register"),
]
MODULE_ID = {0x00: "Unknown or unspecified", 0x0D: "QSFP+", 0x0E: "CFP", 0x11: "CFP2", 0x12: "CFP4"}   # others: Reserved


def block_of(addr):
    for lo, hi, text in BLOCKS:
        if lo <= addr <= hi:
            return text
    return None


def rev(value, n):
    return int(format(value, "0%db" % n)[::-1], 2)


class CfpModule:
    """A CFP module on the clause-45 management bus: PRTAD `port`, MMD 1. An ADDRESS frame loads the pointer, WRITE stores,
    READ returns, READ-INC returns and then increments the pointer. It changes its output when MDC falls (like a PHY)."""

    def __init__(self, port, regs):
        self.port = port
        self.regs = dict(regs)
        self.ptr = 0
        self.state, self.ones, self.hdr = "idle", 0, []
        self.rising = 0
        self.base = 0
        self.clk_p = 0
        self.drive = None
        self.wbits = []
        self.log = []                      # ("addr"/"write"/"read"/"readinc", address, value)

    def rise(self, bit):
        if self.state == "idle":
            if bit:
                self.ones += 1
            elif self.ones >= 32:
                self.state, self.hdr, self.ones = "hdr", [0], 0
            else:
                self.ones = 0
        elif self.state == "hdr":
            self.hdr.append(bit)
            if len(self.hdr) == 14:
                h = self.hdr
                st = h[0] << 1 | h[1]
                op = h[2] << 1 | h[3]
                prt = int("".join(map(str, h[4:9])), 2)
                dev = int("".join(map(str, h[9:14])), 2)
                self.base = self.rising
                self.wbits = []
                mine = st == 0 and prt == self.port and dev == DEVAD_PMD
                if op in (OP_READ, OP_READINC) and mine:
                    addr = self.ptr
                    val = self.regs.get(addr, 0)
                    self.plan = {2: 0}                       # TA bit 2 driven low by the module, then 16 data bits
                    for k in range(16):
                        self.plan[3 + k] = (val >> (15 - k)) & 1
                    self.state = "read"
                    self.log.append(("read" if op == OP_READ else "readinc", addr, val))
                    if op == OP_READINC:
                        self.ptr = (self.ptr + 1) & 0xFFFF
                elif op in (OP_ADDR, OP_WRITE):
                    self.state = "write"
                    self.cur = (op, mine)
                else:
                    self.state = "idle"
        elif self.state == "write":
            k = self.rising - self.base
            if 3 <= k <= 18:
                self.wbits.append(bit)
            if k == 18:
                val = int("".join(map(str, self.wbits)), 2)
                op, mine = self.cur
                if mine:
                    if op == OP_ADDR:
                        self.ptr = val
                        self.log.append(("addr", val, None))
                    else:
                        self.regs[self.ptr] = val
                        self.log.append(("write", self.ptr, val))
                self.state = "idle"
        elif self.state == "read" and self.rising - self.base == 18:
            self.state = "idle"

    def fall(self):
        if self.state == "read":
            self.drive = self.plan.get(self.rising - self.base + 1)
        else:
            self.drive = None

    def __call__(self, bench, cycle):
        clk = bench.out(MDC)
        host = bool(bench.oe(MDIO))
        level = bench.out(MDIO) if host else (1 if self.drive is None else self.drive)
        if clk and not self.clk_p:
            self.rising += 1
            self.rise(level)
        elif self.clk_p and not clk:
            self.fall()
        bench.set_pin(MDIO, level)
        self.clk_p = clk


class Host:
    """The management host: clause-45 frames out of mailbox words, one engine command per word pair."""

    def __init__(self, b, port):
        self.b, self.port = b, port

    def s2w(self, cmd, n, value=0):
        self.b.send(THR, (cmd << 8) | n)
        if cmd == 1:
            self.b.send(THR, value)
        return self.b.recv(THR, limit=4000)

    def head(self, op):
        for _ in range(2):
            self.s2w(1, 16, 0xFFFF)                                   # preamble, 32 ones
        hdr = (0b00 << 12) | (op << 10) | (self.port << 5) | DEVAD_PMD   # ST=00 (clause 45), OP, PRTAD, DEVAD
        self.s2w(1, 14, rev(hdr, 14))

    def send_frame(self, op, data):
        self.head(op)
        self.s2w(1, 2, rev(0b10, 2))                                  # TA = 10 driven by the host
        self.s2w(1, 16, rev(data, 16))

    def set_addr(self, a):
        self.send_frame(OP_ADDR, a)

    def write(self, v):
        self.send_frame(OP_WRITE, v)

    def read(self, inc):
        self.head(OP_READINC if inc else OP_READ)
        ta = self.s2w(2, 2)                                           # line released: module drives TA bit 2 = 0
        val = rev(self.s2w(2, 16), 16)
        assert ta >> 1 == 0, "the module must drive the second turnaround bit low (got %s)" % bin(ta)
        return val


def ascii_regs(base, text, width):
    """CFP text fields: one ASCII character per 16-bit register (low byte), space padded."""
    return {base + i: ord(c) for i, c in enumerate(text.ljust(width))}


def make_regs(mod_id, vendor, pn, extra=None):
    regs = {0x8000: mod_id, 0x8001: 0x0100, 0x8002: 0x0007, 0x8003: 0x0001}     # id, ext id, connector (LC), app code (placeholders)
    regs.update(ascii_regs(0x8021, vendor, 16))                                    # vendor name
    regs.update(ascii_regs(0x8034, pn, 16))                                        # vendor part number
    regs[0x8080] = 0x0A28                                                          # NVR2 first word
    regs[0x8100] = 0x0004                                                          # NVR3: number of network lanes
    regs[0x8180] = 0x1234                                                          # NVR4
    regs[0x8400] = 0xCAFE                                                          # vendor NVR
    regs[0x8480] = 0xF00D
    regs[0xA000] = 0x0000                                                          # module control
    regs[0xA016] = 0x2710                                                          # DDM word (placeholder)
    regs[0xA080] = 0x0003                                                          # MLG
    regs.update(extra or {})
    return regs


def run(name, port, regs, script):
    """script(host, dev, exp) performs operations and appends expected cfp annotations and mdio lines to exp."""
    b = Bench()
    b.own_pins({MDC: THR, MDIO: THR})
    b.load(THR, open(os.path.join(ROOT, "programs", "sync2wire.pws")).read(), step_defs(TICK))
    b.start(1 << THR)
    b.chip.set_pin(MDIO, 1)
    dev = CfpModule(port, regs)
    b.chip.hooks.append(lambda chip: dev(b, chip.cycle))
    b.run(300)
    host = Host(b, port)
    exp = {"cfp": [], "mdio": []}
    mark = b.cycle
    script(host, dev, exp)
    b.run(400)
    print("%s: %d clocks, %d module-side frames" % (name, b.cycle - mark, len(dev.log)))

    chans = [("uo", MDC), ("bus", MDIO - 8)]
    # mdio layer: the clause-45 frame decode (what the host actually put on the wire)
    lines = b.decode(chans, "mdio:mdc=0:mdio=1", "mdio=decode", RATE)
    got = [l.split(": ", 1)[1] for l in lines]
    assert got == exp["mdio"], "mdio layer\n expected %s\n decoded  %s" % (exp["mdio"], got)
    print("  mdio layer: %d frames decoded as sent" % len(got))
    # cfp layer: register-block labels and the module identifier
    lines = b.decode(chans, "mdio:mdc=0:mdio=1,cfp", "cfp=register:decode", RATE)
    got = [l.split(": ", 1)[1] for l in lines]
    assert got == exp["cfp"], "cfp layer\n expected %s\n decoded  %s" % (exp["cfp"], got)
    print("  cfp layer: %d annotations decoded as expected" % len(got))
    return dev, got


def main():
    # ---------------- run 1: a CFP module (module id 0x0E), PRTAD 3
    regs1 = make_regs(0x0E, "ROTOR OPTICS", "CFP-100G-LR4")

    def script1(h, dev, exp):
        def rd(addr, inc=False, expect_val=None):
            """ADDRESS frame then one read; computes the expected annotations from the intended operation."""
            h.set_addr(addr)
            v = h.read(inc)
            assert v == dev.regs.get(addr, 0), (hex(addr), hex(v))
            if expect_val is not None:
                assert v == expect_val, (hex(addr), hex(v), hex(expect_val))
            exp["mdio"].append("ADDR: %04X READ:  %04X PRTAD: 03 DEVAD: 01" % (addr, v))
            lab = block_of(addr)
            if lab:
                exp["cfp"].append(lab)
                if addr == 0x8000:
                    exp["cfp"].append("Module identifier: " + MODULE_ID.get(v, "Reserved"))
            return v

        def burst(addr, n):
            """ADDRESS frame, then n READ-INC frames: the pointer advances after every read."""
            h.set_addr(addr)
            vals = []
            for i in range(n):
                v = h.read(True)
                a = addr + i
                assert v == dev.regs.get(a, 0), (hex(a), hex(v))
                exp["mdio"].append("ADDR: %04X READ:  %04X PRTAD: 03 DEVAD: 01" % (a, v))
                lab = block_of(a)
                if lab:
                    exp["cfp"].append(lab)
                    if a == 0x8000:
                        exp["cfp"].append("Module identifier: " + MODULE_ID.get(v, "Reserved"))
                vals.append(v)
            return vals

        # module id, ext id, connector, app code: four READ-INC frames from 0x8000 (module id decoded once)
        v = burst(0x8000, 4)
        assert v[0] == 0x0E
        # vendor name 0x8021..0x802C read as 12 characters
        v = burst(0x8021, 12)
        assert "".join(chr(x) for x in v) == "ROTOR OPTICS"
        # one READ per block, with an ADDRESS frame before each
        for a in (0x8080, 0x8100, 0x8180, 0x8400, 0x8480, 0x8800, 0x8880, 0xA000, 0xA080):
            rd(a)
        # a block boundary crossed by READ-INC: 0x807F (last of NVR 1) then 0x8080 (first of NVR 2)
        burst(0x807F, 2)
        # addresses outside every labelled block: the decoder prints nothing
        rd(0x8200)
        rd(0xA100)
        rd(0x7FFF)
        # WRITE (no annotation from cfp), then read back: user NVR 0x8800 and module control 0xA010
        h.set_addr(0x8800)
        h.write(0xBEEF)
        exp["mdio"].append("ADDR: 8800 WRITE: BEEF PRTAD: 03 DEVAD: 01")
        assert rd(0x8800) == 0xBEEF
        h.set_addr(0xA010)
        h.write(0x0001)
        exp["mdio"].append("ADDR: A010 WRITE: 0001 PRTAD: 03 DEVAD: 01")
        assert rd(0xA010) == 0x0001
        assert dev.regs[0x8800] == 0xBEEF and dev.regs[0xA010] == 1
        # the part number (0x8034..0x8039), single READ-INC burst across an ASCII field
        v = burst(0x8034, 6)
        assert "".join(chr(x) for x in v) == "CFP-10"

    dev1, got1 = run("run 1 (CFP, PRTAD 3)", 3, regs1, script1)

    # ---------------- run 2: a different module, PRTAD 9, module id changes (hot swap) so every identifier text is exercised
    regs2 = make_regs(0x11, "LASER WORKS", "CFP2-ER4")

    def script2(h, dev, exp):
        def rd(addr):
            h.set_addr(addr)
            v = h.read(False)
            assert v == dev.regs.get(addr, 0)
            exp["mdio"].append("ADDR: %04X READ:  %04X PRTAD: 09 DEVAD: 01" % (addr, v))
            lab = block_of(addr)
            if lab:
                exp["cfp"].append(lab)
                if addr == 0x8000:
                    exp["cfp"].append("Module identifier: " + MODULE_ID.get(v, "Reserved"))
            return v

        for ident in (0x11, 0x12, 0x0D, 0x00, 0x55, 0x0E):
            dev.regs[0x8000] = ident              # module swapped / reprogrammed on the bench side
            assert rd(0x8000) == ident
        # the other blocks again with different contents
        for a in (0x8001, 0x8021, 0x8035, 0x80A0, 0x8123, 0x81F0, 0x8440, 0x84FF, 0x887F, 0x8890, 0xA016, 0xA07F, 0xA0FF):
            dev.regs.setdefault(a, (a * 7 + 3) & 0xFFFF)
            rd(a)

    dev2, got2 = run("run 2 (CFP2, PRTAD 9)", 9, regs2, script2)

    # the two runs differ in what they decode (so the check cannot pass by accident)
    assert got1 != got2
    assert "Module identifier: CFP" in got1 and "Module identifier: CFP2" in got2
    for t in ("CFP4", "QSFP+", "Unknown or unspecified", "Reserved"):
        assert "Module identifier: " + t in got2, t
    print("PASS")


if __name__ == "__main__":
    main()
