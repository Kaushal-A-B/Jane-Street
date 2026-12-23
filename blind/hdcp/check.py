"""HDCP over DDC (the HDCP port at I2C address 0x3A: Bksv, Aksv, An, Ri', Bcaps, Bstatus, KSV FIFO, V'H0-4, HDCP2Version, RxStatus,
Write_Message, Read_Message) on Pinwheel, decoded by sigrok `hdcp` stacked on `i2c`.

No new firmware: the unchanged programs/i2c_master.pws (mailbox commands 1 START, 2 WRITE, 3 READ+ACK, 4 READ+NACK, 5 STOP) runs on
thread 3, SCL = P8, SDA = P9 (open drain). The chip is the transmitter side (I2C master); the receiver (the display) is a Python model
of an HDCP port at 0x3A sitting on the bus in a per-clock hook, wired-AND resolved. The host sequences every bus event through the
mailbox (one word per event); the bytes of the keys, random numbers and messages are mailbox words, so they reach the pins through the
firmware. The model is NOT HDCP cryptography: no key exchange is computed (no device keys, no AES/RSA/SHA-1 of the HDCP spec); it
holds the registers and behaves like a port (offsets, auto-increment, FIFO-style message window, RxStatus length/ready/reauth bits) and
answers with fixed or hash-made stand-in bytes. sigrok's hdcp decoder only decodes which register or message is accessed, so that is
what is tested. The exact bytes are checked on the sigrok i2c layer and against what the chip read.

Two receivers are used one after the other: sink A (HDCP 1.4 + HDCP 2.2 capable, an HDMI sink with two devices behind it) and sink B (a
1.4-only repeater with different Bksv/Bstatus). HDCP 1.4 part: Bksv, Bcaps, write An, Aksv, Ainfo, Ri' x2, Bstatus, KSV FIFO, V'H0..H4,
Pj'. HDCP 2.2 part (sink A): HDCP2Version, write AKE_Init, RxStatus polled (not ready, then ready length 522), read AKE_Send_Cert (all
522 bytes), write AKE_No_stored_km (129 bytes), read AKE_Send_H_prime, write LC_Init, read LC_Send_L_prime, write SKE_Send_Eks, RxStatus
with a re-authentication request. Expected annotation texts and spans come from the operation list below, never from the firmware.

Run:  cd /srv/asic-comp/blind/hdcp && SIGROK_PREFIX=/tmp/sigrok/root python3 check.py
"""
import hashlib
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
from harness import Bench, step_defs, ROOT  # noqa: E402

SCL, SDA = 8, 9
S, W, RA, RN, P = 1, 2, 3, 4, 5
TICK = 150                  # clocks per quarter SCL period -> 100 kHz at 60 MHz (the DDC limit)
RATE = 60_000_000
ADDR = 0x3A

# HDCP port offsets
BKSV, RI, PJ, AKSV, AINFO, AN = 0x00, 0x08, 0x0A, 0x10, 0x15, 0x18
VH = (0x20, 0x24, 0x28, 0x2C, 0x30)
BCAPS, BSTATUS, KSVFIFO = 0x40, 0x41, 0x43
HDCP2VER, WRMSG, RXSTATUS, RDMSG = 0x50, 0x60, 0x70, 0x80


def valid_ksv(k):
    """A KSV is five bytes with exactly twenty 1 bits (and twenty 0 bits)."""
    return sum(bin(x).count("1") for x in k) == 20


