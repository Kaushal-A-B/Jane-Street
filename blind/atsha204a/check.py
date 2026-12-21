"""ATSHA204A (Microchip CryptoAuthentication) on Pinwheel: the chip, running firmware.pws (the generic I2C master plus
one added wake command) on thread 0, wakes a model of the ATSHA204A, sends commands and reads the responses.
sigrok's `atsha204a` decoder (stacked on `i2c`) must decode exactly what was handed to the mailbox.

Everything the chip puts on the pins comes from mailbox words sent by this script; the expected decoder output is
built here from the same payload lists (never in the firmware). The ATSHA204A is a model in this file: it needs
SDA held low for at least 60 us (tWLO) with SCL high before it wakes, then 2.5 ms (tWHI) before it takes a command,
checks the frame length and CRC-16 of every command, executes a subset of commands and answers reads from a response
buffer.

Run:  cd /srv/asic-comp/blind/atsha204a && SIGROK_PREFIX=/tmp/sigrok/root python3 check.py
Mutation switches (to show the check can fail): MUTATE=wake (wake pulse too short), MUTATE=expect (a wrong expected value).
"""
import hashlib
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
os.environ.setdefault("SIGROK_PREFIX", "/tmp/sigrok/root")
from harness import Bench, step_defs  # noqa: E402

CLOCK_HZ = 60_000_000            # the real clock of the demo board; every time below is real time at this clock
TICK = 100                       # clocks per quarter SCL period -> SCL = 150 kHz (the device allows up to 1 MHz)
SCL, SDA = 8, 9                  # pins P8, P9 (open drain, uio[0], uio[1])
ADDR_W, ADDR_R = 0xC8, 0xC9      # ATSHA204A default I2C address 0xC8
WAKE_TICKS = 45                  # 45 * 100 clocks = 75 us low (tWLO min 60 us)
SHORT_TICKS = 10                 # 17 us: too short, the device must stay asleep
TWLO = int(60e-6 * CLOCK_HZ)     # 3600 clocks
TWHI = int(2.5e-3 * CLOCK_HZ)    # 150000 clocks
WAIT_AFTER_WAKE = TWHI + 6000

# command opcodes (datasheet); word addresses
OP = {"Read": 0x02, "MAC": 0x08, "Write": 0x12, "Nonce": 0x16, "Random": 0x1B, "DevRev": 0x30}
WA_RESET, WA_SLEEP, WA_IDLE, WA_CMD = 0, 1, 2, 3


def crc16(data):
    """The ATSHA204A CRC: polynomial 0x8005, bits taken LSB first, init 0, sent low byte first."""
    crc = 0
    for byte in data:
        for bit in range(8):
            d = (byte >> bit) & 1
            c = (crc >> 15) & 1
            crc = (crc << 1) & 0xFFFF
            if d ^ c:
                crc ^= 0x8005
    return crc


def with_crc(body):
    c = crc16(body)
    return list(body) + [c & 0xFF, c >> 8]


def cmd_packet(opcode, p1, p2, data=()):
    """word address 0x03, count, opcode, param1, param2 (lo, hi), data, CRC (lo, hi)"""
    count = 7 + len(data)
    return [WA_CMD] + with_crc([count, opcode, p1, p2 & 0xFF, p2 >> 8] + list(data))


def response(data):
    """count, data, CRC (what the device returns)"""
    return with_crc([len(data) + 3] + list(data))


assert response([0x11]) == [0x04, 0x11, 0x33, 0x43]            # the well-known wake response (datasheet)
assert cmd_packet(OP["Read"], 0x00, 0x0000) == [3, 7, 2, 0, 0, 0, 0x1E, 0x2D]   # a Read of config word 0 (datasheet example)


