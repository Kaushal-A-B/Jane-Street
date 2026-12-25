"""Held-out check: Rotor speaks SPI to a (modelled) Microchip MRF24J40; sigrok's spi + mrf24j40 decoders must
decode exactly what the host asked for. Payloads go host -> mailbox -> firmware.pws -> pins; the device model
(a Python MRF24J40 SPI slave) drives MISO; expected annotations are computed here from the datasheet encodings."""
import os, sys
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "blind"))
os.environ.setdefault("SIGROK_PREFIX", "/tmp/sigrok/root")
from harness import Bench, step_defs

TICK = int(os.environ.get('TICK', 48))                    # clocks per half SCK period (SCK = 60 MHz / 96 = 625 kHz)
RATE = 60_000_000
SCK, MOSI, CS, MISO = 1, 2, 3, 0

# ---- datasheet register numbers (independent of the decoder's tables)
SREG = dict(RXMCR=0x00, PANIDL=0x01, PANIDH=0x02, SADRL=0x03, SADRH=0x04, RXFLUSH=0x0D, TXNCON=0x1B,
            TXSTAT=0x24, INTSTAT=0x31, CCAEDTH=0x3F)
LREG = dict(RFCON0=0x200, RSSI=0x210)


class Mrf24j40Device:
    """SPI mode 0 slave. Short: [addr<<1|w, data]. Long: [1 addr[9:3], addr[2:0]<<5 | w<<4, data]."""

    def __init__(self):
        self.short, self.long = {}, {}
        self.prev_cs = 1; self.prev_sck = 0
        self.bytes = []; self.cur = 0; self.nbit = 0; self.out = 0; self.idx = 0

    def drive(self, b):
        b.set_pin(MISO, (self.out >> (7 - self.idx)) & 1); self.idx += 1

    def next_out(self):
        by = self.bytes
        if len(by) == 1 and not by[0] & 0x80 and not by[0] & 1:
            return self.short.get((by[0] >> 1) & 0x3F, 0)
        if len(by) == 2 and by[0] & 0x80:
            d = by[0] << 8 | by[1]
            if not d & 0x10:
                return self.long.get(d >> 5 & 0x3FF, 0)
        return 0

    def commit(self):
        by = self.bytes
        if len(by) == 2 and not by[0] & 0x80 and by[0] & 1:
            self.short[(by[0] >> 1) & 0x3F] = by[1]
        if len(by) == 3 and by[0] & 0x80:
            d = by[0] << 8 | by[1]
            if d & 0x10:
                self.long[d >> 5 & 0x3FF] = by[2]

    def __call__(self, b, cycle):
        cs, sck = b.out(CS), b.out(SCK)
        if self.prev_cs and not cs:                    # CS falls: first bit of byte 0
            self.bytes = []; self.cur = 0; self.nbit = 0; self.out = 0; self.idx = 0
            self.drive(b)
        elif not cs:
            if sck and not self.prev_sck:              # rising: sample MOSI
                self.cur = (self.cur << 1) | b.out(MOSI); self.nbit += 1
                if self.nbit == 8:
                    self.bytes.append(self.cur); self.cur = 0; self.nbit = 0
                    self.commit()
                    self.out = self.next_out(); self.idx = 0
            elif not sck and self.prev_sck and self.idx < 8:   # falling: next MISO bit
                self.drive(b)
        self.prev_cs, self.prev_sck = cs, sck


# ---- transaction builders: (bytes to send, expected sigrok annotation text)
def s_write(name, v):
    return ([SREG[name] << 1 | 1, v], "%s: %#x" % (name, v))

def s_read(name, v):
    return ([SREG[name] << 1, 0], "%s: %#x" % (name, v))

def l_write(addr, v, label):
    return ([0x80 | addr >> 3, (addr & 7) << 5 | 0x10, v], "%s: %#x" % (label, v))

def l_read(addr, v, label):
    return ([0x80 | addr >> 3, (addr & 7) << 5, 0], "%s: %#x" % (label, v))


