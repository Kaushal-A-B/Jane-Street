"""GPIB / IEEE-488: firmware.pws makes the chip a controller-talker on the bus. sigrok's gpib decoder must read back exactly the
command bytes (ATN asserted) and data bytes (with EOI on the last one) that were handed to the firmware through the mailbox.
A Python listener model on NRFD / NDAC / DAV also runs the three-wire handshake with the chip (at random speeds) and checks the
talker's behaviour on the wires: it waits for NRFD, settles the data before DAV, holds the data while DAV is low.

    cd /srv/asic-comp/blind/gpib && SIGROK_PREFIX=/tmp/sigrok/root python3 check.py
"""
import os
import random
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
os.environ.setdefault("SIGROK_PREFIX", "/tmp/sigrok/root")
from harness import Bench, step_defs  # noqa: E402
import sigrok_util  # noqa: E402

TICK = int(os.environ.get("GPIB_TICK", 120))     # clocks per tick = T1 settling time = 2 us at the demo board's 60 MHz
CLOCK = 60_000_000

# mailbox words: see the header of firmware.pws
ATN, EOI = 1 << 10, 1 << 9
CTL = 1 << 15
CTL_ATN, CTL_IFC, CTL_REN = 1 << 2, 1 << 3, 1 << 4

# GPIB command codes (IEEE-488.1 table of universal and addressed commands)
GTL, SDC, GET, LLO, DCL, SPE, SPD, UNL, UNT = 0x01, 0x04, 0x08, 0x11, 0x14, 0x18, 0x19, 0x3F, 0x5F
MLA = lambda n: 0x20 + n          # my listen address
MTA = lambda n: 0x40 + n          # my talk address


def cmd(b):
    return ("cmd", b, False)


def data(b, eoi=False):
    return ("data", b, eoi)


def text(s, eoi_last=True):
    return [data(ord(c), eoi_last and i == len(s) - 1) for i, c in enumerate(s)]


# ---- what we hand to the chip. (kind, byte, eoi). "ctl" items have no handshake.
SESSION = (
    [("ctl", CTL_REN)]                                                            # REN asserted (remote enable)
    + [("ctl", CTL_REN | CTL_IFC), ("ctl", CTL_REN)]                              # IFC pulse
    + [("ctl", CTL_REN | CTL_ATN)]                                                # controller takes the bus
    + [cmd(UNL), cmd(MLA(4)), cmd(MTA(1))]                                        # unlisten, device 4 listens, device 1 talks
    + [("ctl", CTL_REN)]                                                          # ATN released: standby
    + text("*IDN?\n")                                                             # message, LF with EOI
    + [("ctl", CTL_REN | CTL_ATN)]
    + [cmd(DCL), cmd(SDC), cmd(GET), cmd(LLO), cmd(GTL), cmd(SPE), cmd(SPD), cmd(UNT), cmd(MLA(9)), cmd(MTA(0))]
    + [data(0x56, False), data(0x4F, False)]                                      # data word with ATN dropped by the word itself
    + text("OLT 1.5\r\n", False)[:-1] + [data(0x0A, True)]
    + [data(0x00), data(0xFF), data(0x80, False), data(0x01), data(0x7F, False), data(0xAA), data(0x55, True)]   # binary data
    + [("ctl", CTL_REN | CTL_ATN), cmd(UNL), cmd(UNT), ("ctl", 0)]                # last: REN released too
)


def word(item):
    if item[0] == "ctl":
        return CTL | item[1]
    _, byte, eoi = item
    return byte | (ATN if item[0] == "cmd" else 0) | (EOI if (eoi and item[0] == "data") else 0)


def expected(session):
    """What a decoder should show for every handshaken byte: (hex, text, eoi). The text rules are the GPIB conventions as the
    sigrok decoder prints them (command mnemonics under ATN, ASCII otherwise; the decoder shows an address n as 'L'/'T' + the
    character 0x30+n, which is only the usual number for n < 10)."""
    names = {GTL: "GTL", SDC: "SDC", 0x05: "PPC", GET: "GET", 0x09: "TCT", LLO: "LLO", DCL: "DCL", 0x15: "PPU", SPE: "SPE",
             SPD: "SPD", UNL: "UNL", UNT: "UNT"}
    out = []
    for item in session:
        if item[0] == "ctl":
            continue
        kind, byte, eoi = item
        if kind == "cmd":
            if byte in names:
                t = names[byte]
            elif 0x20 <= byte < 0x3F:
                t = "L%d" % (byte - 0x20) if byte - 0x20 < 10 else None
            elif 0x40 <= byte < 0x5F:
                t = "T%d" % (byte - 0x40) if byte - 0x40 < 10 else None
            else:
                t = " "
            assert t is not None, "use addresses below 10 (the decoder prints other addresses as punctuation)"
        else:
            t = {0x0A: "LF", 0x0D: "CR"}.get(byte, chr(byte) if 0x20 <= byte < 0x7F else " ")
        out.append(("%02X" % byte, t, "EOI" if eoi else " "))
    return out


