"""NXP PCF8563 / Epson RTC-8564 real-time clock on Pinwheel, decoded by sigrok `rtc8564` stacked on `i2c`.

No new firmware: the unchanged programs/i2c_master.pws (mailbox commands 1 START, 2 WRITE, 3 READ+ACK, 4 READ+NACK, 5 STOP)
runs on thread 3, SCL = P8, SDA = P9 (open drain). The RTC register transactions (write: START, 0xA2, register pointer,
data bytes, STOP; read: START, 0xA2, pointer, repeated START, 0xA3, data bytes, STOP) are sequenced from the host, one
mailbox word per bus event. A Python PCF8563 model sits on the bus in a per-clock hook (wired AND of chip and device pulls) so
reads return what the model holds. Expected values are computed here from the intended operations, never in the firmware.

Run:  cd /srv/asic-comp/blind/rtc8564 && SIGROK_PREFIX=/tmp/sigrok/root python3 check.py
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
from harness import Bench, step_defs, ROOT  # noqa: E402

ADDR7 = 0x51            # PCF8563 / RTC-8564: write 0xA2, read 0xA3
SCL, SDA = 8, 9
S, W, RA, RN, P = 1, 2, 3, 4, 5
TICK = 125              # clocks per quarter SCL period -> 120 kHz at 60 MHz
RATE = 60_000_000

# per-register mask of the bits that exist in the part (unused bits read 0 on the PCF8563)
MASK = [0xA8, 0x1F, 0xFF, 0x7F, 0x3F, 0x3F, 0x07, 0x9F, 0xFF, 0xFF, 0xBF, 0xBF, 0x87, 0x83, 0x83, 0xFF]


def bcd(n):
    return ((n // 10) << 4) | (n % 10)


class Pcf8563:
    """Register file of 16 bytes with an auto-incrementing pointer (wraps 0x0F -> 0x00). Power-up: VL (reg 2 bit 7) set,
    everything else 0. The clock is frozen (no time passes between a write and a read back)."""

    def __init__(self):
        self.regs = [0] * 16
        self.regs[2] = 0x80
        self.ptr = 0
        self.dev_low = 0
        self.scl_p = self.sda_p = 1
        self.state, self.cnt, self.sh, self.rw = "idle", 0, 0, 0
        self.tx = 0
        self.master_ack = False
        self.log = []                          # ("W", reg, value) for every register write

    def _store(self, v):
        r = self.ptr
        self.regs[r] = v & MASK[r]
        self.log.append(("W", r, v & MASK[r]))
        self.ptr = (self.ptr + 1) & 0x0F

    def __call__(self, bench, cycle):
        scl = 0 if (bench.oe(SCL) and not bench.out(SCL)) else 1
        chip_sda_low = bool(bench.oe(SDA)) and not bench.out(SDA)
        sda = 0 if (chip_sda_low or self.dev_low) else 1
        sp, dp = self.scl_p, self.sda_p
        if scl and sp and dp != sda:                      # SDA moves while SCL is high
            if not sda:                                   # START or repeated START
                self.state, self.cnt, self.sh, self.dev_low = "addr", 0, 0, 0
            else:                                         # STOP
                self.state, self.dev_low = "idle", 0
        elif scl and not sp:                              # rising SCL
            if self.cnt < 8:
                if self.state in ("addr", "ptr", "wdata"):
                    self.sh = ((self.sh << 1) | sda) & 0xFF
                self.cnt += 1
            elif self.cnt == 8:
                self.master_ack = (sda == 0)
                self.cnt = 9
        elif sp and not scl:                              # falling SCL
            if self.cnt == 8 and self.state in ("addr", "ptr", "wdata"):
                ok = True
                if self.state == "addr":
                    self.rw = self.sh & 1
                    ok = (self.sh >> 1) == ADDR7
                elif self.state == "ptr":
                    self.ptr = self.sh & 0x0F
                else:
                    self._store(self.sh)
                self.dev_low = 1 if ok else 0
                if not ok:
                    self.state = "idle"
            elif self.cnt == 8:                           # read: release for the master's ACK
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
        self.tx = self.regs[self.ptr]
        self.ptr = (self.ptr + 1) & 0x0F
        self.dev_low = 0 if (self.tx >> 7) & 1 else 1


def main():
    b = Bench()
    b.own_pins({SCL: 3, SDA: 3})
    b.load(3, open(os.path.join(ROOT, "programs", "i2c_master.pws")).read(), step_defs(TICK))
    dev = Pcf8563()
    b.start(0b1000)
    b.chip.set_pin(SCL, 1)
    b.chip.set_pin(SDA, 1)
    b.chip.hooks.append(lambda chip: dev(b, chip.cycle))
    b.run(300)

    def cmd(c, d=0):
        b.send(3, (c << 8) | d)
        return b.recv(3, limit=4000)

    # ---- what we expect sigrok to decode, built from the intended operations
    exp_i2c = []                 # i2c layer: address/data annotations
    exp_regs = []                # rtc8564 layer: "Write register NN: VV" / "Read register NN: VV"
    exp_dt = []                  # rtc8564 layer: "Write date/time: ..." / "Read date/time: ..."
    exp_bits = []                # rtc8564 layer: decoded fields per register (second/minute/.../VL/century)
    seen = {"d": -1, "mo": -1, "y": -1, "h": -1, "mi": -1, "s": -1}   # the decoder keeps the last value of each field

    def fields(reg, v, out):
        """Field annotations the decoder prints for a register byte (in its order)."""
        if reg == 2:
            out.append("Voltage low: %d" % (v >> 7))
            seen["s"] = (v & 0x7F) // 16 * 10 + (v & 0x0F)
            out.append("Second: %d" % seen["s"])
        elif reg == 3:
            out.append("Reserved bit")
            seen["mi"] = (v & 0x7F) // 16 * 10 + (v & 0x0F)
            out.append("Minute: %d" % seen["mi"])
        elif reg == 4:
            out.extend(["Reserved bit"] * 2)
            seen["h"] = (v & 0x3F) // 16 * 10 + (v & 0x0F)
            out.append("Hour: %d" % seen["h"])
        elif reg == 5:
            out.extend(["Reserved bit"] * 2)
            seen["d"] = (v & 0x3F) // 16 * 10 + (v & 0x0F)
            out.append("Day: %d" % seen["d"])
        elif reg == 6:
            out.extend(["Reserved bit"] * 5)
            out.append("Weekday: %d" % (v & 7))
        elif reg == 7:
            out.append("Century bit: %d" % (v >> 7))
            out.extend(["Reserved bit"] * 2)
            seen["mo"] = (v & 0x1F) // 16 * 10 + (v & 0x0F)
            out.append("Month: %d" % seen["mo"])
        elif reg == 8:
            seen["y"] = v // 16 * 10 + (v & 0x0F)
            out.append("Year: %d" % seen["y"])

    def dt_text():
        return "%02d.%02d.%02d %02d:%02d:%02d" % (seen["d"], seen["mo"], seen["y"], seen["h"], seen["mi"], seen["s"])

    def write_regs(first, vals):
        """START, 0xA2, pointer, data bytes..., STOP."""
        cmd(S)
        assert cmd(W, ADDR7 << 1) == 0
        assert cmd(W, first) == 0
        exp_i2c.extend(["Write", "Address write: %02X" % ADDR7, "Data write: %02X" % first])
        for i, v in enumerate(vals):
            assert cmd(W, v) == 0
            exp_i2c.append("Data write: %02X" % v)
            exp_regs.append("Write register %02X: %02X" % (first + i, v))
            fields(first + i, v, exp_bits)
        cmd(P)
        exp_dt.append("Write date/time: " + dt_text())

    def read_regs(first, n):
        """START, 0xA2, pointer, repeated START, 0xA3, n data bytes (last NACK), STOP."""
        cmd(S)
        assert cmd(W, ADDR7 << 1) == 0
        assert cmd(W, first) == 0
        cmd(S)
        assert cmd(W, (ADDR7 << 1) | 1) == 0
        got = [cmd(RA) for _ in range(n - 1)] + [cmd(RN)]
        cmd(P)
        exp_i2c.extend(["Write", "Address write: %02X" % ADDR7, "Data write: %02X" % first,
                        "Read", "Address read: %02X" % ADDR7] + ["Data read: %02X" % v for v in got])
        for i, v in enumerate(got):
            exp_regs.append("Read register %02X: %02X" % (first + i, v))
            fields(first + i, v, exp_bits)
        exp_dt.append("Read date/time: " + dt_text())
        return got

    # 1. power-up state: VL=1 in the seconds register (oscillator stop / low voltage flag), read regs 2..8
    got = read_regs(0x02, 7)
    assert got == [0x80, 0, 0, 0, 0, 0, 0], got

    # 2. set the clock: 31.12.26 23:59:30, Thursday (4), century bit 0; control regs 0 and 1 first (9 bytes from reg 0)
    t1 = [0x00, 0x00, bcd(30), bcd(59), bcd(23), bcd(31), 4, bcd(12), bcd(26)]
    write_regs(0x00, t1)
    assert dev.regs[:9] == t1 and dev.regs[2] & 0x80 == 0
    # 3. read it back: regs 2..8 in one burst
    assert read_regs(0x02, 7) == t1[2:]

    # 4. a second payload: 29.02.99 08:05:07, Monday (1), century bit 1 (2000s flag) -- partial write of regs 2..8 only
    t2 = [bcd(7), bcd(5), bcd(8), bcd(29), 1, 0x80 | bcd(2), bcd(99)]
    write_regs(0x02, t2)
    assert dev.regs[2:9] == t2
    # 5. single-register reads (pointer set, repeated start, one byte): minutes, month/century, years
    assert read_regs(0x03, 1) == [bcd(5)]
    assert read_regs(0x07, 1) == [0x80 | bcd(2)]
    assert read_regs(0x08, 2)[0] == bcd(99)        # reads past the years register into the alarm minute (reg 9 = 0)

    # 6. alarm / timer registers are plain register writes the decoder does not interpret: alarm 06:30 (regs 9, 10)
    write_regs(0x09, [0x80 | bcd(30), bcd(6)])
    assert dev.regs[9:11] == [0x80 | bcd(30), bcd(6)]
    # 7. control register 2 (alarm interrupt enable + alarm flag clear): reg 1 = 0x02
    write_regs(0x01, [0x02])
    assert dev.regs[1] == 0x02
    # 8. a final full re-read of the time, regs 2..8
    assert read_regs(0x02, 7) == t2
    b.run(400)

    chans = [("bus", SCL - 8), ("bus", SDA - 8)]
    lines = b.decode(chans, "i2c:scl=0:sda=1", "i2c=address-write:address-read:data-write:data-read", RATE)
    got_i2c = [l.split(": ", 1)[1] for l in lines]
    assert got_i2c == exp_i2c, "i2c layer\n expected %s\n decoded  %s" % (exp_i2c, got_i2c)
    print("i2c layer: %d annotations decoded as sent" % len(got_i2c))

    spec = "i2c:scl=0:sda=1,rtc8564"
    lines = b.decode(chans, spec, "rtc8564=read:write:reg-read:reg-write", RATE)
    got = [l.split(": ", 1)[1] for l in lines]
    got_regs = [g for g in got if g.startswith(("Write register", "Read register"))]
    got_dt = [g for g in got if g.startswith(("Write date/time", "Read date/time"))]
    assert got_regs == exp_regs, "register layer\n expected %s\n decoded  %s" % (exp_regs, got_regs)
    assert got_dt == exp_dt, "date/time layer\n expected %s\n decoded  %s" % (exp_dt, got_dt)
    print("rtc8564 register layer: %d register accesses, %d date/time summaries decoded as sent" % (len(got_regs), len(got_dt)))
    for g in got_dt:
        print("   ", g)

    # field decode (seconds with VL, minutes, hours, days, weekday, months with century bit, years)
    lines = b.decode(chans, spec, "rtc8564=bit-reserved:bit-vl:bit-century:reg-0x02:reg-0x03:reg-0x04:reg-0x05:reg-0x06:"
                     "reg-0x07:reg-0x08", RATE)
    got_bits = [l.split(": ", 1)[1] for l in lines]
    assert got_bits == exp_bits, "field layer\n expected %s\n decoded  %s" % (exp_bits, got_bits)
    print("rtc8564 field layer: %d field annotations decoded as sent" % len(got_bits))

    # control register 2 annotation (multi-line text): written value 0x02 -> AIE = 1, everything else 0
    lines = b.decode(chans, spec, "rtc8564=reg-0x01", RATE)
    text = "\n".join(lines)
    for want in ("TI/TP = 0", "AF = 0", "TF = 0", "AIE = 1: INT# pin output enabled", "TIE = 0"):
        assert want in text, (want, text)
    # (the first write of reg 1 in step 2 wrote 0x00, so the AIE=1 line must come exactly once)
    assert text.count("AIE = 1") == 1 and text.count("AIE = 0") == 1, text
    print("rtc8564 control register 2 decoded (AIE=0 then AIE=1)")
    print("PASS")


if __name__ == "__main__":
    main()
