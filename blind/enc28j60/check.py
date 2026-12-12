"""ENC28J60 over SPI, driven by the unchanged programs/spi_host.pws on the Pinwheel model, decoded by sigrok.

The firmware is the general SPI host (mailbox command 2 = shift one byte, 1 = chip select low, 3 = chip
select high). The ENC28J60 command sequences (reset, bank select, ERXST/ERXND, MAADR, MACON, packet write
to the transmit buffer, TXRTS, read back, PHY access through MII) are written here, on the host side, and
reach the pins one mailbox word per byte. A small ENC28J60 model answers on MISO, so reads return real data.

Run:  cd /srv/asic-comp/blind/enc28j60 && SIGROK_PREFIX=/tmp/sigrok/root python3 check.py
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
from harness import Bench, step_defs, ROOT  # noqa: E402

# ------------------------------------------------------------------ register map (from the datasheet)
# name -> (bank, address); bank None = present in every bank. Names starting with M need the dummy byte.
REG = {}
for _n, _a in [("ERDPTL", 0), ("ERDPTH", 1), ("EWRPTL", 2), ("EWRPTH", 3), ("ETXSTL", 4), ("ETXSTH", 5),
               ("ETXNDL", 6), ("ETXNDH", 7), ("ERXSTL", 8), ("ERXSTH", 9), ("ERXNDL", 10), ("ERXNDH", 11),
               ("ERXRDPTL", 12), ("ERXRDPTH", 13)]:
    REG[_n] = (0, _a)
REG.update({"ERXFCON": (1, 0x18), "EPKTCNT": (1, 0x19)})
for _n, _a in [("MACON1", 0), ("MACON3", 2), ("MACON4", 3), ("MABBIPG", 4), ("MAIPGL", 6), ("MAIPGH", 7),
               ("MAMXFLL", 10), ("MAMXFLH", 11), ("MICMD", 0x12), ("MIREGADR", 0x14), ("MIWRL", 0x16),
               ("MIWRH", 0x17), ("MIRDL", 0x18), ("MIRDH", 0x19)]:
    REG[_n] = (2, _a)
for _n, _a in [("MAADR5", 0), ("MAADR6", 1), ("MAADR3", 2), ("MAADR4", 3), ("MAADR1", 4), ("MAADR2", 5),
               ("MISTAT", 0x0A), ("EREVID", 0x12)]:
    REG[_n] = (3, _a)
REG.update({"EIE": (None, 0x1B), "EIR": (None, 0x1C), "ESTAT": (None, 0x1D), "ECON2": (None, 0x1E),
            "ECON1": (None, 0x1F)})
BYNAME = {v: k for k, v in REG.items()}
ECON1_TXRTS, ECON1_BSEL = 0x08, 0x03
EIR_TXIF, ESTAT_CLKRDY = 0x08, 0x01


def is_mac(name):
    return name[0] == "M"


# ------------------------------------------------------------------ the ENC28J60 device model
class Enc28j60:
    """Answers on MISO (input pin P1) from the chip's SCK (P1 out), MOSI (P2 out), CS (P3 out), mode 0."""

    def __init__(self):
        self.reset()
        self.buf = bytearray(8192)
        self.sent = []                 # frames the model transmitted (TXRTS)
        self.phy = {0x02: 0x0083, 0x03: 0x1400, 0x00: 0x3100}
        self.sck_p = self.cs_p = None
        self.nbits = self.rx = self.n = 0
        self.out = 0

    def reset(self):
        self.regs = {}
        self.bank = 0
        self.regs[(None, 0x1D)] = ESTAT_CLKRDY
        self.regs[(3, 0x12)] = 0x06            # EREVID: B7
        self.tx_polls = 0
        self.mii_busy = 0
        self.op = self.addr = None

    # register access (a = 5 bit address) ------------------------------------------------
    def key(self, a):
        return (None, a) if a >= 0x1B else (self.bank, a)

    def rd(self, a):
        k = self.key(a)
        if k == (None, 0x1F):
            v = (self.regs.get(k, 0) & ~ECON1_BSEL) | self.bank
            if v & ECON1_TXRTS:             # the transmission takes two polls to finish
                self.tx_polls -= 1
                if self.tx_polls <= 0:
                    self.finish_tx()
                    v &= ~ECON1_TXRTS
            return v
        if k == (3, 0x0A):                  # MISTAT: BUSY bit 0
            if self.mii_busy:
                self.mii_busy -= 1
                return 0x01
            return 0x00
        return self.regs.get(k, 0)

    def wr(self, a, v):
        k = self.key(a)
        if k == (None, 0x1F):
            self.bank = v & ECON1_BSEL
            if v & ECON1_TXRTS and not self.regs.get(k, 0) & ECON1_TXRTS:
                self.tx_polls = 2
            self.regs[k] = v & ~ECON1_BSEL
            return
        self.regs[k] = v
        if k == (2, 0x12) and v & 0x01:     # MICMD.MIIRD: read the PHY register into MIRD
            val = self.phy.get(self.regs.get((2, 0x14), 0), 0)
            self.regs[(2, 0x18)], self.regs[(2, 0x19)] = val & 0xFF, val >> 8
            self.mii_busy = 2
        if k == (2, 0x17):                  # MIWRH completes a PHY write
            self.phy[self.regs.get((2, 0x14), 0)] = (v << 8) | self.regs.get((2, 0x16), 0)
            self.mii_busy = 2
        if k in ((0, 0x02), (0, 0x03)):     # writing EWRPT
            pass

    def w16(self, lo):                      # 16-bit pointer from bank 0 registers
        return self.regs.get((0, lo), 0) | (self.regs.get((0, lo + 1), 0) << 8)

    def finish_tx(self):
        st, nd = self.w16(4), self.w16(6)
        self.sent.append(bytes(self.buf[st + 1:nd + 1]))   # byte at ETXST is the per-packet control byte
        self.regs[(None, 0x1C)] = self.regs.get((None, 0x1C), 0) | EIR_TXIF
        self.regs[(None, 0x1F)] = self.regs.get((None, 0x1F), 0) & ~ECON1_TXRTS

    # SPI byte level ---------------------------------------------------------------------
    def respond(self, rx, n):
        """rx = byte just received (None on chip select falling), n = bytes received so far in this frame.
        Returns the byte to shift out next."""
        if rx is None:
            self.op = None
            return 0
        if n == 1:
            self.op, self.addr = rx >> 5, rx & 0x1F
            if rx == 0xFF:
                self.reset()
                return 0
            if self.op == 0:                                  # RCR
                name = BYNAME.get(self.key(self.addr))
                self.dummy = name is not None and is_mac(name)
                return 0 if self.dummy else self.rd(self.addr)
            if self.op == 1:                                  # RBM
                return self.rbm()
            return 0
        if self.op == 0:                                      # RCR second byte after the dummy
            if self.dummy and n == 2:
                return self.rd(self.addr)
            return 0
        if self.op == 1:
            return self.rbm()
        if self.op == 2 and n == 2:                           # WCR
            self.wr(self.addr, rx)
        elif self.op == 3:                                    # WBM
            p = self.w16(2)
            self.buf[p % 8192] = rx
            self.set16(2, p + 1)
        elif self.op == 4 and n == 2:                         # BFS
            self.wr(self.addr, self.rd_raw(self.addr) | rx)
        elif self.op == 5 and n == 2:                         # BFC
            self.wr(self.addr, self.rd_raw(self.addr) & ~rx & 0xFF)
        return 0

    def rd_raw(self, a):
        k = self.key(a)
        if k == (None, 0x1F):
            return (self.regs.get(k, 0) & ~ECON1_BSEL) | self.bank
        return self.regs.get(k, 0)

    def set16(self, lo, v):
        self.regs[(0, lo)], self.regs[(0, lo + 1)] = v & 0xFF, (v >> 8) & 0x1F

    def rbm(self):
        p = self.w16(0)
        self.set16(0, p + 1)
        return self.buf[p % 8192]

    # pin level --------------------------------------------------------------------------
    def __call__(self, bench, cycle):
        sck, mosi, cs = bench.out(1), bench.out(2), bench.out(3)
        if self.cs_p is not None:
            if self.cs_p and not cs:                          # selected
                self.n, self.nbits, self.rx = 0, 0, 0
                self.out = self.respond(None, 0)
                bench.set_pin(1, (self.out >> 7) & 1)
            if not cs and not self.cs_p and sck != self.sck_p:
                if sck:                                       # rising edge: sample MOSI
                    self.rx = ((self.rx << 1) | mosi) & 0xFF
                    self.nbits += 1
                else:                                         # falling edge: shift the next bit
                    if self.nbits == 8:
                        self.n += 1
                        self.out = self.respond(self.rx, self.n)
                        self.nbits, self.rx = 0, 0
                    bench.set_pin(1, (self.out >> (7 - self.nbits)) & 1)
        self.sck_p, self.cs_p = sck, cs


