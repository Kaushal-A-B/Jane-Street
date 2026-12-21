"""IEEE-488 (sigrok decoder `ieee488`): the chip talks the parallel GPIB bus (16 lines) and the serial IEC bus (ATN, CLK, DATA,
the Commodore variant) and sigrok's `ieee488` decoder must read back exactly what was handed to the firmware.

  parallel: the existing blind/gpib/firmware.pws, unchanged (controller/talker, three-wire handshake, mailbox word per bus byte)
  serial:   the existing programs/iec_tx.pws, unchanged (IEC talker, mailbox word per byte)

Everything the decoder shows (raw bytes, command / address / data annotations, EOI, talker text lines, IEC peripheral names, IEC
bits) and everything it hands to a stacked decoder (GPIB_RAW, TALK_LISTEN, DATA_BYTE, TALKER_BYTES, TALKER_TEXT) is computed here
from the IEEE-488 / IEC command tables and compared. A tiny private stacked decoder (probe/ieee488_probe) prints those packets.
A Python listener model (three-wire handshake / IEC listener) is also run on the wires.

    cd /srv/asic-comp/blind/ieee488 && SIGROK_PREFIX=/tmp/sigrok/root python3 check.py
Environment: SKIP_LISTENER=1 (leave the wire-level listener comparison out, so only sigrok judges), PAR_FW / SER_FW = other firmware text (used for the mutation tests), PAR_TICK / SER_TICK = clocks per tick.
"""
import ast
import os
import random
import re
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.join(HERE, "..", "..")
sys.path.insert(0, os.path.join(HERE, ".."))
os.environ.setdefault("SIGROK_PREFIX", "/tmp/sigrok/root")
from harness import Bench, step_defs  # noqa: E402
import sigrok_util  # noqa: E402

CLOCK = 60_000_000
PAR_FW = os.environ.get("PAR_FW", os.path.join(ROOT, "blind", "gpib", "firmware.pws"))
SER_FW = os.environ.get("SER_FW", os.path.join(ROOT, "programs", "iec_tx.pws"))
PAR_TICK = int(os.environ.get("PAR_TICK", 120))      # 2 us at 60 MHz = the T1 settling time
SER_TICK = int(os.environ.get("SER_TICK", 1200))     # 20 us at 60 MHz = the real IEC bit time unit

# ------------------------------------------------------------------------------------------------ sigrok helpers
_DEC = None


def decoder_dir():
    """A private decoder directory: every stock decoder (symlinks) plus the probe decoder."""
    global _DEC
    if _DEC is None:
        src = os.path.join(os.environ["SIGROK_PREFIX"], "usr/share/libsigrokdecode/decoders")
        _DEC = tempfile.mkdtemp(prefix="srdec")
        for n in os.listdir(src):
            os.symlink(os.path.join(src, n), os.path.join(_DEC, n))
        os.symlink(os.path.join(HERE, "probe", "ieee488_probe"), os.path.join(_DEC, "ieee488_probe"))
    return _DEC


def sr(b, channels, spec, ann, start):
    """Run sigrok-cli on the recorded pins. Returns [(first_sample, last_sample, decoder, text)]."""
    data = sigrok_util.samples(b, channels, start, None)
    with tempfile.NamedTemporaryFile(suffix=".bin", delete=False) as f:
        f.write(data)
        name = f.name
    env = sigrok_util._env()
    env["SIGROKDECODE_DIR"] = decoder_dir()
    try:
        r = subprocess.run(["sigrok-cli", "-I", "binary:numchannels=%d:samplerate=%d" % (len(channels), CLOCK), "-i", name,
                            "--protocol-decoder-samplenum", "-P", spec, "-A", ann], capture_output=True, text=True, env=env, timeout=600)
    finally:
        os.unlink(name)
    assert r.returncode == 0, "sigrok-cli failed: " + r.stderr[:300]
    out = []
    for l in r.stdout.splitlines():
        m = re.match(r"^(\d+)-(\d+) (\S+): (.*)$", l)
        if m:
            out.append((int(m.group(1)), int(m.group(2)), m.group(3), m.group(4)))
    return out


def probe_packets(lines):
    pk = []
    for ss, es, dec, t in lines:
        assert dec.startswith("ieee488_probe"), dec
        ptype, addr, pdata = t.split("|", 2)
        pk.append((ptype, ast.literal_eval(addr), ast.literal_eval(pdata)))
    return pk


