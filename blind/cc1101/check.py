"""TI CC1101 over SPI, driven by the unchanged programs/spi_host.pws on the Pinwheel model, decoded by sigrok.

Firmware: programs/spi_host.pws, reused unchanged (mailbox: 1 = CSn low, 2 = shift one byte, 3 = CSn high).
SCLK = P1, SI (MOSI) = P2, CSn = P3, SO (MISO) = input P1. GDO0/GDO2 are not wired.
The CC1101 access layer (single/burst register access, command strobes, status registers, FIFO, PATABLE) lives here, on the host.
A CC1101 model (register file with datasheet reset values, status byte with CHIP_RDYn / STATE / FIFO_BYTES_AVAILABLE, 64 byte
TX and RX FIFOs, PATABLE, strobes with state changes and latencies, TX underflow, SO high while the crystal wakes up after
SRES / SPWD) answers on SO.  Expected sigrok annotations are built from what the host meant to send and what the model returned,
never from the firmware or from the decoder.

Run:  cd /srv/asic-comp/blind/cc1101 && SIGROK_PREFIX=/tmp/sigrok/root python3 check.py
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
from harness import Bench, step_defs, ROOT  # noqa: E402

# ---- register map (CC1101 datasheet, SWRS061)
CFG = ["IOCFG2", "IOCFG1", "IOCFG0", "FIFOTHR", "SYNC1", "SYNC0", "PKTLEN", "PKTCTRL1", "PKTCTRL0", "ADDR", "CHANNR", "FSCTRL1",
       "FSCTRL0", "FREQ2", "FREQ1", "FREQ0", "MDMCFG4", "MDMCFG3", "MDMCFG2", "MDMCFG1", "MDMCFG0", "DEVIATN", "MCSM2", "MCSM1",
       "MCSM0", "FOCCFG", "BSCFG", "AGCCTRL2", "AGCCTRL1", "AGCCTRL0", "WOREVT1", "WOREVT0", "WORCTRL", "FREND1", "FREND0",
       "FSCAL3", "FSCAL2", "FSCAL1", "FSCAL0", "RCCTRL1", "RCCTRL0", "FSTEST", "PTEST", "AGCTEST", "TEST2", "TEST1", "TEST0"]
RESET = [0x29, 0x2E, 0x3F, 0x07, 0xD3, 0x91, 0xFF, 0x04, 0x45, 0x00, 0x00, 0x0F, 0x00, 0x1E, 0xC4, 0xEC, 0x8C, 0x22, 0x02, 0x22,
         0xF8, 0x47, 0x07, 0x30, 0x04, 0x36, 0x6C, 0x03, 0x40, 0x91, 0x87, 0x6B, 0xFB, 0xB6, 0x10, 0xE9, 0x2A, 0x00, 0x1F, 0x41,
         0x00, 0x59, 0x7F, 0x3F, 0x88, 0x31, 0x0B]
assert len(CFG) == len(RESET) == 0x2F
ADDR = {n: i for i, n in enumerate(CFG)}
STATUS_REG = {"PARTNUM": 0x30, "VERSION": 0x31, "FREQEST": 0x32, "LQI": 0x33, "RSSI": 0x34, "MARCSTATE": 0x35, "PKTSTATUS": 0x38,
              "TXBYTES": 0x3A, "RXBYTES": 0x3B}
STROBE = {"SRES": 0x30, "SFSTXON": 0x31, "SXOFF": 0x32, "SCAL": 0x33, "SRX": 0x34, "STX": 0x35, "SIDLE": 0x36, "SWOR": 0x38,
          "SPWD": 0x39, "SFRX": 0x3A, "SFTX": 0x3B, "SNOP": 0x3D}
IDLE, RX, TX, FSTXON, CALIB, SETTLING, RXOVF, TXUNF = range(8)
MARC = {IDLE: 0x01, RX: 0x0D, TX: 0x13, FSTXON: 0x12, CALIB: 0x08, RXOVF: 0x11, TXUNF: 0x16}
# state names from the datasheet. The sigrok decoder calls state 7 TXFIFO_OVERFLOW (the datasheet says TXFIFO_UNDERFLOW).
STATE_NAME = ["IDLE", "RX", "TX", "FSTXON", "CALIBRATE", "SETTLING", "RXFIFO_OVERFLOW", "TXFIFO_UNDERFLOW"]
DECODER_STATE_NAME = {**dict(enumerate(STATE_NAME)), 7: "TXFIFO_OVERFLOW"}

CAL_TIME, TX_LATENCY, RESET_TIME, WAKE_TIME = 30000, 40000, 3000, 2000   # clocks, model times (a host transaction takes ~5000)


class Cc1101:
    """Pin level SPI mode 0 slave. SCLK = chip out P1, SI = P2, CSn = P3; drives SO on input pin P1."""

    def __init__(self):
        self.reset()
        self.sleeping = False
        self.busy_until = 0
        self.sent = []                    # packets put on the air: dicts
        self.cs_p = self.sck_p = None
        self.waiting = False
        self.cycle = 0
        self.resp_fn = None

    def reset(self):
        self.regs = list(RESET)
        self.patable = [0xC6, 0, 0, 0, 0, 0, 0, 0]
        self.state = IDLE
        self.tx, self.rx = [], []
        self.timer = None                 # (cycle, action)
        self.rssi, self.lqi = 0x00, 0x00
        self.txunf = False

    # ---- status
    def status(self, rw):
        """STATUS byte: CHIP_RDYn | STATE | FIFO_BYTES_AVAILABLE (RX bytes when the header's R/W bit is 1, else TX bytes free)."""
        n = len(self.rx) if rw else 64 - len(self.tx)
        return (self.state << 4) | min(n, 15)

    def status_reg(self, a):
        if a == 0x30:
            return 0x00
        if a == 0x31:
            return 0x14
        if a == 0x34:
            return self.rssi
        if a == 0x33:
            return self.lqi
        if a == 0x35:
            return MARC[self.state] if self.state != IDLE or not self.sleeping else 0x00
        if a == 0x3A:
            return len(self.tx) | (0x80 if self.txunf else 0)
        if a == 0x3B:
            return len(self.rx) | (0x80 if self.state == RXOVF else 0)
        return 0

    # ---- strobes
    def strobe(self, a, cycle):
        if a == 0x30:                                    # SRES
            self.reset()
            self.busy_until = cycle + RESET_TIME
            self.waiting = True
        elif a == 0x33:                                  # SCAL (from IDLE)
            if self.state == IDLE:
                self.state = CALIB
                self.timer = (cycle + CAL_TIME, self.end_cal)
        elif a == 0x34:                                  # SRX
            if self.state in (IDLE, TX, FSTXON):
                self.state = RX
        elif a == 0x35:                                  # STX
            if self.state in (IDLE, RX, FSTXON):
                self.state = TX
                self.timer = (cycle + TX_LATENCY, self.end_tx)
        elif a == 0x36 or a == 0x32:                     # SIDLE / SXOFF
            self.state, self.timer = IDLE, None
        elif a == 0x31:                                  # SFSTXON
            if self.state == IDLE:
                self.state = FSTXON
        elif a == 0x39:                                  # SPWD: sleep when CSn goes high
            self.sleeping = True
        elif a == 0x3A:                                  # SFRX (only in IDLE / RXFIFO_OVERFLOW)
            if self.state in (IDLE, RXOVF):
                self.rx = []
                self.state = IDLE
        elif a == 0x3B:                                  # SFTX (only in IDLE / TXFIFO_UNDERFLOW)
            if self.state in (IDLE, TXUNF):
                self.tx, self.txunf = [], False
                self.state = IDLE

    def end_cal(self):
        self.state = IDLE

    def end_tx(self):
        """Packet leaves the antenna. PKTCTRL0[1:0]: 0 fixed (PKTLEN), 1 variable (length byte first)."""
        mode = self.regs[ADDR["PKTCTRL0"]] & 3
        if mode == 1:
            n = self.tx[0] if self.tx else 0
            need = 1 + n
        else:
            n = self.regs[ADDR["PKTLEN"]]
            need = n
        if len(self.tx) < need or not self.tx:
            self.state, self.txunf = TXUNF, True         # FIFO ran dry in the middle of a packet
            return
        raw, self.tx = self.tx[:need], self.tx[need:]
        freq = (self.regs[ADDR["FREQ2"]] << 16) | (self.regs[ADDR["FREQ1"]] << 8) | self.regs[ADDR["FREQ0"]]
        self.sent.append({"payload": bytes(raw[1:] if mode == 1 else raw), "sync": (self.regs[ADDR["SYNC1"]], self.regs[ADDR["SYNC0"]]),
                          "freq_hz": 26e6 / 65536 * freq, "channel": self.regs[ADDR["CHANNR"]], "pa": self.patable[0]})
        self.state = IDLE                                # TXOFF_MODE = 0 (MCSM1 default 0x30)

    def air_receive(self, payload, rssi=0xA0, lqi_crc_ok=0x85):
        """A packet arrives over the air (variable length, APPEND_STATUS): length byte, payload, RSSI, LQI|CRC_OK go to the RX FIFO."""
        if self.state != RX:
            return False
        data = [len(payload)] + list(payload)
        if self.regs[ADDR["PKTCTRL1"]] & 4:
            data += [rssi, lqi_crc_ok]
        if len(self.rx) + len(data) > 64:
            self.state = RXOVF
            return False
        self.rx += data
        self.rssi, self.lqi = rssi, lqi_crc_ok & 0x7F
        self.state = IDLE                                # RXOFF_MODE = 0
        return True

    # ---- the serial interface
    def header(self, c, cycle):
        """The header byte has arrived: decide what follows (and run a strobe)."""
        self.burst, self.a = (c >> 6) & 1, c & 0x3F
        if self.a >= 0x30 and self.a not in (0x3E, 0x3F):
            if self.burst and self.rw:
                self.kind = "status"                      # 0xC0 | addr
            else:
                self.kind = "strobe"
                self.strobe(self.a, cycle)
        elif self.a == 0x3E:
            self.kind = "patable"
        elif self.a == 0x3F:
            self.kind = "fifo"
        else:
            self.kind = "cfg"

    def read_byte(self, k):
        if k > 0 and not self.burst:
            return 0                                      # a single access moves one data byte only
        if self.kind == "cfg":
            i = self.a + (k if self.burst else 0)
            return self.regs[i] if i < 0x2F else 0
        if self.kind == "status":
            return self.status_reg(self.a + k)
        if self.kind == "patable":
            return self.patable[k % 8 if self.burst else 0]
        if self.kind == "fifo":
            return self.rx.pop(0) if self.rx else 0
        return 0

    def write_byte(self, k, d):
        if k > 0 and not self.burst:
            return                                        # a single access takes one data byte only
        if self.kind == "cfg":
            if self.a + k < 0x2F:
                self.regs[self.a + k] = d
        elif self.kind == "patable":
            self.patable[k % 8] = d
        elif self.kind == "fifo":
            if len(self.tx) < 64:
                self.tx.append(d)

    def __call__(self, bench, cycle):
        sck, mosi, cs = bench.out(1), bench.out(2), bench.out(3)
        if self.timer and cycle >= self.timer[0]:
            act = self.timer[1]
            self.timer = None
            act()
        if self.cs_p is not None:
            if self.cs_p and not cs:                      # CSn falls: SO is CHIP_RDYn until the crystal runs
                if self.sleeping:
                    self.busy_until, self.sleeping = cycle + WAKE_TIME, False
                    self.state = IDLE
                self.waiting = cycle < self.busy_until
                self.n = self.nbits = self.rx_sh = self.rw = 0
                self.kind = None
                self.out_byte = None
                bench.set_pin(1, 1 if self.waiting else 0)
            if not cs and self.waiting and cycle >= self.busy_until:
                self.waiting = False
                bench.set_pin(1, 0)                       # ready: SO falls
            if not cs and not self.cs_p and sck != self.sck_p and not self.waiting:
                if sck:                                   # rising edge: sample SI
                    self.rx_sh = ((self.rx_sh << 1) | mosi) & 0xFF
                    self.nbits += 1
                    if self.n == 0 and self.nbits == 1:
                        self.rw = mosi                    # R/W bit of the header
                else:                                     # falling edge: next SO bit
                    if self.nbits == 8:
                        if self.n == 0:
                            self.header(self.rx_sh, cycle)
                        elif not self.rw:
                            self.write_byte(self.n - 1, self.rx_sh)
                        self.n += 1
                        self.nbits = self.rx_sh = 0
                        self.out_byte = self.read_byte(self.n - 1) if self.rw and self.kind != "strobe" else None
                        if self.waiting or cycle < self.busy_until:     # SRES just ran: CHIP_RDYn high again
                            self.waiting = True
                            bench.set_pin(1, 1)
                            self.sck_p, self.cs_p = sck, cs
                            return
                    so = self.out_byte if self.out_byte is not None else self.status(self.rw)
                    bench.set_pin(1, (so >> (7 - self.nbits)) & 1)
        self.sck_p, self.cs_p = sck, cs


# ---- host side
class Host:
    def __init__(self, bench):
        self.b = bench
        self.log = []                  # expected sigrok annotations, in the order the decoder emits them

    def cmd(self, c, d=0):
        self.b.send(0, (c << 8) | d)
        for _ in range(400):
            self.b.run(40)
            if self.b.stat() & 0x1000:
                return self.b.recv(0)
        raise AssertionError("firmware did not reply")

    def so(self):
        return (self.b.chip.ui_in >> 1) & 1

    def wait_so_low(self, limit=400):
        for _ in range(limit):
            if not self.so():
                return
            self.b.run(50)
        raise AssertionError("SO never went low (CC1101 not ready)")

    def txn(self, data, wait_after=False):
        """CSn low, wait for SO low (crystal running), the bytes, CSn high. Returns the bytes seen on SO."""
        self.cmd(1)
        self.wait_so_low()
        got = [self.cmd(2, x) for x in data]
        if wait_after:
            self.wait_so_low()
        self.cmd(3)
        return got

    # -- the annotations the decoder must show
    def status_ann(self, st, kind):
        """kind: 'Strobe', 'Write', 'Burst write', 'Read', 'Burst read', 'Status read'."""
        state, n = (st >> 4) & 7, st & 15
        # datasheet: R/W = 1 gives RX bytes available, R/W = 0 gives TX bytes free.  The sigrok decoder compares the command
        # with 'Single read' instead of 'Read', so a plain single Read is labelled as TX FIFO (decoder quirk, asserted here).
        rx = kind in ("Burst read", "Status read")
        txt = "Status = %02X; " % st + ("CHIP_RDYn is high! " if st & 0x80 else "") + \
              "STATE is %s, %d bytes %s" % (DECODER_STATE_NAME[state], n, "available in RX FIFO" if rx else "free in TX FIFO")
        self.log.append(txt)

    def strobe(self, name):
        r = self.txn([0x80 * 0 | STROBE[name]], wait_after=(name == "SRES"))
        self.log.append("Strobe " + name)
        self.status_ann(r[0], "Strobe")
        return r[0]

    def write(self, name, val):
        a = ADDR[name]
        r = self.txn([a, val])
        self.status_ann(r[0], "Write")
        self.log.append("Write: %s (%02X) = %02X" % (name, a, val))

    def burst_write(self, name, vals):
        a = ADDR[name]
        r = self.txn([0x40 | a] + list(vals))
        self.status_ann(r[0], "Burst write")
        self.log.append("Burst write: %s (%02X) = %s" % (name, a, " ".join("%02X" % v for v in vals)))

    def read(self, name):
        a = ADDR[name]
        r = self.txn([0x80 | a, 0])
        self.status_ann(r[0], "Read")
        self.log.append("Read: %s (%02X) = %02X" % (name, a, r[1]))
        return r[1]

    def burst_read(self, name, n):
        a = ADDR[name]
        r = self.txn([0xC0 | a] + [0] * n)
        self.status_ann(r[0], "Burst read")
        self.log.append("Burst read: %s (%02X) = %s" % (name, a, " ".join("%02X" % v for v in r[1:])))
        return r[1:]

    def status_read(self, name):
        a = STATUS_REG[name]
        r = self.txn([0xC0 | a, 0])
        self.status_ann(r[0], "Status read")
        self.log.append("Status read: %s (%02X) = %02X" % (name, a, r[1]))
        return r[1]

    def patable(self, vals=None, n=1):
        """vals: burst write 8 (or fewer) bytes; None: burst read n bytes; n == 1 with vals: single write."""
        if vals is not None:
            hdr = 0x3E if len(vals) == 1 else 0x7E
            r = self.txn([hdr] + list(vals))
            self.status_ann(r[0], "Write" if hdr == 0x3E else "Burst write")
            self.log.append("%s: PATABLE (3E) = %s" % ("Write" if hdr == 0x3E else "Burst write", " ".join("%02X" % v for v in vals)))
            return None
        hdr = 0xBE if n == 1 else 0xFE
        r = self.txn([hdr] + [0] * n)
        self.status_ann(r[0], "Read" if n == 1 else "Burst read")
        self.log.append("%s: PATABLE (3E) = %s" % ("Read" if n == 1 else "Burst read", " ".join("%02X" % v for v in r[1:])))
        return r[1:]

    def fifo_write(self, vals):
        hdr = 0x3F if len(vals) == 1 else 0x7F
        r = self.txn([hdr] + list(vals))
        k = "Write" if hdr == 0x3F else "Burst write"
        self.status_ann(r[0], k)
        self.log.append("%s: FIFO (3F) = %s" % (k, " ".join("%02X" % v for v in vals)))

    def fifo_read(self, n):
        hdr = 0xBF if n == 1 else 0xFF
        r = self.txn([hdr] + [0] * n)
        k = "Read" if hdr == 0xBF else "Burst read"
        self.status_ann(r[0], k)
        self.log.append("%s: FIFO (3F) = %s" % (k, " ".join("%02X" % v for v in r[1:])))
        return bytes(r[1:])

    def poll_idle(self, limit=40):
        for _ in range(limit):
            st = self.strobe("SNOP")
            if (st >> 4) & 7 == IDLE:
                return
        raise AssertionError("never returned to IDLE")


# ---- the scenario
CONFIG = [0x29, 0x2E, 0x06, 0x47, 0xD3, 0x91, 0x3D, 0x04, 0x05, 0x00, 0x00, 0x06, 0x00, 0x10, 0xB1, 0x3B, 0xCA, 0x83, 0x13, 0x22,
          0xF8, 0x15, 0x07, 0x30, 0x18, 0x16, 0x6C, 0x43, 0x40, 0x91, 0x87, 0x6B, 0xFB, 0x56, 0x10, 0xE9, 0x2A, 0x00, 0x1F, 0x41,
          0x00, 0x59, 0x7F, 0x3F, 0x81, 0x35, 0x09]     # SmartRF style: 433.92 MHz, 2-FSK, variable length packets, CRC
assert len(CONFIG) == 0x2F
PATABLE = [0x60, 0x50, 0x84, 0x8E, 0xC0, 0xC8, 0xC2, 0x00]
MSG_A = b"Hello CC1101!"
MSG_B = bytes([0x00, 0x01, 0x7E, 0x7F, 0x80, 0xA5, 0xFE, 0xFF] + list(range(0x30, 0x3C)))         # 20 bytes, binary and printable
RX_A = b"pong:42\x00\xFF"
RX_B = bytes([0xDE, 0xAD, 0xBE, 0xEF, 0x00])
HALF = int(os.environ.get("HALF", "80"))      # clocks per half SCLK period (80 default; 58 is the smallest the certifier proves)


def main():
    b = Bench()
    b.own_pins({1: 0, 2: 0, 3: 0})
    defs = step_defs(HALF)
    defs["MISOPIN"] = 1
    b.load(0, open(os.path.join(ROOT, "programs", "spi_host.pws")).read(), defs)
    b.start(0b0001)
    b.run(300)
    dev = Cc1101()
    b.chip.hooks.append(lambda chip: dev(b, chip.cycle))      # the model sees every clock, also during host frames
    h = Host(b)

    # 1. reset (CSn low, wait SO low, SRES, wait SO low), chip identity, reset values
    st = h.strobe("SRES")
    assert st >> 4 == IDLE, hex(st)
    assert h.status_read("PARTNUM") == 0x00
    assert h.status_read("VERSION") == 0x14
    assert h.read("IOCFG0") == 0x3F and h.read("FSCTRL1") == 0x0F and h.read("PKTCTRL0") == 0x45
    assert h.burst_read("FREQ2", 3) == [0x1E, 0xC4, 0xEC]
    assert h.status_read("MARCSTATE") == 0x01

    # 2. the whole register block in one burst, read back in one burst; single writes; PATABLE
    h.burst_write("IOCFG2", CONFIG)
    assert h.burst_read("IOCFG2", 0x2F) == CONFIG
    assert dev.regs == CONFIG
    h.write("CHANNR", 5)
    h.write("ADDR", 0x42)
    h.burst_write("SYNC1", [0x12, 0x34])
    f_hz = 868.3e6
    fw = round(f_hz / (26e6 / 65536))
    h.burst_write("FREQ2", [fw >> 16, (fw >> 8) & 255, fw & 255])
    assert h.burst_read("FREQ2", 3) == [fw >> 16, (fw >> 8) & 255, fw & 255]
    assert h.read("CHANNR") == 5 and h.read("ADDR") == 0x42
    assert h.burst_read("SYNC1", 2) == [0x12, 0x34]
    h.patable(PATABLE)
    assert h.patable(n=8) == PATABLE
    h.patable([0xC0])
    assert h.patable(n=1) == [0xC0]
    assert dev.patable[0] == 0xC0 and dev.patable[1:] == PATABLE[1:]

    # 3. calibrate
    st = h.strobe("SCAL")
    st = h.strobe("SNOP")
    assert (st >> 4) & 7 == CALIB, hex(st)
    assert h.status_read("MARCSTATE") == 0x08
    h.poll_idle()

    # 4. transmit packet A: FIFO gets length byte + payload in one burst, STX, wait for IDLE
    h.strobe("SFTX")
    h.fifo_write([len(MSG_A)] + list(MSG_A))
    assert h.status_read("TXBYTES") == len(MSG_A) + 1
    h.strobe("STX")
    st = h.strobe("SNOP")
    assert (st >> 4) & 7 == TX, hex(st)
    h.poll_idle()
    assert h.status_read("TXBYTES") == 0
    p = dev.sent[-1]
    assert p["payload"] == MSG_A and p["sync"] == (0x12, 0x34) and p["channel"] == 5 and p["pa"] == 0xC0, p
    assert abs(p["freq_hz"] - f_hz) < 400, p

    # 5. packet B: binary payload, length byte and first bytes written one FIFO byte at a time (single access), then a burst
    h.strobe("SFTX")
    for v in [len(MSG_B)] + list(MSG_B[:3]):
        h.fifo_write([v])
    h.fifo_write(list(MSG_B[3:]))
    assert h.status_read("TXBYTES") == len(MSG_B) + 1
    h.strobe("STX")
    h.poll_idle()
    assert dev.sent[-1]["payload"] == MSG_B, dev.sent[-1]
    assert [q["payload"] for q in dev.sent] == [MSG_A, MSG_B]

    # 6. TX FIFO underflow: length byte says 10, only 3 bytes follow
    h.fifo_write([10, 1, 2, 3])
    h.strobe("STX")
    for _ in range(40):
        if (h.strobe("SNOP") >> 4) & 7 == TXUNF:
            break
    else:
        raise AssertionError("no TXFIFO underflow")
    assert h.status_read("MARCSTATE") == 0x16
    assert h.status_read("TXBYTES") == 0x80 | 4
    h.strobe("SFTX")
    assert h.strobe("SNOP") >> 4 == IDLE and len(dev.tx) == 0
    assert len(dev.sent) == 2

    # 7. receive: packet A read with one burst from the FIFO, packet B with single FIFO reads
    h.strobe("SRX")
    st = h.strobe("SNOP")
    assert (st >> 4) & 7 == RX
    assert dev.air_receive(RX_A, rssi=0xA0, lqi_crc_ok=0x85)
    n = h.status_read("RXBYTES")
    assert n == len(RX_A) + 3, n                  # length byte + payload + RSSI + LQI/CRC
    got = h.fifo_read(n)
    assert got == bytes([len(RX_A)]) + RX_A + bytes([0xA0, 0x85]), got
    assert h.status_read("RSSI") == 0xA0 and h.status_read("LQI") == 0x05
    h.strobe("SRX")
    assert dev.air_receive(RX_B, rssi=0x77, lqi_crc_ok=0xC3)
    n = h.status_read("RXBYTES")
    assert n == len(RX_B) + 3
    got = bytes(h.fifo_read(1)[0] for _ in range(n))
    assert got == bytes([len(RX_B)]) + RX_B + bytes([0x77, 0xC3]), got
    assert h.status_read("RXBYTES") == 0
    h.strobe("SFRX")

    # 8. sleep and wake: SPWD, CSn low, SO stays high until the (modelled) crystal is up, then SNOP
    h.strobe("SIDLE")
    h.strobe("SPWD")
    t0 = b.cycle
    st = h.strobe("SNOP")
    assert b.cycle - t0 >= WAKE_TIME - 200, "host did not wait for SO"
    assert st >> 4 == IDLE
    assert b.stat() & 0xF0 == 0, "late flag set"
    print(f"firmware ran {b.cycle} clocks, {len(h.log)} decoder annotations expected")

    # ---- sigrok: SPI decoder stacked with cc1101
    ch = [("uo", 1), ("uo", 2), ("ui", 1), ("uo", 3)]       # SCLK, SI, SO, CSn
    spec = "spi:clk=0:mosi=1:miso=2:cs=3:cpol=0:cpha=0:cs_polarity=active-low,cc1101"
    lines = b.decode(ch, spec, "cc1101", rate=60_000_000)
    got = [l.split(": ", 1)[1] if ": " in l else l for l in lines]
    if os.environ.get("PROBE"):
        print("\n".join(got))
    bad = [g for g in got if "arning" in g or "excess" in g or "missing" in g or "unknown" in g or "unhandled" in g]
    assert not bad, bad
    assert got == h.log, next(((i, g, e) for i, (g, e) in enumerate(zip(got, h.log)) if g != e), (len(got), len(h.log)))
    # named facts, independent of the log machinery
    hx = lambda m: " ".join("%02X" % x for x in m)
    assert "Strobe SRES" in got and "Strobe STX" in got and "Strobe SRX" in got and "Strobe SPWD" in got and "Strobe SCAL" in got
    assert "Burst write: FIFO (3F) = %s" % hx([len(MSG_A)] + list(MSG_A)) in got
    assert "Burst write: FIFO (3F) = %s" % hx(MSG_B[3:]) in got
    assert "Burst read: FIFO (3F) = %s" % hx([len(RX_A)] + list(RX_A) + [0xA0, 0x85]) in got
    assert "Burst write: IOCFG2 (00) = %s" % hx(CONFIG) in got
    assert "Burst write: PATABLE (3E) = %s" % hx(PATABLE) in got
    assert "Burst write: FREQ2 (0D) = %s" % hx([fw >> 16, (fw >> 8) & 255, fw & 255]) in got
    assert "Status read: VERSION (31) = 14" in got and "Write: CHANNR (0A) = 05" in got
    assert any("STATE is TX," in g for g in got) and any("STATE is RX," in g for g in got)
    assert any("STATE is CALIBRATE," in g for g in got)
    assert any("CHIP_RDYn" not in g and "STATE is IDLE" in g for g in got)
    print("PASS")


if __name__ == "__main__":
    main()