# ------------------------------------------------------------------------------------ the ATSHA204A model
class Atsha204a:
    """I2C slave at 0xC8/0xC9 on the wired-AND bus, driven from a hook that runs before every chip clock."""

    def __init__(self, bench):
        self.b = bench
        self.scl_p = self.sda_p = 1
        self.dev_sda = 1
        self.state = "idle"
        self.cnt = self.sh = 0
        self.awake = False
        self.ready_at = 0
        self.t_fall = 0
        self.scl_moved = True
        self.rx = []
        self.rw = 0
        self.buf = []
        self.idx = 0
        self.master_ack = False
        self.mem = {}                    # data zone: 32 byte slots by block address
        self.config = bytes(range(0x10, 0x10 + 88))
        self.log = []                    # what the device itself understood
        self.wakes = 0
        self.short_wakes = 0
        self.nacks = 0
        self.commands = []

    # ---- the device's functions
    def execute(self, rx):
        wa = rx[0]
        if wa == WA_SLEEP:
            self.awake = False
            self.log.append("sleep")
            return
        if wa == WA_IDLE:
            self.log.append("idle")
            return
        if wa == WA_RESET:
            self.buf, self.idx = [], 0
            self.log.append("reset")
            return
        if wa != WA_CMD:
            self.log.append(("bad word address", wa))
            return
        pkt = rx[1:]
        count = pkt[0]
        if count != len(pkt) or crc16(pkt[:-2]) != pkt[-2] | (pkt[-1] << 8):
            self.log.append("crc/length error")
            self.buf = response([0xFF])
            self.idx = 0
            return
        op, p1, p2 = pkt[1], pkt[2], pkt[3] | (pkt[4] << 8)
        data = pkt[5:-2]
        self.commands.append((op, p1, p2, tuple(data)))
        self.log.append(("cmd", op, p1, p2, len(data)))
        if op == OP["Read"]:
            n = 32 if p1 & 0x80 else 4
            if p1 & 3 == 0:
                out = list(self.config[p2 * 4:p2 * 4 + n])
            else:
                out = [self.mem.get((p2 >> 3, w), 0) for w in range(n)] if n == 32 else \
                      [self.mem.get((p2 >> 3, (p2 & 7) * 4 + k), 0) for k in range(4)]
            self.buf = response(out)
        elif op == OP["Write"]:
            n = 32 if p1 & 0x80 else 4
            assert len(data) == n, (len(data), n)
            for k, v in enumerate(data):
                self.mem[(p2 >> 3, k if n == 32 else (p2 & 7) * 4 + k)] = v
            self.buf = response([0x00])
        elif op == OP["DevRev"]:
            self.buf = response([0x00, 0x02, 0x00, 0x09])
        elif op == OP["Random"]:
            self.buf = response(list(hashlib.sha256(b"rnd%d" % len(self.commands)).digest()))
        elif op == OP["Nonce"]:
            self.tempkey = hashlib.sha256(bytes(data) + b"nonce").digest()
            self.buf = response(list(hashlib.sha256(b"rnd%d" % len(self.commands)).digest()))
        elif op == OP["MAC"]:
            self.buf = response(list(hashlib.sha256(bytes(data) + bytes([p1, p2 & 0xFF])).digest()))
        else:
            self.buf = response([0x03])               # parse error
        self.idx = 0

    def wake(self, cyc):
        self.awake = True
        self.ready_at = cyc + TWHI
        self.buf = response([0x11])
        self.idx = 0
        self.wakes += 1
        self.log.append(("wake", cyc))

    # ---- the wires
    def __call__(self, chip):
        b = self.b
        cyc = chip.cycle
        scl = 0 if (b.oe(SCL) and not b.out(SCL)) else 1
        sda_chip = 0 if (b.oe(SDA) and not b.out(SDA)) else 1
        sda = sda_chip & self.dev_sda
        b.set_pin(SCL, scl)
        b.set_pin(SDA, sda)
        sp, dp = self.scl_p, self.sda_p
        self.scl_p, self.sda_p = scl, sda
        if scl and sp:
            if dp and not sda:                       # falling SDA with SCL high: START (or the start of a wake pulse)
                self.state, self.cnt, self.sh, self.dev_sda = "addr", 0, 0, 1
                self.rx = []
                self.t_fall, self.scl_moved = cyc, False
            elif sda and not dp:                     # rising SDA with SCL high: STOP (or the end of a wake pulse)
                if not self.scl_moved:
                    if cyc - self.t_fall >= TWLO:
                        self.wake(cyc)
                    else:
                        self.short_wakes += 1
                elif self.state in ("wdata", "wack") and self.rx:
                    self.execute(self.rx)
                self.state, self.dev_sda = "idle", 1
                self.rx = []
        elif scl and not sp:                         # SCL rising: data is valid
            if self.state in ("addr", "wdata", "rdata") and self.cnt < 8:
                if self.state == "rdata":
                    self.cnt += 1
                else:
                    self.sh = ((self.sh << 1) | sda) & 0xFF
                    self.cnt += 1
            elif self.cnt == 8:                      # acknowledge bit
                self.cnt = 9
                if self.state == "rdata":
                    self.master_ack = sda == 0
        elif sp and not scl:                         # SCL falling: the device may change SDA
            self.scl_moved = True
            if self.state in ("addr", "wdata") and self.cnt == 8:
                ok = True
                if self.state == "addr":
                    self.rw = self.sh & 1
                    ok = (self.sh >> 1) == (ADDR_W >> 1) and self.awake and cyc >= self.ready_at
                    if not ok:
                        self.nacks += 1
                        self.log.append(("nack", self.sh))
                else:
                    self.rx.append(self.sh)
                self.dev_sda = 0 if ok else 1
                if not ok:
                    self.state = "idle"
            elif self.state == "rdata" and 1 <= self.cnt <= 7:
                self.dev_sda = (self.cur >> (7 - self.cnt)) & 1
            elif self.state == "rdata" and self.cnt == 8:
                self.dev_sda = 1
            elif self.cnt == 9:
                self.dev_sda = 1
                self.cnt = 0
                if self.state == "addr":
                    self.state = "rdata" if self.rw else "wdata"
                    if self.rw:
                        self.start_byte()
                elif self.state == "rdata":
                    if self.master_ack:
                        self.idx += 1
                        self.start_byte()
                    else:
                        self.state = "idle"
                        self.buf, self.idx = [], 0           # the response is consumed once the master stops
                elif self.state == "wdata":
                    pass

    def start_byte(self):
        self.cur = self.buf[self.idx] if self.idx < len(self.buf) else 0xFF
        self.dev_sda = (self.cur >> 7) & 1


