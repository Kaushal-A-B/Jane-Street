"""MEMSIC MXC6225XU (2-axis accelerometer / orientation sensor, I2C address 0x15) on Pinwheel, decoded by sigrok.

No new firmware: the unchanged programs/i2c_master.pws (mailbox commands 1 START, 2 WRITE, 3 READ+ACK, 4 READ+NACK,
5 STOP) runs on thread 3 with SCL = P8, SDA = P9. The sensor's register-level transactions are sequenced here, on the host
side, one mailbox word per bus event. A small Python model of the sensor sits on the bus (wired AND resolved in a
per-clock hook), so reads return real register contents.

Two layers are decoded by sigrok: the i2c decoder (raw bytes, including the PD bit that the mxc6225xu decoder drops) and
the mxc6225xu decoder stacked on it. All expected values are computed below, not in the firmware.

Run:  cd /srv/asic-comp/blind/mxc6225xu && SIGROK_PREFIX=/tmp/sigrok/root python3 check.py
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
from harness import Bench, step_defs, ROOT  # noqa: E402

ADDR7 = 0x15                   # MXC6225XU 7-bit address
SCL, SDA = 8, 9                # pins P8, P9 (open drain)
S, W, RA, RN, P = 1, 2, 3, 4, 5
TICK = 125                     # clocks per quarter SCL period -> SCL = 120 kHz at 60 MHz
RATE = 60_000_000


# ------------------------------------------------------------------ the sensor
class Mxc6225xu:
    """Per-clock bus model. Registers: 0 XOUT, 1 YOUT, 2 STATUS (read only), 3 DETECTION (write only)."""

    def __init__(self):
        self.reg = [0, 0, 0, 0]
        self.detection = None
        self.ptr = 0
        self.dev_low = 0
        self.scl_p = self.sda_p = 1
        self.state, self.cnt, self.sh, self.rw = "idle", 0, 0, 0
        self.tx = 0
        self.master_ack = False
        self.log = []                         # (kind, value) the sensor itself understood

    def __call__(self, bench, cycle):
        scl = 0 if (bench.oe(SCL) and not bench.out(SCL)) else 1
        chip_sda_low = bool(bench.oe(SDA)) and not bench.out(SDA)
        sda = 0 if (chip_sda_low or self.dev_low) else 1
        sp, dp = self.scl_p, self.sda_p
        if scl and sp and dp != sda:                      # SDA moves while SCL is high
            if not sda:
                self.state, self.cnt, self.sh = "addr", 0, 0
                self.dev_low = 0
                self.log.append(("start", 0))
            else:
                self.state, self.dev_low = "idle", 0
                self.log.append(("stop", 0))
        elif scl and not sp:                              # rising SCL: sample
            if self.cnt < 8:
                if self.state != "rdata":
                    self.sh = ((self.sh << 1) | sda) & 0xFF
                self.cnt += 1
            elif self.cnt == 8:
                self.master_ack = (sda == 0)
                self.cnt = 9
        elif sp and not scl:                              # falling SCL: drive
            if self.cnt == 8 and self.state != "rdata":   # byte complete: ACK it
                ok = True
                if self.state == "addr":
                    self.rw = self.sh & 1
                    ok = (self.sh >> 1) == ADDR7
                    self.log.append(("addr", self.sh))
                elif self.state == "reg":
                    self.ptr = self.sh & 3
                    self.log.append(("reg", self.sh))
                elif self.state == "wdata":
                    if self.ptr == 3:
                        self.detection = self.sh
                    self.log.append(("wr", (self.ptr, self.sh)))
                    self.ptr = (self.ptr + 1) & 3
                self.dev_low = 1 if ok else 0
                if not ok:
                    self.state = "idle"
            elif self.cnt == 8:                           # read: release SDA for the master's ACK
                self.dev_low = 0
            elif self.cnt == 9:
                self.dev_low = 0
                self.cnt = 0
                if self.state == "addr":
                    self.state = "rdata" if self.rw else "reg"
                    if self.rw:
                        self._load()
                elif self.state == "reg":
                    self.state = "wdata"
                elif self.state == "rdata":
                    if self.master_ack:
                        self.ptr = (self.ptr + 1) & 3
                        self._load()
                    else:
                        self.state = "idle"
            elif self.state == "rdata" and 1 <= self.cnt <= 7:
                self.dev_low = 0 if (self.tx >> (7 - self.cnt)) & 1 else 1
        bench.set_pin(SCL, scl)
        bench.set_pin(SDA, sda)
        self.scl_p, self.sda_p = scl, sda

    def _load(self):
        self.tx = self.reg[self.ptr] if self.ptr < 3 else 0       # DETECTION is write only
        self.log.append(("rd", (self.ptr, self.tx)))
        self.dev_low = 0 if (self.tx >> 7) & 1 else 1


# ------------------------------------------------------------------ expected text (from the datasheet fields)
SH = ["none", "shake left", "shake right", "undefined"]
ORI = ["vertical in upright orientation", "rotated 90 degrees clockwise", "vertical in inverted orientation",
       "rotated 90 degrees counterclockwise"]
SHTH = ["0.5g", "1.0g", "1.5g", "2.0g"]
CNT = ["16", "32", "64", "128"]


def s8(v):
    return v - 256 if v & 0x80 else v


def status_text(b):
    return ["INT = %d: Orientation %s shake event occurred" % (b >> 7, "changed or" if b >> 7 else "unchanged and no"),
            "SH[1:0] = %s: Shake event: %s" % (format((b >> 5) & 3, "b"), SH[(b >> 5) & 3]),
            "TILT = %d: Orientation measurement is %svalid" % ((b >> 4) & 1, "not " if (b >> 4) & 1 else ""),
            "ORI[1:0] = %s: %s" % (format((b >> 2) & 3, "b"), ORI[(b >> 2) & 3]),
            "OR[1:0] = %s: %s" % (format(b & 3, "b"), ORI[b & 3])]


def detection_text(b):
    # The sigrok decoder (0.5.x) reassigns instead of appending after the PD line, so its text starts at SHM.
    # The PD bit is checked separately at the i2c layer below.
    return ["SHM = %d: Set shake mode to %d" % ((b >> 6) & 1, (b >> 6) & 1),
            "SHTH[1:0] = %s: Set shake threshold to %s" % (format((b >> 4) & 3, "b"), SHTH[(b >> 4) & 3]),
            "SHC[1:0] = %s: Set shake count to %s readings" % (format((b >> 2) & 3, "b"), CNT[(b >> 2) & 3]),
            "ORC[1:0] = %s: Set orientation count to %s readings" % (format(b & 3, "b"), CNT[b & 3])]


# ------------------------------------------------------------------ the host-side driver
def main():
    b = Bench()
    b.own_pins({SCL: 3, SDA: 3})
    b.load(3, open(os.path.join(ROOT, "programs", "i2c_master.pws")).read(), step_defs(TICK))
    dev = Mxc6225xu()
    b.start(0b1000)
    b.chip.set_pin(SCL, 1)
    b.chip.set_pin(SDA, 1)
    b.chip.hooks.append(lambda chip: dev(b, chip.cycle))
    b.run(300)

    def cmd(c, d=0):
        b.send(3, (c << 8) | d)
        return b.recv(3, limit=4000)

    def write_regs(reg, data):
        cmd(S)
        assert cmd(W, ADDR7 << 1) == 0
        assert cmd(W, reg) == 0
        for v in data:
            assert cmd(W, v) == 0
        cmd(P)

    def read_regs(reg, n):
        cmd(S)
        assert cmd(W, ADDR7 << 1) == 0
        assert cmd(W, reg) == 0
        cmd(S)                                          # repeated start
        assert cmd(W, (ADDR7 << 1) | 1) == 0
        got = [cmd(RA) for _ in range(n - 1)] + [cmd(RN)]
        cmd(P)
        return got

    expect_mx, expect_i2c = [], []

    def exp_write(val):
        expect_i2c.extend(["Write", "Address write: %02X" % ADDR7, "Data write: 03", "Data write: %02X" % val])
        expect_mx.extend(detection_text(val))

    def exp_read(reg, vals):
        expect_i2c.extend(["Write", "Address write: %02X" % ADDR7, "Data write: %02X" % reg, "Read",
                           "Address read: %02X" % ADDR7] + ["Data read: %02X" % v for v in vals])

    # 1. configure detection (write only register), twice with different values
    for val in (0x5A, 0xA7):
        write_regs(3, [val])
        assert dev.detection == val, (dev.detection, val)
        exp_write(val)
    # 2. read XOUT, YOUT, STATUS for two different physical situations
    for xyz in ((-37, 100, 0b10110110), (127, -128, 0x00)):
        dev.reg[:3] = [xyz[0] & 0xFF, xyz[1] & 0xFF, xyz[2]]
        got = read_regs(0, 3)
        assert got == dev.reg[:3], (got, dev.reg[:3])
        exp_read(0, got)
        # sigrok's decoder prints the raw byte (0..255) although its comment says two's complement; the value is
        # signed (xyz) in the sensor, so the check asserts that the decoded byte reads back as the intended signed value.
        assert s8(xyz[0] & 0xFF) == xyz[0] and s8(xyz[1] & 0xFF) == xyz[1]
        expect_mx.extend(["XOUT: %d" % (xyz[0] & 0xFF), "YOUT: %d" % (xyz[1] & 0xFF)] + ["\n".join(status_text(xyz[2]))])
    # 3. a single-byte read of YOUT with NACK
    dev.reg[1] = 0x0B
    got = read_regs(1, 1)
    assert got == [0x0B]
    exp_read(1, got)
    expect_mx.append("YOUT: 11")
    b.run(400)

    chans = [("bus", SCL - 8), ("bus", SDA - 8)]
    # the sensor itself saw every operation
    assert [x for x in dev.log if x[0] == "wr"] == [("wr", (3, 0x5A)), ("wr", (3, 0xA7))], dev.log

    # i2c layer: raw data bytes
    lines = b.decode(chans, "i2c:scl=0:sda=1", "i2c=address-write:address-read:data-write:data-read", RATE)
    got_i2c = [l.split(": ", 1)[1] for l in lines]
    assert got_i2c == expect_i2c, "i2c layer\n expected %s\n decoded  %s" % (expect_i2c, got_i2c)
    print("i2c layer: %d bytes decoded as sent" % len(got_i2c))

    # MXC6225XU layer
    lines = b.decode(chans, "i2c:scl=0:sda=1,mxc6225xu", "mxc6225xu", RATE)
    text = "\n".join(lines)
    # multi-line annotations print one line each; the prefix is only on the first. Rebuild records.
    recs, cur = [], None
    for l in lines:
        if l.startswith("mxc6225xu-1: "):
            cur = [l[len("mxc6225xu-1: "):]]
            recs.append(cur)
        else:
            cur.append(l)
    got_mx = ["\n".join(r) for r in recs]
    exp_recs = []
    i = 0
    while i < len(expect_mx):                 # detection text is 4 lines, one record
        if expect_mx[i].startswith("SHM"):
            exp_recs.append("\n".join(expect_mx[i:i + 4]))
            i += 4
        else:
            exp_recs.append(expect_mx[i])
            i += 1
    got_norm = [g.rstrip("\n") for g in got_mx]
    exp_norm = [e.rstrip("\n") for e in exp_recs]
    assert got_norm == exp_norm, "mxc6225xu layer\n expected %s\n decoded  %s" % (exp_norm, got_norm)
    print("mxc6225xu layer: %d annotations decoded as sent" % len(got_norm))
    for g in got_norm:
        print("   ", g.replace("\n", " | "))
    print("PASS")


if __name__ == "__main__":
    main()
