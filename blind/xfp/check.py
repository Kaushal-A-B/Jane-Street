"""XFP transceiver management registers over I2C on Pinwheel, decoded by sigrok `xfp` stacked on `i2c`.

No new firmware: the unchanged programs/i2c_master.pws (mailbox commands 1 START, 2 WRITE, 3 READ+ACK, 4 READ+NACK, 5 STOP)
runs on thread 3, SCL = P8, SDA = P9 (open drain). The host does what a line card does to an XFP module:
  1. write 0x01 to byte 127 (high-memory page select),
  2. read the 128 bytes of lower memory (diagnostics: thresholds, A/D readouts, status) from pointer 0,
  3. read the 128 bytes of table 01 (serial ID: transceiver type, vendor, wavelength, dates...) from pointer 0x80.
A Python XFP module model (I2C slave 0x50, 8-bit pointer with auto-increment, page select in byte 127) sits on the bus in a
per-clock hook, wired AND resolved, so reads return the module's memory image.

The decoder numbers every data byte it reads from the start of the capture (0..255) and maps byte numbers to fields; table 01
is decoded only if byte 127 read back as 0x01. The expected annotations are built here from the intended field values
(temperatures, powers, strings, bit flags), written from the XFP (INF-8077i) field layout, never from the firmware and never by
reading back the memory image. The decoder's own conversion factors are used where it deviates from the standard (see NOTES.md).

Run:  cd /srv/asic-comp/blind/xfp && SIGROK_PREFIX=/tmp/sigrok/root python3 check.py
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
from harness import Bench, step_defs, ROOT  # noqa: E402

ADDR7 = 0x50            # XFP 2-wire address 1010000x: write 0xA0, read 0xA1
SCL, SDA = 8, 9
S, W, RA, RN, P = 1, 2, 3, 4, 5
TICK = int(os.environ.get("TICK", "125"))     # clocks per quarter SCL period -> 120 kHz at 60 MHz
RATE = 60_000_000

# ---- hand-written XFP name tables (INF-8077i), independent of the decoder's module
GCS_NAMES = ["TX disable", "Soft TX disable", "MOD_NR", "P_Down", "Soft P_Down", "Interrupt", "RX_LOS", "Data_Not_Ready",
             "TX_NR", "TX_Fault", "TX_CDR not locked", "RX_NR", "RX_CDR not locked"]          # bit 15 first
TRX = [["10GBASE-SR", "10GBASE-LR", "10GBASE-ER", "10GBASE-LRM", "10GBASE-SW", "10GBASE-LW", "10GBASE-EW"],
       ["1200-MX-SN-I", "1200-SM-LL-L", "Extended Reach 1550 nm", "Intermediate reach 1300 nm FP"],
       [],
       ["1000BASE-SX / 1xFC MMF", "1000BASE-LX / 1xFC SMF", "2xFC MMF", "2xFC SMF", "OC48-SR", "OC48-IR", "OC48-LR"],
       ["I-64.1r", "I-64.1", "I-64.2r", "I-64.2", "I-64.3", "I-64.5"],
       ["S-64.1", "S-64.2a", "S-64.2b", "S-64.3a", "S-64.3b", "S-64.5a", "S-64.5b"],
       ["L-64.1", "L-64.2a", "L-64.2b", "L-64.2c", "L-64.3", "G.959.1 P1L1-2D2"],
       ["V-64.2a", "V-64.2b", "V-64.3"]]                        # byte 131 + t, bit 7 first
CDR_NAMES = ["9.95Gb/s", "10.3Gb/s", "10.5Gb/s", "10.7Gb/s", "11.1Gb/s", "(unknown)", "lineside loopback mode", "XFI loopback mode"]
ENH = ["VPS", "soft TX_DISABLE", "soft P_Down", "VPS LV regulator mode", "VPS bypassed regulator mode", "active FEC control",
       "wavelength tunability", "CMU"]
AUX = ["not implemented", "APD bias voltage", "(unknown)", "TEC current", "laser temperature", "laser wavelength",
       "5V supply voltage", "3.3V supply voltage", "1.8V supply voltage", "-5.2V supply voltage", "5V supply current",
       "(unknown)", "(unknown)", "3.3V supply current", "1.8V supply current", "-5.2V supply current"]
CONNECTOR = {0x01: "SC", 0x07: "LC", 0x0B: "Optical pigtail", 0x20: "HSSDC II"}
MODULE = {0x06: "XFP", 0x08: "XFP-E", 0x01: "GBIC", 0x03: "SFP"}


def temp(v):             # 1/256 degC, two's complement
    s = v - 0x10000 if v & 0x8000 else v
    return "%.1f C" % (s / 256.0)


def bias(v):             # the decoder's scale (see NOTES.md: the standard says 2 uA per count)
    return "%.1f mA" % (v / 500000.0)


def power(v):            # 0.1 uW per count
    return "%.2f mW" % (v / 10000.0)


class Image:
    """A module memory image plus the annotations the decoder must print for it: (name, value) in decode order."""

    def __init__(self):
        self.lower = bytearray(128)
        self.upper = bytearray(128)
        self.exp = []

    def lo16(self, off, v):
        self.lower[off], self.lower[off + 1] = v >> 8, v & 0xFF

    def up(self, byte, data):
        for i, d in enumerate(data):
            self.upper[byte - 128 + i] = d

    def note(self, name, value):
        self.exp.append((name, value))


def build(p):
    """Image for the parameter dict p. Order of `note` calls = order the decoder prints (increasing byte number)."""
    im = Image()
    im.lower[0] = p["module_id"]
    im.note("Module identifier", MODULE.get(p["module_id"], "Unknown"))
    im.lower[1] = p["scc"]
    if p["scc"]:
        im.note("Signal Conditioner Control", "%.2x" % p["scc"])
    # alarm / warning thresholds, bytes 2..57
    thr_names = [(0, "Temp high alarm", "t"), (2, "Temp low alarm", "t"), (4, "Temp high warning", "t"), (6, "Temp low warning", "t"),
                 (16, "Bias high alarm", "b"), (18, "Bias low alarm", "b"), (20, "Bias high warning", "b"), (22, "Bias low warning", "b"),
                 (24, "TX power high alarm", "p"), (26, "TX power low alarm", "p"), (28, "TX power high warning", "p"),
                 (30, "TX power low warning", "p"), (32, "RX power high alarm", "p"), (34, "RX power low alarm", "p"),
                 (36, "RX power high warning", "p"), (38, "RX power low warning", "p")]
    for off, name, kind in thr_names:
        v = p["thr"][name]
        im.lo16(2 + off, v)
        if v:
            im.note(name, {"t": temp, "b": bias, "p": power}[kind](v))
    if p["vps"]:
        im.lower[58], im.lower[59] = p["vps"] >> 8, p["vps"] & 0xFF
        im.note("VPS", "%.2x%.2x" % (p["vps"] >> 8, p["vps"] & 0xFF))
    if p["ber"] != [0, 0]:
        im.lower[70], im.lower[71] = p["ber"]
        im.note("BER", str(p["ber"]))
    if p["wcr"] != [0] * 4:
        im.lower[72:76] = bytes(p["wcr"])
        im.note("WCR", str(p["wcr"]))
    if p["fec"] != [0] * 4:
        im.lower[76:80] = bytes(p["fec"])
        im.note("FEC", str(p["fec"]))
    im.lower[80:96] = bytes(p["intr"])
    im.note("Interrupt bits", " ".join("%.2x" % x for x in p["intr"]))
    ad = p["ad"]                                   # temp, bias, tx, rx, aux1, aux2
    im.lo16(96, ad["temp"])
    im.lo16(100, ad["bias"])
    im.lo16(102, ad["tx"])
    im.lo16(104, ad["rx"])
    im.lo16(106, ad["aux1"])
    im.lo16(108, ad["aux2"])
    for key, name, f in (("temp", "Module temperature", temp), ("bias", "TX bias current", bias),
                         ("tx", "Measured TX output power", power), ("rx", "Measured RX input power", power),
                         ("aux1", "AUX 1 measurement", str), ("aux2", "AUX 2 measurement", str)):
        if ad[key]:
            im.note(name, f(ad[key]))
    im.lo16(110, p["gcs"])
    im.note("General Control/Status", ", ".join(GCS_NAMES[b] for b in range(13) if p["gcs"] & (0x8000 >> b)))
    im.lower[127] = p["page_reg_expect"]            # what byte 127 reads back after the host's page-select write
    # ---- table 01 (serial ID)
    u = im.up
    u(128, [p["module_id"]])
    if p["page"] == 1:
        im.note("Module identifier", MODULE.get(p["module_id"], "Unknown"))
    out = []
    pw = (p["ext"] >> 6) + 1
    out.append("Power level %d module" % pw)
    if p["ext"] & 0x20 == 0:
        out.append("CDR")
    if p["ext"] & 0x10 == 0:
        out.append("TX ref clock input required")
    u(129, [p["ext"]])
    im.note("Extended id", ", ".join(out))
    u(130, [p["connector"]])
    im.note("Connector", CONNECTOR[p["connector"]])
    u(131, p["trx"])
    names = []
    for t, byte in enumerate(p["trx"]):
        for b in range(8):
            if byte & (0x80 >> b):
                names.append(TRX[t][b])
    im.note("Transceiver compliance", ", ".join(names))
    u(139, [p["enc"]])
    im.note("Serial encoding support", p["enc_text"])
    u(140, [p["brmin"], p["brmax"]])
    im.note("Minimum bit rate", "%.3f GB/s" % (p["brmin"] / 10.0))
    im.note("Maximum bit rate", "%.3f GB/s" % (p["brmax"] / 10.0))
    u(142, [p["smf"], p["e50"], p["mm50"], p["mm625"], p["cu"]])
    im.note("Link length (SMF)", "(standard)" if p["smf"] == 0 else "%d km" % p["smf"])
    im.note("Link length (extended, 50μm MMF)", "(standard)" if p["e50"] == 0 else "%d m" % (p["e50"] * 2))
    im.note("Link length (50μm MMF)", "(standard)" if p["mm50"] == 0 else "%d m" % p["mm50"])
    im.note("Link length (62.5μm MMF)", "(standard)" if p["mm625"] == 0 else "%d m" % p["mm625"])
    im.note("Link length (copper)", "(unknown)" if p["cu"] == 0 else "%d m" % (p["cu"] * 2))
    u(147, [p["tech"]])
    x = p["tech"] >> 4
    dev = p["tech"] & 15
    txt = ["850 nm VCSEL", "1310 nm VCSEL", "1550 nm VCSEL", "1310 nm FP", "1310 nm DFB", "1550 nm DFB"][x] + " transmitter"
    dt = [("no wavelength control", "sctive wavelength control"), ("uncooled transmitter device", "cooled transmitter"),
          ("PIN detector", "APD detector"), ("transmitter not tunable", "transmitter tunable")]
    txt = [txt] + [dt[b][(dev >> (3 - b)) & 1] for b in range(4)]
    im.note("Device technology", ", ".join(txt))
    u(148, p["vendor"].ljust(16).encode())
    im.note("Vendor", p["vendor"].strip())
    u(164, [p["cdr"]])
    im.note("CDR support", ", ".join(CDR_NAMES[b] for b in range(8) if p["cdr"] & (0x80 >> b)))
    u(165, p["oui"])
    im.note("Vendor OUI", "-".join("%.2X" % x for x in p["oui"]))
    u(168, p["pn"].ljust(16).encode())
    im.note("Vendor part number", p["pn"].strip())
    u(184, p["rev"].ljust(2).encode())
    im.note("Vendor revision", p["rev"].strip())
    wl = p["wl_nm"] * 20
    u(186, [wl >> 8, wl & 0xFF])
    im.note("Wavelength", "%d nm" % p["wl_nm"])
    tol = int(round(p["tol_nm"] * 200))
    u(188, [tol >> 8, tol & 0xFF])
    im.note("Wavelength tolerance", "%.1f nm" % p["tol_nm"])
    u(190, [p["tcase"]])
    im.note("Maximum case temperature", "%d C" % p["tcase"])
    pw_ = p["pwr"]                                  # (0.02 W units, 0.01 W units, 5V/3.3V byte, 1.8V/-5.2V byte)
    u(192, pw_)
    im.note("Max power dissipation", "%.3f W" % (pw_[0] * 0.02))
    im.note("Max power dissipation (powered down)", "%.3f W" % (pw_[1] * 0.01))
    im.note("Max current required (5V supply)", "%.3f A" % ((pw_[2] >> 4) * 0.050))
    im.note("Max current required (3.3V supply)", "%.3f A" % ((pw_[2] & 15) * 0.100))
    im.note("Max current required (1.8V supply)", "%.3f A" % ((pw_[3] >> 4) * 0.100))
    im.note("Max current required (-5.2V supply)", "%.3f A" % ((pw_[3] & 15) * 0.050))
    u(196, p["sn"].ljust(16).encode())
    im.note("Vendor serial number", p["sn"].strip())
    u(212, p["date"].encode())
    d = p["date"]
    t = "%.4d-%.2d-%.2d" % (int(d[0:2]) + 2000, int(d[2:4]), int(d[4:6]))
    lot = d[6:].strip()
    im.note("Manufacturing date", t + (" lot " + lot if lot else ""))
    u(220, [p["diag"], p["enh"], p["aux"]])
    im.note("Diagnostic monitoring", ("BER support" if p["diag"] & 0x10 else "no BER support") + ", " +
            ("average power measurement" if p["diag"] & 0x08 else "OMA power measurement"))
    im.note("Enhanced option support", ", ".join(ENH[b] for b in range(8) if p["enh"] & (0x80 >> b)))
    im.note("AUX1 monitoring", AUX[p["aux"] >> 4])
    im.note("AUX2 monitoring", AUX[p["aux"] & 15])
    u(224, bytes(p["vid"]))
    for c in p["vid"]:
        if 0x20 < c < 0x7F:                         # (the check avoids the space character: sigrok's output is stripped)
            im.note("Vendor ID", chr(c))
    if p["page"] != 1:
        # decoder ignores table 01 unless byte 127 read 0x01: drop everything noted from byte 128 on
        k = [i for i, e in enumerate(im.exp) if e[0] == "General Control/Status"][0]
        im.exp = im.exp[:k + 1]
    return im


# ---------------------------------------------------------------- the module on the bus
class XfpModule:
    """I2C slave 0x50. Memory: lower 128 bytes, plus table pages selected by byte 127; pointer auto-increments and wraps at 256."""

    def __init__(self, im, pages):
        self.lower = bytearray(im.lower)
        self.pages = pages                       # {page number: bytearray(128)}
        self.page = 0
        self.ptr = 0
        self.dev_low = 0
        self.scl_p = self.sda_p = 1
        self.state, self.cnt, self.sh, self.rw = "idle", 0, 0, 0
        self.tx = 0
        self.master_ack = False
        self.writes = []

    def mem(self, a):
        if a == 127:
            return self.page
        if a < 128:
            return self.lower[a]
        return self.pages.get(self.page, bytearray(128))[a - 128]

    def _store(self, v):
        self.writes.append((self.ptr, v))
        if self.ptr == 127:
            self.page = v
        self.ptr = (self.ptr + 1) & 0xFF

    def __call__(self, bench, cycle):
        scl = 0 if (bench.oe(SCL) and not bench.out(SCL)) else 1
        chip_sda_low = bool(bench.oe(SDA)) and not bench.out(SDA)
        sda = 0 if (chip_sda_low or self.dev_low) else 1
        sp, dp = self.scl_p, self.sda_p
        if scl and sp and dp != sda:
            if not sda:
                self.state, self.cnt, self.sh, self.dev_low = "addr", 0, 0, 0
            else:
                self.state, self.dev_low = "idle", 0
        elif scl and not sp:
            if self.cnt < 8:
                if self.state in ("addr", "ptr", "wdata"):
                    self.sh = ((self.sh << 1) | sda) & 0xFF
                self.cnt += 1
            elif self.cnt == 8:
                self.master_ack = (sda == 0)
                self.cnt = 9
        elif sp and not scl:
            if self.cnt == 8 and self.state in ("addr", "ptr", "wdata"):
                ok = True
                if self.state == "addr":
                    self.rw = self.sh & 1
                    ok = (self.sh >> 1) == ADDR7
                elif self.state == "ptr":
                    self.ptr = self.sh
                else:
                    self._store(self.sh)
                self.dev_low = 1 if ok else 0
                if not ok:
                    self.state = "idle"
            elif self.cnt == 8:
                self.dev_low = 0
            elif self.cnt == 9:
                self.dev_low = 0
                self.cnt = 0
                if self.state == "addr":
                    if self.rw:
                        self.state = "rdata"
                        self._load()
                    else:
                        self.state = "ptr"
                elif self.state == "ptr":
                    self.state = "wdata"
                elif self.state == "rdata":
                    if self.master_ack:
                        self._load()
                    else:
                        self.state = "idle"
            elif self.state == "rdata" and 1 <= self.cnt <= 7:
                self.dev_low = 0 if (self.tx >> (7 - self.cnt)) & 1 else 1
        bench.set_pin(SCL, scl)
        bench.set_pin(SDA, sda)
        self.scl_p, self.sda_p = scl, sda

    def _load(self):
        self.tx = self.mem(self.ptr)
        self.ptr = (self.ptr + 1) & 0xFF
        self.dev_low = 0 if (self.tx >> 7) & 1 else 1


# ---------------------------------------------------------------- one run
def run(name, p):
    im = build(p)
    pages = {p["page"]: bytearray(im.upper)}
    b = Bench()
    b.own_pins({SCL: 3, SDA: 3})
    b.load(3, open(os.path.join(ROOT, "programs", "i2c_master.pws")).read(), step_defs(TICK))
    dev = XfpModule(im, pages)
    b.start(0b1000)
    b.chip.set_pin(SCL, 1)
    b.chip.set_pin(SDA, 1)
    b.chip.hooks.append(lambda chip: dev(b, chip.cycle))
    b.run(300)

    def cmd(c, d=0):
        b.send(3, (c << 8) | d)
        return b.recv(3, limit=4000)

    exp_i2c = []

    # 1. page select: write byte 127
    cmd(S)
    assert cmd(W, ADDR7 << 1) == 0
    assert cmd(W, 127) == 0
    assert cmd(W, p["page"]) == 0
    cmd(P)
    exp_i2c.extend(["Write", "Address write: %02X" % ADDR7, "Data write: 7F", "Data write: %02X" % p["page"]])
    assert dev.page == p["page"] and dev.writes == [(127, p["page"])]

    def read_block(first, n):
        cmd(S)
        assert cmd(W, ADDR7 << 1) == 0
        assert cmd(W, first) == 0
        cmd(S)
        assert cmd(W, (ADDR7 << 1) | 1) == 0
        got = [cmd(RA) for _ in range(n - 1)] + [cmd(RN)]
        cmd(P)
        exp_i2c.extend(["Write", "Address write: %02X" % ADDR7, "Data write: %02X" % first,
                        "Read", "Address read: %02X" % ADDR7] + ["Data read: %02X" % v for v in got])
        return got

    low = read_block(0x00, 128)
    high = read_block(0x80, 128)
    # what the module was meant to return (intended image, not the decoder)
    want_low = bytearray(im.lower)
    want_low[127] = p["page"]
    assert bytes(low) == bytes(want_low), "lower memory read back differs"
    assert bytes(high) == bytes(im.upper), "table 01 read back differs"
    b.run(400)

    chans = [("bus", SCL - 8), ("bus", SDA - 8)]
    lines = b.decode(chans, "i2c:scl=0:sda=1", "i2c=address-write:address-read:data-write:data-read", RATE)
    got_i2c = [l.split(": ", 1)[1] for l in lines]
    assert got_i2c == exp_i2c, "i2c layer differs (first mismatch at %d)" % next(
        i for i, (a, c) in enumerate(zip(got_i2c + [None], exp_i2c + [None])) if a != c)
    print("%s: i2c layer: %d annotations decoded as sent (%d clocks)" % (name, len(got_i2c), b.cycle))

    spec = "i2c:scl=0:sda=1,xfp"
    for row, idx in (("fieldnames-and-values", 0), ("fields", 1)):
        lines = b.decode(chans, spec, "xfp=" + row, RATE)
        got = [l.split(": ", 1)[1] for l in lines]
        want = [("%s: %s" % e) if idx == 0 else e[1] for e in im.exp]
        assert got == want, "xfp %s\n expected (%d) %s\n decoded  (%d) %s" % (row, len(want), want, len(got), got)
        print("  xfp %-22s %d annotations decoded as expected" % (row + ":", len(got)))
    return im, [("%s: %s" % e) for e in im.exp]


def params_a():
    return dict(
        module_id=0x06, scc=0x00, page=1, page_reg_expect=1,
        thr={"Temp high alarm": 0x5A00, "Temp low alarm": 0xF600, "Temp high warning": 0x5000, "Temp low warning": 0x0000,
             "Bias high alarm": 50000, "Bias low alarm": 5000, "Bias high warning": 45000, "Bias low warning": 0,
             "TX power high alarm": 12000, "TX power low alarm": 1000, "TX power high warning": 10000, "TX power low warning": 2000,
             "RX power high alarm": 10000, "RX power low alarm": 10, "RX power high warning": 5000, "RX power low warning": 0},
        vps=0, ber=[0, 0], wcr=[0] * 4, fec=[0] * 4,
        intr=[0x03] + [0] * 15,
        ad=dict(temp=0x2D80, bias=20000, tx=8000, rx=4000, aux1=0, aux2=0),
        gcs=0x4800,
        ext=0x58, connector=0x07, trx=[0x80, 0, 0, 0, 0, 0, 0, 0], enc=0x80, enc_text="64B/66B", brmin=99, brmax=111,
        smf=0, e50=0, mm50=82, mm625=26, cu=0, tech=0x00, vendor="ROTOR LABS", cdr=0xC0, oui=[0x00, 0x1B, 0x21],
        pn="XFP10G-SR", rev="A1", wl_nm=850, tol_nm=20.0, tcase=70, pwr=[0x64, 0x32, 0x2E, 0x10], sn="RTR0000117",
        date="260317A1", diag=0x08, enh=0xE0, aux=0x00, vid=list(b"ROTOR-XFP-A") + [0] * 21)


def params_b():
    return dict(
        module_id=0x06, scc=0x5A, page=1, page_reg_expect=1,
        thr={"Temp high alarm": 0x5F00, "Temp low alarm": 0xEC00, "Temp high warning": 0x5500, "Temp low warning": 0xF100,
             "Bias high alarm": 60000, "Bias low alarm": 3000, "Bias high warning": 52000, "Bias low warning": 4000,
             "TX power high alarm": 15000, "TX power low alarm": 500, "TX power high warning": 12500, "TX power low warning": 800,
             "RX power high alarm": 20000, "RX power low alarm": 5, "RX power high warning": 15000, "RX power low warning": 50},
        vps=0x1234, ber=[0x01, 0x23], wcr=[0, 0, 0x12, 0x34], fec=[0, 0, 0, 1],
        intr=list(range(0x10, 0x20)),
        ad=dict(temp=0xFB00, bias=33333, tx=6500, rx=150, aux1=1234, aux2=77),
        gcs=0x0208,
        ext=0x80, connector=0x01, trx=[0x40, 0, 0, 0, 0x40, 0, 0, 0], enc=0xC0, enc_text="64B/66B, 8B/10B", brmin=99, brmax=107,
        smf=10, e50=0, mm50=0, mm625=0, cu=0, tech=0x42, vendor="PHOTON WORKS", cdr=0xA8, oui=[0xAC, 0xDE, 0x48],
        pn="XFP10G-LR1310", rev="B", wl_nm=1310, tol_nm=3.0, tcase=85, pwr=[0x96, 0x28, 0x3C, 0x21], sn="PW25-0042-X",
        date="250911  ", diag=0x10, enh=0x42, aux=0x1D, vid=[0xFF, 0x41, 0x42, 0x00, 0x7E, 0x43, 0x80] + [0] * 25)


def params_c():
    """Page 3 selected: the decoder maps only table 01, so nothing past byte 127 may be annotated."""
    p = params_b()
    p.update(module_id=0x08, scc=0x00, page=3, page_reg_expect=3, vps=0, ber=[0, 0], wcr=[0] * 4, fec=[0] * 4,
             gcs=0x1000, intr=[0xFF] + [0] * 15)
    p["ad"] = dict(temp=0x1900, bias=0, tx=0, rx=0, aux1=0, aux2=500)
    return p


def main():
    ia, ea = run("run A (10GBASE-SR, 850 nm)", params_a())
    ib, eb = run("run B (10GBASE-LR, 1310 nm)", params_b())
    ic, ec = run("run C (page 3 selected: table 01 must stay undecoded)", params_c())
    assert ea != eb and eb != ec
    assert "Module identifier: XFP" in ea and "Wavelength: 850 nm" in ea and "Wavelength: 1310 nm" in eb
    assert not any(e.startswith(("Vendor", "Wavelength", "Connector")) for e in ec)
    assert "Module identifier: XFP-E" in ec and len(ec) < len(ea)
    print("PASS")


if __name__ == "__main__":
    main()
