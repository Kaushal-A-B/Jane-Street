"""EDID (a display's 128-byte block, plus a CEA-861 extension block, read over DDC at I2C address 0x50) on Pinwheel, decoded by
sigrok `edid` stacked on `i2c`.

No new firmware: the unchanged programs/i2c_master.pws (mailbox commands 1 START, 2 WRITE, 3 READ+ACK, 4 READ+NACK, 5 STOP) runs on
thread 3, SCL = P8, SDA = P9 (open drain). The chip is the I2C master (the "graphics card" side); the display is a Python model of an
I2C ROM at 0x50 (offset byte, then sequential reads with auto-increment) sitting on the bus in a per-clock hook, wired-AND resolved.

Two displays are connected one after the other (the ROM content is swapped by the host between them):
  1. a 24" digital monitor, one 128-byte block: preferred 1920x1080 timing, range limits, name, serial number descriptors;
  2. an analog 17" monitor with a CEA-861 extension (second 128-byte block, read at offset 128): two detailed timings, name, text
     descriptor, video / audio / vendor-specific / speaker-allocation data blocks.
Each EDID is described by a parameter dict. From the dict, `encode()` builds the 128 (or 256) ROM bytes (with a correct checksum), and
`expected()` independently builds the annotation texts sigrok must print for those parameters (never from the firmware or from the
bytes). The span of each expected annotation (which sample range it covers) is derived from the sigrok i2c layer's data-byte positions.
The ROM bytes the chip really read over the pins are also compared with the encoder's bytes (i2c layer), so a wrong byte cannot hide.

Run:  cd /srv/asic-comp/blind/edid && SIGROK_PREFIX=/tmp/sigrok/root python3 check.py
"""
import collections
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
ADDR = 0x50


# ---------------------------------------------------------------- the display: an I2C ROM with auto-increment
class EdidRom:
    def __init__(self, addr=ADDR, content=b""):
        self.addr = addr
        self.mem = list(content) + [0xFF] * (256 - len(content))
        self.ptr = 0
        self.nwr = 0
        self.reads = []                        # every byte the ROM sent
        self.scl_p = self.sda_p = 1
        self.dev_low = 0
        self.state, self.cnt, self.sh, self.rw = "idle", 0, 0, 0
        self.tx = 0
        self.master_ack = False

    def set_content(self, content):
        self.mem = list(content) + [0xFF] * (256 - len(content))

    def __call__(self, bench, cycle):
        scl = 0 if (bench.oe(SCL) and not bench.out(SCL)) else 1
        chip_sda_low = bool(bench.oe(SDA)) and not bench.out(SDA)
        sda = 0 if (chip_sda_low or self.dev_low) else 1
        sp, dp = self.scl_p, self.sda_p
        if scl and sp and dp != sda:                      # START / repeated START / STOP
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
                elif self.nwr == 0:
                    self.ptr = self.sh                    # word address (offset)
                    self.nwr = 1
                else:
                    pass                                  # a ROM: further bytes are acknowledged and ignored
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
                        self.ptr = (self.ptr + 1) & 0xFF
                        self._load()
                    else:
                        self.state = "idle"
            elif self.state == "rdata" and 1 <= self.cnt <= 7:
                self.dev_low = 0 if (self.tx >> (7 - self.cnt)) & 1 else 1
        bench.set_pin(SCL, scl)
        bench.set_pin(SDA, sda)
        self.scl_p, self.sda_p = scl, sda

    def _load(self):
        self.tx = self.mem[self.ptr]
        self.reads.append((self.ptr, self.tx))
        self.dev_low = 0 if (self.tx >> 7) & 1 else 1


# ---------------------------------------------------------------- EDID parameters -> bytes
def pack_id(m):
    v = ((ord(m[0]) - 64) << 10) | ((ord(m[1]) - 64) << 5) | (ord(m[2]) - 64)
    return [v >> 8, v & 0xFF]


def enc_cm(v10):                                   # a 10-bit chromaticity value -> (high 8 bits, low 2 bits)
    return v10 >> 2, v10 & 3