class Sink:
    """The HDCP port of a display. State: registers, a FIFO window for KSV list and messages, HDCP 2.2 message flow."""

    def __init__(self, bksv, bcaps, bstatus, ksv_list, hdcp2, ri0, addr=ADDR):
        assert valid_ksv(bksv) and all(valid_ksv(k) for k in ksv_list)
        self.addr = addr
        self.bksv, self.bcaps, self.bstatus, self.ksv_list = bksv, bcaps, bstatus, b"".join(ksv_list)
        self.hdcp2 = hdcp2
        self.regs = {}                                     # written registers (An, Aksv, Ainfo)
        self.ri = ri0
        self.pj = 0x5A
        self.vprime = b"\x00" * 20
        self.pending = None                                # a message the sink wants the transmitter to read
        self.polls = 0
        self.reauth = False
        self.wbuf = []
        self.fifo_pos = 0
        self.msg_pos = 0
        self.log = []                                      # (what, bytes) the sink accepted
        self.ptr = 0
        self.nwr = 0
        self.rbytes = 0
        self.scl_p = self.sda_p = 1
        self.dev_low = 0
        self.state, self.cnt, self.sh, self.rw = "idle", 0, 0, 0
        self.tx = 0
        self.master_ack = False

    # ---- the port
    def reg_read(self, ptr):
        r = self.regs
        if BKSV <= ptr < BKSV + 5:
            return self.bksv[ptr - BKSV]
        if RI <= ptr < RI + 2:
            return (self.ri >> (8 * (ptr - RI))) & 0xFF
        if ptr == PJ:
            return self.pj
        if 0x20 <= ptr < 0x34:
            return self.vprime[ptr - 0x20]
        if ptr == BCAPS:
            return self.bcaps
        if BSTATUS <= ptr < BSTATUS + 2:
            return (self.bstatus >> (8 * (ptr - BSTATUS))) & 0xFF
        if ptr == KSVFIFO:
            v = self.ksv_list[self.fifo_pos] if self.fifo_pos < len(self.ksv_list) else 0
            self.fifo_pos += 1
            return v
        if ptr == HDCP2VER:
            return 0x04 if self.hdcp2 else 0x00
        if RXSTATUS <= ptr < RXSTATUS + 2:
            if self.pending is not None and self.polls >= 1:
                v = len(self.pending) | 0x400
            else:
                v = 0x800 if self.reauth else 0
            return (v >> (8 * (ptr - RXSTATUS))) & 0xFF
        if ptr == RDMSG:
            if self.pending is None:
                return 0
            v = self.pending[self.msg_pos]
            self.msg_pos += 1
            return v
        return 0

    def after_read(self, ptr):
        if ptr == RXSTATUS + 1 and self.pending is not None:
            self.polls += 1                                 # one status poll done
        if RI <= ptr < RI + 2 and ptr == RI + 1:
            self.ri = (self.ri + 0x1021) & 0xFFFF            # a new Ri' for the next frame group (stand-in sequence)

    def reg_write(self, ptr, v):
        if AN <= ptr < AN + 8 or AKSV <= ptr < AKSV + 5 or ptr == AINFO:
            self.regs[ptr] = v
            if ptr == AKSV + 4:                              # Aksv complete: the sink computes V' (a stand-in hash, not SHA-1/HDCP)
                an = bytes(self.regs[AN + i] for i in range(8))
                aksv = bytes(self.regs[AKSV + i] for i in range(5))
                self.vprime = hashlib.sha1(an + aksv + self.bksv).digest()
        elif ptr == WRMSG:
            self.wbuf.append(v)

    def end_write(self):
        if self.wbuf:
            m = bytes(self.wbuf)
            self.wbuf = []
            self.log.append(("msg", m))
            mid = m[0]
            if mid == 2:                                     # AKE_Init -> AKE_Send_Cert (1 + 521 bytes)
                self.pending = bytes([3]) + (hashlib.sha256(b"cert" + m[1:9]).digest() * 17)[:521]
            elif mid == 4:                                   # AKE_No_stored_km -> AKE_Send_H_prime (1 + 32)
                self.pending = bytes([7]) + hashlib.sha256(b"H" + m[1:9]).digest()
            elif mid == 9:                                   # LC_Init -> LC_Send_L_prime (1 + 32)
                self.pending = bytes([10]) + hashlib.sha256(b"L" + m[1:9]).digest()
            elif mid == 11:                                  # SKE_Send_Eks: done; the sink then asks for re-authentication
                self.pending = None
                self.reauth = True
            self.polls = 0
            self.msg_pos = 0

    def end_read(self):
        if self.rbytes and self.pending is not None and self.msg_pos >= len(self.pending):
            self.pending = None
            self.msg_pos = 0

    # ---- the bus
    def __call__(self, bench, cycle):
        scl = 0 if (bench.oe(SCL) and not bench.out(SCL)) else 1
        chip_sda_low = bool(bench.oe(SDA)) and not bench.out(SDA)
        sda = 0 if (chip_sda_low or self.dev_low) else 1
        sp, dp = self.scl_p, self.sda_p
        if scl and sp and dp != sda:                      # START / repeated START / STOP
            if self.state in ("wdata", "rdata"):
                self.end_write() if self.state == "wdata" else self.end_read()
            if not sda:
                self.state, self.cnt, self.sh, self.dev_low = "addr", 0, 0, 0
            else:
                self.state, self.dev_low = "idle", 0
        elif scl and not sp:                              # rising SCL
            if self.cnt < 8:
                if self.state in ("addr", "wdata"):
                    self.sh = ((self.sh << 1) | sda) & 0xFF
                self.cnt += 1
            elif self.cnt == 8:
                self.master_ack = (sda == 0)
                self.cnt = 9
        elif sp and not scl:                              # falling SCL
            if self.cnt == 8 and self.state in ("addr", "wdata"):
                ok = True
                if self.state == "addr":
                    self.rw = self.sh & 1
                    ok = (self.sh >> 1) == self.addr
                    self.nwr = 0
                    self.rbytes = 0
                elif self.nwr == 0:
                    self.ptr = self.sh                    # register offset
                    self.nwr = 1
                    self.fifo_pos = 0 if self.ptr == KSVFIFO else self.fifo_pos
                else:
                    self.reg_write(self.ptr, self.sh)
                    if self.ptr not in (WRMSG,):
                        self.ptr = (self.ptr + 1) & 0xFF
                self.dev_low = 1 if ok else 0
                if not ok:
                    self.state = "idle"
            elif self.cnt == 8:
                self.dev_low = 0
            elif self.cnt == 9:
                self.dev_low = 0
                self.cnt = 0
                if self.state == "addr":
                    self.state = "rdata" if self.rw else "wdata"
                    if self.rw:
                        self._load()
                elif self.state == "rdata":
                    if self.master_ack:
                        self._load()
                    else:
                        self.state = "idle"
                        self.end_read()
            elif self.state == "rdata" and 1 <= self.cnt <= 7:
                self.dev_low = 0 if (self.tx >> (7 - self.cnt)) & 1 else 1
        bench.set_pin(SCL, scl)
        bench.set_pin(SDA, sda)
        self.scl_p, self.sda_p = scl, sda

    def _load(self):
        p = self.ptr
        self.tx = self.reg_read(p)
        self.rbytes += 1
        self.after_read(p)
        if p not in (KSVFIFO, RDMSG):
            self.ptr = (p + 1) & 0xFF
        self.dev_low = 0 if (self.tx >> 7) & 1 else 1


