"""MRF24J40 (IEEE 802.15.4 radio, SPI) driven by the unchanged programs/spi_host.pws on the Pinwheel model,
decoded by sigrok (spi stacked with mrf24j40).

The firmware is the general SPI host (mailbox command 1 = chip select low, 2 = shift one byte, 3 = chip select high).
The MRF24J40 access layer (short address: addr<<1|write then data; long address: 0x80|addr[9:3], addr[2:0]<<5|write<<4,
then data) and the whole radio sequence are written here, on the host side; they reach the pins one mailbox word per byte.
A small MRF24J40 model answers on MISO, so reads return real data (INTSTAT, TXSTAT, the RX FIFO ...).

Run:  cd /srv/asic-comp/blind/mrf24j40 && SIGROK_PREFIX=/tmp/sigrok/root python3 check.py
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
from harness import Bench, step_defs, ROOT  # noqa: E402

# ------------------------------------------------------------------ register names (datasheet; names as the decoder prints them)
S = dict(RXMCR=0x00, PANIDL=0x01, PANIDH=0x02, SADRL=0x03, SADRH=0x04, EADR0=0x05, RXFLUSH=0x0D, ORDER=0x10,
         TXMCR=0x11, PACON2=0x18, TXNCON=0x1B, TXSTAT=0x24, SOFTRST=0x2A, TXSTBL=0x2E, INTSTAT=0x31, INTCON=0x32,
         RFCTL=0x36, BBREG1=0x39, BBREG2=0x3A, BBREG3=0x3B, BBREG4=0x3C, BBREG6=0x3E, CCAEDTH=0x3F)
L = dict(RFCON0=0x200, RFCON1=0x201, RFCON2=0x202, RFCON6=0x206, RFCON7=0x207, RFCON8=0x208, RFSTATE=0x20F,
         SLPCON1=0x220)
SNAME = {v: k for k, v in S.items()}
LNAME = {v: k for k, v in L.items()}
INT_TXNIF, INT_RXIF = 0x01, 0x08
BB1_RXDECINV = 0x04
TX_FIFO, RX_FIFO = 0x000, 0x300


def crc16(data):                      # IEEE 802.15.4 FCS: CRC-16/KERMIT (reflected 0x1021, init 0)
    c = 0
    for b in data:
        c ^= b
        for _ in range(8):
            c = (c >> 1) ^ 0x8408 if c & 1 else c >> 1
    return c


# ------------------------------------------------------------------ the MRF24J40 device model
class Mrf24j40:
    """Answers on MISO (input P1) from the chip's SCK (P1 out), MOSI (P2 out), CS (P3 out), SPI mode 0."""

    def __init__(self):
        self.s = {}                              # short registers
        self.l = bytearray(0x400)                # long address space: TX FIFO, ..., RX FIFO
        self.sent = []                           # frames the radio "transmitted" (TXNCON.TXNTRIG)
        self.txstat_next = [0x00]                # TXSTAT values to report for successive transmissions
        self.sck_p = self.cs_p = None
        self.n = self.nbits = self.rx = self.out = 0
        self.b0 = self.b1 = None
        self.rfstate_polls = 0
        self.inbox = None                        # frame to receive (set by the scenario)

    # -- register behaviour
    def rd_short(self, a):
        if a == S["INTSTAT"]:                    # cleared by the read
            v = self.s.get(a, 0)
            self.s[a] = 0
            return v
        return self.s.get(a, 0)

    def wr_short(self, a, v):
        self.s[a] = v
        if a == S["SOFTRST"]:
            self.s = {S["SOFTRST"]: 0}           # reset is self clearing (bits 2:0 -> 0)
            self.rfstate_polls = 0
        elif a == S["TXNCON"] and v & 1:         # TXNTRIG: transmit the normal FIFO
            hdr, flen = self.l[TX_FIFO], self.l[TX_FIFO + 1]
            self.sent.append(bytes(self.l[TX_FIFO + 2:TX_FIFO + 2 + flen]))
            assert hdr <= flen
            self.s[S["TXSTAT"]] = self.txstat_next.pop(0) if self.txstat_next else 0
            self.s[S["TXNCON"]] = v & ~1
            self.s[S["INTSTAT"]] = self.s.get(S["INTSTAT"], 0) | INT_TXNIF
        elif a == S["RXFLUSH"] and v & 1:
            self.s[S["INTSTAT"]] = self.s.get(S["INTSTAT"], 0) & ~INT_RXIF
            self.l[RX_FIFO] = 0

    def rd_long(self, a):
        if a == L["RFSTATE"]:                    # RFSTATE: 0xA0 = RX state once the PLL has locked
            self.rfstate_polls += 1
            return 0xA0 if self.rfstate_polls >= 2 else 0x00
        return self.l[a]

    def wr_long(self, a, v):
        self.l[a] = v

    def receive(self, frame):                    # a frame arrives over the air (host-triggered in the scenario)
        fcs = crc16(frame)
        body = bytes([len(frame) + 2]) + frame + bytes([fcs & 0xFF, fcs >> 8, 0x9C, 0x55])   # len, frame, FCS, LQI, RSSI
        self.l[RX_FIFO:RX_FIFO + len(body)] = body
        self.s[S["INTSTAT"]] = self.s.get(S["INTSTAT"], 0) | INT_RXIF

    # -- SPI byte level
    def respond(self, rx, n):
        """rx = byte just received (None on chip select falling), n = bytes received so far. Returns the next byte to shift out."""
        if rx is None:
            self.b0 = self.b1 = None
            return 0
        if n == 1:
            self.b0 = rx
            if not rx & 0x80 and not rx & 1:
                return self.rd_short((rx >> 1) & 0x3F)
            return 0
        if self.b0 & 0x80:                       # long
            if n == 2:
                self.b1 = rx
                a = ((self.b0 & 0x7F) << 3) | (rx >> 5)
                self.addr = a
                self.lw = bool(rx & 0x10)
                return 0 if self.lw else self.rd_long(a)
            if n == 3 and self.lw:
                self.wr_long(self.addr, rx)
            return 0
        if n == 2 and self.b0 & 1:               # short write
            self.wr_short((self.b0 >> 1) & 0x3F, rx)
        return 0

    def __call__(self, bench, cycle):
        sck, mosi, cs = bench.out(1), bench.out(2), bench.out(3)
        if self.cs_p is not None:
            if self.cs_p and not cs:
                self.n, self.nbits, self.rx = 0, 0, 0
                self.out = self.respond(None, 0)
                bench.set_pin(1, (self.out >> 7) & 1)
            if not cs and not self.cs_p and sck != self.sck_p:
                if sck:
                    self.rx = ((self.rx << 1) | mosi) & 0xFF
                    self.nbits += 1
                else:
                    if self.nbits == 8:
                        self.n += 1
                        self.out = self.respond(self.rx, self.n)
                        self.nbits, self.rx = 0, 0
                    bench.set_pin(1, (self.out >> (7 - self.nbits)) & 1)
        self.sck_p, self.cs_p = sck, cs