# ------------------------------------------------------------------ the host side: ENC28J60 commands
class Host:
    def __init__(self, bench, dev):
        self.b, self.dev = bench, dev
        self.log = []          # expected decoder annotations, built from what we meant to send
        self.bank = 0          # the bank the host believes is selected (ECON1)
        self.late = 0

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

    def select(self, name):
        bank, a = REG[name]
        if bank is not None and bank != self.bank:
            self.set_bank(bank)
        return a

    def set_bank(self, bank):
        # clear the two bank bits, then set the wanted ones (BFC then BFS), as the datasheet suggests
        self.bfc("ECON1", 0x03)
        if bank:
            self.bfs("ECON1", bank)

    def src(self):
        self.txn([0xFF])
        self.bank = 0
        self.log += ["System Reset Command"]

    def wcr(self, name, v):
        a = self.select(name)
        self.txn([0x40 | a, v])
        self.log += ["Write Control Register", f"Reg {name}", f"Data 0x{v:02X}"]
        if name == "ECON1":
            self.bank = v & 3

    def rcr(self, name):
        a = self.select(name)
        if is_mac(name):
            r = self.txn([a, 0, 0])
            v = r[2]
            self.log += ["Read Control Register", f"Reg {name}", "Dummy Byte", f"Data 0x{v:02X}"]
        else:
            r = self.txn([a, 0])
            v = r[1]
            self.log += ["Read Control Register", f"Reg {name}", f"Data 0x{v:02X}"]
        return v

    def _bf(self, op, label, name, mask):
        a = self.select(name)
        self.txn([op | a, mask])
        self.log += [label, f"Reg {name}", f"Data 0b{mask:08b}"]

    def bfs(self, name, mask):
        self._bf(0x80, "Bit Field Set", name, mask)
        if name == "ECON1":
            self.bank |= mask & 3

    def bfc(self, name, mask):
        self._bf(0xA0, "Bit Field Clear", name, mask)
        if name == "ECON1":
            self.bank &= ~mask & 3

    def wbm(self, data):
        self.txn([0x7A] + list(data))
        self.log += [f"Write Buffer Memory: Length {len(data)}"] + [f"Data 0x{x:02X}" for x in data]

    def rbm(self, n):
        r = self.txn([0x3A] + [0] * n)[1:]
        self.log += [f"Read Buffer Memory: Length {n}"] + [f"Data 0x{x:02X}" for x in r]
        return r

    def wr16(self, lo, hi, v):
        self.wcr(lo, v & 0xFF)
        self.wcr(hi, v >> 8)

    def phy_read(self, reg):
        self.wcr("MIREGADR", reg)
        self.wcr("MICMD", 0x01)
        polls = 0
        while self.rcr("MISTAT") & 1:
            polls += 1
            assert polls < 10, "MII busy forever"
        self.wcr("MICMD", 0x00)
        return self.rcr("MIRDL") | (self.rcr("MIRDH") << 8), polls

    def phy_write(self, reg, v):
        self.wcr("MIREGADR", reg)
        self.wcr("MIWRL", v & 0xFF)
        self.wcr("MIWRH", v >> 8)
        while self.rcr("MISTAT") & 1:
            pass