def enc_dtd(d):
    pc = d["pix10k"]
    b = [pc & 0xFF, pc >> 8, d["ha"] & 0xFF, d["hb"] & 0xFF, ((d["ha"] >> 8) << 4) | (d["hb"] >> 8),
         d["va"] & 0xFF, d["vb"] & 0xFF, ((d["va"] >> 8) << 4) | (d["vb"] >> 8),
         d["hso"] & 0xFF, d["hsp"] & 0xFF, ((d["vso"] & 15) << 4) | (d["vsp"] & 15),
         ((d["hso"] >> 8) << 6) | ((d["hsp"] >> 8) << 4) | ((d["vso"] >> 4) << 2) | (d["vsp"] >> 4),
         d["wmm"] & 0xFF, d["hmm"] & 0xFF, ((d["wmm"] >> 8) << 4) | (d["hmm"] >> 8), d["hbord"], d["vbord"], d["flags"]]
    return b


def enc_text_desc(tag, text):
    t = (text + "\n").ljust(13)[:13]
    return [0, 0, 0, tag, 0] + [ord(c) for c in t]


def enc_range(r):
    return [0, 0, 0, 0xFD, 0, r["vmin"], r["vmax"], r["hmin"], r["hmax"], r["pmax10"], 0x00 if not r["gtf2"] else 0x02,
            0x0A, 0x20, 0x20, 0x20, 0x20, 0x20, 0x20]


def enc_desc(d):
    k = d[0]
    if k == "dtd":
        return enc_dtd(d[1])
    if k == "name":
        return enc_text_desc(0xFC, d[1])
    if k == "serial":
        return enc_text_desc(0xFF, d[1])
    if k == "text":
        return enc_text_desc(0xFE, d[1])
    if k == "range":
        return enc_range(d[1])
    raise ValueError(k)


def checksum_fix(blk):
    blk = list(blk[:127])
    blk.append((-sum(blk)) & 0xFF)
    assert len(blk) == 128 and sum(blk) % 256 == 0
    return blk