# ---------------------------------------------------------------- the two sinks and the scenario
KSV_A = bytes([0x8D, 0x4E, 0x31, 0x6B, 0xC5])       # 20 ones
KSV_A1 = bytes([0x35, 0xC9, 0x1E, 0xA6, 0x72])
KSV_A2 = bytes([0xB1, 0x2D, 0x76, 0xE8, 0x92])
KSV_B = bytes([0x17, 0x7A, 0xD2, 0x54, 0x93])
KSV_B1 = bytes([0xE4, 0x39, 0x8B, 0x16, 0xCD])
KSV_TX = bytes([0x6C, 0x93, 0xA5, 0x2E, 0x4D])        # the transmitter's Aksv
AN_1 = bytes([0x11, 0x22, 0x33, 0x44, 0x55, 0x66, 0x77, 0x88])
AN_2 = bytes([0xF0, 0x0D, 0xCA, 0xFE, 0xBA, 0xBE, 0x5A, 0xA5])
for _k in (KSV_A, KSV_A1, KSV_A2, KSV_B, KSV_B1, KSV_TX):
    assert valid_ksv(_k), _k.hex()


def bstatus_word(count, depth, hdmi, maxdev=0, cascade=0):
    return count | (maxdev << 7) | (depth << 8) | (cascade << 11) | (hdmi << 12)


class Op:
    """One bus transaction: kind 'w' (write offset + data) or 'r' (write offset, repeated START, read n bytes)."""

    def __init__(self, kind, off, data=None, n=0, text=None, note=""):
        self.kind, self.off, self.data, self.n, self.text, self.note = kind, off, data, n, text, note