# ------------------------------------------------------------------------------------------------ the protocol model
CMD_NAME = {0x01: "Go To Local", 0x04: "Selected Device Clear", 0x05: "Parallel Poll Configure", 0x08: "Global Execute Trigger",
            0x09: "Take Control", 0x11: "Local Lock Out", 0x14: "Device Clear", 0x15: "Parallel Poll Unconfigure",
            0x18: "Serial Poll Enable", 0x19: "Serial Poll Disable"}
GTL, SDC, PPC, GET, TCT, LLO, DCL, PPU, SPE, SPD, UNL, UNT = 0x01, 0x04, 0x05, 0x08, 0x09, 0x11, 0x14, 0x15, 0x18, 0x19, 0x3F, 0x5F
MLA = lambda n: 0x20 + n
MTA = lambda n: 0x40 + n
MSA = lambda n: 0x60 + n
CTRL = {0: "NUL", 1: "SOH", 2: "STX", 3: "ETX", 4: "EOT", 5: "ENQ", 6: "ACK", 7: "BEL", 8: "BS", 9: "TAB", 10: "LF", 11: "VT",
        12: "FF", 13: "CR", 14: "SO", 15: "SI", 16: "DLE", 17: "DC1", 18: "DC2", 19: "DC3", 20: "DC4", 21: "NAK", 22: "SYN",
        23: "ETB", 24: "CAN", 25: "EM", 26: "SUB", 27: "ESC", 28: "FS", 29: "GS", 30: "RS", 31: "US"}
IEC_NAMES = {8: "Disk 0", 9: "Disk 1"}


def data_text(b):
    if 0x20 <= b < 0x7F:
        return chr(b)
    if b in CTRL:
        return "[%s]" % CTRL[b]
    return "[%02x]" % b


class Item:
    """One thing the host hands to the chip. kind: cmd (ATN byte), data, ctl (line change, parallel only)."""

    def __init__(self, kind, byte=0, eoi=False, lines=None):
        self.kind, self.byte, self.eoi, self.lines = kind, byte, eoi, lines


def cmd(b):
    return Item("cmd", b)


def data(b, eoi=False):
    return Item("data", b, eoi)


def text(s, eoi_last=True):
    return [data(ord(c), eoi_last and i == len(s) - 1) for i, c in enumerate(s)]


def ctl(atn=False, ifc=False, ren=True):
    return Item("ctl", lines=(atn, ifc, ren))


