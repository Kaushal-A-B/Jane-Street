#!/usr/bin/env python3
"""Held-out check: Rotor runs an SPI flash host (work/firmware.pws); sigrok's spi + spiflash decoders must decode
exactly the transactions the host script asked for.  A Python model of a Macronix MX25L3205D answers on MISO."""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "blind"))
os.environ.setdefault("SIGROK_PREFIX", "/tmp/sigrok/root")
from harness import Bench, step_defs  # noqa: E402

TICK = int(os.environ.get("TICK", 64))                 # clocks per tick = half an SCK period
CLOCK_HZ = 60_000_000     # real-time rate of the decode (SCK = 468.75 kHz)
SCK, MOSI, CS, MISO_PIN = 1, 2, 3, 0       # chip outputs P1..P3, input P0
CS_LOW, CS_HIGH = 0x100, 0x200

# ---------------------------------------------------------------- device model (what the flash does)
class Flash:
    ID = (0xC2, 0x20, 0x15)          # MX25L3205D
    RES = 0x15
    def __init__(self):
        self.mem = {}
        self.wel = 0
        self.wip_reads = 0           # reads of the status register that still show WIP
        self.cs = 1; self.sck = 0
        self.rx = []; self.bits = 0; self.cur = 0; self.txbyte = 0xFF; self.txbit = 0
        self.miso = 0
    def rd(self, a): return self.mem.get(a & 0xFFFFFF, 0xFF)
    def respond(self, rx):
        """The byte the device shifts out while the master sends byte number len(rx)."""
        n = len(rx)
        if n == 0: return 0x00          # MISO is not driven during the command byte: the bench pulls it low
        c = rx[0]
        addr = lambda: (rx[1] << 16) | (rx[2] << 8) | rx[3]
        if c == 0x9F: return self.ID[n - 1] if 1 <= n <= 3 else 0xFF
        if c == 0x05:
            return (self.wel << 1) | (1 if self.wip_reads else 0)
        if c == 0x03: return self.rd(addr() + n - 4) if n >= 4 else 0xFF
        if c == 0x0B: return self.rd(addr() + n - 5) if n >= 5 else 0xFF
        if c == 0xAB: return self.RES if n >= 4 else 0xFF
        if c == 0x90:
            if n >= 4:
                first_manuf = rx[3] == 0
                ids = (self.ID[0], self.RES)
                if not first_manuf: ids = ids[::-1]
                return ids[(n - 4) % 2]
            return 0xFF
        return 0xFF
    def end(self):                     # CS_N rose: the command executes
        rx = self.rx
        if not rx: return
        c = rx[0]
        if c == 0x06: self.wel = 1
        elif c == 0x04: self.wel = 0
        elif c == 0x05 and self.wip_reads and len(rx) > 1: self.wip_reads = 0
        elif c == 0x02 and self.wel and len(rx) > 4:
            a = (rx[1] << 16) | (rx[2] << 8) | rx[3]
            for i, d in enumerate(rx[4:]):
                pa = (a & ~0xFF) | ((a + i) & 0xFF)          # page wrap
                self.mem[pa] = self.rd(pa) & d
            self.wel = 0; self.wip_reads = 1
        elif c == 0x20 and self.wel and len(rx) == 4:
            a = ((rx[1] << 16) | (rx[2] << 8) | rx[3]) & ~0xFFF
            for k in [k for k in self.mem if a <= k < a + 4096]: del self.mem[k]
            self.wel = 0; self.wip_reads = 1
    def __call__(self, bench, cycle):
        cs, sck, mosi = bench.out(CS), bench.out(SCK), bench.out(MOSI)
        if cs and not self.cs: self.end()
        if self.cs and not cs:                          # selected
            self.rx = []; self.bits = 0; self.cur = 0; self.txbyte = self.respond([]); self.txbit = 0
        if not cs:
            if sck and not self.sck:                    # rising edge: sample MOSI
                self.cur = (self.cur << 1) | mosi; self.bits += 1
                if self.bits == 8:
                    self.rx.append(self.cur); self.cur = 0; self.bits = 0
                    self.txbyte = self.respond(self.rx); self.txbit = 0
            if not sck and self.sck:                    # falling edge: next MISO bit
                self.miso = (self.txbyte >> (7 - self.txbit)) & 1 if self.txbit < 8 else 0
                self.txbit += 1
        else:
            self.miso = 0
        bench.set_pin(MISO_PIN, self.miso)
        self.cs, self.sck = cs, sck