# ------------------------------------------------------------------------------------ the host side
S, W, RA, RN, P, WAKE = 1, 2, 3, 4, 5, 6


class Host:
    def __init__(self):
        self.b = Bench()
        b = self.b
        b.own_pins({SCL: 0, SDA: 0})
        b.load(0, open(os.path.join(HERE, "firmware.pws")).read(), step_defs(TICK))
        b.start(0b0001)
        b.run(300)
        self.dev = Atsha204a(b)
        b.chip.hooks.append(self.dev)
        b.run(2000)
        self.t0 = b.cycle

    def op(self, c, d=0):
        self.b.send(0, (c << 8) | d)
        return self.b.recv(0, limit=4000)

    def wake(self, ticks=WAKE_TICKS):
        assert self.op(WAKE, ticks) == 0
        self.b.run(WAIT_AFTER_WAKE)

    def write(self, payload):
        """START, address write, bytes, STOP. Returns False if the device NACKed at the address."""
        self.op(S)
        ok = self.op(W, ADDR_W) == 0
        if ok:
            for x in payload:
                assert self.op(W, x) == 0, "NACK on a data byte"
        self.op(P)
        return ok

    def read(self):
        """START, address read, the count byte, the rest, STOP. Returns the bytes (count included)."""
        self.op(S)
        assert self.op(W, ADDR_R) == 0
        count = self.op(RA)
        out = [count]
        for _ in range(count - 2):
            out.append(self.op(RA))
        out.append(self.op(RN))
        self.op(P)
        return out


# ------------------------------------------------------------------------------------ the scenario
CHALLENGE = [(0x5A * i + 0x17) & 0xFF for i in range(32)]
NUMIN = [(0xC3 ^ (i * 11)) & 0xFF for i in range(20)]
SLOT = [(0xA0 + 7 * i) & 0xFF for i in range(32)]
WORD4 = [0xDE, 0xAD, 0xBE, 0xEF]