def enc_base(p):
    b = [0, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0]
    b += pack_id(p["mfg"]) + [p["product"] & 0xFF, p["product"] >> 8] + list(p["serial"].to_bytes(4, "little"))
    b += [p["week"], p["year"] - 1990, p["ver"], p["rev"]]
    b += [p["video_in"], p["w_cm"], p["h_cm"], p["gamma100"] - 100, p["features"]]
    c = p["chroma"]                                  # Rx Ry Gx Gy Bx By Wx Wy, 10 bit
    hi, lo = zip(*[enc_cm(v) for v in c])
    b += [(lo[0] << 6) | (lo[1] << 4) | (lo[2] << 2) | lo[3], (lo[4] << 6) | (lo[5] << 4) | (lo[6] << 2) | lo[7]] + list(hi)
    bm = 0                                           # established timings: 17 bit map, index 0 = bit 16
    for m in p["est"]:
        bm |= 1 << (16 - EST_MODES.index(m))
    b += [(bm >> 9) & 0xFF, (bm >> 1) & 0xFF, (bm & 1) << 7]
    std = []
    for (x, ratio, hz) in p["std"]:
        std += [x // 8 - 31, (RATIOS.index(ratio) << 6) | (hz - 60)]
    std += [1, 1] * (8 - len(p["std"]))
    b += std
    for d in p["descs"]:
        b += enc_desc(d)
    assert len(b) == 126, len(b)
    b += [p["n_ext"]]
    return checksum_fix(b + [0])


def enc_ext(e):
    blocks = []
    for blk in e["blocks"]:
        k = blk[0]
        if k == "video":
            body, tag = [(0x80 if nat else 0) | v for v, nat in blk[1]], 2
        elif k == "audio":
            body, tag = [(blk[1] << 3) | (blk[2] - 1), sum(1 << i for i in blk[3]), blk[4]], 1
        elif k == "vsdb":
            body, tag = list(blk[1].to_bytes(3, "little")) + [(blk[2][0] << 4) | blk[2][1], (blk[2][2] << 4) | blk[2][3]] + list(blk[3]), 3
        elif k == "speaker":
            body, tag = [blk[1], 0, 0], 4
        blocks += [(tag << 5) | len(body)] + body
    d = 4 + len(blocks)
    ex = [2, 3, d, (0x80 if e["underscan"] else 0) | (0x40 if e["basic_audio"] else 0) | (e["ycbcr"] << 4) | len(e["dtds"])]
    ex += blocks
    for t in e["dtds"]:
        ex += enc_dtd(t)
    assert len(ex) <= 127
    ex += [0] * (127 - len(ex))
    return checksum_fix(ex + [0]), d


EST_MODES = ['720x400@70Hz', '720x400@88Hz', '640x480@60Hz', '640x480@67Hz', '640x480@72Hz', '640x480@75Hz', '800x600@56Hz',
             '800x600@60Hz', '800x600@72Hz', '800x600@75Hz', '832x624@75Hz', '1024x768@87Hz(i)', '1024x768@60Hz',
             '1024x768@70Hz', '1024x768@75Hz', '1280x1024@75Hz', '1152x870@75Hz']      # EDID 1.x established timing bit order
RATIOS = [(16, 10), (4, 3), (5, 4), (16, 9)]                                              # standard timing aspect ratio codes
SPEAKERS = ['FL/FR', 'LFE', 'FC', 'RL/RR', 'RC', 'FLC/FRC', 'RLC/RRC', 'FLW/FRW']


# ---------------------------------------------------------------- parameters -> expected annotation texts
def fcol(v10):
    return "%1.3f" % (v10 / 1024.0)


def exp_dtd(first, d, base):
    """(first_byte, last_byte, class, text) for a detailed timing descriptor at byte offset `base`."""
    r = []
    fld = lambda a, z, t: r.append((base + a, base + z, "f", t))
    r.append((base, base + 17, "s", "Preferred timing descriptor" if first else "Detailed timing descriptor"))
    fld(0, 1, "Pixel clock: %.2f MHz" % (d["pix10k"] / 100.0))
    fld(2, 4, "Horizontal active: %d, blanking: %d" % (d["ha"], d["hb"]))
    fld(5, 7, "Vertical active: %d, blanking: %d" % (d["va"], d["vb"]))
    fld(8, 11, "Horizontal sync offset: %d, pulse width: %d, Vertical sync offset: %d, pulse width: %d" % (d["hso"], d["hsp"], d["vso"], d["vsp"]))
    fld(12, 14, "Physical size: %dx%dmm" % (d["wmm"], d["hmm"]))
    fld(15, 15, "Horizontal border: %d pixels" % d["hbord"])
    fld(16, 16, "Vertical border: %d lines" % d["vbord"])
    f = d["flags"]
    txt = "Flags: "
    if f & 0x80:
        txt += "interlaced, "
    assert (f >> 5) & 3 == 0                         # no stereo in these displays
    sync = (f >> 3) & 3
    pn = ["negative", "positive"]
    txt += "sync type "
    if sync == 3:
        txt += "digital separate (Vsync polarity %s, Hsync polarity %s)" % (pn[(f >> 2) & 1], pn[(f >> 1) & 1])
    elif sync == 2:
        txt += "digital composite (serrate on composite polarity %s)" % pn[(f >> 1) & 1]
    else:
        raise ValueError("sync type not used here")
    fld(17, 17, txt)
    return r


def exp_desc(d, base):
    r = []
    k = d[0]
    if k == "dtd":
        raise AssertionError
    tag = {"name": 0xFC, "serial": 0xFF, "text": 0xFE, "range": 0xFD}[k]
    r.append((base, base + 1, "f", "Flag"))
    r.append((base + 2, base + 2, "f", "Flag (reserved)"))
    r.append((base + 3, base + 3, "f", "Tag: %X" % tag))
    r.append((base + 4, base + 4, "f", "Flag"))
    sect = {"name": "Monitor name", "serial": "Serial number", "text": "Text", "range": "Monitor range limits"}[k]
    r.append((base, base + 17, "s", sect))
    if k == "range":
        x = d[1]
        r.append((base + 5, base + 5, "f", "Minimum vertical rate: %dHz" % x["vmin"]))
        r.append((base + 6, base + 6, "f", "Maximum vertical rate: %dHz" % x["vmax"]))
        r.append((base + 7, base + 7, "f", "Minimum horizontal rate: %dkHz" % x["hmin"]))
        r.append((base + 8, base + 8, "f", "Maximum horizontal rate: %dkHz" % x["hmax"]))
        r.append((base + 9, base + 9, "f", "Maximum pixel clock: %dMHz" % (x["pmax10"] * 10)))
        if x["gtf2"]:
            r.append((base + 10, base + 10, "f", "Secondary timing formula supported"))
            r.append((base + 11, base + 17, "f", "GTF"))
        else:
            r.append((base + 10, base + 10, "f", "Secondary timing formula unsupported"))
            r.append((base + 11, base + 17, "f", "Padding"))
    else:
        r.append((base + 5, base + 17, "f", d[1]))
    return r


def exp_base(p):
    """Expected annotations of the 128-byte block: list of (first byte, last byte, class, text); class f = fields, s = sections."""
    r = []
    f = lambda a, z, t: r.append((a, z, "f", t))
    s = lambda a, z, t: r.append((a, z, "s", t))
    s(0, 7, "Header")
    f(0, 7, "Header pattern")
    s(8, 17, "Vendor/product")
    f(8, 9, p["mfg"])
    f(10, 11, "Product 0x%04x" % p["product"])
    sb = p["serial"].to_bytes(4, "big")              # decoder prints bytes 15..12 as text when all are alphanumeric
    f(12, 15, "Serial " + (sb.decode() if sb.decode("latin-1").isalnum() else str(p["serial"])))
    f(16, 17, "Manufactured " + ("week %d, " % p["week"] if p["week"] else "") + str(p["year"]))
    s(18, 19, "EDID Version")
    f(18, 18, "Version %d" % p["ver"])
    f(19, 19, "Revision %d" % p["rev"])
    s(20, 24, "Basic display")
    vi = p["video_in"]
    if vi & 0x80:
        f(20, 20, "Video input: VESA DFP 1.")
    else:
        f(20, 20, "Signal level standard: %.2x" % ((vi >> 5) & 3))
        if vi & 0x10:
            f(20, 20, "Blank-to-black setup expected")
        sy = [t for m, t in ((8, "separate syncs"), (4, "composite syncs"), (2, "sync on green"), (1, "Vsync serration required")) if vi & m]
        if sy:
            f(20, 20, "Supported syncs: " + ", ".join(sy))
    f(21, 22, "Physical size: %dx%dcm" % (p["w_cm"], p["h_cm"]))
    f(23, 23, "Gamma: %1.2f" % (p["gamma100"] / 100.0))
    ft = p["features"]
    dp = [t for m, t in ((0x80, "standby"), (0x40, "suspend"), (0x20, "active off")) if ft & m]
    if dp:
        f(24, 24, "DPMS support: " + ", ".join(dp))
    dt = {0: "Monochrome", 1: "RGB color", 2: "non-RGB multicolor"}.get((ft >> 3) & 3)
    if dt:
        f(24, 24, "Display type: " + dt)
    if ft & 4:
        f(24, 24, "Color space: standard sRGB")
    f(24, 24, "Generalized timing formula: %ssupported" % ("" if ft & 1 else "not "))
    s(25, 34, "Color characteristics")
    c = p["chroma"]
    for name, i in (("red", 0), ("green", 2), ("blue", 4), ("white", 6)):
        f(25, 34, "Chromacity %s: X %s, Y %s" % (name, fcol(c[i]), fcol(c[i + 1])))
    s(35, 37, "Established timings")
    if p["est"]:
        f(35, 37, "Supported established modes: " + ", ".join(m for m in EST_MODES if m in p["est"]))
    s(38, 53, "Standard timings")
    if p["std"]:
        f(38, 53, "Supported standard modes: " + ", ".join("%dx%d@%dHz" % (x, x // rx * ry, hz) for (x, (rx, ry), hz) in p["std"]))
    pref = bool(ft & 2)
    for i, d in enumerate(p["descs"]):
        base = 54 + 18 * i
        if d[0] == "dtd":
            r += exp_dtd(i == 0 and pref, d[1], base)
        else:
            r += exp_desc(d, base)
    f(126, 126, "Extensions present: %d" % p["n_ext"])
    f(127, 127, "Checksum: %d (OK)" % 0)              # value patched by the caller from the encoded block
    return r


def exp_ext(e, d_off, pref_from_base, ext_bytes):
    r = []
    f = lambda a, z, t: r.append((a, z, "f", t))
    s = lambda a, z, t: r.append((a, z, "s", t))
    s(0, 0, "Extensions Tag")
    s(1, 1, "Version")
    f(1, 1, "3")
    s(2, 2, "DTD offset")
    f(2, 2, str(d_off))
    s(3, 3, "Format support | DTD count")
    f(3, 3, "Underscan: %s, %s Audio, YCbCr: %s, DTDs: %d" % ("yes" if e["underscan"] else "no", "Basic" if e["basic_audio"] else "No",
                                                             ["None", "422", "444", "422+444"][e["ycbcr"]], len(e["dtds"])))
    s(4, d_off - 1, "Data block collection")
    pos = 4
    for blk in e["blocks"]:
        k = blk[0]
        if k == "video":
            n = len(blk[1])
            f(pos, pos, "2: Video Data Block")
            f(pos + 1, pos + n, "VIC: " + ", ".join("%d%s" % (v, " (Native)" if nat else "") for v, nat in blk[1]))
        elif k == "audio":
            n = 3
            f(pos, pos, "1: Audio Data Block")
            rates = {0: "32", 1: "44", 2: "48", 3: "88", 4: "96", 5: "176", 6: "192"}
            f(pos + 1, pos + 3, "Format: %s Channels: %d Rates: %s Extra: [%02X]" % (
                "1 (LPCM)" if blk[1] == 1 else str(blk[1]), blk[2], " ".join(rates[i] for i in sorted(blk[3])), blk[4]))
        elif k == "vsdb":
            n = 5 + len(blk[3])
            f(pos, pos, "3: Vendor Specific Data Block")
            oui = " ".join("%02X" % x for x in blk[1].to_bytes(3, "big"))
            known = " (HDMI Licensing, LLC)" if blk[1] == 0x000C03 else ""
            pa = blk[2]
            f(pos + 1, pos + n, "OUI: %s%s, PhyAddr: %d.%d.%d.%d, [%s]" % (oui, known, pa[0], pa[1], pa[2], pa[3], " ".join("%02X" % x for x in blk[3])))
        elif k == "speaker":
            n = 3
            f(pos, pos, "4: Speacker Allocation Data Block")            # (sic) the decoder's spelling
            f(pos + 1, pos + 3, "Speakers: " + " ".join(SPEAKERS[i] for i in range(8) if blk[1] >> i & 1))
        pos += 1 + n
    assert pos == d_off
    for i, t in enumerate(e["dtds"]):
        base = d_off + 18 * i
        s(base, base + 17, "DTD")
        r += exp_dtd(i == 0 and pref_from_base, t, base)
    s(d_off + 18 * len(e["dtds"]), 126, "Padding")
    f(127, 127, "Checksum: %d (OK)" % ext_bytes[127])
    return r


# ---------------------------------------------------------------- the two displays
DTD_1080P = dict(pix10k=14850, ha=1920, hb=280, va=1080, vb=45, hso=88, hsp=44, vso=4, vsp=5, wmm=531, hmm=299, hbord=0, vbord=0, flags=0x1E)
DTD_SXGA = dict(pix10k=10800, ha=1280, hb=408, va=1024, vb=42, hso=48, hsp=112, vso=1, vsp=3, wmm=338, hmm=270, hbord=0, vbord=0, flags=0x1E)
DTD_720P = dict(pix10k=7425, ha=1280, hb=370, va=720, vb=30, hso=110, hsp=40, vso=5, vsp=5, wmm=338, hmm=270, hbord=0, vbord=0, flags=0x1E)
DTD_480I = dict(pix10k=2700, ha=720, hb=138, va=240, vb=22, hso=19, hsp=62, vso=4, vsp=3, wmm=338, hmm=270, hbord=0, vbord=0, flags=0x9A)   # interlaced, digital separate sync

# Green and white 10-bit values have their two low bits zero: the decoder (see NOTES) drops those bits for green and white.
EDID1 = dict(mfg="DEL", product=0xA0B1, serial=74565, week=12, year=2021, ver=1, rev=3,
             video_in=0x80, w_cm=53, h_cm=30, gamma100=220, features=0x2E,       # DPMS suspend+active off, RGB, sRGB, preferred timing, no GTF
             chroma=[655, 338, 308, 612, 154, 61, 320, 336],
             est=['720x400@70Hz', '640x480@60Hz', '640x480@75Hz', '800x600@60Hz', '1024x768@60Hz'],
             std=[(1280, (5, 4), 60), (1280, (16, 10), 60), (1680, (16, 10), 60), (1920, (16, 9), 60)],
             descs=[("dtd", DTD_1080P),
                    ("range", dict(vmin=56, vmax=75, hmin=30, hmax=83, pmax10=17, gtf2=False)),
                    ("name", "ROTOR U2412M"),
                    ("serial", "CN0X1Y2Z3W4")],
             n_ext=0)

EDID2 = dict(mfg="ACR", product=0x0734, serial=0x534E3037, week=0, year=2008, ver=1, rev=3,
             video_in=0x18, w_cm=34, h_cm=27, gamma100=234, features=0xE9,       # DPMS all three, RGB, no sRGB, no preferred timing... GTF
             chroma=[640, 348, 300, 600, 152, 64, 316, 332],
             est=['720x400@88Hz', '640x480@67Hz', '800x600@56Hz', '800x600@72Hz', '1024x768@70Hz', '1280x1024@75Hz', '1152x870@75Hz'],
             std=[(1024, (4, 3), 85), (1280, (5, 4), 75)],
             descs=[("dtd", DTD_SXGA), ("dtd", DTD_720P), ("name", "RotorView 17"), ("text", "Lab bench")],
             n_ext=1)
EXT2 = dict(underscan=True, basic_audio=True, ycbcr=3,
            blocks=[("video", [(16, True), (4, False), (31, False), (19, False)]),
                    ("audio", 1, 2, [0, 1, 2], 0x07),
                    ("vsdb", 0x000C03, (1, 0, 0, 0), [0x38, 0x3C]),
                    ("speaker", 0x0B)],
            dtds=[DTD_480I])

# a second, different pair of identical-structure parameters to prove the check is not tied to one blob: EDID 3 is EDID1 with other values
EDID3 = dict(EDID1, mfg="LGD", product=0x0F21, serial=0x4B393142, week=47, year=2015, w_cm=60, h_cm=34, gamma100=210,
             features=0xB3,      # DPMS standby+active off, non-RGB multicolor, preferred timing, GTF supported
             chroma=[640, 336, 300, 600, 152, 60, 312, 328],
             est=['1024x768@75Hz', '1280x1024@75Hz'], std=[(1600, (4, 3), 60)],
             descs=[("dtd", DTD_SXGA), ("name", "Bench 20"), ("serial", "SN-7-0042"), ("text", "spare")])


# ---------------------------------------------------------------- sigrok output parsing
LINE = re.compile(r"^(\d+)-(\d+) (\S+): (.*)$")


def sigrok(b, channels, spec, ann):
    """Run sigrok-cli on the pins with sample numbers shown (the Bench.decode helper does not pass that option); same capture window
    and sample rate as Bench.decode."""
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
                           capture_output=True, text=True, env=sigrok_util._env(), timeout=900)
    finally:
        os.unlink(name)
    assert r.returncode == 0, r.stderr[:300]
    return [l.rstrip() for l in r.stdout.splitlines() if l.strip()]


def parse(lines):
    out = []
    for l in lines:
        m = LINE.match(l)
        assert m, l
        out.append((int(m.group(1)), int(m.group(2)), m.group(3), m.group(4)))
    return out


def main():
    b = Bench()
    b.own_pins({SCL: 3, SDA: 3})
    b.load(3, open(os.path.join(ROOT, "programs", "i2c_master.pws")).read(), step_defs(TICK))
    rom = EdidRom()
    b.start(0b1000)
    b.chip.set_pin(SCL, 1)
    b.chip.set_pin(SDA, 1)
    b.chip.hooks.append(lambda chip: rom(b, chip.cycle))
    b.run(300)

    def cmd(c, d=0):
        b.send(3, (c << 8) | d)
        return b.recv(3, limit=4000)

    reads = []                                     # one entry per EDID read: list of bytes the chip received

    def ddc_read(offset, n):
        """START, addr+W, offset, repeated START, addr+R, n bytes (last one NACKed), STOP: the standard DDC read."""
        cmd(S)
        assert cmd(W, ADDR << 1) == 0, "display did not acknowledge 0x50"
        assert cmd(W, offset) == 0
        cmd(S)
        assert cmd(W, (ADDR << 1) | 1) == 0
        got = [cmd(RA) for _ in range(n - 1)] + [cmd(RN)]
        cmd(P)
        reads.append((offset, got))
        return got

    # ---- display 1: a plain 128-byte EDID
    e1 = enc_base(EDID1)
    rom.set_content(e1)
    got = ddc_read(0, 128)
    assert got == e1, "the chip read different bytes than the ROM holds"
    # ---- display 2 (cable swapped): EDID 1.3 base block + CEA extension, two reads (offset 0 and offset 128)
    e2 = enc_base(EDID2)
    x2, d2 = enc_ext(EXT2)
    rom.set_content(e2 + x2)
    assert ddc_read(0, 128) == e2
    assert ddc_read(128, 128) == x2
    # ---- display 3: another single-block EDID with different contents (different vendor, serial, modes, descriptors)
    e3 = enc_base(EDID3)
    rom.set_content(e3)
    assert ddc_read(0, 128) == e3
    b.run(400)
    assert [v for _, v in rom.reads] == e1 + e2 + x2 + e3, "ROM log"

    # ---------------- sigrok
    chans = [("bus", SCL - 8), ("bus", SDA - 8)]
    i2c_spec = "i2c:scl=0:sda=1"
    ann_i2c = "i2c=start:repeat-start:stop:ack:nack:address-write:address-read:data-write:data-read"
    pk = parse(sigrok(b, chans, i2c_spec, ann_i2c))
    pk = [(s, e, t) for s, e, _, t in pk]
    # ---- 1. the i2c layer: the exact transaction structure, and the exact bytes
    exp_i2c_text = []
    for off, data in reads:
        exp_i2c_text += ["Start", "Write", "Address write: 50", "ACK", "Data write: %02X" % off, "ACK", "Start repeat", "Read", "Address read: 50", "ACK"]
        for v in data[:-1]:
            exp_i2c_text += ["Data read: %02X" % v, "ACK"]
        exp_i2c_text += ["Data read: %02X" % data[-1], "NACK", "Stop"]
    got_text = [t for _, _, t in pk]
    if got_text != exp_i2c_text:
        for i, (g, x) in enumerate(zip(got_text, exp_i2c_text)):
            if g != x:
                print("first difference at", i, got_text[max(0, i - 6):i + 4], exp_i2c_text[max(0, i - 6):i + 4])
                break
        print(len(got_text), len(exp_i2c_text))
    assert got_text == exp_i2c_text, "i2c layer differs from the transactions sent"
    print("i2c layer: %d reads, %d packets decoded as sent" % (len(reads), len(pk)))

    # split the i2c packet stream per transaction and note spans
    trans = []
    cur = None
    for s, e, t in pk:
        if t == "Start":
            cur = dict(addrw=None, offset=None, addrr=None, bytes=[])
            trans.append(cur)
        elif t.startswith("Address write"):
            cur["addrw"] = (s, e)
        elif t.startswith("Data write"):
            cur["offset"] = (s, e)
        elif t.startswith("Address read"):
            cur["addrr"] = (s, e)
        elif t == "ACK" and cur["addrr"] is not None and not cur["bytes"] and cur.get("addrr_ack") is None:
            cur["addrr_ack"] = (s, e)             # the decoder's ADDRESS READ packet runs on to the start of the ACK annotation (the ACK bit is sampled after the address bits)
            cur["addrr"] = (cur["addrr"][0], s)
        elif t.startswith("Data read"):
            cur["bytes"].append((s, e))
    assert len(trans) == len(reads)

    # ---- 2. the edid layer
    fields = parse(sigrok(b, chans, i2c_spec + ",edid", "edid=fields"))
    sects = parse(sigrok(b, chans, i2c_spec + ",edid", "edid=sections"))
    got_f = collections.Counter((s, e, t) for s, e, _, t in fields)
    got_s = collections.Counter((s, e, t) for s, e, _, t in sects)

    exp_f, exp_s = collections.Counter(), collections.Counter()
    ex_flat = [(EDID1, None, e1), (EDID2, None, e2), ("ext", (EXT2, d2, x2), x2), (EDID3, None, e3)]
    ti = 0
    pref = False
    for kind, extra, blk in ex_flat:
        tr = trans[ti]
        ti += 1
        by = tr["bytes"]
        assert len(by) == 128
        if kind == "ext":
            ext, doff, xb = extra
            ann = exp_ext(ext, doff, pref, xb)
            exp_s[(tr["addrw"][0], tr["offset"][1], "Offset: 128")] += 1
            exp_s[(tr["addrr"][0], tr["addrr"][1], "Extension: 1")] += 1
        else:
            ann = exp_base(kind)
            ann = [(a, z, c, ("Checksum: %d (OK)" % blk[127]) if t.startswith("Checksum: ") else t) for a, z, c, t in ann]
            pref = bool(kind["features"] & 2)
            exp_s[(tr["addrw"][0], tr["offset"][1], "Offset: 0")] += 1
            exp_s[(tr["addrr"][0], tr["addrr"][1], "EDID")] += 1
        for a, z, c, t in ann:
            (exp_f if c == "f" else exp_s)[(by[a][0], by[z][1], t)] += 1
    ok = True
    for name, g, x in (("fields", got_f, exp_f), ("sections", got_s, exp_s)):
        if g != x:
            ok = False
            print("MISMATCH in %s" % name)
            for k in sorted((x - g).elements()):
                print("   expected but not decoded:", k)
            for k in sorted((g - x).elements()):
                print("   decoded but not expected:", k)
    assert ok, "edid layer differs from the expected annotations"
    print("edid layer: %d field and %d section annotations decoded as expected (3 displays, 4 blocks)" % (sum(got_f.values()), sum(got_s.values())))
    names = [t for _, _, _, t in fields if t.startswith(("Product", "Serial", "Manufactured", "Chromacity red", "Supported", "Pixel", "Version"))]
    for t in names[:40]:
        print("   ", t)
    # the monitor names, as printed by sigrok
    nm = [t for _, _, _, t in fields if t in ("ROTOR U2412M", "RotorView 17", "Bench 20", "CN0X1Y2Z3W4", "Lab bench", "SN-7-0042", "spare")]
    assert nm == ["ROTOR U2412M", "CN0X1Y2Z3W4", "RotorView 17", "Lab bench", "Bench 20", "SN-7-0042", "spare"], nm
    print("PASS")


if __name__ == "__main__":
    main()