def expect(session, iec):
    """Everything the decoder should show / hand on, from the IEEE-488 tables. iec=True: serial bus (no ctl items, ATN is per byte)."""
    e = dict(raw=[], gpib=[], eoi=[], warn=[], text=[], periph=[], bits=[], py_raw=[], py_tl=[], py_data=[], py_bytes=[], py_text=[])
    talker, listeners = None, []
    atn = False                                 # ATN level on the bus
    ifc = False
    acc = []                                    # pending data bytes since the last flush
    last_addr = None                            # IEC peripheral tracking
    last_sec = None
    nbyte = 0

    def flush():
        nonlocal acc
        if acc:
            e["py_bytes"].append((talker, [x for x in acc]))
            e["py_text"].append((talker, "".join(data_text(x) for x in acc)))
            e["text"].append("".join(data_text(x) for x in acc))
            acc = []

    for it in session:
        if it.kind == "ctl":
            n_atn, n_ifc, _ = it.lines
            if n_atn and not atn:
                flush()
            atn = n_atn
            if n_ifc and not ifc:                # IFC asserted: everybody is deselected (the decoder clears, then flushes)
                talker, listeners = None, []
                flush()
            ifc = n_ifc
            continue
        b = it.byte
        is_atn = it.kind == "cmd"
        nbyte += 1
        e["raw"].append(("/%02x" if is_atn else "%02x") % b)
        e["py_raw"].append(b | 0x100 if is_atn else b)
        if iec:
            e["bits"] += [(b >> i) & 1 for i in range(8)]
        if is_atn:
            flush()
            atn = True
            if b < 0x20:
                if b in CMD_NAME:
                    e["gpib"].append(CMD_NAME[b])
                else:
                    e["gpib"].append("Unknown command 0x%02x" % b)
                    e["warn"].append("Unknown GPIB command")
            elif b == UNL:
                e["gpib"].append("Unlisten")
                listeners = []
                e["py_tl"].append((talker, []))
                last_addr = last_sec = None
            elif b == UNT:
                e["gpib"].append("Untalk")
                talker = None
                e["py_tl"].append((None, sorted(listeners)))
                last_addr = last_sec = None
            elif 0x20 <= b < 0x40:
                n = b & 31
                e["gpib"].append("Listen %d" % n)
                if talker == n:
                    talker = None
                listeners.append(n)
                e["py_tl"].append((talker, sorted(listeners)))
                last_addr = n
                if n in IEC_NAMES:
                    e["periph"].append(IEC_NAMES[n])
            elif 0x40 <= b < 0x60:
                n = b & 31
                e["gpib"].append("Talk %d" % n)
                if n in listeners:
                    listeners.remove(n)
                talker = n
                e["py_tl"].append((talker, sorted(listeners)))
                last_addr = n
                if n in IEC_NAMES:
                    e["periph"].append(IEC_NAMES[n])
            else:
                # 0x60..0x7f secondary address; the decoder shows >= 0x80 as "Secondary <whole byte>" (IEC channel bytes)
                e["gpib"].append("Secondary %d" % (b & 31 if b < 0x80 else b))
                if last_addr is not None and 8 <= last_addr < 16:
                    ch = b & 15
                    nm = {0x60: "Reopen", 0xE0: "Close", 0xF0: "Open"}.get(b & 0xF0)
                    if nm:
                        e["periph"].append("%s %d" % (nm, ch))
        else:
            atn = False
            if acc and acc[-1] in (10, 13) and b not in (10, 13):
                flush()
            acc.append(b)
            e["gpib"].append(data_text(b))
            e["py_data"].append((talker, b))
            if it.eoi:
                e["eoi"].append(nbyte - 1)
                flush()
    flush()
    return e


# ------------------------------------------------------------------------------------------------ compare with sigrok
def compare(b, e, channels, spec, start, label, iec):
    cls = lambda c: sr(b, channels, spec, "ieee488=" + c, start)
    raw = cls("raw")
    got = [t for _, _, _, t in raw]
    assert got == e["raw"], "%s raw bytes\n got %r\nwant %r" % (label, got, e["raw"])
    g = [t for _, _, _, t in cls("cmd:laddr:taddr:saddr:data")]
    assert g == e["gpib"], "%s command/data row\n got %r\nwant %r" % (label, g, e["gpib"])
    eo = cls("eoi")
    # an EOI mark must end where its byte's DAV (or last clock pulse) ends, and exist exactly for the bytes sent with EOI
    ends = [r[1] for r in raw]
    got_idx = []
    for ss, es, _, t in eo:
        assert t == "EOI", t
        # EOI is released with / shortly after the rising edge of DAV (parallel: one tick later when the firmware goes idle)
        near = [i for i, x in enumerate(ends) if 0 <= es - x <= 3 * PAR_TICK and ((raw[i][0] <= ss) if iec else (raw[i][0] >= ss))]
        assert near, "%s EOI annotation %d-%d belongs to no byte" % (label, ss, es)
        got_idx.append(min(near, key=lambda i: abs(ends[i] - es)))
    assert got_idx == e["eoi"], "%s EOI on bytes %r, expected %r" % (label, got_idx, e["eoi"])
    tx = [t for _, _, _, t in cls("text")]
    assert tx == e["text"], "%s talker text\n got %r\nwant %r" % (label, tx, e["text"])
    wr = [t for _, _, _, t in cls("warn")]
    assert wr == e["warn"], "%s warnings\n got %r\nwant %r" % (label, wr, e["warn"])
    if iec:
        bits = [int(t) for _, _, _, t in cls("bit")]
        assert bits == e["bits"], "%s bits\n got %r\nwant %r" % (label, bits, e["bits"])
        pe = [t for _, _, _, t in sr(b, channels, spec.replace("ieee488:", "ieee488:iec_periph=yes:", 1), "ieee488=periph", start)]
        assert pe == e["periph"], "%s IEC peripherals\n got %r\nwant %r" % (label, pe, e["periph"])
    # what a stacked decoder receives
    pk = probe_packets(sr(b, channels, spec + ",ieee488_probe", "ieee488_probe", start))
    of = lambda t: [(a, d) for p, a, d in pk if p == t]
    assert [d for _, d in of("GPIB_RAW")] == e["py_raw"], "%s GPIB_RAW\n got %r\nwant %r" % (label, of("GPIB_RAW"), e["py_raw"])
    assert of("TALK_LISTEN") == e["py_tl"], "%s TALK_LISTEN\n got %r\nwant %r" % (label, of("TALK_LISTEN"), e["py_tl"])
    assert of("DATA_BYTE") == e["py_data"], "%s DATA_BYTE\n got %r\nwant %r" % (label, of("DATA_BYTE"), e["py_data"])
    assert of("TALKER_BYTES") == e["py_bytes"], "%s TALKER_BYTES\n got %r\nwant %r" % (label, of("TALKER_BYTES"), e["py_bytes"])
    assert of("TALKER_TEXT") == e["py_text"], "%s TALKER_TEXT\n got %r\nwant %r" % (label, of("TALKER_TEXT"), e["py_text"])
    return len(raw)