def scenario():
    """Returns (host, list of transactions). Each transaction: ('w', bytes) written by the host,
    ('r', bytes) read back from the device, or ('wake',) / ('short',)."""
    h = Host()
    tx = []

    def do_write(p):
        assert h.write(p), "device did not acknowledge"
        tx.append(("w", p))

    def do_read():
        r = h.read()
        tx.append(("r", r))
        return r

    short = SHORT_TICKS
    wake_ticks = WAKE_TICKS if os.environ.get("MUTATE") != "wake" else 20          # 20 ticks = 33 us: too short

    # 1. wake, read the wake response
    h.wake(wake_ticks)
    tx.append(("wake",))
    r = do_read()
    assert r == [4, 0x11, 0x33, 0x43], r
    # 2. Read config word 0 (4 bytes)
    do_write(cmd_packet(OP["Read"], 0x00, 0x0000))
    r = do_read()
    assert r[1:-2] == list(h.dev.config[0:4]), r
    # 3. DevRev
    do_write(cmd_packet(OP["DevRev"], 0x00, 0x0000))
    r = do_read()
    assert r[1:-2] == [0, 2, 0, 9], r
    # 4. Random
    do_write(cmd_packet(OP["Random"], 0x00, 0x0000))
    r = do_read()
    assert len(r) == 35
    # 5. Nonce with 20 byte NumIn
    do_write(cmd_packet(OP["Nonce"], 0x00, 0x0000, NUMIN))
    r = do_read()
    assert len(r) == 35
    # 6. Write 32 bytes to data slot 1, then read them back
    do_write(cmd_packet(OP["Write"], 0x82, 0x0008, SLOT))
    r = do_read()
    assert r == [4, 0, 3, 0x40], r
    do_write(cmd_packet(OP["Read"], 0x82, 0x0008))
    r = do_read()
    assert r[1:-2] == SLOT, "readback of the data slot differs"
    # 7. Write 4 bytes, MAC with a 32 byte challenge
    do_write(cmd_packet(OP["Write"], 0x02, 0x0009, WORD4))
    r = do_read()
    assert r == [4, 0, 3, 0x40], r
    do_write(cmd_packet(OP["MAC"], 0x00, 0x0001, CHALLENGE))
    r = do_read()
    assert r[1:-2] == list(hashlib.sha256(bytes(CHALLENGE) + bytes([0, 1])).digest())
    # 8. a command with a wrong CRC: the device answers with the error status (0xFF)
    bad = cmd_packet(OP["DevRev"], 0x00, 0x0000)
    bad[-1] ^= 0x55
    do_write(bad)
    r = do_read()
    assert r == response([0xFF]), r
    # 9. Idle, then a command still works without a wake
    do_write([WA_IDLE])
    do_write(cmd_packet(OP["Read"], 0x00, 0x0003))
    r = do_read()
    assert r[1:-2] == list(h.dev.config[12:16]), r
    # 10. Sleep; a command now gets a NACK; a pulse that is too short does not wake; a good wake does
    do_write([WA_SLEEP])
    assert h.dev.awake is False
    h.op(S)
    assert h.op(W, ADDR_W) == 1, "a sleeping device must not acknowledge"
    h.op(P)
    tx.append(("w", None))                    # the NACKed address (decoded as an address with no data)
    h.wake(short)
    tx.append(("short",))
    h.op(S)
    assert h.op(W, ADDR_W) == 1, "a 17 us pulse must not wake the device"
    h.op(P)
    tx.append(("w", None))
    h.wake(wake_ticks)
    tx.append(("wake",))
    r = do_read()
    assert r == [4, 0x11, 0x33, 0x43], r
    do_write(cmd_packet(OP["Read"], 0x02, 0x0009))
    r = do_read()
    assert r[1:-2] == WORD4, r
    assert h.dev.wakes == 2 and h.dev.short_wakes >= 1, (h.dev.wakes, h.dev.short_wakes)
    return h, tx


# ------------------------------------------------------------------------------------ expected decoder output
OPNAME = {v: k for k, v in OP.items()}
ZONE = {0: "CONFIG", 1: "OTP", 2: "DATA"}