def main():
    b = Bench()
    b.own_pins({SCL: 3, SDA: 3})
    b.load(3, open(os.path.join(ROOT, "programs", "i2c_master.pws")).read(), step_defs(TICK))
    sinkA = Sink(KSV_A, bcaps=0x80, bstatus=bstatus_word(2, 1, 1), ksv_list=[KSV_A1, KSV_A2], hdcp2=True, ri0=0x4C5B)
    sinkB = Sink(KSV_B, bcaps=0xC0, bstatus=bstatus_word(5, 2, 0), ksv_list=[KSV_B1], hdcp2=False, ri0=0xE0A7)
    cur = {"sink": sinkA}
    b.start(0b1000)
    b.chip.set_pin(SCL, 1)
    b.chip.set_pin(SDA, 1)
    b.chip.hooks.append(lambda chip: cur["sink"](b, chip.cycle))
    b.run(300)

    def cmd(c, d=0):
        b.send(3, (c << 8) | d)
        return b.recv(3, limit=4000)

    trans = []                                       # (kind, offset, bytes written or read)

    def write(off, data):
        cmd(S)
        assert cmd(W, ADDR << 1) == 0, "sink did not acknowledge 0x3A"
        assert cmd(W, off) == 0
        for v in data:
            assert cmd(W, v) == 0
        cmd(P)
        trans.append(("w", off, bytes(data)))

    def read(off, n):
        cmd(S)
        assert cmd(W, ADDR << 1) == 0, "sink did not acknowledge 0x3A"
        assert cmd(W, off) == 0
        cmd(S)                                       # a repeated START: this is what the decoder follows
        assert cmd(W, (ADDR << 1) | 1) == 0
        got = [cmd(RA) for _ in range(n - 1)] + [cmd(RN)]
        cmd(P)
        trans.append(("r", off, bytes(got)))
        return bytes(got)

    expect_hdcp = []                                 # annotation text per transaction (None: the decoder prints nothing)

    def t(text):
        expect_hdcp.append(text)

    ksvs = lambda *a: b"".join(a)

    # ================= sink A, HDCP 1.4 authentication
    assert read(BKSV, 5) == KSV_A;                      t("1.4 Bksv - Receiver KSV")
    assert read(BCAPS, 1) == b"\x80";                   t("1.4 Bcaps")
    write(AN, AN_1);                                    t("1.4 An - Session random number")
    write(AKSV, KSV_TX);                                t("1.4 Aksv - Transmitter KSV")
    write(AINFO, b"\x02");                              t("1.4 Ainfo - Transmitter KSV")
    assert read(RI, 2) == bytes([0x5B, 0x4C]);          t("1.4 Ri' - Link Verification")
    assert read(RI, 2) == bytes([0x7C, 0x5C]);  t("1.4 Ri' - Link Verification")      # 0x4C5B + 0x1021 = 0x5C7C
    assert read(BSTATUS, 2) == bytes([0x02, 0x11]);     t("1.4 Bstatus, 2 devices, depth 1, hdmi mode True")
    assert read(KSVFIFO, 10) == KSV_A1 + KSV_A2;        t("1.4 KSV FIFO")
    vp = hashlib.sha1(AN_1 + KSV_TX + KSV_A).digest()   # the model's stand-in V'
    for i, off in enumerate(VH):
        assert read(off, 4) == vp[4 * i:4 * i + 4];     t("1.4 V'H%d" % i)
    assert read(PJ, 1) == b"\x5A";                      t("1.4 Pj' - Enhanced Link Verification")
    # ================= sink A, HDCP 2.2 (the same port at 0x3A)
    assert read(HDCP2VER, 1) == b"\x04";                t("HDCP2")
    rtx = bytes([0xA1, 0xB2, 0xC3, 0xD4, 0xE5, 0xF6, 0x07, 0x18])
    write(WRMSG, bytes([2]) + rtx + bytes([0x02, 0x00, 0x03]));    t("Write_Message, AKE_Init")
    assert read(RXSTATUS, 2) == b"\x00\x00";            t("RxStatus, reauth False, ready False, length 0")
    assert read(RXSTATUS, 2) == bytes([522 & 255, (522 >> 8) | 0x04]);  t("RxStatus, reauth False, ready True, length 522")
    cert = read(RDMSG, 522)
    exp_cert = bytes([3]) + (hashlib.sha256(b"cert" + rtx).digest() * 17)[:521]
    assert cert == exp_cert;                            t("Read_Message, AKE_Send_Cert")
    ekm = bytes((i * 7 + 3) & 0xFF for i in range(128))
    write(WRMSG, bytes([4]) + ekm);                     t("Write_Message, AKE_No_stored_km")
    # the sink needs the status poll before the message is ready; poll twice (the first reports not ready)
    assert read(RXSTATUS, 2) == b"\x00\x00";            t("RxStatus, reauth False, ready False, length 0")
    st = read(RXSTATUS, 2);                             t("RxStatus, reauth False, ready True, length 33")
    assert st == bytes([33, 0x04])
    # H' was derived from the first 8 bytes of the message by the model
    hp = read(RDMSG, 33)
    assert hp == bytes([7]) + hashlib.sha256(b"H" + ekm[:8]).digest();   t("Read_Message, AKE_Send_H_prime")
    rn = bytes([0x01, 0x02, 0x03, 0x04, 0x05, 0x06, 0x07, 0x08])
    write(WRMSG, bytes([9]) + rn);                      t("Write_Message, LC_Init")
    assert read(RXSTATUS, 2) == b"\x00\x00";            t("RxStatus, reauth False, ready False, length 0")
    assert read(RXSTATUS, 2) == bytes([33, 0x04]);      t("RxStatus, reauth False, ready True, length 33")
    lp = read(RDMSG, 33)
    assert lp == bytes([10]) + hashlib.sha256(b"L" + rn).digest();       t("Read_Message, LC_Send_L_prime")
    eks = bytes([11]) + bytes(range(0x30, 0x40)) + bytes(range(0x50, 0x58))
    write(WRMSG, eks);                                  t("Write_Message, SKE_Send_Eks")
    assert read(RXSTATUS, 2) == bytes([0x00, 0x08]);    t("RxStatus, reauth True, ready False, length 0")
    # ================= sink B (the display is swapped): a different Bksv/Bstatus, no HDCP 2.x
    cur["sink"] = sinkB
    assert read(BKSV, 5) == KSV_B;                      t("1.4 Bksv - Receiver KSV")
    assert read(BCAPS, 1) == b"\xC0";                   t("1.4 Bcaps")
    write(AN, AN_2);                                    t("1.4 An - Session random number")
    write(AKSV, KSV_TX);                                t("1.4 Aksv - Transmitter KSV")
    assert read(RI, 2) == bytes([0xA7, 0xE0]);          t("1.4 Ri' - Link Verification")
    assert read(BSTATUS, 2) == bytes([0x05, 0x02]);     t("1.4 Bstatus, 5 devices, depth 2, hdmi mode False")
    assert read(KSVFIFO, 5) == KSV_B1;                  t("1.4 KSV FIFO")
    assert read(VH[0], 4) == hashlib.sha1(AN_2 + KSV_TX + KSV_B).digest()[:4];   t("1.4 V'H0")
    assert read(HDCP2VER, 1) == b"\x00";                t("NOT HDCP2")
    b.run(400)

    # what the sinks accepted from the chip (what reached the pins and was latched by a device that decoded the bus itself)
    assert sinkA.regs[AINFO] == 0x02 and bytes(sinkA.regs[AKSV + i] for i in range(5)) == KSV_TX
    assert bytes(sinkA.regs[AN + i] for i in range(8)) == AN_1 and bytes(sinkB.regs[AN + i] for i in range(8)) == AN_2
    assert [m for k, m in sinkA.log if k == "msg"] == [bytes([2]) + rtx + bytes([0x02, 0x00, 0x03]), bytes([4]) + ekm, bytes([9]) + rn, eks]

    # ---------------- sigrok
    chans = [("bus", SCL - 8), ("bus", SDA - 8)]
    pk = parse(sigrok(b, chans, "i2c:scl=0:sda=1",
                      "i2c=start:repeat-start:stop:ack:nack:address-write:address-read:data-write:data-read"))
    pk = [(s, e, x) for s, e, _, x in pk]
    exp = []
    for kind, off, data in trans:
        exp += ["Start", "Write", "Address write: 3A", "ACK", "Data write: %02X" % off, "ACK"]
        if kind == "w":
            for v in data:
                exp += ["Data write: %02X" % v, "ACK"]
            exp += ["Stop"]
        else:
            exp += ["Start repeat", "Read", "Address read: 3A", "ACK"]
            for v in data[:-1]:
                exp += ["Data read: %02X" % v, "ACK"]
            exp += ["Data read: %02X" % data[-1], "NACK", "Stop"]
    got = [x for _, _, x in pk]
    if got != exp:
        for i, (g, x) in enumerate(zip(got, exp)):
            if g != x:
                print("first difference at", i, got[max(0, i - 4):i + 4], exp[max(0, i - 4):i + 4])
                break
        print(len(got), len(exp))
    assert got == exp, "i2c layer differs from the transactions sent"
    print("i2c layer: %d transactions, %d packets decoded as sent" % (len(trans), len(pk)))

    # spans of every transaction at the i2c layer: first Start to the NACK (read) or Stop (write)
    spans = []
    i = 0
    for kind, off, data in trans:
        start = pk[i][0]
        while pk[i][2] != "Stop":
            i += 1
        end_pkt = pk[i - 1] if kind == "r" else pk[i]            # the last NACK for reads, the Stop for writes
        assert kind == "w" or end_pkt[2] == "NACK"
        spans.append((start, end_pkt[1]))
        i += 1
    assert i == len(pk)

    names = ":".join(["message-0x%02X" % k for k in range(18)] + ["summary", "warnings"])
    hd = parse(sigrok(b, chans, "i2c:scl=0:sda=1,hdcp", "hdcp=" + names))
    got_h = [x for _, _, _, x in hd]
    assert len(got_h) == len(expect_hdcp) and got_h == expect_hdcp, "hdcp layer\n expected %s\n decoded  %s" % (expect_hdcp, got_h)
    for (s, e, _, x), (ss, es) in zip(hd, spans):
        assert (s, e) == (ss, es), "span of %r: sigrok %s, i2c transaction %s" % (x, (s, e), (ss, es))
    # the message ids are annotation classes: select class 0x03 (AKE_Send_Cert) and class 0x07 alone
    only3 = [x for _, _, _, x in parse(sigrok(b, chans, "i2c:scl=0:sda=1,hdcp", "hdcp=message-0x03:message-0x07"))]
    assert only3 == ["Read_Message, AKE_Send_Cert", "Read_Message, AKE_Send_H_prime"], only3
    print("hdcp layer: %d annotations (one per transaction), text and span as expected" % len(got_h))
    for x in dict.fromkeys(got_h):
        print("   ", x)
    print("PASS")


