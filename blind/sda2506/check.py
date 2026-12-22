"""SDA 2506-5 serial EEPROM controller on the Pinwheel model, decoded by sigrok `sda2506`.

Firmware: firmware.pws (new, thread 0). The chip is the master: CLK = P1, CE = P2 (push-pull outputs), DATA = P8 (uio[0], bidirectional).
Every command reaches the pins through the mailbox (word 1: op and address, word 2 for a write: the data byte); the byte of a read goes
back through the mailbox. An EEPROM model written here (a hook on the chip's clock, so it also runs during host frames) takes the command
bits, programs or erases a cell only if CE stayed low long enough, and answers reads on DATA. sigrok must decode exactly the script;
the expected annotations are computed here from the script, never in the firmware. The chip's reply and the model's memory are checked too.

Run:  cd /srv/asic-comp/blind/sda2506 && SIGROK_PREFIX=/tmp/sigrok/root python3 check.py [--fast]
Timing: 1 tick = 25 us at 60 MHz (1500 clocks), so one CLK period is 75 us for a command bit; --fast uses 100 clocks per tick.
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
from harness import Bench, step_defs  # noqa: E402

FAST = "--fast" in sys.argv
TICK = 100 if FAST else 1500            # clocks per tick; 1500 = 25 us at 60 MHz
PROG = 40                               # ticks of CE low for write / erase
MIN_PROG = 30 * TICK                    # the EEPROM model needs CE low at least this long (clocks) to program a cell
DATA_READY = int(0.8 * TICK)            # EEPROM puts the bit on DATA this many clocks after CLK falls (20 us at the real tick)
# sigrok's decoder waits int(2.5 * (1e6 / samplerate)) samples after a falling CLK before it takes the data bit (its comment says
# 25 us, but the formula is not in seconds: it gets *smaller* as the sample rate grows). Choose the rate that makes that wait one tick.
SKIP = TICK
RATE = int(2.5e6 / SKIP) + 1            # decoder sample rate giving a wait of SKIP samples (one chip clock = one sample)
CLK, CE, DATA = 1, 2, 8


class Eeprom:
    """128 x 8 EEPROM. Called every clock with the pins the chip drives. CE high = command mode: a bit is taken at each rising CLK
    (LSB first). At CE falling the command is known: last bit CB = 0 is a read (address in the 7 bits before it); CB = 1 is a write
    (8 data bits, 7 address bits, DATA low at CE fall) or an erase (7 address bits, DATA high at CE fall). Write and erase finish when
    CE rises again, and only if CE was low for MIN_PROG clocks. Read: the next bit (LSB first) appears DATA_READY clocks after each
    falling CLK while CE is low."""

    def __init__(self, ready=DATA_READY):
        self.mem = [(i * 37 + 11) & 0xFF for i in range(128)]
        self.ready = ready
        self.clk = 0
        self.ce = 1
        self.bits = []
        self.mode = None            # None, "read", "prog"
        self.drive = None           # level the EEPROM drives on DATA, None = released
        self.drive_at = None
        self.next_level = 0
        self.ce_fall = 0
        self.rbits = []
        self.nread = 0
        self.log = []               # (kind, addr, value) of every executed command
        self.errors = []
        self.contention = 0
        self.started = False

    def __call__(self, b, cyc):
        clk, ce = b.out(CLK), b.out(CE)
        chip_oe, chip_lvl = b.oe(DATA), b.out(DATA)
        if not self.started:                                                # power-up: the pins settle before the first edge counts
            self.started = cyc > 300
            self.clk, self.ce = clk, ce
            b.set_pin(DATA, 1)
            return
        if chip_oe and self.drive is not None:
            self.contention += 1
        if clk and not self.clk and ce:                                     # rising CLK in command mode
            if not chip_oe:
                self.errors.append("command bit with DATA not driven")
            self.bits.append(chip_lvl)
        if clk and not self.clk and not ce and self.mode == "read":
            pass                                                            # rising CLK in data mode: nothing
        if ce != self.ce:
            if not ce:                                                      # CE falls: the command is complete
                self.ce_fall = cyc
                flag = chip_lvl
                if clk:
                    self.errors.append("CE fell with CLK high")
                n = len(self.bits)
                lastbit = self.bits[-1] if n else None
                val = lambda bs: sum(x << i for i, x in enumerate(bs))
                if lastbit == 0 and n == 8:
                    self.mode, self.addr = "read", val(self.bits[0:7])
                    self.rbits = [(self.mem[self.addr] >> i) & 1 for i in range(8)]
                    self.nread = 0
                elif lastbit == 1 and n == 16 and flag == 0:
                    self.mode, self.cmd = "prog", ("write", val(self.bits[8:15]), val(self.bits[0:8]))
                elif lastbit == 1 and n == 8 and flag == 1:
                    self.mode, self.cmd = "prog", ("erase", val(self.bits[0:7]), 0xFF)
                else:
                    self.mode = None
                    self.errors.append("bad command: %d bits %s flag %d" % (n, self.bits, flag))
                self.bits = []
            else:                                                           # CE rises: end of read or programming
                if self.mode == "read":
                    if self.nread != 8:
                        self.errors.append("read ended after %d clocks" % self.nread)
                    self.log.append(("read", self.addr, val_of(self.rbits)))
                elif self.mode == "prog":
                    kind, addr, v = self.cmd
                    if cyc - self.ce_fall >= MIN_PROG:
                        self.mem[addr] = v
                        self.log.append((kind, addr, v))
                    else:
                        self.errors.append("%s of %02X: CE low only %d clocks, not programmed" % (kind, addr, cyc - self.ce_fall))
                self.mode = None
                self.drive = None
                self.drive_at = None
                self.bits = []
        if self.mode == "read" and not clk and self.clk and not ce:         # falling CLK: next bit after the data-ready time
            if self.nread < 8:
                self.next_level = self.rbits[self.nread]
                self.nread += 1
                self.drive_at = cyc + self.ready
        if self.drive_at is not None and cyc >= self.drive_at:
            self.drive = self.next_level
            self.drive_at = None
        self.clk, self.ce = clk, ce
        level = chip_lvl if chip_oe else (self.drive if self.drive is not None else 1)     # pulled-up open line
        b.set_pin(DATA, level)


def val_of(bits):
    return sum(x << i for i, x in enumerate(bits))


# ------------------------------------------------------------------ what sigrok must print, from the script alone
def expected(script):
    """script: list of (op, addr, data); returns the lists for the annotation classes cmd, data, cmdbit, databit.
    The decoder prints, at CE falling, 'addr: AA' and 'CB: c' (class data), then for a read 'read: AA' and the command 'read',
    for a write 'data: DD' and the command 'Write to AA: DD', for an erase the command 'Erase: AA'; in a read, one databit per
    CLK fall and a data byte after the eighth."""
    cmd, data, cmdbit, databit = [], [], [], []
    memory = {}
    for op, addr, d in script:
        if op == "read":
            cmdbit += [str(addr >> i & 1) for i in range(7)] + ["0"]
            data += ["addr: %02X" % addr, "CB: 00", "read: %02X" % addr, ]
            cmd += ["read"]
            value = d
            databit += [str(value >> i & 1) for i in range(8)]
            data += ["%02X" % value]
        elif op == "write":
            cmdbit += [str(d >> i & 1) for i in range(8)] + [str(addr >> i & 1) for i in range(7)] + ["1"]
            data += ["addr: %02X" % addr, "CB: 01", "data: %02X" % d]
            cmd += ["Write to %02X: %02X" % (addr, d)]
        else:
            cmdbit += [str(addr >> i & 1) for i in range(7)] + ["1"]
            data += ["addr: %02X" % addr, "CB: 01"]
            cmd += ["Erase: %02X" % addr]
    return cmd, data, cmdbit, databit


def run(ready, script_ops, strict=True):
    """Run the script through the mailbox. Returns (bench, eeprom, replies)."""
    b = Bench()
    b.own_pins({0: 0})
    src = open(os.path.join(HERE, "firmware.pws")).read()
    b.load(0, src, dict(step_defs(TICK), PROG=PROG))
    dev = Eeprom(ready)
    b.chip.hooks.append(lambda chip: dev(b, chip.cycle))
    b.set_pin(DATA, 1)
    b.start(0b0001)
    b.run(600)
    replies = []
    for op, addr, d in script_ops:
        if op == "read":
            b.send(0, (0 << 8) | addr)
        elif op == "write":
            b.send(0, (1 << 8) | addr)
            b.send(0, d)
        else:
            b.send(0, (2 << 8) | addr)
        # the chip answers when the command is finished; the model runs on every clock, also while the host polls
        for _ in range(400):
            b.run(5000)
            if b.stat() & 0x1000:
                break
        replies.append(b.recv(0))
    b.run(3 * TICK)
    return b, dev, replies


# ------------------------------------------------------------------ the script
# (op, addr, data); for a read, data is the byte that must come back (computed from a reference memory below)
ops = [("read", 0x05, None), ("erase", 0x05, None), ("read", 0x05, None), ("write", 0x05, 0xA7), ("read", 0x05, None),
       ("write", 0x7F, 0x3C), ("write", 0x00, 0x81), ("read", 0x7F, None), ("read", 0x00, None), ("read", 0x2A, None),
       ("erase", 0x7F, None), ("read", 0x7F, None), ("write", 0x40, 0x00), ("read", 0x40, None), ("write", 0x05, 0x5A),
       ("read", 0x05, None)]

ref = [(i * 37 + 11) & 0xFF for i in range(128)]       # reference memory, same initial contents as the model's by construction of the test
script, want = [], []
for op, addr, d in ops:
    if op == "write":
        ref[addr] = d
    elif op == "erase":
        ref[addr] = d = 0xFF
    else:
        d = ref[addr]
        want.append(d)
    script.append((op, addr, d))

b, dev, replies = run(DATA_READY, ops)
rd = [r for (op, a, d), r in zip(script, replies) if op == "read"]
assert not dev.errors, dev.errors
assert dev.contention == 0, "chip and EEPROM drove DATA at the same time (%d clocks)" % dev.contention
assert rd == want, "chip read back %s, expected %s" % (rd, want)
assert [r for (op, a, d), r in zip(script, replies) if op != "read"] == [0] * sum(op != "read" for op, a, d in script)
assert dev.mem == ref, "EEPROM contents differ from the reference"
assert [(k, a, v) for k, a, v in dev.log] == [(op, a, d) for op, a, d in script], "EEPROM saw %s" % dev.log


def decode(bench, cls):
    lines = bench.decode([("uo", CLK), ("bus", 0), ("uo", CE)], "sda2506", "sda2506=" + cls, RATE, start=500)
    return [l.split(": ", 1)[1] for l in lines]


e_cmd, e_data, e_cmdbit, e_databit = expected(script)
g_cmd, g_data, g_cmdbit, g_databit = (decode(b, c) for c in ("cmd", "data", "cmdbit", "databit"))
for name, g, e in (("commands", g_cmd, e_cmd), ("data", g_data, e_data), ("command bits", g_cmdbit, e_cmdbit), ("data bits", g_databit, e_databit)):
    print("sigrok %s: %d annotations" % (name, len(g)))
    assert g == e, "%s: sigrok decoded %s ... expected %s" % (name, g[:40], e[:40])
print("chip late flag clear:", not (b.stat() >> 4) & 0xF)

# control 1: the check can fail. An EEPROM that is slower than the decoder's data-ready wait gives stale bits.
b2, dev2, rep2 = run(int(1.6 * TICK), [("write", 0x11, 0x96), ("read", 0x11, None)])
bad = decode(b2, "data")
good = ["addr: 11", "CB: 01", "data: 96", "addr: 11", "CB: 00", "read: 11", "96"]
assert bad != good, "a late EEPROM went unnoticed"
print("control: EEPROM answering after 1.6 ticks is decoded as", bad[-1], "instead of 96: the decoder does see timing errors")
print("PASS: %d commands (%d reads, %d writes, %d erases), %d clocks" % (len(script), len(want), sum(o == "write" for o, a, d in script),
                                                                        sum(o == "erase" for o, a, d in script), b.cycle))