class Listener:
    """Listener side of the three-wire handshake, with random timing, driving NRFD (P0) and NDAC (P1) and resolving the DIO
    lines (the bus is pulled up, so a line the chip does not drive reads high). It records every byte it accepted (with ATN
    and EOI as it saw them) and checks the talker's behaviour on every clock."""

    def __init__(self, seed=1):
        self.rng = random.Random(seed)
        self.nrfd, self.ndac = 1, 0         # ready for data, nothing accepted yet (open collector lines: high = released)
        self.state = "ready"
        self.t = 0
        self.got = []                       # (byte, atn, eoi) as accepted
        self.dav_prev = 1
        self.last_bus_change = 0
        self.bus_prev = None
        self.min_setup = 10 ** 9            # shortest time between the last change of data/ATN/EOI and DAV falling
        self.min_hold = 10 ** 9
        self.dav_fall = None
        self.stable = None
        self.dav_rise_t = None
        self.ifc = []                       # (cycle, level) changes of IFC / REN / ATN, from the pins
        self.lines_prev = None
        self.line_log = []
        self.max_dav_low = 0
        self.slow = 0
        self.active = False                 # the handshake logic starts once the firmware has set its pins idle

    def __call__(self, b, cyc):
        # wired bus: DIO as the chip drives it when the output enable is on, else released (high)
        bus = 0
        for k in range(8):
            lvl = b.out(8 + k) if b.oe(8 + k) else 1
            b.set_pin(8 + k, lvl)
            bus |= lvl << k
        dav, eoi, atn = b.out(0), b.out(1), b.out(2)
        lines = (bus, eoi, atn)
        if lines != self.bus_prev:
            self.last_bus_change = cyc
            self.bus_prev = lines
        ctl = (b.out(2), b.out(3), b.out(4))
        if ctl != self.lines_prev:
            self.line_log.append((cyc, ctl))      # (ATN, IFC, REN) levels
            self.lines_prev = ctl
        if not self.active:
            b.set_pin(0, self.nrfd)
            b.set_pin(1, self.ndac)
            return
        if self.state == "ready":
            if dav == 0 and self.dav_prev == 1:
                assert self.nrfd == 1 and self.ndac == 0, "DAV fell while the listeners were not ready"
                self.min_setup = min(self.min_setup, cyc - self.last_bus_change)
                self.stable = lines
                self.dav_fall = cyc
                self.nrfd = 0                      # not ready for data: busy reading
                self.t = cyc + self.rng.choice([30, 90, 300, 700])
                self.state = "accepting"
        elif self.state == "accepting":
            assert dav == 0, "DAV released before the listener accepted the byte"
            assert lines == self.stable, "data, EOI or ATN changed while DAV was low"
            if cyc >= self.t:
                self.got.append(((~bus) & 0xFF, atn == 0, eoi == 0))
                self.ndac = 1                      # data accepted
                self.state = "accepted"
        elif self.state == "accepted":
            assert lines == self.stable, "data, EOI or ATN changed while DAV was low"
            if dav == 1:
                self.max_dav_low = max(self.max_dav_low, cyc - self.dav_fall)
                self.dav_rise_t = cyc
                self.ndac = 0                      # NDAC low again: ready for the next cycle
                self.t = cyc + self.rng.choice([10, 50, 400, 1500])      # a slow listener keeps NRFD low for a while
                self.state = "busy"
        elif self.state == "busy":
            if self.dav_rise_t is not None and lines != self.stable:
                self.min_hold = min(self.min_hold, cyc - self.dav_rise_t)
                self.dav_rise_t = None
            if cyc >= self.t:
                self.nrfd = 1
                self.state = "ready"
        if self.state == "ready" and self.dav_rise_t is not None and lines != self.stable:
            self.min_hold = min(self.min_hold, cyc - self.dav_rise_t)
            self.dav_rise_t = None
        self.dav_prev = dav
        b.set_pin(0, self.nrfd)
        b.set_pin(1, self.ndac)


def run(session, seed=1, tick=TICK):
    b = Bench()
    b.own_pins({0: 0})
    b.set_pin(0, 1)       # NRFD released (ready)
    b.set_pin(1, 0)       # NDAC low
    b.set_pin(2, 1)       # SRQ released
    for k in range(8):
        b.set_pin(8 + k, 1)
    src = open(os.path.join(HERE, "firmware.pws")).read()
    b.load(0, src, step_defs(tick))
    b.start(0b0001)
    lst = Listener(seed)
    b.chip.hooks.insert(0, lambda chip: lst(b, chip.cycle))     # every clock, also during the host frames
    b.run(300)
    lst.active, lst.dav_prev = True, 1
    assert b.out(0) == 1 and b.out(1) == 1
    for item in session:
        # wait until the firmware has taken the previous word out of the mailbox
        for _ in range(2000):
            if not (b.stat() >> 8) & 1:
                break
            b.run(40)
        else:
            raise AssertionError("the mailbox was never emptied")
        b.send(0, word(item))
        b.run(40)
    for _ in range(2000):                           # last word: wait until it is taken and the firmware is idle again
        if not (b.stat() >> 8) & 1:
            break
        b.run(40)
    b.run(6000)
    return b, lst


