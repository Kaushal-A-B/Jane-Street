"""Atmel AVR In-System Programming on Pinwheel: the unchanged programs/spi_host.pws plus an ISP programmer on the host, decoded by
sigrok's `spi` decoder stacked with `avr_isp`.

Wiring: SCK = P1 (SPI mode 0), MOSI = P2, RESET (to the target, active low) = P3 (spi_host's "chip select"), MISO = input pin P1.
RESET stays low for the whole programming session, as on a real AVR; the decoder's SPI layer sees CS low for the whole session and
avr_isp groups the byte stream into 4-byte commands itself.

Firmware: programs/spi_host.pws, reused unchanged (mailbox: 1 = RESET asserted, 2 = shift one byte, 3 = RESET released).
Everything AVR (the four-byte commands, the polling of RDY/BSY, paged flash programming, signature and fuse reads) is host side
sequencing, on top of the generic SPI program, one mailbox word per byte.

Target model (check.py, pin level, sees every clock): an AVR in serial programming mode (ATmega88, ATmega168, ATtiny85 signatures), echo
of the previous command bytes, flash with page buffer (programming can only clear bits, so a page must be erased first), chip erase,
RDY/BSY, fuses, lock bits, calibration byte, EEPROM.  Expected annotations are built from the operations the host performed and from
the datasheet (ATmega88/168 serial programming instruction set); never from the firmware or from the decoder.

Run:  cd /srv/asic-comp/blind/avr_isp && SIGROK_PREFIX=/tmp/sigrok/root python3 check.py
Environment: HALF = clocks per half SCK (default 160: 187 kHz at 60 MHz), TSCALE = divisor of the modelled busy times (default 10).
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
from harness import Bench, step_defs, ROOT  # noqa: E402

CLK = 60_000_000
HALF = int(os.environ.get("HALF", "160"))
TSCALE = int(os.environ.get("TSCALE", "10"))      # the model's t_WD_* times are the datasheet's divided by this (keeps the run short)
# datasheet times: t_WD_FLASH 4.5 ms, t_WD_ERASE 9 ms, t_WD_FUSE 4.5 ms; the 20 ms after RESET low before the first PE
T_FLASH, T_ERASE, T_FUSE, T_RESET = (int(x * CLK / 1000 / TSCALE) for x in (4.5, 9.0, 4.5, 20.0))

# part: (signature, flash bytes, page words, fuse low/high/ext defaults, lock default, calibration byte, name the sigrok decoder uses)
PARTS = {
    "ATmega88": ((0x1E, 0x93, 0x0A), 8192, 32, (0x62, 0xDF, 0xF9), 0xFF, 0x8C),
    "ATmega168": ((0x1E, 0x94, 0x06), 16384, 64, (0x62, 0xDF, 0xF9), 0xFF, 0x7A),
    "ATtiny85": ((0x1E, 0x93, 0x0B), 8192, 32, (0x62, 0xDF, 0xFF), 0xFF, 0x55),
}


class AvrTarget:
    """AVR in serial programming mode. SCK = chip out P1, MOSI = P2, RESET = P3 (low = programming); drives MISO on input pin P1."""

    def __init__(self, part):
        self.sig, self.size, self.pw, self.fuses, self.lock, self.cal = PARTS[part]
        self.fuses = list(self.fuses)
        self.flash = bytearray(b"\xff" * self.size)
        self.eeprom = bytearray(b"\xff" * 512)
        self.pagebuf = {}
        self.pe = False
        self.busy_until = 0
        self.cs_p = self.sck_p = None
        self.cmd = []
        self.out = 0
        self.nb = 0
        self.sh = 0
        self.reset_low_at = None
        self.log = []
        self.active = True

    # ---- the command set (ATmega88/168 datasheet, "Serial Programming Instruction set")
    def byte3(self, c, cycle):
        """The reply byte 3, known once command bytes 0..2 have arrived."""
        busy = cycle < self.busy_until
        if c[0] == 0xAC and c[1] == 0x53:
            return c[2]                                              # programming enable: echo
        if not self.pe:
            return 0xFF
        if c[0] == 0xAC and c[1] in (0x80, 0xA0, 0xA4, 0xA8, 0xE0):
            return c[2]                                              # chip erase, write fuse/lock: echo
        if c[0] == 0x30 and c[1] == 0x00:
            return self.sig[c[2]] if c[2] < 3 else 0x00             # signature byte
        if c[0] == 0x50 and c[1] == 0x00 and c[2] == 0x00:
            return self.fuses[0]
        if c[0] == 0x58 and c[1] == 0x08 and c[2] == 0x00:
            return self.fuses[1]
        if c[0] == 0x50 and c[1] == 0x08 and c[2] == 0x00:
            return self.fuses[2]
        if c[0] == 0x58 and c[1] == 0x00 and c[2] == 0x00:
            return self.lock | 0xC0
        if c[0] == 0x38 and c[1] == 0x00:
            return self.cal
        if c[0] == 0xF0:
            return 1 if busy else 0                                  # poll RDY/BSY
        if c[0] in (0x20, 0x28):
            a = ((c[1] << 8 | c[2]) * 2 + (c[0] == 0x28)) % self.size
            return self.flash[a]
        if c[0] == 0xA0:
            return self.eeprom[(c[1] << 8 | c[2]) % 512]
        return 0x00

    def execute(self, c, cycle):
        """All four bytes have arrived: the side effects."""
        if c[0] == 0xAC and c[1] == 0x53:
            self.pe = True
            return
        if not self.pe or cycle < self.busy_until and c[0] != 0xF0:
            return
        if c[0] == 0xAC and c[1] == 0x80:
            self.flash = bytearray(b"\xff" * self.size)
            self.pagebuf = {}
            self.busy_until = cycle + T_ERASE
        elif c[0] == 0xAC and c[1] in (0xA0, 0xA4, 0xA8):
            self.fuses[{0xA0: 0, 0xA4: 1, 0xA8: 2}[c[1]]] = c[3]
            self.busy_until = cycle + T_FUSE
        elif c[0] == 0xAC and c[1] == 0xE0:
            self.lock = c[3] | 0xC0
            self.busy_until = cycle + T_FUSE
        elif c[0] in (0x40, 0x48):                                   # load page buffer, low / high byte of word c[2]
            self.pagebuf[(c[2] % self.pw, c[0] == 0x48)] = c[3]
        elif c[0] == 0x4C:                                           # write the page that contains word address c[1]:c[2]
            wa = (c[1] << 8 | c[2]) & ~(self.pw - 1)
            for (off, hi), v in self.pagebuf.items():
                a = (wa + off) * 2 + hi
                self.flash[a % self.size] &= v                       # flash programming only clears bits
            self.pagebuf = {}
            self.busy_until = cycle + T_FLASH
        elif c[0] == 0xC0:
            self.eeprom[(c[1] << 8 | c[2]) % 512] &= c[3]
            self.busy_until = cycle + T_FUSE

    # ---- pins
    def __call__(self, bench, cycle):
        cs, sck = bench.out(3), bench.out(1)
        if cs != self.cs_p:
            if not cs:                                               # RESET goes low: programming session begins
                self.cmd, self.nb, self.sh, self.out = [], 0, 0, 0
                self.pe = False
                self.reset_low_at = cycle
                bench.set_pin(1, 0)
            else:
                self.pe = False                                      # RESET released: the target runs its program
                bench.set_pin(1, 1)                                  # MISO is not driven by the target any more (pull-up)
        elif not cs and sck != self.sck_p:
            if sck:                                                  # rising edge: sample MOSI
                self.sh = (self.sh << 1 | bench.out(2)) & 0xFF
                self.nb += 1
                if self.nb == 8:
                    self.cmd.append(self.sh)
                    self.nb, self.sh = 0, 0
                    n = len(self.cmd)
                    if n == 4:
                        self.execute(self.cmd, cycle)
                        self.log.append((cycle, list(self.cmd)))
                        self.cmd = []
                        self.out = 0x00
                    elif n == 1 or n == 2:
                        self.out = self.cmd[n - 1]                   # byte 1 = echo of byte 0, byte 2 = echo of byte 1
                    elif n == 3:
                        self.out = self.byte3(self.cmd, cycle)
            else:                                                    # falling edge: next MISO bit
                bench.set_pin(1, (self.out >> (7 - self.nb)) & 1)
        self.cs_p, self.sck_p = cs, sck


# ---- the host side: an ISP programmer built on the mailbox of spi_host
class Programmer:
    def __init__(self, bench):
        self.b = bench
        self.log = []                  # the annotations avr_isp must show, in order
        self.mosi, self.miso = [], []  # what the bytes on the wire must be
        self.per_byte = 16 * HALF

    def mbx(self, c, d=0):
        self.b.send(0, (c << 8) | d)
        self.b.run(self.per_byte if c == 2 else 200)
        for _ in range(400):
            if self.b.stat() & 0x1000:
                return self.b.recv(0)
            self.b.run(40)
        raise AssertionError("firmware did not reply")

    def reset(self, assert_it):
        self.mbx(1 if assert_it else 3)

    def raw(self, c):
        assert len(c) == 4
        r = [self.mbx(2, x) for x in c]
        self.mosi += c
        self.miso += r
        return r

    # decoder text for a command that the decoder does not know: lower-case hex like its own format
    @staticmethod
    def unk(c, r):
        return "Unknown command: %s (reply: %s)!" % (" ".join("%02x" % x for x in c), " ".join("%02x" % x for x in r))

    def op(self, c, ann=None):
        """One four-byte command. Checks the echo that every AVR gives (reply byte i = command byte i-1 for i = 1, 2)."""
        r = self.raw(c)
        assert r[1] == c[0] and r[2] == c[1], ("echo", c, r)
        if ann is None:
            self.log.append(self.unk(c, r))
        else:
            self.log += ann(c, r) if callable(ann) else ann
        return r

    # -- the instruction set
    def pe(self):
        r = self.op([0xAC, 0x53, 0x00, 0x00], ["Programming enable"])
        return r[2] == 0x53 and r[3] == 0x00             # datasheet: the 0x53 is echoed in the third byte

    def signature(self, partname):
        sig, size, pw, *_ = PARTS[partname]
        got = []
        for i in range(3):
            r = self.raw([0x30, 0x00, i, 0x00])
            assert r[1] == 0x30 and r[2] == 0x00
            got.append(r[3])
        assert tuple(got) == sig, ("signature", got, sig)
        self.log += ["Vendor code: 0x%02x (Atmel)" % got[0], "Part family / memory size: 0x%02x" % got[1], "Part number: 0x%02x" % got[2],
                     "Device: Atmel %s" % partname]
        return got

    def fuses(self):
        res = []
        for c, txt in (([0x50, 0x00, 0x00, 0x00], "Read fuse bits: 0x%02x"), ([0x58, 0x08, 0x00, 0x00], "Read fuse high bits: 0x%02x"),
                       ([0x50, 0x08, 0x00, 0x00], "Read extended fuse bits: 0x%02x")):
            r = self.op(c, lambda c, r, txt=txt: [txt % r[3]])
            res.append(r[3])
        return res

    def poll_ready(self):
        n = 0
        while True:
            r = self.op([0xF0, 0x00, 0x00, 0x00])
            n += 1
            if not r[3] & 1:
                return n
            assert n < 400, "RDY/BSY stuck"

    def chip_erase(self):
        self.op([0xAC, 0x80, 0x00, 0x00], ["Chip erase"])
        return self.poll_ready()

    def program(self, image, pw):
        """Load pages of pw words and write each, polling RDY/BSY after each page. image: bytes (even length)."""
        words = len(image) // 2
        for page in range(0, words, pw):
            for w in range(page, min(page + pw, words)):
                self.op([0x40, 0x00, w % pw, image[2 * w]])
                self.op([0x48, 0x00, w % pw, image[2 * w + 1]])
            self.op([0x4C, page >> 8, page & 0xFF, 0x00])
            self.poll_ready()

    def read_flash(self, nbytes):
        out = bytearray()
        for w in range(nbytes // 2):
            out.append(self.op([0x20, w >> 8, w & 0xFF, 0x00])[3])
            out.append(self.op([0x28, w >> 8, w & 0xFF, 0x00])[3])
        return bytes(out)

    def write_fuse(self, which, val):
        # the sigrok avr_isp decoder takes every 0xAC command with bit 7 of byte 1 set for "Chip erase" (asserted below)
        c = [0xAC, {"low": 0xA0, "high": 0xA4, "ext": 0xA8}[which], 0x00, val]
        self.op(c, ["Chip erase"])
        self.poll_ready()

    def write_lock(self, val):
        self.op([0xAC, 0xE0, 0x00, val], ["Chip erase"])
        self.poll_ready()


def make_image(seed, nwords):
    """A little-endian AVR-ish program image of nwords 16 bit words, derived from the seed (not random, so the check is repeatable)."""
    x, out = seed, bytearray()
    for _ in range(nwords):
        x = (x * 1103515245 + 12345) & 0x7FFFFFFF
        out += bytes([(x >> 8) & 0xFF, (x >> 16) & 0xFF])
    return bytes(out)


IMG_A = bytes([0x0C, 0x94, 0x34, 0x00, 0x0C, 0x94, 0x3E, 0x00, 0x0C, 0x94, 0x3E, 0x00]) + make_image(7, 52)      # 64 bytes: jmp 0x34 ...
IMG_B = bytes([0x0C, 0x94, 0x5A, 0x00]) + make_image(1234, 78)                                                  # 160 bytes: 2.5 pages of 32 words... of 64 on mega168
EEP = [(0x0010, 0xA5), (0x0011, 0x5A)]


def main():
    b = Bench()
    b.own_pins({1: 0, 2: 0, 3: 0})
    defs = step_defs(HALF)
    defs["MISOPIN"] = 1
    b.load(0, open(os.path.join(ROOT, "programs", "spi_host.pws")).read(), defs)
    b.start(0b0001)
    b.run(300)
    p = Programmer(b)
    windows = []                         # (name, start cycle, end cycle, expected annotations, expected mosi, expected miso)
    tgt = {}

    def session(part, body):
        t = AvrTarget(part)
        tgt[part] = t
        b.chip.hooks.append(lambda chip, t=t: t(b, chip.cycle) if t.active else None)
        p.log, p.mosi, p.miso = [], [], []
        p.reset(False)
        b.run(500)
        t0 = b.cycle
        p.reset(True)                    # RESET low (SCK is already low: spi_host idles in mode 0)
        b.run(T_RESET + 2000)            # t_RESET: wait before the first programming enable (20 ms, scaled like the busy times)
        body(t)
        p.reset(False)                   # RESET released: the target would start running its program
        b.run(500)
        t.active = False
        windows.append((part, t0, b.cycle, list(p.log), list(p.mosi), list(p.miso)))
        return t

    # ---- session 1: ATmega88. identify, erase, program 64 bytes, verify, EEPROM, fuses
    def s1(t):
        assert p.pe()
        p.signature("ATmega88")
        assert p.fuses() == [0x62, 0xDF, 0xF9]
        # flash is blank (0xFF); put something in it first, so the chip erase is meaningful: program, then erase, then program the real image
        p.program(make_image(99, 16), 32)
        assert t.flash[:32] == make_image(99, 16)
        polls = p.chip_erase()
        assert t.flash == bytearray(b"\xff" * t.size) and polls >= 1
        p.program(IMG_A, 32)
        got = p.read_flash(len(IMG_A))
        assert got == IMG_A, (got.hex(), IMG_A.hex())
        for a, v in EEP:
            p.op([0xC0, a >> 8, a & 0xFF, v])
            p.poll_ready()
        assert [p.op([0xA0, a >> 8, a & 0xFF, 0x00])[3] for a, v in EEP] == [v for a, v in EEP]
        p.op([0x38, 0x00, 0x00, 0x00])                            # calibration byte, unknown to the decoder
        p.write_lock(0xFC)
        assert p.op([0x58, 0x00, 0x00, 0x00])[3] == 0xFC          # read lock bits (decoder: unknown command)

    t1 = session("ATmega88", s1)
    assert bytes(t1.flash[:len(IMG_A)]) == IMG_A and t1.flash[len(IMG_A):] == b"\xff" * (t1.size - len(IMG_A))

    # ---- session 2: ATmega168 (128 byte pages), a longer image that crosses a page boundary, fuse writes
    def s2(t):
        assert p.pe()
        p.signature("ATmega168")
        assert p.fuses() == [0x62, 0xDF, 0xF9]
        p.chip_erase()
        p.program(IMG_B, 64)
        got = p.read_flash(len(IMG_B))
        assert got == IMG_B
        p.write_fuse("low", 0xE2)
        p.write_fuse("high", 0xD7)
        p.write_fuse("ext", 0xFD)
        assert p.fuses() == [0xE2, 0xD7, 0xFD]

    t2 = session("ATmega168", s2)
    assert bytes(t2.flash[:len(IMG_B)]) == IMG_B and t2.flash[len(IMG_B):] == b"\xff" * (t2.size - len(IMG_B))
    assert t2.fuses == [0xE2, 0xD7, 0xFD]

    # ---- the signature session of the unknown part, in its own window
    t3 = AvrTarget("ATtiny85")
    t3.active = True
    b.chip.hooks.append(lambda chip: t3(b, chip.cycle) if t3.active else None)
    p.log, p.mosi, p.miso = [], [], []
    p.reset(False)
    b.run(500)
    t0 = b.cycle
    p.reset(True)
    b.run(T_RESET + 2000)
    assert p.pe()
    sigs = [p.raw([0x30, 0x00, i, 0x00])[3] for i in range(3)]
    assert tuple(sigs) == PARTS["ATtiny85"][0]
    p.reset(False)
    b.run(500)
    t3.active = False
    w3 = (t0, b.cycle)

    # ---- no target: nobody drives MISO (it floats high)
    p.mosi, p.miso, p.log = [], [], []
    b.set_pin(1, 1)
    p.reset(False)
    b.run(500)
    t0 = b.cycle
    p.reset(True)
    b.run(2000)
    r = p.raw([0xAC, 0x53, 0x00, 0x00])
    assert r == [0xFF] * 4, r                                    # a real programmer would see no echo and retry / give up here
    p.reset(False)
    b.run(500)
    w4 = (t0, b.cycle)
    assert b.stat() & 0xF0 == 0, "late flag set"
    print(f"firmware ran {b.cycle} clocks; sessions: " + ", ".join(f"{n} {len(a)} annotations / {len(m)} bytes" for n, s, e, a, m, _ in windows))

    # ---- sigrok
    ch = [("uo", 1), ("uo", 2), ("ui", 1), ("uo", 3)]            # SCK, MOSI, MISO, RESET(CS)
    spi = "spi:clk=0:mosi=1:miso=2:cs=3:cpol=0:cpha=0:cs_polarity=active-low"

    def texts(lines):
        return [l.split(": ", 1)[1] if ": " in l else l for l in lines]

    mut = os.environ.get("MUTATE")          # negative controls: a wrong expectation must make the check fail
    for name, t0, t1_, exp, mosi, miso in windows:
        if mut == "ann" and name == "ATmega168":
            exp = exp[:20] + [exp[20] + "!"] + exp[21:]
        if mut == "byte" and name == "ATmega88":
            mosi = mosi[:300] + [mosi[300] ^ 1] + mosi[301:]
        lines = texts(b.decode(ch, spi + ",avr_isp", "avr_isp", rate=CLK, start=t0, end=t1_))
        warn = [l for l in lines if "arning" in l]
        assert not warn, (name, warn)
        assert lines == exp, (name, next(((i, g, e) for i, (g, e) in enumerate(zip(lines, exp)) if g != e), (len(lines), len(exp))))
        # the raw SPI layer: every byte on the wire, both directions
        def hexl(ls):
            return [int(x, 16) for x in ls]
        gm = hexl(texts(b.decode(ch, spi, "spi=mosi-data", rate=CLK, start=t0, end=t1_)))
        gi = hexl(texts(b.decode(ch, spi, "spi=miso-data", rate=CLK, start=t0, end=t1_)))
        assert gm == mosi, (name, "MOSI", len(gm), len(mosi))
        assert gi == miso, (name, "MISO", len(gi), len(miso))
        print(f"  {name}: {len(exp)} avr_isp annotations and {len(mosi)} bytes each way agree")
        named = {"ATmega88": ["Programming enable", "Vendor code: 0x1e (Atmel)", "Part family / memory size: 0x93", "Part number: 0x0a",
                              "Device: Atmel ATmega88", "Chip erase", "Read fuse bits: 0x62", "Read fuse high bits: 0xdf",
                              "Read extended fuse bits: 0xf9"],
                 "ATmega168": ["Programming enable", "Vendor code: 0x1e (Atmel)", "Part family / memory size: 0x94", "Part number: 0x06",
                               "Device: Atmel ATmega168", "Chip erase", "Read fuse bits: 0xe2", "Read fuse high bits: 0xd7",
                               "Read extended fuse bits: 0xfd"]}[name]
        for n in named:                                           # written out by hand from the datasheet, not from the log machinery
            assert n in lines, (name, n)
    # the program bytes themselves are on the wire in load-page commands, in the order the images have them
    for name, t0, t1_, exp, mosi, miso in windows:
        img = IMG_A if name == "ATmega88" else IMG_B
        loads = [mosi[i:i + 4] for i in range(0, len(mosi), 4) if mosi[i] in (0x40, 0x48)]
        lo = [c[3] for c in loads if c[0] == 0x40][-len(img) // 2:]
        hi = [c[3] for c in loads if c[0] == 0x48][-len(img) // 2:]
        assert bytes(x for pair in zip(lo, hi) for x in pair) == img

    # decoder bug 1: a part that is not in its (short) table raises KeyError inside sigrok. sigrok-cli still exits 0 and prints the
    # annotations that came before, so the harness's decode() cannot see it: run sigrok-cli here and look at stderr.
    import subprocess
    import tempfile
    import sigrok_util
    os.environ.setdefault("SIGROK_PREFIX", "/tmp/sigrok/root")
    with tempfile.NamedTemporaryFile(suffix=".bin", delete=False) as f:
        f.write(sigrok_util.samples(b, ch, w3[0], w3[1]))
    r = subprocess.run(["sigrok-cli", "-I", "binary:numchannels=4:samplerate=%d" % CLK, "-i", f.name, "-P", spi + ",avr_isp", "-A", "avr_isp"],
                       capture_output=True, text=True, env=sigrok_util._env())
    os.unlink(f.name)
    assert "KeyError: (147, 11)" in r.stderr, r.stderr[-300:]       # (0x93, 0x0b): ATtiny85 is not in sigrok's table
    out = texts(r.stdout.splitlines())
    assert out == ["Programming enable", "Vendor code: 0x1e (Atmel)", "Part family / memory size: 0x93", "Part number: 0x0b"], out
    print("  unknown part (ATtiny85, signature 1E 93 0B): sigrok's avr_isp raises KeyError (147, 11) after 'Part number: 0x0b', no 'Device:' line")
    # the SPI layer alone still sees the whole signature
    gi = [int(x, 16) for x in texts(b.decode(ch, spi, "spi=miso-data", rate=CLK, start=w3[0], end=w3[1]))]
    assert [gi[7], gi[11], gi[15]] == [0x1E, 0x93, 0x0B], gi
    # no target: "Programming enable" with the decoder's own warning
    lines = texts(b.decode(ch, spi + ",avr_isp", "avr_isp", rate=CLK, start=w4[0], end=w4[1]))
    assert lines == ["Programming enable", "Warning: Unexpected bytes in reply!"], lines
    print("PASS")


if __name__ == "__main__":
    main()