# ------------------------------------------------------------------ the scenario
MAC = [0x02, 0x50, 0x57, 0x00, 0x00, 0x01]                     # locally administered "PW"
PAYLOAD = b"PINWHEEL ENC28J60 BLIND TEST"
PACKET = bytes([0xFF] * 6) + bytes(MAC) + b"\x88\xb5" + PAYLOAD  # broadcast, experimental ethertype
RXST, RXND, TXST = 0x0000, 0x19FF, 0x1A00
HALF = 80                                                       # clocks per half SCK period


def main():
    b = Bench()
    b.own_pins({1: 0, 2: 0, 3: 0})
    defs = step_defs(HALF)
    defs["MISOPIN"] = 1
    src = open(os.path.join(ROOT, "programs", "spi_host.pws")).read()
    b.load(0, src, defs)
    b.start(0b0001)
    b.run(300)
    dev = Enc28j60()
    # the device must see every clock, also those that pass inside host-link frames: a chip hook
    b.chip.hooks.append(lambda chip: dev(b, chip.cycle))
    h = Host(b, dev)

    # 1. reset, wait for CLKRDY
    h.src()
    st = h.rcr("ESTAT")
    assert st & ESTAT_CLKRDY, hex(st)

    # 2. receive buffer, transmit buffer pointers (bank 0)
    h.wr16("ERXSTL", "ERXSTH", RXST)
    h.wr16("ERXNDL", "ERXNDH", RXND)
    h.wr16("ERXRDPTL", "ERXRDPTH", RXST)
    h.wr16("ETXSTL", "ETXSTH", TXST)
    h.wr16("EWRPTL", "EWRPTH", TXST)
    assert h.rcr("ERXNDH") == 0x19 and h.rcr("ERXNDL") == 0xFF

    # 3. receive filter (bank 1)
    h.wcr("ERXFCON", 0xA1)
    assert h.rcr("ERXFCON") == 0xA1

    # 4. MAC (bank 2)
    h.wcr("MACON1", 0x0D)           # MARXEN | TXPAUS | RXPAUS
    h.wcr("MACON3", 0x32)           # PADCFG0, TXCRCEN, FRMLNEN
    h.wcr("MABBIPG", 0x12)
    h.wcr("MAIPGL", 0x12)
    h.wr16("MAMXFLL", "MAMXFLH", 1518)
    assert h.rcr("MACON3") == 0x32

    # 5. MAC address and revision (bank 3)
    for i, name in enumerate(["MAADR1", "MAADR2", "MAADR3", "MAADR4", "MAADR5", "MAADR6"]):
        h.wcr(name, MAC[i])
    back = [h.rcr(n) for n in ["MAADR1", "MAADR2", "MAADR3", "MAADR4", "MAADR5", "MAADR6"]]
    assert back == MAC, back
    rev = h.rcr("EREVID")
    assert rev == 0x06, hex(rev)

    # 6. packet into the transmit buffer: per-packet control byte 0x00, then the frame
    h.wbm(bytes([0x00]) + PACKET)
    h.wr16("ETXNDL", "ETXNDH", TXST + len(PACKET))
    # 7. transmit, poll TXRTS
    h.bfs("ECON1", ECON1_TXRTS)
    polls = 0
    while h.rcr("ECON1") & ECON1_TXRTS:
        polls += 1
        assert polls < 10
    assert polls == 1, polls          # the model keeps TXRTS for two polls
    eir = h.rcr("EIR")
    assert eir & EIR_TXIF, hex(eir)
    assert dev.sent == [PACKET], dev.sent
    h.bfc("EIR", EIR_TXIF)

    # 8. read the packet back through the read buffer memory
    h.wr16("ERDPTL", "ERDPTH", TXST + 1)
    back = bytes(h.rbm(len(PACKET)))
    assert back == PACKET, back

    # 9. PHY through MII: read the ID registers, write and read back PHLCON
    p1, polls = h.phy_read(0x02)
    p2, _ = h.phy_read(0x03)
    assert (p1, p2) == (0x0083, 0x1400), (hex(p1), hex(p2))
    assert polls >= 1
    h.phy_write(0x14, 0x3476)
    ph, _ = h.phy_read(0x14)
    assert ph == 0x3476, hex(ph)

    assert dev.regs[(None, 0x1F)] & ECON1_BSEL == 0 and dev.bank == h.bank, (dev.bank, h.bank)
    assert b.stat() & 0xF0 == 0, "late flag set"
    print(f"firmware ran {b.cycle} clocks, {len(h.log)} decoder annotations expected")

    # ---- sigrok: SPI decoder stacked with enc28j60
    ch = [("uo", 1), ("uo", 2), ("ui", 1), ("uo", 3)]      # SCK, MOSI, MISO, CS
    spec = "spi:clk=0:mosi=1:miso=2:cs=3:cpol=0:cpha=0:cs_polarity=active-low,enc28j60"
    lines = b.decode(ch, spec, "enc28j60", rate=60_000_000)
    got = [l.split(": ", 1)[1] if ": " in l else l for l in lines]
    if os.environ.get("PROBE"):
        print("\n".join(got))
    assert not any("Warning" in g for g in got), [g for g in got if "Warning" in g]
    assert got == h.log, next(((i, g, e) for i, (g, e) in enumerate(zip(got, h.log)) if g != e),
                              (len(got), len(h.log)))
    # the decoded values are exactly the intended ones: spot-check named facts too
    assert "Reg EREVID" in got and got[got.index("Reg EREVID") + 1] == "Data 0x06"
    i = got.index(f"Write Buffer Memory: Length {len(PACKET) + 1}")
    assert got[i + 1:i + 2 + len(PACKET)] == ["Data 0x00"] + [f"Data 0x{x:02X}" for x in PACKET]
    i = got.index(f"Read Buffer Memory: Length {len(PACKET)}")
    assert got[i + 1:i + 1 + len(PACKET)] == [f"Data 0x{x:02X}" for x in PACKET]
    print("PASS")


if __name__ == "__main__":
    main()