def hx(bs):
    return " ".join("%02x" % x for x in bs)


def expected(tx):
    """The annotations sigrok's atsha204a decoder must print (frame row only), built from the payloads."""
    exp = []
    last_w = None
    for t in tx:
        if t[0] in ("wake", "short"):
            continue
        if t[0] == "w":
            p = t[1]
            if p is None:
                continue
            last_w = p[0]
            exp.append("Word addr: " + {0: "RESET", 1: "SLEEP", 2: "IDLE", 3: "COMMAND"}[p[0]])
            if p[0] != WA_CMD:
                continue
            count, op, p1 = p[1], p[2], p[3]
            p2 = [p[4], p[5]]
            data, crc = p[6:-2], p[-2:]
            exp.append("Count: %d" % count)
            exp.append("Opcode: " + OPNAME[op])
            if op in (OP["Read"], OP["Write"]):
                exp.append("Zone: %s, %sLength: %s" % (ZONE[p1 & 3], "Encrypted: No, " if op == OP["Write"] else "",
                                                       "32 bytes" if p1 & 0x90 else "4 bytes"))
                exp.append("Address: %02x %02x" % (p2[1], p2[0]))
            elif op == OP["DevRev"]:
                exp.append("Mode: %02X" % p1)
                exp.append("-")
            elif op in (OP["Nonce"], OP["Random"]):
                exp.append("Mode: %02X" % p1)
                exp.append("Zero: %02x %02x" % (p2[1], p2[0]))
            elif op == OP["MAC"]:
                exp.append("Mode: %02X" % p1)
                exp.append("SlotID: %02x %02x" % (p2[1], p2[0]))
            if data:
                if op == OP["Write"]:
                    exp.append("Value: " + hx(data))
                elif op == OP["MAC"]:
                    exp.append("Challenge: " + hx(data))
                else:
                    exp.append("Data: " + hx(data))
            exp.append("CRC: %02X %02X" % (crc[0], crc[1]))
        else:
            r = t[1]
            exp.append("Count: %d" % r[0])
            if last_w is None or last_w != WA_CMD:
                continue                     # a read with no command before it (wake response): count only
            if r[0] == 4:
                exp.append("Data: %02x" % r[1])
                exp.append("CRC: %02X %02X" % (r[2], r[3]))
                exp.append("Status: " + {0x00: "Command success", 0xFF: "CRC / communications error"}[r[1]])
            else:
                exp.append("Data: " + hx(r[1:-2]))
                exp.append("CRC: %02X %02X" % (r[-2], r[-1]))
            last_w = None
    return exp


def main():
    h, tx = scenario()
    b = h.b
    lines = b.decode([("bus", 0), ("bus", 1)], "i2c:scl=0:sda=1,atsha204a",
                     "atsha204a=waddr:count:opcode:param1:param2:data:crc:status:warning", rate=CLOCK_HZ, start=h.t0 - 100)
    got = [l.split(": ", 1)[1] if ": " in l else l for l in lines]
    if os.environ.get("SR_PROBE"):
        for l in lines:
            print(l)
    # sigrok prints every annotation on its own line; the Data of a response after a read of a count of 4 is
    # printed once as data and once as a status, the frame row is what we compare
    exp = expected(tx)
    if os.environ.get("MUTATE") == "expect":
        exp[10] = exp[10][:-1] + "0"
    # the decoder lists the status annotation (row 'status') after the CRC of the same response; the expected list has
    # the same order, so compare as is.
    assert not any(g.startswith("Warning") for g in got), [g for g in got if g.startswith("Warning")]
    assert got == exp, "sigrok decoded:\n%s\nexpected:\n%s" % ("\n".join(got), "\n".join(exp))
    dev = h.dev
    assert dev.nacks == 2
    print("device log: %d wakes, %d too-short pulses ignored, %d NACKs, %d commands executed" %
          (dev.wakes, dev.short_wakes, dev.nacks, len(dev.commands)))
    print("sigrok atsha204a: %d annotations match the %d transactions; run %d clocks" % (len(got), len(tx), b.cycle))
    print("PASS")


if __name__ == "__main__":
    main()