LINE = re.compile(r"^(\d+)-(\d+) (\S+): (.*)$")


def parse(lines):
    out = []
    for l in lines:
        m = LINE.match(l)
        assert m, l
        out.append((int(m.group(1)), int(m.group(2)), m.group(3), m.group(4)))
    return out


def sigrok(b, channels, spec, ann):
    """Run sigrok-cli on the pins with sample numbers shown (Bench.decode does not pass that option); same capture window and rate."""
    import subprocess
    import tempfile
    import sigrok_util
    os.environ.setdefault("SIGROK_PREFIX", "/tmp/sigrok/root")
    data = sigrok_util.samples(b, channels, b.t_start + 150, None)
    with tempfile.NamedTemporaryFile(suffix=".bin", delete=False) as f:
        f.write(data)
        name = f.name
    try:
        r = subprocess.run(["sigrok-cli", "-I", "binary:numchannels=%d:samplerate=%d" % (len(channels), RATE), "-i", name,
                            "-P", spec, "-A", ann, "--protocol-decoder-samplenum"],
                           capture_output=True, text=True, env=sigrok_util._env(), timeout=1800)
    finally:
        os.unlink(name)
    assert r.returncode == 0, r.stderr[:300]
    return [l.rstrip() for l in r.stdout.splitlines() if l.strip()]


if __name__ == "__main__":
    main()