# ------------------------------------------------------------------------------------------------ parallel bus
ATNW, EOIW, CTLW = 1 << 10, 1 << 9, 1 << 15


def par_word(it):
    if it.kind == "ctl":
        atn, ifc, ren = it.lines
        return CTLW | atn << 2 | ifc << 3 | ren << 4
    return it.byte | (ATNW if it.kind == "cmd" else 0) | (EOIW if it.eoi else 0)


class Listener:
    """The listeners' side of the three-wire handshake with random speed, and a check of the talker on the wires.
    NRFD = P0, NDAC = P1 (inputs of the chip), SRQ = P2 (held released). The DIO lines are a wired bus (pull-up)."""

    def __init__(self, seed):
        self.rng = random.Random(seed)
        self.nrfd, self.ndac = 1, 0
        self.state, self.t = "ready", 0
        self.got = []
        self.prev_dav = 1
        self.lines_prev = None
        self.last_change = 0
        self.min_setup = 10 ** 9
        self.active = False
        self.stable = None
        self.line_log = []

    def __call__(self, b, cyc):
        bus = 0
        for k in range(8):
            lvl = b.out(8 + k) if b.oe(8 + k) else 1
            b.set_pin(8 + k, lvl)
            bus |= lvl << k
        dav, eoi, atn, ifc, ren = b.out(0), b.out(1), b.out(2), b.out(3), b.out(4)
        lines = (bus, eoi, atn)
        if lines != self.lines_prev:
            self.last_change, self.lines_prev = cyc, lines
        if (atn, ifc, ren) != (self.line_log[-1][1] if self.line_log else None):
            self.line_log.append((cyc, (atn, ifc, ren)))
        b.set_pin(0, self.nrfd)
        b.set_pin(1, self.ndac)
        b.set_pin(2, 1)
        if not self.active:
            return
        if self.state == "ready":
            if dav == 0 and self.prev_dav == 1:
                assert self.nrfd == 1 and self.ndac == 0, "DAV fell while the listeners were not ready"
                self.min_setup = min(self.min_setup, cyc - self.last_change)
                self.stable = lines
                self.nrfd, self.t, self.state = 0, cyc + self.rng.choice([30, 90, 300, 700]), "accepting"
        elif self.state == "accepting":
            assert dav == 0 and lines == self.stable, "bus changed or DAV released before NDAC"
            if cyc >= self.t:
                self.got.append(((~bus) & 255, atn == 0, eoi == 0))
                self.ndac, self.state = 1, "accepted"
        elif self.state == "accepted":
            assert lines == self.stable, "data changed while DAV was low"
            if dav == 1:
                self.ndac, self.t, self.state = 0, cyc + self.rng.choice([10, 50, 400, 1500]), "busy"
        elif self.state == "busy":
            if cyc >= self.t:
                self.nrfd, self.state = 1, "ready"
        self.prev_dav = dav
        b.set_pin(0, self.nrfd)
        b.set_pin(1, self.ndac)


PAR_CH = [("bus", k) for k in range(8)] + [("uo", 1), ("uo", 0), ("ui", 0), ("ui", 1), ("uo", 3), ("ui", 2), ("uo", 2), ("uo", 4)]
PAR_SPEC = ("ieee488:dio1=0:dio2=1:dio3=2:dio4=3:dio5=4:dio6=5:dio7=6:dio8=7:eoi=8:dav=9:nrfd=10:ndac=11:ifc=12:srq=13:atn=14:ren=15")