# ---------------------------------------------------------------- the host script (what we ask the chip to send)
PRESET = bytes([0x52, 0x6F, 0x74, 0x6F, 0x72, 0x2D, 0x46, 0x4C, 0x41, 0x53, 0x48])   # "Rotor-FLASH"
PAYLOAD1 = bytes([0xDE, 0xAD, 0xBE, 0xEF, 0x01, 0x80, 0x7F])
PAYLOAD2 = bytes([0x00, 0xA5, 0x5A, 0xFF, 0x3C])

def a3(a): return [(a >> 16) & 255, (a >> 8) & 255, a & 255]
def hexs(bs): return " ".join("%02x" % b for b in bs)

# each op: (name, bytes the master sends, expected bytes seen on MISO, expected commands-row text(s))
# status text as spiflash prints it for a status byte
def status_text(s):
    return ("%srite operation in progress.\n" % ("W" if s & 1 else "No w")
            + "Internal write enable latch is %sset.\n" % ("" if s & 2 else "not ")
            + "Block protection bits (BP3-BP0): 0x%x.\n" % ((s & 0x3c) >> 2)
            + "Device is %sin continuously program mode (CP mode).\n" % ("" if s & 0x40 else "not ")
            + "Status register writes are %sallowed.\n" % ("not " if s & 0x80 else ""))

ADDR_P = 0x012345         # not page aligned: tests the page wrap too? (no: 7 bytes fit)
ADDR_W = 0x0123FE         # PAYLOAD2 crosses the page end: wraps to 0x012300
OPS = []
def op(name, tx, rx, ann):
    rx = list(rx); rx[0] = 0x00          # during the command byte nobody drives MISO (the bench reads 0)
    OPS.append((name, tx, rx, ann))

op("RDID", [0x9F, 0, 0, 0], [0xFF, 0xC2, 0x20, 0x15], ["Read identification (RDID): Device = Macronix MX25L3205D"])
op("READ preset", [0x03] + a3(0x000000) + [0] * len(PRESET), [0xFF] * 4 + list(PRESET),
   ["Read data (addr 0x000000, %d bytes): %s" % (len(PRESET), hexs(PRESET))])
op("RDSR idle", [0x05, 0], [0xFF, 0x00], ["Command: Read status register (RDSR)"])
op("WREN", [0x06], [0xFF], ["Command: Write enable (WREN)"])
op("RDSR wel", [0x05, 0], [0xFF, 0x02], ["Command: Read status register (RDSR)"])
op("PP 1", [0x02] + a3(ADDR_P) + list(PAYLOAD1), [0xFF] * (4 + len(PAYLOAD1)),
   ["Page program (addr 0x%06x, %d bytes): %s" % (ADDR_P, len(PAYLOAD1), hexs(PAYLOAD1))])
op("RDSR wip", [0x05, 0], [0xFF, 0x01], ["Command: Read status register (RDSR)"])
op("RDSR done", [0x05, 0], [0xFF, 0x00], ["Command: Read status register (RDSR)"])
op("READ back", [0x03] + a3(ADDR_P - 1) + [0] * (len(PAYLOAD1) + 2), [0xFF] * 4 + [0xFF] + list(PAYLOAD1) + [0xFF],
   ["Read data (addr 0x%06x, %d bytes): %s" % (ADDR_P - 1, len(PAYLOAD1) + 2, hexs([0xFF] + list(PAYLOAD1) + [0xFF]))])
op("WREN", [0x06], [0xFF], ["Command: Write enable (WREN)"])
op("PP 2 (page wrap)", [0x02] + a3(ADDR_W) + list(PAYLOAD2), [0xFF] * (4 + len(PAYLOAD2)),
   ["Page program (addr 0x%06x, %d bytes): %s" % (ADDR_W, len(PAYLOAD2), hexs(PAYLOAD2))])