# ------------------------------------------------------------------ the host side: MRF24J40 commands over the SPI host firmware
class Host:
    def __init__(self, bench):
        self.b = bench
        self.log = []          # expected decoder annotations, built from what we meant to send (not from the decoder)
        self.txf = []          # bytes written into the TX FIFO since the last trigger
        self.rxf = []          # bytes read from the RX FIFO since the last flush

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

    # short address
    def sw(self, name, v):
        self.txn([(S[name] << 1) | 1, v])
        if name == "TXNCON" and v & 1 and self.txf:
            self.log.append("TX frame: " + " ".join("%02X" % x for x in self.txf))
            self.txf = []
        if name == "RXFLUSH" and v & 1 and self.rxf:
            self.log.append("RX frame: " + " ".join("%02X" % x for x in self.rxf))
            self.rxf = []
        self.log.append("%s: %#x" % (name, v))

    def sr(self, name):
        v = self.txn([S[name] << 1, 0])[1]
        self.log.append("%s: %#x" % (name, v))
        if name == "TXSTAT":
            n = (v & 0xC0) >> 6
            if n > 0:
                self.log.append("TX fail (>= 4 retries)" if v & 1 else "TX retries: %d" % n)
            if v & 0x20:
                self.log.append("CCAFAIL (channel busy)")
        return v

    # long address
    def _l(self, a, w):
        return [0x80 | (a >> 3), ((a & 7) << 5) | (0x10 if w else 0)]

    def lw(self, name_or_addr, v):
        if isinstance(name_or_addr, str):
            a, label = L[name_or_addr], name_or_addr
        else:
            a = name_or_addr
            label = "TX:%#x" % a                 # the TX FIFO area (0x000..0x07F)
            self.txf.append(v)
        self.txn(self._l(a, True) + [v])
        self.log.append("%s: %#x" % (label, v))

    def lr(self, name_or_addr):
        if isinstance(name_or_addr, str):
            a, label = L[name_or_addr], name_or_addr
        else:
            a = name_or_addr
            label = "RX:%#x" % a
        v = self.txn(self._l(a, False) + [0])[2]
        self.log.append("%s: %#x" % (label, v))
        if not isinstance(name_or_addr, str):
            self.rxf.append(v)
        return v

    # high level
    def transmit(self, mhr, payload):
        frame = bytes(mhr) + bytes(payload)
        self.lw(TX_FIFO, len(mhr))
        self.lw(TX_FIFO + 1, len(frame))
        for i, x in enumerate(frame):
            self.lw(TX_FIFO + 2 + i, x)
        self.sw("TXNCON", 0x01)
        return frame


