"""Analog Devices ADE77xx (ADE7758 register map) over SPI, driven by the unchanged programs/spi_host.pws on the Pinwheel model,
decoded by sigrok (spi + ade77xx).

Firmware: programs/spi_host.pws reused unchanged (mailbox: 0 = mode, 1 = CS low, 2 = shift one byte, 3 = CS high).
The ADE7758 SPI mode is mode 3 (SCLK idles high, data changes on the falling edge, sampled on the rising edge): CPOL=1, CPHA=1.
SCLK = P1, MOSI (DIN) = P2, CS = P3 (active low), MISO (DOUT) = input P1.

The ADE77xx access layer (command byte = register address, bit 7 set for a write; then 1 to 3 data bytes as wide as the register)
lives here, on the host. A small ADE7758 model (register file with the register widths, read-only measurement registers, a
status register that is cleared by a read) answers on DOUT.  The expected annotations are computed from the register table of the
datasheet written below (independent of sigrok's lists.py) and from the values the host wrote / the model holds.

Run:  cd /srv/asic-comp/blind/ade77xx && SIGROK_PREFIX=/tmp/sigrok/root python3 check.py
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
from harness import Bench, step_defs, ROOT  # noqa: E402

# ---- register map (ADE7758 datasheet rev E): addr -> (name, access, bits)
_T = """01 AWATTHR R 16;02 BWATTHR R 16;03 CWATTHR R 16;04 AVARHR R 16;05 BVARHR R 16;06 CVARHR R 16;07 AVAHR R 16;08 BVAHR R 16;
09 CVAHR R 16;0A AIRMS R 24;0B BIRMS R 24;0C CIRMS R 24;0D AVRMS R 24;0E BVRMS R 24;0F CVRMS R 24;10 FREQ R 12;11 TEMP R 8;
12 WFORM R 24;13 OPMODE W 8;14 MMODE W 8;15 WAVMODE W 8;16 COMPMODE W 8;17 LCYCMODE W 8;18 MASK W 24;19 STATUS R 24;
1A RSTATUS R 24;1B ZXTOUT W 16;1C LINECYC W 16;1D SAGCYC W 8;1E SAGLVL W 8;1F VPINTLVL W 8;20 IPINTLVL W 8;21 VPEAK R 8;
22 IPEAK R 8;23 GAIN W 8;24 AVRMSGAIN W 12;25 BVRMSGAIN W 12;26 CVRMSGAIN W 12;27 AIGAIN W 12;28 BIGAIN W 12;29 CIGAIN W 12;
2A AWG W 12;2B BWG W 12;2C CWG W 12;2D AVARG W 12;2E BVARG W 12;2F CVARG W 12;30 AVAG W 12;31 BVAG W 12;32 CVAG W 12;
33 AVRMSOS W 12;34 BVRMSOS W 12;35 CVRMSOS W 12;36 AIRMSOS W 12;37 BIRMSOS W 12;38 CIRMSOS W 12;39 AWATTOS W 12;
3A BWATTOS W 12;3B CWATTOS W 12;3C AVAROS W 12;3D BVAROS W 12;3E CVAROS W 12;3F APHCAL W 7;40 BPHCAL W 7;41 CPHCAL W 7;
42 WDIV W 8;43 VARDIV W 8;44 VADIV W 8;45 APCFNUM W 16;46 APCFDEN W 12;47 VARCFNUM W 16;48 VARCFDEN W 12;7E CHKSUM R 8;
7F VERSION R 8"""
REG = {}
for item in _T.replace("\n", "").split(";"):
    a, n, acc, bits = item.split()
    REG[int(a, 16)] = (n, acc, int(bits))
NAME = {v[0]: k for k, v in REG.items()}
NB = lambda bits: (bits + 7) // 8
# decoder names and the datasheet say (R/W) for the configuration registers; names above are the datasheet's, case differs for Mask/Status
DEC_NAME = {"MASK": "Mask", "STATUS": "Status", "GAIN": "Gain", "VERSION": "Version"}

# values the model holds in its read-only registers
RO = {0x01: 0x1234, 0x02: 0xFFF0, 0x03: 0x0001, 0x04: 0x7FFF, 0x05: 0x8000, 0x06: 0x00AB, 0x07: 0x2222, 0x08: 0x3333, 0x09: 0x4444,
      0x0A: 0x123456, 0x0B: 0x00FFEE, 0x0C: 0x800001, 0x0D: 0x2A3B4C, 0x0E: 0x2A3B4D, 0x0F: 0x2A3B4E, 0x10: 0x0A7F, 0x11: 0x4D,
      0x12: 0xFEDCBA, 0x21: 0x7B, 0x22: 0x3C, 0x7E: 0xA9, 0x7F: 0x03}
STATUS_FIRST = 0x0000A5     # status flags; cleared when read
HALF = int(os.environ.get("HALF", "80"))      # clocks per half SCLK period


class Ade7758:
    """Pin level SPI mode 3 slave. SCLK = chip out P1, DIN = P2, CS = P3; drives DOUT on input pin P1."""

    def __init__(self):
        self.regs = {}
        self.status = STATUS_FIRST
        self.sck_p = self.cs_p = None
        self.nbits = self.rx = self.n = 0
        self.cmd = None
        self.out = 0
        self.seen = []                      # (cmd, [data bytes]) as the model received them, per chip select

    def read(self, a):
        if a in (0x19, 0x1A):               # STATUS / RSTATUS: reading clears (RSTATUS returns the value that was cleared)
            v, self.status = self.status, 0
            return v
        if a in RO:
            return RO[a]
        return self.regs.get(a, 0)

    def byte_done(self, b):
        if self.n == 0:
            self.cmd = b
            self.seen.append((b, []))
            a = b & 0x7F
            self.val = self.read(a) if not b & 0x80 and a in REG else 0
            self.wr = 0
        else:
            self.seen[-1][1].append(b)
            a = self.cmd & 0x7F
            if self.cmd & 0x80 and a in REG:
                self.wr = (self.wr << 8) | b
                if self.n == NB(REG[a][2]) and REG[a][1] == "W":
                    self.regs[a] = self.wr
        self.n += 1
        a = self.cmd & 0x7F
        if a in REG and not self.cmd & 0x80:
            nb = NB(REG[a][2])
            k = self.n - 1                  # index of the next data byte
            self.out = (self.val >> (8 * (nb - 1 - k))) & 0xFF if k < nb else 0
        else:
            self.out = 0

    def __call__(self, bench, cycle):
        sck, mosi, cs = bench.out(1), bench.out(2), bench.out(3)
        if self.cs_p is not None:
            if self.cs_p and not cs:
                self.n = self.nbits = self.rx = 0
                self.out = 0
            if not cs and sck != self.sck_p:
                if sck:                                    # rising edge: sample DIN
                    self.rx = ((self.rx << 1) | mosi) & 0xFF
                    self.nbits += 1
                    if self.nbits == 8:
                        self.byte_done(self.rx)
                        self.nbits = self.rx = 0
                else:                                      # falling edge: next DOUT bit
                    bench.set_pin(1, (self.out >> (7 - self.nbits)) & 1)
        self.sck_p, self.cs_p = sck, cs


class Host:
    def __init__(self, bench):
        self.b = bench
        self.log = []                  # expected sigrok annotations, in the order the decoder emits them
        self.ops = []

    def cmd(self, c, d=0):
        self.b.send(0, (c << 8) | d)
        for _ in range(400):
            self.b.run(40)
            if self.b.stat() & 0x1000:
                return self.b.recv(0)
        raise AssertionError("firmware did not reply")

    def txn(self, data):
        self.cmd(1)
        got = [self.cmd(2, x) for x in data]
        self.cmd(3)
        return got

    def write(self, a, v):
        name, acc, bits = REG[a]
        assert acc == "W" and v < (1 << bits)
        nb = NB(bits)
        data = [v >> (8 * (nb - 1 - i)) & 0xFF for i in range(nb)]
        self.txn([0x80 | a] + data)
        self.log.append("%s: %#x" % (DEC_NAME.get(name, name), v))
        self.ops.append(("w", a, v))

    def read(self, a):
        name, acc, bits = REG[a]
        nb = NB(bits)
        got = self.txn([a] + [0] * nb)
        v = 0
        for x in got[1:]:
            v = (v << 8) | x
        self.log.append("%s: %#x" % (DEC_NAME.get(name, name), v))
        self.ops.append(("r", a, v))
        return v


def main():
    b = Bench()
    b.own_pins({1: 0, 2: 0, 3: 0})
    defs = step_defs(HALF)
    defs["MISOPIN"] = 1
    b.load(0, open(os.path.join(ROOT, "programs", "spi_host.pws")).read(), defs)
    b.start(0b0001)
    b.run(300)
    dev = Ade7758()
    b.chip.hooks.append(lambda chip: dev(b, chip.cycle))
    h = Host(b)
    h.cmd(0, 3)                                  # SPI mode 3
    b.run(100)

    # 1. identify: VERSION (8 bit), CHKSUM
    assert h.read(0x7F) == RO[0x7F]
    assert h.read(0x7E) == RO[0x7E]
    # 2. configuration writes of every width: 8, 12, 16, 24 and 7 bit, then read-backs through the pins
    cfg = [(0x13, 0x04), (0x14, 0x7C), (0x16, 0x01), (0x17, 0xA2), (0x1D, 0x40), (0x1E, 0x12),   # OPMODE MMODE COMPMODE LCYCMODE SAGCYC SAGLVL
           (0x18, 0x0123F5),                                                                      # Mask, 24 bit
           (0x1B, 0xFFFF), (0x1C, 0x00C8),                                                        # ZXTOUT, LINECYC, 16 bit
           (0x24, 0x7FF), (0x27, 0x800), (0x39, 0x0A5), (0x46, 0xFFF), (0x3F, 0x55), (0x41, 0x7F), # 12 bit and 7 bit
           (0x45, 0x0137), (0x23, 0x0B)]
    for a, v in cfg:
        h.write(a, v)
    for a, v in cfg:
        assert h.read(a) == v, hex(a)
    # 3. measurement registers (16, 24, 12, 8 bit)
    for a in (0x01, 0x02, 0x04, 0x05, 0x0A, 0x0C, 0x0D, 0x10, 0x11, 0x12, 0x21, 0x22):
        assert h.read(a) == RO[a], hex(a)
    # 4. interrupt status: first read returns the flags, second read returns 0 (cleared by the read), then RSTATUS
    assert h.read(0x19) == STATUS_FIRST
    assert h.read(0x19) == 0
    h.write(0x18, 0x000000)
    h.read(0x1A)
    # 5. a full sweep of the register map: write every writable register with a distinct value of its width, read every register back
    k = 0
    sweep = {}
    for a in sorted(REG):
        name, acc, bits = REG[a]
        if acc == "W":
            k += 1
            v = (0x5A5A5A * k + 0x13579B * a) & ((1 << bits) - 1)
            h.write(a, v)
            sweep[a] = v
    for a in sorted(REG):
        name, acc, bits = REG[a]
        v = h.read(a)
        if acc == "R":
            if a in (0x19, 0x1A):
                assert v == 0
            else:
                assert v == RO[a], hex(a)
        else:
            assert v == sweep[a], (hex(a), v, sweep[a])
    # 6. a short transfer: command for a 24 bit register, one data byte, chip select released (the decoder reports SHORT)
    h.txn([0x0A, 0x00])
    h.log.append("AIRMS: SHORT")
    # 7. and the register still reads correctly afterwards
    assert h.read(0x0A) == RO[0x0A]

    assert b.stat() & 0xF0 == 0, "late flag set"
    # the model saw exactly the bytes the host meant to send (data reached the pins)
    assert len(dev.seen) == len(h.ops) + 1, (len(dev.seen), len(h.ops))
    print(f"firmware ran {b.cycle} clocks, {len(h.log)} decoder annotations expected")

    # ---- sigrok: SPI decoder stacked with ade77xx
    ch = [("uo", 1), ("uo", 2), ("ui", 1), ("uo", 3)]       # SCLK, MOSI, MISO, CS
    spec = "spi:clk=0:mosi=1:miso=2:cs=3:cpol=1:cpha=1:cs_polarity=active-low,ade77xx"
    lines = b.decode(ch, spec, "ade77xx", rate=60_000_000)
    if os.environ.get("PROBE"):
        print("\n".join(lines[:12]), "...", "\n".join(lines[-6:]), sep="\n")
    got_all = [l.split(": ", 1)[1] if ": " in l else l for l in lines]
    warn = [g for g in got_all if "hort transfer" in g or "nknown" in g]
    assert warn == ["Short transfer!"], warn          # only the deliberate short transfer
    got = [g for g in got_all if g != "Short transfer!"]
    assert got == h.log, next(((i, g, e) for i, (g, e) in enumerate(zip(got, h.log)) if g != e), (len(got), len(h.log)))
    # named facts, independent of the log machinery
    for exp in ("Version: 0x3", "OPMODE: 0x4", "Mask: 0x123f5", "LINECYC: 0xc8", "AVRMSGAIN: 0x7ff", "APHCAL: 0x55",
                "AIRMS: 0x123456", "FREQ: 0xa7f", "WFORM: 0xfedcba", "Status: 0xa5", "AWATTHR: 0x1234"):
        assert exp in got, exp
    print("PASS")


if __name__ == "__main__":
    main()