op("RDSR", [0x05, 0], [0xFF, 0x01], ["Command: Read status register (RDSR)"])
op("FAST READ", [0x0B] + a3(ADDR_W) + [0x00] + [0] * 4, [0xFF] * 5 + [PAYLOAD2[0], PAYLOAD2[1], 0xFF, 0xFF],
   ["Fast read data (addr 0x%06x, 4 bytes): %s" % (ADDR_W, hexs([PAYLOAD2[0], PAYLOAD2[1], 0xFF, 0xFF]))])
op("READ wrapped", [0x03] + a3(0x012300) + [0] * 3, [0xFF] * 4 + list(PAYLOAD2[2:]),
   ["Read data (addr 0x012300, 3 bytes): %s" % hexs(PAYLOAD2[2:])])
op("WREN", [0x06], [0xFF], ["Command: Write enable (WREN)"])
op("SE", [0x20] + a3(0x012000), [0xFF] * 4, ["Erase sector 73728 (0x012000)"])
op("READ erased", [0x03] + a3(ADDR_P) + [0] * 3, [0xFF] * 7,
   ["Read data (addr 0x%06x, 3 bytes): ff ff ff" % ADDR_P])
op("REMS", [0x90, 0, 0, 0x00, 0, 0], [0xFF] * 4 + [0xC2, 0x15], ["Read electronic manufacturer & device ID (REMS): Device = Macronix MX25L3205D"])
op("RES", [0xAB, 0, 0, 0, 0], [0xFF] * 4 + [0x15], ["Release from deep powerdown / Read electronic ID (RDP/RES): Device = Macronix MX25L3205D"])
op("WRDI", [0x04], [0xFF], ["Command: Write disable (WRDI)"])


def main():
    b = Bench()
    fw = open(os.path.join(HERE, "firmware.pws")).read()
    defs = dict(step_defs(TICK)); defs["MISOPIN"] = MISO_PIN
    b.load(0, fw, defs)
    b.start(0b0001)
    b.run(300)
    flash = Flash()
    for i, v in enumerate(PRESET): flash.mem[i] = v      # factory content
    # the host side: every byte goes through the thread's mailbox
    got_all = []
    def xfer(word, run_clocks):
        b.send(0, word)
        b.run(run_clocks, device=flash)
        return b.recv(0)
    byte_clocks = 16 * TICK + 400
    for name, tx, rx, ann in OPS:
        assert xfer(CS_LOW, 2 * TICK + 400) == 0
        got = [xfer(t, byte_clocks) for t in tx]
        assert xfer(CS_HIGH, 2 * TICK + 400) == 0
        assert got == rx, "%s: mailbox returned %s, device sent %s" % (name, hexs(got), hexs(rx))
        got_all.append(got)
    st = b.stat()
    assert (st >> 4) & 0xF == 0, "late flag set on thread 0: %04x" % st

    ch = [("uo", SCK), ("ui", MISO_PIN), ("uo", MOSI), ("uo", CS)]
    spec = "spi:clk=0:miso=1:mosi=2:cs=3,spiflash:chip=macronix_mx25l3205d"
    lines = b.decode(ch, spec, "spiflash=commands", CLOCK_HZ)
    got = [l.split(": ", 1)[1] for l in lines]
    exp = []
    for name, tx, rx, ann in OPS:
        exp += ann
    # RDSR status read prints a long description: the command-row text is just the command name; the status goes to the bits row
    if os.environ.get("CHECK_DEBUG"):
        for g in got: print(repr(g))
    assert got == exp, "\nexpected %s\n\ngot      %s" % (exp, got)
    # status registers: bits row
    lines = b.decode(ch, spec, "spiflash=bits", CLOCK_HZ)
    keys = ("rite operation in progress.", "Internal write enable latch", "Block protection bits", "Device is ", "Status register writes")
    stat_got = [(l.split(": ", 1)[1] if l.startswith("spiflash") else l.strip()) for l in lines if any(k in l for k in keys)]     # sigrok prints a multi-line annotation as several lines
    stat_exp = [x for n, tx, r, a in OPS if tx[0] == 0x05 for x in status_text(r[1]).splitlines()]
    assert stat_got == stat_exp, "status: %s vs %s" % (stat_got, stat_exp)
    warn = b.decode(ch, spec, "spiflash=warnings", CLOCK_HZ)
    assert warn == [], "unexpected warnings %s" % warn
    print("decoded %d commands, %d status lines; flash content check ok; PASS" % (len(got), len(stat_exp)))


if __name__ == "__main__":
    main()