# ------------------------------------------------------------------ the scenario
HALF = 80                                  # clocks per half SCK period: SCK about 375 kHz at 60 MHz
PAN, SHORT_ME, SHORT_PEER = 0xBEEF, 0x1234, 0xFFFF


def mhr(seq, dst, src):                    # data frame, PAN id compression, short addresses
    return [0x41, 0x88, seq, PAN & 0xFF, PAN >> 8, dst & 0xFF, dst >> 8, src & 0xFF, src >> 8]


def main():
    b = Bench()
    b.own_pins({1: 0, 2: 0, 3: 0})
    defs = step_defs(HALF)
    defs["MISOPIN"] = 1
    b.load(0, open(os.path.join(ROOT, "programs", "spi_host.pws")).read(), defs)
    b.start(0b0001)
    b.run(300)
    dev = Mrf24j40()
    b.chip.hooks.append(lambda chip: dev(b, chip.cycle))     # sees every clock, also inside host-link frames
    h = Host(b)

    # 1. datasheet initialisation: soft reset, PA/LNA and PLL, calibration, TX/RX setup, interrupts
    h.sw("SOFTRST", 0x07)
    h.sw("PACON2", 0x98)
    h.sw("TXSTBL", 0x95)
    for name, v in [("RFCON0", 0x03), ("RFCON1", 0x01), ("RFCON2", 0x80), ("RFCON6", 0x90), ("RFCON7", 0x80),
                    ("RFCON8", 0x10), ("SLPCON1", 0x21)]:
        h.lw(name, v)
    h.sw("BBREG2", 0x80)
    h.sw("CCAEDTH", 0x60)
    h.sw("BBREG6", 0x40)
    h.sw("INTCON", 0xF6)                   # unmask TXNIE and RXIE
    h.lw("RFCON0", 0x03 | (5 << 4))        # channel 16 (RFCON0 = channel<<4 | RFOPT 0x03)
    h.sw("RFCTL", 0x04)                    # reset the RF state machine
    h.sw("RFCTL", 0x00)
    polls = 0
    while h.lr("RFSTATE") != 0xA0:         # wait for the RX state
        polls += 1
        assert polls < 10, "RFSTATE never reached RX"
    assert polls == 1, polls
    # 2. addressing
    h.sw("PANIDL", PAN & 0xFF)
    h.sw("PANIDH", PAN >> 8)
    h.sw("SADRL", SHORT_ME & 0xFF)
    h.sw("SADRH", SHORT_ME >> 8)
    eui = [0x02, 0x50, 0x57, 0x00, 0x00, 0x00, 0x00, 0x01]
    for i, x in enumerate(eui):                # EADR0..EADR7 are consecutive short addresses 0x05..0x0C
        h.txn([((S["EADR0"] + i) << 1) | 1, x])
        h.log.append("EADR%d: %#x" % (i, x))
    assert [dev.s.get(S["EADR0"] + i) for i in range(8)] == eui
    assert h.sr("PANIDL") == PAN & 0xFF and h.sr("SADRH") == SHORT_ME >> 8

    # 3. transmit four frames (different payloads and TX outcomes)
    plans = [(b"PINWHEEL 802.15.4", 0x00), (b"\x00\xFF\x55\xAA hello", 0x80), (b"third", 0xC1), (b"fourth", 0x20)]
    dev.txstat_next = [p[1] for p in plans]
    sent = []
    for seq, (payload, txstat) in enumerate(plans, start=0x21):
        sent.append(h.transmit(mhr(seq, SHORT_PEER, SHORT_ME), payload))
        polls = 0
        while True:
            i = h.sr("INTSTAT")
            if i & INT_TXNIF:
                break
            polls += 1
            assert polls < 10
        assert h.sr("TXSTAT") == txstat
    assert dev.sent == sent, dev.sent

    # 4. receive a frame: the radio gets an ack-less data frame from a peer; read it out of the RX FIFO
    rxframe = bytes(mhr(0x7E, SHORT_ME, 0x4321)) + b"reply from peer"
    assert h.sr("INTSTAT") == 0
    dev.receive(rxframe)
    assert h.sr("INTSTAT") & INT_RXIF
    h.sw("BBREG1", BB1_RXDECINV)           # hold the receiver while the FIFO is read
    n = h.lr(RX_FIFO)
    assert n == len(rxframe) + 2
    body = bytes(h.lr(RX_FIFO + 1 + i) for i in range(n - 2))
    assert body == rxframe, body
    fcs = h.lr(RX_FIFO + n - 1) | (h.lr(RX_FIFO + n) << 8)
    assert fcs == crc16(rxframe), hex(fcs)
    lqi, rssi = h.lr(RX_FIFO + n + 1), h.lr(RX_FIFO + n + 2)
    assert (lqi, rssi) == (0x9C, 0x55)
    h.sw("RXFLUSH", 0x01)
    h.sw("BBREG1", 0x00)
    assert b.stat() & 0xF0 == 0, "late flag set"
    print(f"firmware ran {b.cycle} clocks, {len(h.log)} decoder annotations expected")

    # ---- sigrok: SPI decoder stacked with mrf24j40
    ch = [("uo", 1), ("uo", 2), ("ui", 1), ("uo", 3)]      # SCK, MOSI, MISO, CS
    spec = "spi:clk=0:mosi=1:miso=2:cs=3:cpol=0:cpha=0:cs_polarity=active-low,mrf24j40"
    lines = b.decode(ch, spec, "mrf24j40", rate=60_000_000)
    got = [l.split(": ", 1)[1] if ": " in l else l for l in lines]
    if os.environ.get("PROBE"):
        print("\n".join(lines))
    assert got and not any("CS!" in g or "illegal" in g for g in got), [g for g in got if "CS!" in g or "illegal" in g]
    assert got == h.log, next(((i, g, e) for i, (g, e) in enumerate(zip(got, h.log)) if g != e), (len(got), len(h.log)))
    # the decoded frames are exactly the intended bytes
    for k, f in enumerate(sent):
        assert "TX frame: " + " ".join("%02X" % x for x in [len(f) - len(plans[k][0]), len(f)] + list(f)) in got
    assert "RX frame: " + " ".join("%02X" % x for x in [len(rxframe) + 2] + list(rxframe) +
                                   [crc16(rxframe) & 0xFF, crc16(rxframe) >> 8, 0x9C, 0x55]) in got
    assert "TX retries: 2" in got and "TX fail (>= 4 retries)" in got and "CCAFAIL (channel busy)" in got
    print("PASS")


if __name__ == "__main__":
    main()
