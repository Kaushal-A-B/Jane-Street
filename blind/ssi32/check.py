"""SSI32 (Bosch 32-bit synchronous serial interface, sigrok `ssi32` stacked on `spi`) on the Pinwheel model.

Firmware: programs/spi_host.pws, reused UNCHANGED (mailbox: 1 = CS low, 2 = shift one byte, 3 = CS high; mode 0, 8 bits).
SCK = P1, MOSI = P2, CS = P3 (active low), MISO = input P1.

Frame layout, as read from sigrok's ssi32/pd.py (the decoder is the only specification of the frame that we have):
  * a frame is `msgsize` bytes (decoder option, default 64) with CS low for the whole frame;
  * if the first MOSI byte has bit 7 clear it is a CTRL frame:  byte0 CTRL, byte1 LUN, byte2 SIZE, byte3 CRC, bytes 4.. DATA (SIZE bytes),
    the rest of the frame is padding; MISO carries its own CTRL header and data in the same frame (full duplex);
  * if the first MOSI byte has bit 7 set it is an ACK frame of 4 bytes: byte0 = ACK code, bytes 1..3 reserved. MISO byte0 is the ACK of the other side.
The decoder never checks the CRC byte. The CRC here is CRC-8 (poly 0x07) over CTRL, LUN, SIZE and DATA: an ASSUMPTION of this
check, since neither the decoder nor anything else we have defines the algorithm. It travels as an opaque byte.

The host side (the chip) sends the frames; a small device model on MISO answers in full duplex, one frame later (the response to
frame N is shifted out during frame N+1, as in any full-duplex request/response scheme). Expected annotations are computed here from the
frames that were meant to go out and the bytes the model returned; the firmware computes nothing.

Run:  cd /srv/asic-comp/blind/ssi32 && SIGROK_PREFIX=/tmp/sigrok/root python3 check.py
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
from harness import Bench, step_defs, ROOT  # noqa: E402

MSGSIZE = 64
HALF = int(os.environ.get("HALF", "80"))      # clocks per half SCK period


def crc8(bs):
    c = 0
    for b in bs:
        c ^= b
        for _ in range(8):
            c = ((c << 1) ^ 0x07) & 0xFF if c & 0x80 else (c << 1) & 0xFF
    return c


def ctrl_frame(ctrl, lun, data=b""):
    assert ctrl < 0x80 and len(data) <= MSGSIZE - 4
    hdr = [ctrl, lun, len(data)]
    f = hdr + [crc8(hdr + list(data))] + list(data)
    return f + [0] * (MSGSIZE - len(f))


def ack_frame(code):
    assert code & 0x80
    return [code, 0, 0, 0]


# ------------------------------------------------------------------ the device on MISO
class Ssi32Device:
    """SPI mode 0 slave. Receives frames, keeps them; the response to a frame is shifted out during the next one."""

    def __init__(self, handler):
        self.handler = handler           # handler(frame_bytes) -> bytes of the response frame for the next frame
        self.frames = []                 # frames received (MOSI)
        self.sent = []                   # frames shifted out (MISO)
        self.next_tx = ctrl_frame(0x00, 0)   # idle frame
        self.cs_p = self.sck_p = None
        self.cur = None
        self.tx = []

    def __call__(self, bench, cycle):
        sck, mosi, cs = bench.out(1), bench.out(2), bench.out(3)
        if self.cs_p is not None:
            if self.cs_p and not cs:                      # CS falls: start of frame
                self.cur, self.nbits, self.sh, self.tx = [], 0, 0, list(self.next_tx)
                self.tx += [0] * (MSGSIZE - len(self.tx))
                self.sent.append(list(self.tx))
                bench.set_pin(1, (self.tx[0] >> 7) & 1)
            elif not self.cs_p and cs and self.cur is not None:      # CS rises: frame done
                self.frames.append(self.cur)
                self.next_tx = list(self.handler(self.cur))
                self.cur = None
            if not cs and self.cur is not None and sck != self.sck_p:
                if sck:                                   # rising: sample MOSI
                    self.sh = ((self.sh << 1) | mosi) & 0xFF
                    self.nbits += 1
                    if self.nbits == 8:
                        self.cur.append(self.sh)
                        self.sh = self.nbits = 0
                else:                                     # falling: next MISO bit
                    n = len(self.cur)
                    bit = self.nbits
                    byte = self.tx[n] if n < len(self.tx) else 0
                    bench.set_pin(1, (byte >> (7 - bit)) & 1)
        self.sck_p, self.cs_p = sck, cs


# ------------------------------------------------------------------ the device's behaviour (a sensor hub, invented for the test)
class Hub:
    def __init__(self):
        self.regs = {}
        self.pending = None

    def __call__(self, f):
        if f[0] & 0x80:                         # ACK frame from the host: nothing to do, next frame is idle
            self.pending = None
            return ctrl_frame(0x00, 0)
        ctrl, lun, size = f[0], f[1], f[2]
        data = bytes(f[4:4 + size])
        if ctrl == 0x01:                        # write: store, ack in the next frame
            self.regs[lun] = data
            return ack_frame(0x81)[:4]
        if ctrl == 0x02:                        # read request: the answer is a CTRL frame in the next frame
            return ctrl_frame(0x82 & 0x7F, lun, self.regs.get(lun, b"\x00\x00"))
        if ctrl == 0x03:                        # bulk write
            self.regs[lun] = data
            return ack_frame(0x83)
        return ctrl_frame(0x00, 0)


def ann(frame_out, frame_in):
    """The decoder's annotations for one frame, from the bytes that were meant to be sent / that the device meant to send."""
    out = []
    if frame_out[0] & 0x80:
        out.append("> ACK:0x%02x" % frame_out[0])
        out.append("< ACK:0x%02x" % frame_in[0])
        return out

    def c(tag, f):
        s = "%s CTRL:0x%02x, LUN:0x%02x, SIZE:0x%02x, CRC:0x%02x" % (tag, f[0], f[1], f[2], f[3])
        if f[2]:
            s += ", DATA:0x" + "".join("%02x" % x for x in f[4:4 + f[2]])
        return s
    return [c(">", frame_out), c("<", frame_in)]


