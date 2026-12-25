"""Held-out check: Rotor speaks 1-Wire (reused programs/onewire_master.pws, unchanged) to a Python model of a
DS2432 / DS2433 EEPROM, and sigrok's onewire_link -> onewire_network -> ds243x stack must decode exactly the
traffic that the check script commanded.  Run: cd work && SIGROK_PREFIX=/tmp/sigrok/root python3 check.py"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.join(HERE, "..")
sys.path.insert(0, os.path.join(ROOT, "blind"))
from harness import Bench, step_defs  # noqa: E402

N = int(os.environ.get("TICK", "64"))       # system clocks per 3 us tick
US = N / 3.0                                 # system clocks per microsecond
RATE = int(N / 3e-6)                         # sigrok sample rate (1 clock = 1 sample; 3 us = N samples). Rounded DOWN: the firmware's reset low is exactly 160 ticks = the 480 us minimum of the link decoder, so a rate rounded up can make it read 479.99 us ("Erroneous signal"); N=64 divides 2^24 so ticks are exact
PIN = 8                                      # P8 = uio[0], open drain


# ------------------------------------------------------------------ independent reference code (not from the decoder)
def crc8_dallas(bs):
    c = 0
    for b in bs:
        for _ in range(8):
            c = (c >> 1) ^ 0x8C if (c ^ b) & 1 else c >> 1
            b >>= 1
    return c


def crc16_inv(bs):
    c = 0
    for b in bs:
        for _ in range(8):
            c = (c >> 1) ^ 0xA001 if (c ^ b) & 1 else c >> 1
            b >>= 1
    return c ^ 0xFFFF


def make_rom(family, serial):
    r = [family] + list(serial)
    return r + [crc8_dallas(r)]


# ------------------------------------------------------------------ the 1-Wire slave model
class Eeprom:
    """DS2432/DS2433-like slave. It watches the wired-AND bus through the master's pin (output enable and level), and drives
    the line low for presence and for '0' bits of its own read slots. Protocol logic is a generator that asks for
    ('rx') a byte from the master or ('tx', byte) a byte to the master."""

    def __init__(self, rom):
        self.rom = rom
        self.mem = bytearray(0x100)
        self.present = True
        self.log = []                  # every byte the master wrote to it, per reset
        self.prev_low = False
        self.fall = 0
        self.low_from = self.low_until = -1
        self.gen = None
        self.req = None
        self.bits = []
        self.scratch = None            # (ta1, ta2, es, data)
        self.tx_done = False
        self.resets = 0

    # ---- protocol
    def proto(self):
        cur = []
        self.log.append(cur)

        def rx():
            v = yield ("rx",)
            cur.append(v)
            return v
        cmd = yield from rx()
        if cmd == 0x33:
            for x in self.rom:
                yield ("tx", x)
        elif cmd == 0xCC:
            pass
        elif cmd == 0x55:
            got = []
            for _ in range(8):
                got.append((yield from rx()))
            if got != self.rom:
                while True:
                    yield ("idle",)
        else:
            while True:
                yield ("idle",)
        fc = yield from rx()
        if fc == 0x0F:                                     # write scratchpad: TA1 TA2 8 data, then CRC16 to the master
            ta1 = yield from rx()
            ta2 = yield from rx()
            data = []
            for _ in range(8):
                data.append((yield from rx()))
            self.scratch = [ta1, ta2, 0x07, data]   # E/S: row aligned, whole 8 bytes, no flags
            crc = crc16_inv([0x0F, ta1, ta2] + data)
            yield ("tx", crc & 255)
            yield ("tx", crc >> 8)
        elif fc == 0xAA:                                   # read scratchpad: TA1 TA2 E/S 8 data CRC16
            ta1, ta2, es, data = self.scratch
            out = [ta1, ta2, es] + data
            for x in out:
                yield ("tx", x)
            crc = crc16_inv([0xAA] + out)
            yield ("tx", crc & 255)
            yield ("tx", crc >> 8)
        elif fc == 0x55:                                   # copy scratchpad: TA1 TA2 E/S, 20 byte MAC (accepted unchecked), AA
            ta1 = yield from rx()
            ta2 = yield from rx()
            es = yield from rx()
            for _ in range(20):
                yield from rx()
            a = ta1 | (ta2 << 8)
            for i, x in enumerate(self.scratch[3]):
                self.mem[(a + i) & 0xFF] = x
            while True:
                yield ("tx", 0xAA)
        elif fc == 0xF0:                                   # read memory
            ta1 = yield from rx()
            ta2 = yield from rx()
            a = ta1 | (ta2 << 8)
            while True:
                yield ("tx", self.mem[a & 0xFF])
                a += 1
        while True:
            yield ("idle",)

    def _next(self, send=None):
        try:
            self.req = self.gen.send(send)
        except StopIteration:
            self.req = ("idle",)
        self.bits = []
        if self.req[0] == "tx":
            self.bits = [(self.req[1] >> i) & 1 for i in range(8)]

    # ---- wire
    def __call__(self, b, cycle):
        ml = bool(b.oe(PIN)) and not b.out(PIN)           # master pulls the line low
        if ml and not self.prev_low:                       # falling edge by the master
            self.fall = cycle
            if self.req and self.req[0] == "tx" and self.bits:
                if self.bits.pop(0) == 0:                  # hold the line low through the master's sample point
                    self.low_from, self.low_until = cycle, cycle + int(40 * US)
                if not self.bits:
                    self.tx_done = True                    # last bit of this byte: ask the protocol for more after the slot
        if (not ml) and self.prev_low:                     # rising edge: a reset, or a master write slot
            d = (cycle - self.fall) / US
            if d >= 400:
                self.resets += 1
                if self.present:
                    self.gen = self.proto()
                    self.tx_done = False
                    self._next()
                    self.low_from = cycle + int(30 * US)   # presence pulse 30..130 us after the release
                    self.low_until = cycle + int(130 * US)
                else:
                    self.gen, self.req = None, None
            elif self.req and self.req[0] == "rx":
                self.bits.append(0 if d > 30 else 1)       # a long low is a 0, a short one a 1
                if len(self.bits) == 8:
                    self._next(sum(v << i for i, v in enumerate(self.bits)))
        self.prev_low = ml
        if self.tx_done and not ml and cycle > self.low_until + int(20 * US):
            self.tx_done = False
            self._next(None)
        dev_low = self.present and self.low_from <= cycle < self.low_until
        b.set_pin(PIN, 0 if (ml or dev_low) else 1)


# ------------------------------------------------------------------ host-side helpers
def cmd(b, c, data=0):
    b.send(0, (c << 8) | data)
    return b.recv(0, limit=4000)


def do_reset(b):
    return cmd(b, 1)


def wbyte(b, x):
    cmd(b, 2, x)


def rbyte(b):
    return cmd(b, 3)


def wbytes(b, xs):
    for x in xs:
        wbyte(b, x)


def rbytes(b, n):
    return [rbyte(b) for _ in range(n)]


# ------------------------------------------------------------------ the run
def main():
    b = Bench()
    b.own_pins({PIN: 0})
    src = open(os.path.join(ROOT, "programs", "onewire_master.pws")).read()
    b.load(0, src, step_defs(N))
    b.set_pin(PIN, 1)

    rom33 = make_rom(0x23, [0x11, 0x22, 0x33, 0x44, 0x55, 0x66])        # DS2433
    rom32 = make_rom(0x33, [0xA1, 0xB2, 0xC3, 0xD4, 0xE5, 0xF6])        # DS2432
    dev = Eeprom(rom33)
    dev.mem[0x10:0x14] = bytes([0xDE, 0xAD, 0xBE, 0xEF])
    b.chip.hooks.append(lambda chip: dev(b, chip.cycle))                # runs before the recorder (see harness)
    b.start(0b0001)
    b.run(300)

    exp_ds = []          # expected ds243x annotations, built here from what the script sends / the model returns
    exp_nw = []          # expected onewire_network annotations
    got_master = {}

    def reset_expect(present):
        t = "Reset/presence: %s" % ("true" if present else "false")
        exp_ds.append(t)
        exp_nw.append(t)

    # S0: no device on the bus
    dev.present = False
    assert do_reset(b) == 0, "master saw a presence pulse with no device"
    reset_expect(False)
    dev.present = True

    # S1: DS2433 (family 0x23): Read ROM, then Read memory 0x0010, 4 bytes.  Dallas CRC unit over the ROM must give 0.
    assert do_reset(b) == 1
    reset_expect(True)
    wbyte(b, 0x33)
    exp_nw.append("ROM command: 0x33 'Read ROM'")
    cmd(b, 4)
    rom_rd = rbytes(b, 8)
    assert rom_rd == rom33, (rom_rd, rom33)
    assert cmd(b, 5) == 0, "Dallas CRC-8 over the ROM read back is not 0"
    romv = int.from_bytes(bytes(rom33), "little")
    exp_ds.append("ROM: 0x%016x (family code is 0x23, DS2433 detected)" % romv)
    exp_nw.append("ROM: 0x%016x" % romv)
    wbyte(b, 0xF0)
    exp_ds.append("Function command: Read memory (0xf0)")
    wbytes(b, [0x10, 0x00])
    exp_ds.append("Target address: 0x0010")
    rd = rbytes(b, 4)
    assert rd == [0xDE, 0xAD, 0xBE, 0xEF], rd
    exp_ds += ["Data: 0x%02x" % x for x in rd]
    exp_nw.append("Data: 0xf0")
    exp_nw += ["Data: 0x10", "Data: 0x00"] + ["Data: 0x%02x" % x for x in rd]

    # S2: DS2432 (family 0x33) by Match ROM: write scratchpad (TA 0x0008, 8 data bytes), CRC16 returned by the device
    dev.rom = rom32
    payload = [0x5A, 0xC3, 0x01, 0x80, 0x7F, 0x00, 0xFF, 0x42]
    assert do_reset(b) == 1
    reset_expect(True)
    wbyte(b, 0x55)
    exp_nw.append("ROM command: 0x55 'Match ROM'")
    wbytes(b, rom32)
    romv = int.from_bytes(bytes(rom32), "little")
    exp_ds.append("ROM: 0x%016x (family code is 0x33, DS2432 detected)" % romv)
    exp_nw.append("ROM: 0x%016x" % romv)
    wbyte(b, 0x0F)
    exp_ds.append("Function command: Write scratchpad (0x0f)")
    wbytes(b, [0x08, 0x00])
    exp_ds.append("Target address: 0x0008")
    wbytes(b, payload)
    exp_ds.append("Data: " + ",".join("0x%02x" % x for x in payload))
    crc = rbytes(b, 2)
    want = crc16_inv([0x0F, 0x08, 0x00] + payload)
    assert crc == [want & 255, want >> 8], (crc, want)
    exp_ds.append("CRC: ok")
    exp_nw += ["Data: 0x0f", "Data: 0x08", "Data: 0x00"] + ["Data: 0x%02x" % x for x in payload] + \
              ["Data: 0x%02x" % x for x in crc]

    # S3: Skip ROM, Read scratchpad
    assert do_reset(b) == 1
    reset_expect(True)
    wbyte(b, 0xCC)
    exp_nw.append("ROM command: 0xcc 'Skip ROM'")
    wbyte(b, 0xAA)
    exp_ds.append("Function command: Read scratchpad (0xaa)")
    sp = rbytes(b, 3 + 8 + 2)
    assert sp[:3] == [0x08, 0x00, 0x07] and sp[3:11] == payload, sp
    assert sp[11] | (sp[12] << 8) == crc16_inv([0xAA] + sp[:11])
    exp_ds += ["Target address: 0x0008", "Data status (E/S): 0x07", "Data: " + ",".join("0x%02x" % x for x in payload), "CRC: ok"]
    exp_nw += ["Data: 0xaa"] + ["Data: 0x%02x" % x for x in sp]

    # S4: Copy scratchpad (authorisation TA1 TA2 E/S, 20 MAC bytes), device answers 0xAA
    mac = [(7 * i + 3) & 255 for i in range(20)]
    assert do_reset(b) == 1
    reset_expect(True)
    wbyte(b, 0xCC)
    exp_nw.append("ROM command: 0xcc 'Skip ROM'")
    wbyte(b, 0x55)
    exp_ds.append("Function command: Copy scratchpad (0x55)")
    wbytes(b, [0x08, 0x00, 0x07])
    exp_ds.append("Authorization pattern (TA1, TA2, E/S): 0x08,0x00,0x07")
    wbytes(b, mac)
    macs = ",".join("0x%02x" % x for x in mac)
    exp_ds += ["Message authentication code: " + macs]
    ack = rbyte(b)
    assert ack == 0xAA
    exp_ds.append("Operation succeeded")
    exp_nw += ["Data: 0x55", "Data: 0x08", "Data: 0x00", "Data: 0x07"] + ["Data: 0x%02x" % x for x in mac] + ["Data: 0xaa"]

    # S5: Read memory at 0x0008: the data written by S2/S4 must come back (8 bytes) - proves the whole write path end to end
    assert do_reset(b) == 1
    reset_expect(True)
    wbyte(b, 0xCC)
    exp_nw.append("ROM command: 0xcc 'Skip ROM'")
    wbyte(b, 0xF0)
    exp_ds.append("Function command: Read memory (0xf0)")
    wbytes(b, [0x08, 0x00])
    exp_ds.append("Target address: 0x0008")
    rd = rbytes(b, 8)
    assert rd == payload, rd
    exp_ds += ["Data: 0x%02x" % x for x in rd]
    exp_nw += ["Data: 0xf0", "Data: 0x08", "Data: 0x00"] + ["Data: 0x%02x" % x for x in rd]

    # bookkeeping: what the slave model saw on the wire is exactly what the script commanded
    assert dev.log == [
        [0x33, 0xF0, 0x10, 0x00],
        [0x55] + rom32 + [0x0F, 0x08, 0x00] + payload,
        [0xCC, 0xAA],
        [0xCC, 0x55, 0x08, 0x00, 0x07] + mac,
        [0xCC, 0xF0, 0x08, 0x00],
    ], dev.log
    assert dev.resets == 6
    b.run(2000)

    # ---- sigrok
    lines_ds = b.decode([("bus", 0)], "onewire_link:owr=0,onewire_network,ds243x", "ds243x", rate=RATE, start=100)
    lines_nw = b.decode([("bus", 0)], "onewire_link:owr=0,onewire_network,ds243x", "onewire_network", rate=RATE, start=100)
    got_ds = [l.split(": ", 1)[1] for l in lines_ds]
    got_nw = [l.split(": ", 1)[1] for l in lines_nw]
    if os.environ.get("SHOW"):
        print("\n".join(lines_ds))
    assert got_ds == exp_ds, "ds243x mismatch:\nexpected %s\ngot      %s" % (exp_ds, got_ds)
    assert got_nw == exp_nw, "onewire_network mismatch:\nexpected %s\ngot      %s" % (exp_nw, got_nw)
    late = (b.stat() >> 4) & 1
    assert late == 0, "thread 0 late flag set (a tick deadline was missed)"
    print("decoded %d ds243x and %d onewire_network annotations, tick %d clocks, %d cycles, late flag clear" % (len(got_ds), len(got_nw), N, b.cycle))
    print("PASS")


main()
