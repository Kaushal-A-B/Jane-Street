"""Xicor X2444M/P serial nonvolatile SRAM on the Pinwheel model, decoded by sigrok (spi, then x2444m).

Firmware: programs/spi_host.pws, reused UNCHANGED (no firmware.pws). Mailbox commands: 0 = mode (data 4 = mode 0, chip select active
HIGH, which is what the X2444 CE pin needs), 1 = CE asserted, 2 = shift one byte (returns the byte seen on DO), 3 = CE released.
Pins: SK = P1 (chip out), DI = P2 (chip out), CE = P3 (chip out, active high), DO = input P1 (the model drives it).

The X2444 instruction layer lives here on the host: one 8-bit instruction  1 A3 A2 A1 A0 o2 o1 o0, optionally followed by 16 data bits
(WRITE: host to chip; READ: chip to host), all MSB first, all inside one CE pulse:
    WRDS 0x80, STO 0x81, SLEEP 0x82, WRITE 0x83|a<<3 (+16 bits), WREN 0x84, RCL 0x85, READ 0x86|a<<3 (16 bits come back).
A model of the device (16 x 16 bit RAM, 16 x 16 bit EEPROM shadow, write-enable latch, power-up recall, STO/RCL, SLEEP) answers on DO.
Expected sigrok annotations are built here from what the host meant to send and what the model returned, never from the firmware.

Run:  cd /srv/asic-comp/blind/x2444m && SIGROK_PREFIX=/tmp/sigrok/root python3 check.py
Env:  HALF=<clocks per half SK period> (default 80), MUTATE=1 (put a wrong bit on the wire; the check must then fail), PROBE=1.
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
from harness import Bench, step_defs, ROOT  # noqa: E402

WRDS, STO, SLEEP, WRITE, WREN, RCL, READ = 0x80, 0x81, 0x82, 0x83, 0x84, 0x85, 0x86
NAME = {WRDS: "WRDS", STO: "STO", SLEEP: "SLEEP", WRITE: "WRITE", WREN: "WREN", RCL: "RCL", READ: "READ"}


class X2444:
    """Pin-level model. SK = chip out P1, DI = P2, CE = P3 (active high); drives DO on input pin P1.
    Bits are taken on the rising edge of SK, DO changes after the falling edge (so the first data bit is there before the
    9th rising edge)."""

    def __init__(self, eeprom):
        self.eeprom = list(eeprom)
        self.ram = list(eeprom)               # power-up recall
        self.wen = False                      # write latch is clear after power-up
        self.sleeping = False
        self.ops = []                         # (name, addr, data) as received on the pins
        self.ce_p = self.sk_p = 0
        self.nbits = 0
        self.sh = 0
        self.cmd = None
        self.dout = None                      # 16 bit word being shifted out
        self.stored = 0                       # number of STO operations that really stored
        self.blocked = 0                      # WRITE/STO refused because the latch was clear

    def __call__(self, bench, cycle):
        sk, di, ce = bench.out(1), bench.out(2), bench.out(3)
        if ce and not self.ce_p:
            self.nbits, self.sh, self.cmd, self.dout = 0, 0, None, None
            bench.set_pin(1, 0)
        if self.ce_p and not ce:                          # CE falls: the operation completes
            self.finish()
        if ce and sk != self.sk_p:
            if sk:                                        # rising: take DI
                self.sh = (self.sh << 1) | di
                self.nbits += 1
                if self.nbits == 8:
                    self.cmd, self.sh = self.sh, 0
                    if self.cmd & 0x87 in (READ, READ + 1):
                        self.dout = self.ram[(self.cmd >> 3) & 15]
                        if self.sleeping:
                            self.sleeping = False
            else:                                         # falling: present the next DO bit
                if self.dout is not None and self.nbits >= 8:
                    k = self.nbits - 8                    # data bits already clocked out
                    bench.set_pin(1, (self.dout >> (15 - k)) & 1 if k < 16 else 0)
        self.ce_p, self.sk_p = ce, sk

    def finish(self):
        c = self.cmd
        if c is None:
            return
        op, a = c & 0x87, (c >> 3) & 15
        if op == WRITE and self.nbits == 24:
            self.ops.append(("WRITE", a, self.sh))
            if self.wen:
                self.ram[a] = self.sh
            else:
                self.blocked += 1
        elif op in (READ, READ + 1) and self.nbits == 24:
            self.ops.append(("READ", a, self.ram[a]))
        elif self.nbits == 8 and op in (WRDS, STO, SLEEP, WREN, RCL):
            self.ops.append((NAME[op], None, None))
            if op == WRDS:
                self.wen = False
            elif op == WREN:
                self.wen = True
            elif op == STO:
                if self.wen:
                    self.eeprom, self.stored = list(self.ram), self.stored + 1
                else:
                    self.blocked += 1
            elif op == RCL:
                self.ram = list(self.eeprom)
            elif op == SLEEP:
                self.sleeping = True
        else:
            self.ops.append(("BAD", c, self.nbits))


class Host:
    def __init__(self, bench):
        self.b = bench
        self.log = []                  # expected sigrok annotations (decoder text), in order
        self.mutate = os.environ.get("MUTATE")

    def cmd(self, c, d=0):
        self.b.send(0, (c << 8) | d)
        for _ in range(400):
            self.b.run(40)
            if self.b.stat() & 0x1000:
                return self.b.recv(0)
        raise AssertionError("firmware did not reply")

    def txn(self, byte_list):
        """CE high, the bytes, CE low. Returns the bytes seen on DO."""
        self.cmd(1)
        got = [self.cmd(2, x) for x in byte_list]
        self.cmd(3)
        return got

    def simple(self, op):
        self.txn([op])
        self.log.append(NAME[op])

    def write(self, a, v):
        wire = v ^ (1 if self.mutate and v == 0xA55A else 0)           # MUTATE: one wrong bit on the wire only
        self.txn([WRITE | (a << 3), wire >> 8, wire & 255])
        self.log.append("WRITE: 0x%x => 0x%4.4x" % (a, v))

    def read(self, a):
        r = self.txn([READ | (a << 3), 0, 0])
        v = (r[1] << 8) | r[2]
        self.log.append("READ: 0x%x => 0x%4.4x" % (a, v))
        return v


EEPROM0 = [0x0000, 0xFFFF, 0x1234, 0x5678, 0x9ABC, 0xDEF0, 0x0F0F, 0xF0F0, 0x8001, 0x7FFE, 0xAAAA, 0x5555, 0x0001, 0x8000, 0x3C3C, 0xC3C3]
SWEEP = [(0x9E37 * (i + 1) ^ (i * 0x0111)) & 0xFFFF for i in range(16)]
HALF = int(os.environ.get("HALF", "80"))


def main():
    b = Bench()
    b.own_pins({1: 0, 2: 0, 3: 0})
    defs = step_defs(HALF)
    defs["MISOPIN"] = 1
    b.load(0, open(os.path.join(ROOT, "programs", "spi_host.pws")).read(), defs)
    b.start(0b0001)
    b.run(300)
    dev = X2444(EEPROM0)
    b.chip.hooks.append(lambda chip: dev(b, chip.cycle))      # the model sees every clock, also during host frames
    h = Host(b)
    h.cmd(0, 0x04)                                            # mode 0, chip select (CE) active high

    # 1. power-up: RAM was recalled from the EEPROM, write latch is clear
    assert h.read(0) == EEPROM0[0] and h.read(1) == 0xFFFF and h.read(15) == 0xC3C3 and h.read(2) == 0x1234
    # 2. WRITE with the latch clear is refused
    h.write(3, 0xBEEF)
    assert h.read(3) == EEPROM0[3] and dev.blocked == 1
    # 3. WREN, then WRITE, read back (several values, several addresses)
    h.simple(WREN)
    for a, v in ((3, 0xA55A), (0, 0x0001), (15, 0x8000), (7, 0xFFFF)):
        h.write(a, v)
    for a, v in ((3, 0xA55A), (0, 0x0001), (15, 0x8000), (7, 0xFFFF), (4, EEPROM0[4])):
        assert h.read(a) == v, (a, v)
    # 4. WRDS closes the latch again
    h.simple(WRDS)
    h.write(7, 0x0000)
    assert h.read(7) == 0xFFFF and dev.blocked == 2
    # 5. STO / RCL: RAM -> EEPROM, scribble on the RAM, recall
    h.simple(WREN)
    h.write(9, 0x1234)
    h.simple(STO)
    assert dev.eeprom[9] == 0x1234 and dev.stored == 1
    h.write(9, 0xFFFF)
    assert h.read(9) == 0xFFFF
    h.simple(RCL)
    assert h.read(9) == 0x1234 and h.read(3) == 0xA55A      # word 3 was stored too (STO copies the whole array)
    # 6. a full sweep of all 16 words, written and read back
    for a in range(16):
        h.write(a, SWEEP[a])
    for a in reversed(range(16)):
        assert h.read(a) == SWEEP[a], a
    # 7. SLEEP, and a command after it
    h.simple(SLEEP)
    assert h.read(5) == SWEEP[5]
    h.simple(WRDS)
    assert b.stat() & 0xF0 == 0, "late flag set"
    print(f"firmware ran {b.cycle} clocks, {len(h.log)} decoder annotations expected")

    # the model saw exactly the intended operations on the pins (instruction by instruction, with data)
    exp_ops = []
    for t in h.log:
        if ":" in t:
            n, rest = t.split(": ")
            a, v = rest.split(" => ")
            exp_ops.append((n, int(a, 16), int(v, 16)))
        else:
            exp_ops.append((t, None, None))
    assert dev.ops == exp_ops, next(((i, g, e) for i, (g, e) in enumerate(zip(dev.ops, exp_ops)) if g != e), (len(dev.ops), len(exp_ops)))
    assert dev.ram == SWEEP and dev.eeprom[9] == 0x1234 and dev.eeprom[0] == 0x0001 and dev.eeprom[1] == EEPROM0[1]

    # ---- sigrok: SPI decoder stacked with x2444m
    ch = [("uo", 1), ("uo", 2), ("ui", 1), ("uo", 3)]       # SK, DI, DO, CE
    spec = "spi:clk=0:mosi=1:miso=2:cs=3:cpol=0:cpha=0:cs_polarity=active-high,x2444m"
    lines = b.decode(ch, spec, "x2444m", rate=60_000_000)
    got = [l.split(": ", 1)[1] if ": " in l else l for l in lines]
    if os.environ.get("PROBE"):
        print("\n".join(got))
    bad = [g for g in got if "arning" in g or "rror" in g or "Traceback" in g]
    assert not bad, bad
    assert got == h.log, next(((i, g, e) for i, (g, e) in enumerate(zip(got, h.log)) if g != e), (len(got), len(h.log)))
    # named facts, independent of the log machinery
    for t in ("WRITE: 0x3 => 0xa55a", "WRITE: 0xf => 0x8000", "READ: 0x7 => 0xffff", "READ: 0x9 => 0x1234", "WREN", "WRDS", "STO",
              "RCL", "SLEEP", "READ: 0x2 => 0x1234", "WRITE: 0x3 => 0xbeef"):
        assert t in got, t
    for a in range(16):
        assert "WRITE: 0x%x => 0x%4.4x" % (a, SWEEP[a]) in got and "READ: 0x%x => 0x%4.4x" % (a, SWEEP[a]) in got
    print("PASS")


if __name__ == "__main__":
    main()