def run_parallel(session, seed):
    b = Bench()
    b.own_pins({0: 0})
    for k in range(8):
        b.set_pin(8 + k, 1)
    b.set_pin(0, 1)
    b.set_pin(1, 0)
    b.set_pin(2, 1)
    b.load(0, open(PAR_FW).read(), step_defs(PAR_TICK))
    b.start(0b0001)
    lst = Listener(seed)
    b.chip.hooks.insert(0, lambda chip: lst(b, chip.cycle))
    b.run(300)
    lst.active, lst.prev_dav = True, 1
    assert b.out(0) == 1 and b.out(1) == 1, "DAV / EOI not idle high"

    def drain():
        for _ in range(3000):
            if not (b.stat() >> 8) & 1:
                return
            b.run(40)
        raise AssertionError("mailbox never emptied")
    for it in session:
        drain()
        b.send(0, par_word(it))
        b.run(40)
    drain()
    b.run(8000)
    assert not ((b.stat() >> 4) & 0xF), "late flag set"
    return b, lst


def check_parallel(session, seed, label):
    b, lst = run_parallel(session, seed)
    want = [(it.byte, it.kind == "cmd", it.kind == "data" and it.eoi) for it in session if it.kind != "ctl"]
    assert os.environ.get("SKIP_LISTENER") or lst.got == want, "listener on the wires got\n%r\nwanted\n%r" % (lst.got, want)
    assert lst.min_setup * 1e6 / CLOCK >= 1.1 * PAR_TICK / 120, "T1 settling %.2f us" % (lst.min_setup * 1e6 / CLOCK)
    e = expect(session, iec=False)
    n = compare(b, e, PAR_CH, PAR_SPEC, b.t_start + 150, label, False)
    assert n == len(want)
    # lines the decoder does not look at: REN and IFC from the pins
    ifc_pulses = sum(1 for i in range(1, len(lst.line_log)) if lst.line_log[i][1][1] == 0 and lst.line_log[i - 1][1][1] == 1)
    want_ifc = sum(1 for i, it in enumerate(session) if it.kind == "ctl" and it.lines[1])
    assert ifc_pulses == want_ifc, (ifc_pulses, want_ifc)
    print("%s: %d bus bytes, sigrok ieee488 agrees on raw / cmd+data / EOI / text / warn / stacked packets (T1 >= %.2f us)"
          % (label, n, lst.min_setup * 1e6 / CLOCK))
    return b


PAR1 = ([ctl(), ctl(ifc=True), ctl(), ctl(atn=True)]
        + [cmd(UNL), cmd(MLA(4)), cmd(MLA(12)), cmd(MTA(1)), cmd(MSA(15)), ctl()]
        + text("*IDN?\n")
        + text("A\nB\n")
        + [data(0x58), data(0x59), data(0x5A)]                                      # XYZ: no EOL, no EOI: flushed by IFC
        + [ctl(ifc=True), ctl()]
        + [data(0x00), data(0xFF), data(0x7F), data(0x80), data(0x5B), data(0x5D), data(0x55, True)]   # binary, '[' ']'
        + [ctl(atn=True), cmd(DCL), cmd(SDC), cmd(GET), cmd(LLO), cmd(GTL), cmd(SPE), cmd(SPD), cmd(PPC), cmd(PPU), cmd(TCT),
           cmd(0x02), cmd(0x1F), cmd(MLA(30)), cmd(MTA(30)), cmd(MTA(2)), cmd(MLA(2)), cmd(UNT), cmd(UNL), cmd(0xF0), ctl(ren=False)])

PAR2 = ([ctl(atn=True), cmd(UNL), cmd(MLA(7)), cmd(MLA(2)), cmd(MTA(3)), ctl()]
        + text("VOLT:DC 12.5;*TRG\n")
        + text("A\r\nB", False) + [data(0x0D), data(0x0A, True)]                     # CR LF splits the text, EOI on the final LF
        + [ctl(atn=True), cmd(UNT), cmd(MTA(5)), cmd(MLA(5)), cmd(UNL), ctl(ren=False)])


