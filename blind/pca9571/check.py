"""NXP PCA9571 (8-bit I2C output expander, fixed 7-bit address 0x25) on Pinwheel, decoded by sigrok `pca9571` on `i2c`.

No new firmware: the unchanged programs/i2c_master.pws (mailbox commands 1 START, 2 WRITE, 3 READ+ACK, 4 READ+NACK, 5 STOP)
runs on thread 3, SCL = P8, SDA = P9 (open drain). The PCA9571 transactions (no register pointer: a write is address+W then
one or more output bytes, a read is address+R then one or more input bytes) are sequenced from the host, one mailbox word per
bus event. A Python model of the PCA9571 sits on the bus in a per-clock hook (wired AND of chip and device pulls), so reads
return the real pin state of the model. Expected values are computed here, never in the firmware.

Run:  cd /srv/asic-comp/blind/pca9571 && SIGROK_PREFIX=/tmp/sigrok/root python3 check.py
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
from harness import Bench, step_defs, ROOT  # noqa: E402

ADDR7 = 0x25
SCL, SDA = 8, 9
S, W, RA, RN, P = 1, 2, 3, 4, 5
TICK = 125                  # clocks per quarter SCL period -> 120 kHz at 60 MHz
RATE = 60_000_000


class Pca9571:
    """Bus model. latch = output register (power-up 0xFF). pins = latch AND external pull-downs (ext_low bits forced 0);
    a read returns the pins (the part has quasi-bidirectional I/O)."""

    def __init__(self):
        self.latch = 0xFF
        self.ext_low = 0x00
        self.dev_low = 0
        self.scl_p = self.sda_p = 1
        self.state, self.cnt, self.sh, self.rw = "idle", 0, 0, 0
        self.tx = 0
        self.master_ack = False
        self.writes = []                       # bytes the part latched

    @property
    def pins(self):
        return self.latch & ~self.ext_low & 0xFF

    def __call__(self, bench, cycle):
        scl = 0 if (bench.oe(SCL) and not bench.out(SCL)) else 1
        chip_sda_low = bool(bench.oe(SDA)) and not bench.out(SDA)
        sda = 0 if (chip_sda_low or self.dev_low) else 1
        sp, dp = self.scl_p, self.sda_p
        if scl and sp and dp != sda:                      # SDA moves while SCL is high
            if not sda:
                self.state, self.cnt, self.sh, self.dev_low = "addr", 0, 0, 0
            else:
                self.state, self.dev_low = "idle", 0
        elif scl and not sp:                              # rising SCL
            if self.cnt < 8:
                if self.state in ("addr", "wdata"):
                    self.sh = ((self.sh << 1) | sda) & 0xFF
                self.cnt += 1
            elif self.cnt == 8:
                self.master_ack = (sda == 0)
                self.cnt = 9
        elif sp and not scl:                              # falling SCL
            if self.cnt == 8 and self.state in ("addr", "wdata"):
                ok = True
                if self.state == "addr":
                    self.rw = self.sh & 1
                    ok = (self.sh >> 1) == ADDR7
                else:
                    self.latch = self.sh
                    self.writes.append(self.sh)
                self.dev_low = 1 if ok else 0
                if not ok:
                    self.state = "idle"
            elif self.cnt == 8:                           # read: release for the master's ACK
                self.dev_low = 0
            elif self.cnt == 9:
                self.dev_low = 0
                self.cnt = 0
                if self.state == "addr":
                    self.state = "rdata" if self.rw else "wdata"
                    if self.rw:
                        self._load()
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
        self.tx = self.pins
        self.dev_low = 0 if (self.tx >> 7) & 1 else 1


def main():
    b = Bench()
    b.own_pins({SCL: 3, SDA: 3})
    b.load(3, open(os.path.join(ROOT, "programs", "i2c_master.pws")).read(), step_defs(TICK))
    dev = Pca9571()
    b.start(0b1000)
    b.chip.set_pin(SCL, 1)
    b.chip.set_pin(SDA, 1)
    b.chip.hooks.append(lambda chip: dev(b, chip.cycle))
    b.run(300)

    def cmd(c, d=0):
        b.send(3, (c << 8) | d)
        return b.recv(3, limit=4000)

    expect_i2c, expect_pca = [], []
    last_write = [0xFF]          # decoder's reference: chip port default is high

    def write_bytes(vals, addr=ADDR7):
        cmd(S)
        ack = cmd(W, addr << 1)
        expect_i2c.extend(["Write", "Address write: %02X" % addr])
        if addr != ADDR7:
            assert ack == 1, "wrong address was acknowledged"
            expect_pca.append("Warning: I²C slave 0x%02X not a PCA9571 compatible chip." % addr)
            cmd(P)
            return
        assert ack == 0
        for v in vals:
            assert cmd(W, v) == 0
            expect_i2c.append("Data write: %02X" % v)
            expect_pca.append("Outputs set: %02X" % v)
            last_write[0] = v
        cmd(P)

    def read_bytes(n):
        cmd(S)
        assert cmd(W, (ADDR7 << 1) | 1) == 0
        got = [cmd(RA) for _ in range(n - 1)] + [cmd(RN)]
        cmd(P)
        expect_i2c.extend(["Read", "Address read: %02X" % ADDR7] + ["Data read: %02X" % v for v in got])
        for v in got:
            if v != last_write[0]:
                expect_pca.append("Warning: read value and last write value (%02X) are different" % last_write[0])
            expect_pca.append("Outputs read: %02X" % v)
        return got

    # 1. single writes of different values, each read back (pins follow the latch)
    for v in (0xA5, 0x3C):
        write_bytes([v])
        assert dev.latch == v
        assert read_bytes(1) == [v]
    # 2. a multi-byte write: every byte updates the port, the last one wins
    write_bytes([0x01, 0x80, 0xF0])
    assert dev.writes[-3:] == [0x01, 0x80, 0xF0] and dev.latch == 0xF0
    # 3. multi-byte read of the port
    assert read_bytes(3) == [0xF0] * 3
    # 4. an external device holds pins low: the read differs from the last write, sigrok warns
    dev.ext_low = 0x0F
    write_bytes([0xFF])
    got = read_bytes(2)
    assert got == [0xF0, 0xF0], got
    dev.ext_low = 0
    # 5. an address that is not 0x25 is not acknowledged and sigrok flags it
    write_bytes([0x55], addr=0x24)
    assert dev.latch == 0xFF
    # 6. all-low, all-high
    write_bytes([0x00])
    assert read_bytes(1) == [0x00]
    write_bytes([0xFF])
    b.run(400)

    assert dev.writes == [0xA5, 0x3C, 0x01, 0x80, 0xF0, 0xFF, 0x00, 0xFF], dev.writes

    chans = [("bus", SCL - 8), ("bus", SDA - 8)]
    lines = b.decode(chans, "i2c:scl=0:sda=1", "i2c=address-write:address-read:data-write:data-read", RATE)
    got_i2c = [l.split(": ", 1)[1] for l in lines]
    assert got_i2c == expect_i2c, "i2c layer\n expected %s\n decoded  %s" % (expect_i2c, got_i2c)
    print("i2c layer: %d bytes decoded as sent" % len(got_i2c))

    lines = b.decode(chans, "i2c:scl=0:sda=1,pca9571", "pca9571=value:warning", RATE)
    got = [l.split(": ", 1)[1] for l in lines]
    assert got == expect_pca, "pca9571 layer\n expected %s\n decoded  %s" % (expect_pca, got)
    print("pca9571 layer: %d annotations decoded as sent" % len(got))
    for g in got:
        print("   ", g)
    print("PASS")


if __name__ == "__main__":
    main()
