"""Avago ADNS-5020 optical mouse sensor, serial port master on the Pinwheel model, decoded by sigrok (spi -> adns5020).

Firmware: firmware.pws (new, one mailbox word = one complete two-byte register read or write, with the datasheet waits done by the chip).
Pins: SCLK = P1 (idle high), NCS = P3, SDIO = P8 (bidirectional: the chip switches its output enable off for the data phase of a read).
A sensor model (pin level, in this file) answers on SDIO: the register file, motion latching, reset, and the timing rules of the datasheet
(as remembered, see NOTES.md) which it asserts: tSRAD between address and data, NCS low after a write, NCS high between transactions, no contention.
Expected sigrok annotations are built here from what the host meant to do and what the sensor model returned, never from the firmware.

Run:  cd /srv/asic-comp/blind/adns5020 && SIGROK_PREFIX=/tmp/sigrok/root python3 check.py
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
from harness import Bench, step_defs  # noqa: E402

CLK_HZ = 60_000_000            # real time of the demo board: one clock = 1/60 us
TICK = int(os.environ.get("TICK", "40"))        # clocks per half SCLK period (750 kHz SCLK); the firmware is certified down to 34
us = lambda t: int(round(t * CLK_HZ / 1e6))     # microseconds -> clocks
# datasheet waits, in ticks (the firmware counts ticks; +1 tick of slack for the clock restart)
TSRAD_T, TSCW_T, GAP_T = 8, 40, 60
T_SRAD_MIN, T_SCW_MIN, T_SWW_MIN, T_SRR_MIN = us(4), us(20), us(30), us(4)

# ---- the sensor's register map (ADNS-5020 datasheet as remembered; the same names as the sigrok decoder's table)
REG = {"Product_ID": 0x00, "Revision_ID": 0x01, "Motion": 0x02, "Delta_X": 0x03, "Delta_Y": 0x04, "SQUAL": 0x05,
       "Shutter_Upper": 0x06, "Shutter_Lower": 0x07, "Maximum_Pixel": 0x08, "Pixel_Sum": 0x09, "Minimum_Pixel": 0x0A,
       "Pixel_Grab": 0x0B, "Mouse_Control": 0x0D, "Chip_Reset": 0x3A, "Inv_Rev_ID": 0x3F}
NAME = {v: k for k, v in REG.items()}
PRODUCT_ID, REV_ID = 0x12, 0x01


class Adns5020:
    """Sensor at pin level. SCLK = chip P1, NCS = chip P3, SDIO = bidirectional P8 (wired line: chip when its OE is on, sensor when it drives,
    otherwise a pull-up). SPI mode 3: the sensor samples on rising SCLK, changes its output on falling SCLK."""

    def __init__(self):
        self.reset()
        self.sclk = self.ncs = 1
        self.dev = None            # None = released, 0/1 = driving
        self.nbits = 0
        self.phase = "idle"
        self.cmd = self.sh = 0
        self.log = []              # (kind, reg, value) as the sensor understood it
        self.violations = []
        self.pending_dx = self.pending_dy = 0
        self.t_ncs_fall = self.t_ncs_rise = None
        self.last_kind = None
        self.t_last_rise = 0
        self.out_val = 0
        self.rd_bits = 0
        self.prev_bus = 1
        self.active = False

    def reset(self):
        self.regs = {0x00: PRODUCT_ID, 0x01: REV_ID, 0x02: 0x00, 0x03: 0, 0x04: 0, 0x05: 0x50, 0x06: 0x00, 0x07: 0x20,
                     0x08: 0xC0, 0x09: 0x7B, 0x0A: 0x10, 0x0B: 0x55, 0x0D: 0x00}
        self.lat_dx = self.lat_dy = 0
        self.motion_flag = False

    def move(self, dx, dy):
        """The mouse moved: counters accumulate until the Motion register is read."""
        self.pending_dx += dx
        self.pending_dy += dy
        self.motion_flag = self.motion_flag or bool(dx or dy)
        self.regs[0x05] = 0x50 + (abs(dx) + abs(dy)) % 16     # SQUAL varies with the surface: any number

    def read_value(self, a):
        if a == 0x02:                                         # Motion: bit 7 = motion since last read; reading latches the deltas
            v = 0x80 if self.motion_flag else 0
            self.lat_dx, self.lat_dy = self.pending_dx & 0xFF, self.pending_dy & 0xFF
            self.pending_dx = self.pending_dy = 0
            self.motion_flag = False
            self.regs[0x03], self.regs[0x04] = self.lat_dx, self.lat_dy
            return v
        if a == 0x3F:
            return (~REV_ID) & 0xFF
        return self.regs.get(a, 0)

    def write_value(self, a, v):
        if a == 0x3A:
            if v == 0x5A:
                self.reset()
            return
        if a == 0x0D:
            self.regs[a] = v

    def __call__(self, b, cyc):
        sclk, ncs = b.out(1), b.out(3)
        if not self.active:                                   # the pins are low until the firmware has set them idle
            self.active = sclk == 1 and ncs == 1
            self.sclk = self.ncs = 1
            self.t_ncs_rise = None
            b.set_pin(8, 1)
            return
        chip = b.out(8) if b.oe(8) else None
        if chip is not None and self.dev is not None:
            self.violations.append("SDIO contention at clock %d" % cyc)
        bus = chip if chip is not None else (self.dev if self.dev is not None else 1)
        b.set_pin(8, bus)
        if ncs != self.ncs:
            if not ncs:                                       # NCS falls: new transaction
                if self.t_ncs_rise is not None:
                    gap = cyc - self.t_ncs_rise
                    need = T_SWW_MIN if self.last_kind == "w" else T_SRR_MIN
                    if gap < need:
                        self.violations.append("NCS high only %d clocks after a %s (need %d)" % (gap, self.last_kind, need))
                self.phase, self.nbits, self.sh, self.dev = "cmd", 0, 0, None
            else:                                             # NCS rises: transaction ends
                if self.phase == "wdone":
                    if cyc - self.t_last_rise < T_SCW_MIN:
                        self.violations.append("NCS rose %d clocks after the last SCLK rise of a write (need %d)" % (cyc - self.t_last_rise, T_SCW_MIN))
                    self.last_kind = "w"
                elif self.phase == "rdone":
                    self.last_kind = "r"
                else:
                    self.violations.append("NCS rose in phase %s after %d bits" % (self.phase, self.nbits))
                self.dev = None
                self.phase = "idle"
                self.t_ncs_rise = cyc
            self.ncs = ncs
        if sclk != self.sclk and not ncs:
            if sclk:                                          # rising: sample / bit is out
                self.t_last_rise = cyc
                if self.phase == "cmd":
                    self.sh = (self.sh << 1) | bus
                    self.nbits += 1
                    if self.nbits == 8:
                        self.cmd, self.sh, self.nbits = self.sh, 0, 0
                        if self.cmd & 0x80:
                            self.phase = "wdata"
                        else:
                            self.phase = "rdwait"
                            self.t_addr = cyc
                            self.out_val = self.read_value(self.cmd & 0x7F)
                            self.rd_bits = 0
                elif self.phase == "wdata":
                    self.sh = (self.sh << 1) | bus
                    self.nbits += 1
                    if self.nbits == 8:
                        self.log.append(("w", self.cmd & 0x7F, self.sh))
                        self.write_value(self.cmd & 0x7F, self.sh)
                        self.phase = "wdone"
                elif self.phase == "rdata":
                    if self.rd_bits == 8:
                        self.log.append(("r", self.cmd & 0x7F, self.out_val))
                        self.phase = "rdone"
                elif self.phase in ("rdwait",):
                    self.violations.append("SCLK rose during the read wait")
            else:                                             # falling: the sensor changes its output
                if self.phase in ("rdwait", "rdata"):
                    if self.phase == "rdwait":
                        if cyc - self.t_addr < T_SRAD_MIN:
                            self.violations.append("first data SCLK fall %d clocks after the address byte (tSRAD needs %d)" % (cyc - self.t_addr, T_SRAD_MIN))
                        self.phase = "rdata"
                    if self.rd_bits < 8:
                        self.dev = (self.out_val >> (7 - self.rd_bits)) & 1
                        self.rd_bits += 1
                elif self.phase == "rdone":
                    pass
        self.sclk = sclk


def main():
    b = Bench()
    dev = Adns5020()
    b.chip.hooks.append(lambda chip: dev(b, chip.cycle))
    src = open(os.path.join(HERE, "firmware.pws")).read()
    b.load(0, src, {**step_defs(TICK), "TSRAD": TSRAD_T, "TSCW": TSCW_T, "GAP": GAP_T})
    b.start(0b0001)
    b.run(400)

    ops = []          # (kind, reg, value written / value the sensor returned, what the chip answered)

    def xact(kind, reg, data=0):
        word = ((0x80 if kind == "w" else 0) | reg) << 8 | (data if kind == "w" else 0)
        b.send(0, word)
        for _ in range(60):
            b.run(500)
            if b.stat() & 0x1000:
                break
        got = b.recv(0)
        ops.append((kind, reg, data if kind == "w" else got))
        return got

    def rd(name):
        return xact("r", REG[name] if isinstance(name, str) else name)

    def wr(name, v):
        return xact("w", REG[name] if isinstance(name, str) else name, v)

    # ---- the session
    assert rd("Product_ID") == PRODUCT_ID
    assert rd("Revision_ID") == REV_ID
    assert rd("Inv_Rev_ID") == (~REV_ID) & 0xFF
    assert wr("Mouse_Control", 0x00) == 0
    assert rd("Mouse_Control") == 0x00
    assert wr("Mouse_Control", 0xA5) == 0
    assert rd("Mouse_Control") == 0xA5
    dev.move(+5, -3)                                       # the mouse moves: Motion bit 7, then the deltas
    assert rd("Motion") == 0x80
    assert rd("Delta_X") == 5
    assert rd("Delta_Y") == (-3) & 0xFF
    assert rd("SQUAL") == dev.regs[0x05]
    assert rd("Motion") == 0x00                            # nothing moved since
    dev.move(-100, +127)
    assert rd("Motion") == 0x80
    assert rd("Delta_X") == (-100) & 0xFF
    assert rd("Delta_Y") == 127
    assert rd("Shutter_Upper") == 0x00 and rd("Shutter_Lower") == 0x20
    assert rd("Pixel_Grab") == 0x55
    assert rd("Maximum_Pixel") == 0xC0 and rd("Pixel_Sum") == 0x7B and rd("Minimum_Pixel") == 0x10
    assert wr("Chip_Reset", 0x5A) == 0                     # the sensor resets: Mouse_Control back to its default
    assert rd("Mouse_Control") == 0x00
    assert wr(0x70, 0xFF) == 0                             # an unknown register address, the decoder says "Unknown"
    assert rd(0x0C) == 0x00                                # a reserved one
    assert wr("Mouse_Control", 0x5A) == 0
    assert rd("Mouse_Control") == 0x5A

    # ---- what the sensor saw on the pins, from the pins
    assert not dev.violations, dev.violations
    host_log = [(k, r, v) for k, r, v in ops]
    assert dev.log == host_log, next(((i, a, c) for i, (a, c) in enumerate(zip(dev.log, host_log)) if a != c), (len(dev.log), len(host_log)))

    # ---- sigrok: spi (mode 3) stacked with adns5020. SDIO is wired to both MOSI and MISO.
    sdio = ("bus", 0)
    ch = [("uo", 1), ("uo", 3), sdio, sdio]               # SCLK, NCS, MOSI, MISO
    spec = "spi:clk=0:cs=1:mosi=2:miso=3:cpol=1:cpha=1:cs_polarity=active-low,adns5020"
    lines = b.decode(ch, spec, "adns5020", rate=CLK_HZ)
    got = [l.split(": ", 1)[1] if ": " in l else l for l in lines]
    if os.environ.get("PROBE"):
        print("\n".join(got))
    expect = []
    for k, r, v in ops:
        name = NAME.get(r, ("Reserved %#x" % r) if r <= 0x63 else "Unknown")
        expect.append(("%s: %#x" % (name, v)) if k == "w" else ("%s: %d" % (name, v)))
    if os.environ.get("MUTATE"):
        expect[3] = "Mouse_Control: 0x1"
    assert not [g for g in got if "isplaced" in g or "arning" in g], got
    assert got == expect, next(((i, g, e) for i, (g, e) in enumerate(zip(got, expect)) if g != e), (len(got), len(expect)))
    # named facts that do not go through the log machinery
    for must in ("Product_ID: 18", "Revision_ID: 1", "Inv_Rev_ID: 254", "Mouse_Control: 0xa5", "Motion: 128", "Delta_X: 5", "Delta_Y: 253",
                 "Delta_X: 156", "Delta_Y: 127", "Chip_Reset: 0x5a", "Unknown: 0xff", "Reserved 0xc: 0"):
        assert must in got, (must, got)
    assert len(got) == len(ops) == 27, (len(got), len(ops))
    print("%d register accesses decoded by sigrok adns5020 exactly as sent (%d reads, %d writes)" % (
        len(got), sum(1 for o in ops if o[0] == "r"), sum(1 for o in ops if o[0] == "w")))
    print("PASS")


if __name__ == "__main__":
    main()