def main():
    b = Bench()
    b.own_pins({1: 0, 2: 0, 3: 0})
    defs = step_defs(HALF)
    defs["MISOPIN"] = 1
    b.load(0, open(os.path.join(ROOT, "programs", "spi_host.pws")).read(), defs)
    b.start(0b0001)
    b.run(300)
    hub = Hub()
    dev = Ssi32Device(hub)
    b.chip.hooks.append(lambda chip: dev(b, chip.cycle))      # the model sees every clock

    def cmd(c, d=0):
        b.send(0, (c << 8) | d)
        for _ in range(400):
            b.run(40)
            if b.stat() & 0x1000:
                return b.recv(0)
        raise AssertionError("firmware did not reply")

    def frame(bs):
        cmd(1)
        got = [cmd(2, x) for x in bs]
        cmd(3)
        return got

    log = []
    SENSOR = bytes([0x12, 0x34, 0x56, 0x78, 0x9A, 0xBC, 0xDE, 0xF0])
    BULK = bytes((i * 7 + 3) & 0xFF for i in range(MSGSIZE - 4))       # 60 bytes, the largest a CTRL frame can carry
    script = [
        ctrl_frame(0x01, 2, b"Hello"),            # write LUN 2
        ack_frame(0x81),                           # host-side ACK frame (decoder shows the device ACK byte of the previous request on MISO)
        ctrl_frame(0x01, 5, SENSOR),               # write LUN 5 with 8 bytes
        ack_frame(0x82),
        ctrl_frame(0x02, 5),                       # read LUN 5: size 0, response arrives in the next frame
        ctrl_frame(0x00, 0),                       # poll: the answer comes back on MISO
        ack_frame(0xC3),
        ctrl_frame(0x03, 7, BULK),                 # 60 byte bulk write
        ack_frame(0x80),
        ctrl_frame(0x02, 2),                       # read LUN 2
        ctrl_frame(0x00, 0),
    ]
    for f in script:
        n = len(f)
        got = frame(f)
        sent_miso = dev.sent[-1]
        assert got == sent_miso[:n], "MISO bytes the chip read back differ from what the device shifted out"
        log += ann(f, sent_miso)
    assert dev.frames == [f for f in script], "device saw different MOSI frames than the host meant to send"
    assert hub.regs[2] == b"Hello" and hub.regs[5] == SENSOR and hub.regs[7] == BULK
    assert b.stat() & 0xF0 == 0, "late flag set"

    ch = [("uo", 1), ("uo", 2), ("ui", 1), ("uo", 3)]       # SCK, MOSI, MISO, CS
    spec = "spi:clk=0:mosi=1:miso=2:cs=3:cpol=0:cpha=0:cs_polarity=active-low,ssi32"
    lines = b.decode(ch, spec, "ssi32", rate=60_000_000)
    got = [l.split(": ", 1)[1] if ": " in l else l for l in lines]
    if os.environ.get("PROBE"):
        print("\n".join(got))
    assert got == log, next(((i, g, e) for i, (g, e) in enumerate(zip(got, log)) if g != e), (len(got), len(log)))
    # at least two different frames, with data, in each direction
    assert sum(1 for g in got if g.startswith("> CTRL") and "DATA" in g) >= 3
    assert sum(1 for g in got if g.startswith("< CTRL") and "DATA" in g) >= 1
    print("sigrok ssi32 decoded %d annotations, all as expected" % len(got))
    print("sample:", got[0], "|", got[5])
    print("PASS")


if __name__ == "__main__":
    main()