# ------------------------------------------------------------------------------------------------ serial (IEC) bus
class IecListener:
    """A drive on the IEC bus: holds DATA low until ready, answers EOI (CLK high for more than 200 us) with a DATA pulse, reads the
    8 bits on CLK rising edges (LSB first, DATA released = 1), acknowledges with DATA low. DATA (P8) is wired AND with the chip."""

    def __init__(self, tick):
        self.T = tick
        self.got = []
        self.low = True
        self.state, self.timer, self.bits, self.nb, self.eoi = "wait_clk_high", 0, 0, 0, False
        self.clk_p, self.low_until = 0, 0

    def __call__(self, b, cyc):
        T = self.T
        atn, clk = 1 - b.out(1), b.out(2)
        chip_low = bool(b.oe(8) and not b.out(8))
        if self.state == "wait_clk_high":
            if clk and not self.clk_p:
                self.state, self.timer, self.eoi = "ready", cyc + 2 * T, False
        elif self.state == "ready":
            if cyc >= self.timer:
                self.low, self.state, self.timer = False, "wait_clk_low", cyc + 12 * T
        elif self.state == "wait_clk_low":
            if not clk:
                self.state, self.bits, self.nb = "bits", 0, 0
            elif cyc >= self.timer and not self.eoi:
                self.eoi, self.low, self.low_until = True, True, cyc + 3 * T
            elif self.eoi and self.low and cyc >= self.low_until:
                self.low = False
        elif self.state == "bits":
            if clk and not self.clk_p:
                self.bits |= (0 if chip_low else 1) << self.nb
            elif self.clk_p and not clk:
                self.nb += 1
                if self.nb == 8:
                    self.got.append((self.bits, bool(atn), self.eoi))
                    self.low, self.state = True, "wait_clk_high"
        self.clk_p = clk
        b.set_pin(8, 0 if (chip_low or self.low) else 1)


SER_CH = [("bus", 0), ("uo", 1), ("uo", 2)]            # DATA (P8 as resolved), ATN (P1), CLK (P2)
SER_SPEC = "ieee488:dio1=0:atn=1:clk=2"


def check_serial(session, label):
    b = Bench()
    b.own_pins({1: 0, 2: 0, 8: 0})
    b.set_pin(8, 0)
    b.load(0, open(SER_FW).read(), step_defs(SER_TICK))
    lis = IecListener(SER_TICK)
    b.chip.hooks.insert(0, lambda chip: lis(b, chip.cycle))
    b.start(0b0001)
    b.run(300)
    for it in session:
        b.send(0, it.byte | (it.kind == "cmd") << 8 | it.eoi << 9)
        for _ in range(3000):
            b.run(500)
            if (b.stat() >> 12) & 1:
                break
        r = b.recv(0)
        assert r == 0, "byte %#x not acknowledged (%r)" % (it.byte, r)
    b.run(20 * SER_TICK)
    assert not ((b.stat() >> 4) & 0xF), "late flag set"
    want = [(it.byte, it.kind == "cmd", it.eoi) for it in session]
    assert os.environ.get("SKIP_LISTENER") or lis.got == want, "drive saw\n%r\nwanted\n%r" % (lis.got, want)
    e = expect(session, iec=True)
    n = compare(b, e, SER_CH, SER_SPEC, b.t_start + 150, label, True)
    print("%s: %d IEC bytes, sigrok ieee488 (serial mode) agrees on raw / cmd+data / EOI / bits / text / IEC peripherals / stacked packets" % (label, n))


SER1 = [cmd(0x28), cmd(0xF0)] + text("HELLO\r") + [cmd(UNL)]
SER2 = ([cmd(UNL), cmd(MLA(12)), cmd(0xF2)] + text("DIR\n", False) + text("$:*\r") + [cmd(0xE2), cmd(UNL), cmd(UNT), cmd(MTA(9)), cmd(0x6F), cmd(UNT)]
        + [cmd(MLA(9)), cmd(0xF1)] + [data(0x00), data(0xFF, True)] + [cmd(UNL)])


def main():
    check_parallel(PAR1, 1, "parallel session 1")
    check_parallel(PAR2, 7, "parallel session 2")
    check_serial(SER1, "serial session 1")
    check_serial(SER2, "serial session 2")
    print("PASS")


if __name__ == "__main__":
    main()
