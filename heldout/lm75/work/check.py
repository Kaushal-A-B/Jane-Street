#!/usr/bin/env python3
"""LM75 on the chip: the unchanged programs/i2c_master.pws drives P8=SCL / P9=SDA (open drain); a Python LM75 slave
model (below) answers reads; sigrok's i2c decoder stacked with lm75 must decode exactly the temperatures that the
model was told to return, for several slave addresses.  Expected strings are computed here, not in the firmware."""
import os, sys
os.environ.setdefault("SIGROK_PREFIX", "/tmp/sigrok/root")
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "blind"))
from harness import Bench, step_defs, ROOT

PERIOD = 150                 # clocks per tick = quarter SCL period -> SCL = 60 MHz / 600 = 100 kHz (real time at 60 MHz)
RATE = 60_000_000
SCL, SDA = 8, 9


class Lm75Slave:
    """Bit-level I2C slave on a wired-AND bus. regs: pointer 0 returns (msb, lsb) of the temperature register."""
    def __init__(self, addrs, temp_by_addr):
        self.addrs, self.temp = addrs, temp_by_addr
        self.sda_d = 1           # level the device drives (1 = released)
        self.pscl = self.psda = 1
        self.state = "idle"; self.nbits = 0; self.sh = 0
        self.rw = 0; self.cur = None; self.nbyte = 0; self.writes = []; self.master_acks = []

    def __call__(self, b, cycle):
        scl = 0 if (b.oe(SCL) and not b.out(SCL)) else 1
        sda_m = 0 if (b.oe(SDA) and not b.out(SDA)) else 1
        sda = sda_m & self.sda_d
        b.set_pin(SCL, scl); b.set_pin(SDA, sda)
        if self.pscl and scl:
            if self.psda and not sda:                       # START / repeated START
                self.state = "addr"; self.nbits = 0; self.sh = 0; self.sda_d = 1
            elif not self.psda and sda:                     # STOP
                self.state = "idle"; self.sda_d = 1
        if scl and not self.pscl:                           # rising: sample
            if self.state in ("addr", "wdata"):
                if self.nbits < 8:
                    self.sh = (self.sh << 1) | sda; self.nbits += 1
            elif self.state == "mack":
                self.master_acks.append(sda)                # 0 = ACK
                self._mack = sda
        if not scl and self.pscl:                           # falling: drive next
            if self.state in ("addr", "wdata") and self.nbits == 8:
                self.nbits = 9                              # ninth clock: ACK from us
                if self.state == "addr":
                    a, self.rw = self.sh >> 1, self.sh & 1
                    self.cur = a
                    if a in self.addrs:
                        self.sda_d = 0
                        self.next = "rdata" if self.rw else "wdata"
                        self.nbyte = 0
                    else:
                        self.next = "idle"
                else:
                    self.writes.append(self.sh); self.sda_d = 0; self.next = "wdata"
            elif self.nbits == 9 and self.state in ("addr", "wdata"):
                self.sda_d = 1; self.nbits = 0; self.sh = 0; self.state = self.next
                if self.state == "rdata":
                    self._load()
            elif self.state == "rdata":
                self._rd_falling()
            elif self.state == "mack":
                self.sda_d = 1
                if self._mack == 0:
                    self.nbyte += 1; self.state = "rdata"; self._load(); self._rd_falling(first=True)
                else:
                    self.state = "idle"
        self.pscl, self.psda = scl, sda

    def _load(self):
        msb, lsb = self.temp[self.cur]
        self.sh = (msb, lsb)[self.nbyte % 2]; self.nbits = 0
        self.sda_d = (self.sh >> 7) & 1

    def _rd_falling(self, first=False):
        if first:
            self.nbits = 0
            self.sda_d = (self.sh >> 7) & 1
            return
        self.nbits += 1
        if self.nbits < 8:
            self.sda_d = (self.sh >> (7 - self.nbits)) & 1
        else:
            self.sda_d = 1; self.state = "mack"


def run_txn(b, dev, addr7, nbytes=2):
    """START, address+R, read nbytes (ACK all but the last), STOP, all by mailbox commands. Returns (ack, bytes)."""
    def cmd(c, d=0, clocks=PERIOD * 4 * 11 + 600):
        b.send(0, (c << 8) | d)
        b.run(clocks, device=dev)
        return b.recv(0)
    cmd(1)
    ack = cmd(2, (addr7 << 1) | 1)
    got = []
    if ack == 0:
        for i in range(nbytes):
            got.append(cmd(3 if i < nbytes - 1 else 4))
    cmd(5)
    return ack, got


def lm75_expect(msb, lsb, addr):
    out = []
    if addr not in range(0x48, 0x50):
        out.append("Warning: I²C slave 0x%02x not an LM75 compatible sensor." % addr)
    c = float('%d.%d' % (msb, (lsb >> 7) * 5))
    out += ["Temperature: %.1f °C" % c, "Temperature: %.1f K" % (c + 273.15)]
    return out


def main():
    b = Bench()
    b.own_pins({})                                   # thread 0 owns every pin
    src = open(os.path.join(ROOT, "programs", "i2c_master.pws")).read()
    b.load(0, src, step_defs(PERIOD))
    b.start(0b0001)
    b.run(400)
    # (slave address, (msb, lsb)): 25.5, 100.0, 0.5, 44.0 (0x4F, last valid address), 85.5 at an address outside 0x48..0x4f
    txns = [(0x48, (0x19, 0x80)), (0x4A, (0x64, 0x00)), (0x4F, (0x00, 0x80)), (0x48, (0x2C, 0x00)), (0x50, (0x55, 0x80))]
    dev = Lm75Slave({a for a, _ in txns}, {a: t for a, t in txns})
    expected = []
    for addr, (msb, lsb) in txns:
        dev.temp[addr] = (msb, lsb)
        ack, got = run_txn(b, dev, addr)
        assert ack == 0, "slave 0x%02x did not ACK" % addr
        assert got == [msb, lsb], "mailbox read-back %r != %r" % (got, [msb, lsb])   # firmware really sampled SDA
        expected += lm75_expect(msb, lsb, addr)
        b.run(300, device=dev)
    assert (b.stat() >> 4) & 1 == 0, 'thread 0 reported late'   # STAT bits 7:4 = late flags
    lines = b.decode([("bus", 0), ("bus", 1)], "i2c:scl=0:sda=1,lm75", "lm75=celsius:kelvin:warnings", rate=RATE)
    got = [l.split(": ", 1)[1] for l in lines]
    print("\n".join(lines))
    assert got[:3] == ["Temperature: 25.5 °C", "Temperature: 298.6 K", "Temperature: 100.0 °C"]   # literal sanity of the mirror
    assert got == expected, "expected %r\n decoded %r" % (expected, got)
    # the i2c layer itself: every address byte shows up with the intended slave address
    l2 = b.decode([("bus", 0), ("bus", 1)], "i2c:scl=0:sda=1", "i2c=address-read:data-read", rate=RATE)
    l2 = [l for l in l2 if not l.endswith(": Read")]
    g2 = [l.split(": ", 1)[1] for l in l2]
    exp2 = []
    for addr, (msb, lsb) in txns:
        exp2 += ["Address read: %02X" % addr, "Data read: %02X" % msb, "Data read: %02X" % lsb]
    assert g2 == exp2, "i2c layer: expected %r got %r" % (exp2, g2)
    print("PASS")


if __name__ == "__main__":
    main()