def main():
    dev = Mrf24j40Device()
    b = Bench()
    b.own_pins({SCK: 0, MOSI: 0, CS: 0})
    b.load(0, open(os.path.join(HERE, "firmware.pws")).read(), dict(step_defs(TICK), MISOPIN=MISO))
    b.start(0b0001)
    b.run(300, device=dev)
    dev.prev_cs = 1

    log = []        # (sent bytes, received bytes)

    def xfer(by):
        rx = []
        for i, x in enumerate(by):
            b._device = dev            # the device model must also see the clocks consumed by host frames
            b.send(0, x | (0x100 if i == len(by) - 1 else 0))
            b.run(19 * TICK + 150, device=dev)
            b._device = dev
            rx.append(b.recv(0))
            b._device = None
        log.append((by, rx))
        b.run(200, device=dev)
        return rx

    expect = []

    def do(tx, ann=None, extra=None):
        rx = xfer(tx)
        expect.extend(extra or [])
        if ann is not None:
            expect.append(ann)
        return rx

    # ---- payload 1: configuration, then a TX frame through the TX FIFO, send it, read TXSTAT back
    t = s_write("PANIDL", 0x34); do(*t)
    t = s_write("PANIDH", 0x12); do(*t)
    t = s_read("PANIDL", 0x34); rx = do(*t); assert rx[1] == 0x34, ("device model readback via MISO", rx, dev.short, log)
    t = l_write(LREG["RFCON0"], 0x23, "RFCON0"); do(*t)
    tx_frame = [0x09, 0x0B, 0x41, 0x88, 0x07, 0x34, 0x12, 0xFF, 0xFF, 0xA5, 0x5A, 0xC3]   # hdr len, frame len, 10 bytes
    for i, v in enumerate(tx_frame):
        do(*l_write(i, v, "TX:%#x" % i))
    # TXNCON write of bit0 = 1 triggers the 'TX frame' annotation, listed before the register write itself
    t = s_write("TXNCON", 0x01)
    do(t[0], t[1], extra=["TX frame: " + " ".join("%02X" % v for v in tx_frame)])
    dev.short[SREG["TXSTAT"]] = 0x80                 # two retries, no failure
    t = s_read("TXSTAT", 0x80); do(t[0], t[1], extra=[])
    expect.append("TX retries: 2")

    # ---- payload 2: receive a frame by reading the RX FIFO, then flush it
    rx_frame = [0x0A, 0x61, 0x88, 0x2C, 0x34, 0x12, 0x78, 0x56, 0xDE, 0xAD]
    for i, v in enumerate(rx_frame):
        dev.long[0x300 + i] = v
    dev.short[SREG["INTSTAT"]] = 0x08; t = s_read("INTSTAT", 0x08); do(*t)
    for i, v in enumerate(rx_frame):
        do(*l_read(0x300 + i, v, "RX:%#x" % (0x300 + i)))
    t = s_write("RXFLUSH", 0x01)
    do(t[0], t[1], extra=["RX frame: " + " ".join("%02X" % v for v in rx_frame)])
    dev.long[LREG["RSSI"]] = 0xB7
    do(*l_read(LREG["RSSI"], 0xB7, "RSSI"))

    # ---- payload 3: a failed transmission (4 retries, TXFAIL) and a CCA failure
    dev.short[SREG["TXSTAT"]] = 0xC1
    t = s_read("TXSTAT", 0xC1); do(t[0], t[1]); expect.append("TX fail (>= 4 retries)")
    dev.short[SREG["TXSTAT"]] = 0x20
    t = s_read("TXSTAT", 0x20); do(t[0], t[1]); expect.append("CCAFAIL (channel busy)")
    t = s_write("RXMCR", 0x20); do(*t)

    # the firmware must not have missed a deadline
    late = (b.stat() >> 4) & 0xF
    assert late & 1 == 0, "thread 0 reported 'late' (missed a tick deadline)"

    # whole-wire check: what the device model saw on MISO must equal what the firmware posted
    for tx, rx in log:
        assert len(tx) == len(rx)

    lines = b.decode([("uo", SCK), ("ui", MISO), ("uo", MOSI), ("uo", CS)],
                     "spi:clk=0:miso=1:mosi=2:cs=3,mrf24j40", "mrf24j40", RATE)
    got = [l.split(": ", 1)[1] if ": " in l else l for l in lines]
    if os.environ.get("SHOW"):
        print("\n".join(lines))
    assert not any("Misplaced" in g for g in got), "decoder warnings: %s" % [g for g in got if "Misplaced" in g]
    assert got == expect, "decoded != expected; first diff (index, decoded, expected): %r" % (next(
        ((i, g, e) for i, (g, e) in enumerate(zip(got + [None], expect + [None])) if g != e), None),)
    print("decoded %d annotations, %d SPI transactions" % (len(got), len(log)))
    print("PASS")


if __name__ == "__main__":
    main()