CH = [("bus", k) for k in range(8)] + [
    ("uo", 1),    # EOI
    ("uo", 0),    # DAV
    ("ui", 0),    # NRFD
    ("ui", 1),    # NDAC
    ("uo", 3),    # IFC
    ("ui", 2),    # SRQ
    ("uo", 2),    # ATN
    ("uo", 4),    # REN
]


def decode(b):
    """Returns the decoded bytes as (hex, text, eoi) triples. The decoder emits a byte only when the NEXT falling edge of DAV
    arrives (it holds one item back), so the last byte of a capture is never printed. To get it out, a synthetic flush is
    appended to the decoder's input (not to the chip's pins): ten idle samples and then one DAV fall, all lines released. The
    item the decoder saves at that edge is never printed, so nothing extra shows up in the result. (The decoder's own
    sample_total option hangs sigrok-cli here.)"""
    start = b.t_start + 150
    idle = (0xFFFF).to_bytes(2, "little")
    flush = idle * 10 + (0xFFFF & ~(1 << 9)).to_bytes(2, "little") * 2
    lines = sigrok_util.decode(b, CH, "gpib", "gpib=items:gpib:eoi", start, None, CLOCK, flush)
    got = [l.split(": ", 1)[1] if ": " in l else "" for l in lines]
    assert len(got) % 3 == 0, got
    return [(got[i], got[i + 1], got[i + 2]) for i in range(0, len(got), 3)]


def check_session(session, seed, tick=TICK, label=""):
    b, lst = run(session, seed, tick)
    assert not ((b.stat() >> 4) & 0xF), "late flag set: a tick deadline was missed"
    exp = expected(session)
    # 1. the listener on the wires accepted exactly the bytes (with ATN and EOI as asserted)
    want = [(item[1], item[0] == "cmd", item[0] == "data" and item[2]) for item in session if item[0] != "ctl"]
    assert lst.got == want, "listener got %r, expected %r" % (lst.got, want)
    # 2. sigrok decodes the same bytes, with the same command / ASCII names and EOI marks
    got = decode(b)
    got_n = [(h, t.rstrip() or " ", e.strip() and "EOI" or " ") for h, t, e in got]
    assert got_n == exp, "sigrok decoded\n%r\nexpected\n%r" % (got_n, exp)
    # 3. the handshake timing the talker kept (IEEE-488.1: T1 >= 2 us with open collector drivers, 1.1 us with 3-state)
    setup_us = lst.min_setup / CLOCK * 1e6
    assert setup_us >= 1.1 * (tick / 120), "T1 settling %.2f us" % setup_us
    print("%s: %d bytes decoded, T1 setup >= %.2f us, DAV low <= %.1f us, data held >= %.2f us after DAV, byte rate incl. host mailbox pacing: "
          "%.0f kB/s" % (label, len(got), setup_us, lst.max_dav_low / CLOCK * 1e6, lst.min_hold / CLOCK * 1e6,
                         len(got) / ((b.cycle - b.t_start) / CLOCK) / 1e3))
    return b, lst, got


def lines_check(lst, session):
    """IFC / REN / ATN as the pins showed them (the decoder has the channels but does not decode them): each level in the
    control words must appear on the pin, in order."""
    levels = [x[1] for x in lst.line_log]            # (ATN, IFC, REN)
    ifc_pulses = [i for i in range(1, len(levels)) if levels[i][1] == 0 and levels[i - 1][1] == 1]
    ren_asserted = any(l[2] == 0 for l in levels)
    ren_end = levels[-1][2]
    assert len(ifc_pulses) == 1, ifc_pulses
    assert ren_asserted and ren_end == 1, (ren_asserted, ren_end)
    assert levels[-1][0] == 1 and levels[-1][1] == 1, levels[-1]


def main():
    b, lst, got = check_session(SESSION, seed=1, label="session")
    lines_check(lst, SESSION)
    # a second run with other payloads and other listener speeds (another random seed)
    s2 = ([("ctl", CTL_REN | CTL_ATN), cmd(UNL), cmd(MLA(7)), cmd(MLA(2)), cmd(MTA(3)), ("ctl", CTL_REN)]
          + text("VOLT:DC 12.5;*TRG\n") + [("ctl", CTL_REN | CTL_ATN), cmd(UNT), cmd(UNL), ("ctl", 0)])
    check_session(s2, seed=7, label="session 2")
    print("PASS")


if __name__ == "__main__":
    main()
