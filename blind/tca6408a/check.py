"""TI TCA6408A (8-bit I2C GPIO expander, address 0x20 or 0x21) on Pinwheel, decoded by sigrok `tca6408a` stacked on `i2c`.

No new firmware: the unchanged programs/i2c_master.pws (mailbox commands 1 START, 2 WRITE, 3 READ+ACK, 4 READ+NACK, 5 STOP)
runs on thread 3, SCL = P8, SDA = P9 (open drain). The TCA6408A transactions (write: addr+W, pointer byte, data bytes;
read: addr+W, pointer, repeated START, addr+R, data bytes) are sequenced from the host, one mailbox word per bus event.
A Python model of the TCA6408A (registers 0 input, 1 output, 2 polarity, 3 configuration, with the datasheet reset values and no
auto-increment) sits on the bus in a per-clock hook, wired-AND resolved. Reads return what the model computes from its registers
and external pin levels, so the firmware's received bytes are checked against the model. Expected sigrok annotations are
built here from the intended operations, never from the firmware.

Run:  cd /srv/asic-comp/blind/tca6408a && SIGROK_PREFIX=/tmp/sigrok/root python3 check.py
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
from harness import Bench, step_defs, ROOT  # noqa: E402

SCL, SDA = 8, 9
S, W, RA, RN, P = 1, 2, 3, 4, 5
TICK = 125                  # clocks per quarter SCL period -> 120 kHz at 60 MHz
RATE = 60_000_000


class Tca6408a:
    """Registers: 0 input (read only), 1 output (reset FF), 2 polarity inversion (reset 00), 3 configuration (reset FF, 1 = input).
    ext = levels that external circuitry forces on the pins (used for pins configured as inputs)."""

    def __init__(self, addr=0x20):
        self.addr = addr
        self.out, self.pol, self.cfg = 0xFF, 0x00, 0xFF
        self.ext = 0x00
        self.ptr = 0
        self.nwr = 0
        self.log = []                          # (reg, value) for every data byte the part accepted
        self.dev_low = 0
        self.scl_p = self.sda_p = 1
        self.state, self.cnt, self.sh, self.rw = "idle", 0, 0, 0
        self.tx = 0
        self.master_ack = False

    @property
    def pins(self):                            # pin level: driven output where cfg bit is 0, external level where it is 1
        return (self.out & ~self.cfg | self.ext & self.cfg) & 0xFF

    def read_reg(self, r):
        return {0: (self.pins ^ self.pol) & 0xFF, 1: self.out, 2: self.pol, 3: self.cfg}[r]

    def write_reg(self, r, v):
        if r == 1:
            self.out = v
        elif r == 2:
            self.pol = v
        elif r == 3:
            self.cfg = v
        self.log.append((r, v))

    def __call__(self, bench, cycle):
        scl = 0 if (bench.oe(SCL) and not bench.out(SCL)) else 1
        chip_sda_low = bool(bench.oe(SDA)) and not bench.out(SDA)
        sda = 0 if (chip_sda_low or self.dev_low) else 1
        sp, dp = self.scl_p, self.sda_p
        if scl and sp and dp != sda:                      # SDA moves while SCL is high: START / repeated START / STOP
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
                    ok = (self.sh >> 1) == self.addr
                    self.nwr = 0
                elif self.nwr == 0:
                    self.ptr = self.sh & 0x03 if self.sh <= 3 else 0   # command byte (only 0..3 are used here)
                    self.nwr = 1
                else:
                    self.write_reg(self.ptr, self.sh)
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
        self.tx = self.read_reg(self.ptr)
        self.dev_low = 0 if (self.tx >> 7) & 1 else 1


REGNAME = {0: "Input port", 1: "Output port", 2: "Polarity inversion register", 3: "Configuration register"}
VALTEXT = {0: "State of inputs: %02X", 1: "Outputs set: %02X", 2: "Polarity inverted: %02X", 3: "Configuration: %02X"}


def main():
    b = Bench()
    b.own_pins({SCL: 3, SDA: 3})
    b.load(3, open(os.path.join(ROOT, "programs", "i2c_master.pws")).read(), step_defs(TICK))
    dev = Tca6408a()
    b.start(0b1000)
    b.chip.set_pin(SCL, 1)
    b.chip.set_pin(SDA, 1)
    b.chip.hooks.append(lambda chip: dev(b, chip.cycle))
    b.run(300)

    def cmd(c, d=0):
        b.send(3, (c << 8) | d)
        return b.recv(3, limit=4000)

    expect_i2c, expect_tca = [], []

    def write_reg(reg, vals, addr=None):
        """addr+W, pointer, data bytes, STOP."""
        addr = dev.addr if addr is None else addr
        cmd(S)
        assert cmd(W, addr << 1) == 0
        expect_i2c.extend(["Write", "Address write: %02X" % addr])
        assert cmd(W, reg) == 0
        expect_i2c.append("Data write: %02X" % reg)
        expect_tca.append(REGNAME[reg])
        for v in vals:
            assert cmd(W, v) == 0
            expect_i2c.append("Data write: %02X" % v)
            expect_tca.append(VALTEXT[reg] % v)
        cmd(P)

    def read_reg(reg, n=1, addr=None):
        """addr+W, pointer, repeated START, addr+R, n data bytes, STOP."""
        addr = dev.addr if addr is None else addr
        cmd(S)
        assert cmd(W, addr << 1) == 0
        assert cmd(W, reg) == 0
        cmd(S)                                       # the firmware's START after a transaction in progress is a repeated START
        assert cmd(W, (addr << 1) | 1) == 0
        got = [cmd(RA) for _ in range(n - 1)] + [cmd(RN)]
        cmd(P)
        expect_i2c.extend(["Write", "Address write: %02X" % addr, "Data write: %02X" % reg,
                           "Read", "Address read: %02X" % addr] + ["Data read: %02X" % v for v in got])
        expect_tca.append(REGNAME[reg])
        expect_tca.extend(VALTEXT[reg] % v for v in got)
        return got

    # 1. reset state: read all four registers (datasheet reset values: input = pins (all inputs, nothing driving: 00 here), out FF, pol 00, cfg FF)
    dev.ext = 0x00
    assert read_reg(0) == [0x00]
    assert read_reg(1) == [0xFF]
    assert read_reg(2) == [0x00]
    assert read_reg(3) == [0xFF]
    # 2. configuration: pins 0..3 outputs, 4..7 inputs; write output values; the port pins follow
    write_reg(3, [0xF0])
    assert dev.cfg == 0xF0
    write_reg(1, [0xA5])
    assert dev.out == 0xA5
    assert read_reg(3) == [0xF0]
    assert read_reg(1) == [0xA5]
    # 3. input register: low nibble reflects the driven outputs, high nibble the external levels
    dev.ext = 0x90
    got = read_reg(0)
    assert got == [(0x05 | 0x90)], got
    # 4. polarity inversion of the input register
    write_reg(2, [0xFF])
    got = read_reg(0)
    assert got == [(0x05 | 0x90) ^ 0xFF], got
    assert read_reg(2) == [0xFF]
    write_reg(2, [0x0F])
    assert read_reg(0) == [(0x95 ^ 0x0F)]
    # 5. multi-byte write to one register (no auto-increment: every byte lands in the same register), then multi-byte read
    write_reg(1, [0x3C, 0xC3, 0x5A])
    assert dev.out == 0x5A and dev.log[-3:] == [(1, 0x3C), (1, 0xC3), (1, 0x5A)]
    dev.ext = 0x00
    got = read_reg(0, n=3)
    assert got == [((0x0A) ^ 0x0F)] * 3, got
    # 6. pointer-only write (select register 2, no data), then a normal operation
    cmd(S)
    assert cmd(W, dev.addr << 1) == 0
    assert cmd(W, 2) == 0
    cmd(P)
    expect_i2c.extend(["Write", "Address write: %02X" % dev.addr, "Data write: 02"])
    expect_tca.append(REGNAME[2])
    # 7. write to the register 0 (read-only): acknowledged, ignored by the part, decoded as "State of inputs"
    write_reg(0, [0x77])
    assert dev.out == 0x5A and dev.cfg == 0xF0
    # 8. all pins output low / all inputs
    write_reg(3, [0x00])
    write_reg(1, [0x00])
    assert read_reg(0) == [0x0F]                      # pins low, polarity 0F inverts them
    write_reg(2, [0x00])
    write_reg(3, [0xFF])
    # 9. an address that is not on the bus (0x48): nobody acknowledges; sigrok warns
    cmd(S)
    assert cmd(W, 0x48 << 1) == 1, "wrong address was acknowledged"
    cmd(P)
    expect_i2c.extend(["Write", "Address write: 48"])
    expect_tca.append("Warning: I²C slave 0x48 not a TCA6408A compatible chip.")   # a foreign first address: the decoder warns and goes idle
    # 10. a good write address, then a repeated START and a foreign read address: the decoder warns again
    cmd(S)
    assert cmd(W, dev.addr << 1) == 0
    cmd(S)
    assert cmd(W, (0x48 << 1) | 1) == 1
    cmd(P)
    expect_i2c.extend(["Write", "Address write: %02X" % dev.addr, "Read", "Address read: 48"])
    expect_tca.append("Warning: I²C slave 0x48 not a TCA6408A compatible chip.")
    # 11. the part strapped to its second address (ADDR pin high): 0x21
    dev.addr = 0x21
    write_reg(3, [0x0F])
    write_reg(1, [0x69])
    dev.ext = 0xC0
    got = read_reg(0)
    # pins 0..3 are inputs (external C), pins 4..7 are outputs (from 0x69): 0x60 | 0x0 ; the model computes it independently here
    assert got == [(0x69 & 0xF0) | (0xC0 & 0x0F)] == [0x60], got
    assert dev.cfg == 0x0F and dev.out == 0x69
    b.run(400)

    chans = [("bus", SCL - 8), ("bus", SDA - 8)]
    lines = b.decode(chans, "i2c:scl=0:sda=1", "i2c=address-write:address-read:data-write:data-read", RATE)
    got_i2c = [l.split(": ", 1)[1] for l in lines]
    assert got_i2c == expect_i2c, "i2c layer\n expected %s\n decoded  %s" % (expect_i2c, got_i2c)
    print("i2c layer: %d bytes decoded as sent" % len(got_i2c))

    lines = b.decode(chans, "i2c:scl=0:sda=1,tca6408a", "tca6408a=register:value:warnings", RATE)
    got = [l.split(": ", 1)[1] for l in lines]
    assert got == expect_tca, "tca6408a layer\n expected %s\n decoded  %s" % (expect_tca, got)
    print("tca6408a layer: %d annotations decoded as sent" % len(got))
    for g in got:
        print("   ", g)
    print("PASS")


if __name__ == "__main__":
    main()
