"""GPIB check: the chip (firmware.pws) is a controller/talker; a Python listener model answers the NRFD/NDAC handshake.
Payload goes host -> data memory + mailbox -> firmware -> pins; sigrok's gpib decoder must report exactly it.
Expected values are computed here from the payload (never in the firmware)."""
import os, re, sys
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "blind"))
os.environ.setdefault("SIGROK_PREFIX", "/tmp/sigrok/root")
from harness import Bench, step_defs, ROOT
import sigrok_util

TICK = 128                    # clocks per tick (settle / DAV low / DAV hold = 128 clocks each)
RATE = 60_000_000             # 60 MHz demo board clock: one tick = 2.13 us
ATN, EOI = 0x100, 0x200

# ---- the payloads: (byte, flags). Message 1: addressed command + a query; message 2: universal commands, a response with CR LF + EOI.
def msg_cmd(cmds):  return [(c, ATN) for c in cmds]
def msg_data(bs, eoi_last=True):
    return [(b, EOI if (eoi_last and i == len(bs) - 1) else 0) for i, b in enumerate(bs)]

M1 = msg_cmd([0x3F, 0x45, 0x24, 0x04]) + msg_data(b"*IDN?\n")          # UNL T5 L4 SDC, then "*IDN?\n" + EOI
M2 = (msg_cmd([0x14, 0x11, 0x18, 0x19, 0x09, 0x08, 0x05, 0x15, 0x5F, 0x27, 0x42, 0x61])  # DCL LLO SPE SPD TCT GET PPC PPU UNT L7 T2 secondary
      + msg_data(b"HP,34401A,1.5\r\n\x00\x7f \xff~", eoi_last=True)[:-1] + [(0x7E, EOI)] + msg_cmd([0x3F, 0x5F]))

CMD = {0x01: "GTL", 0x04: "SDC", 0x05: "PPC", 0x08: "GET", 0x09: "TCT", 0x11: "LLO", 0x14: "DCL", 0x15: "PPU",
       0x18: "SPE", 0x19: "SPD", 0x3F: "UNL", 0x5F: "UNT"}

def expect(msg):
    """(hex, gpib, eoi) annotation lists as the IEEE-488 convention and the decoder's text conventions give them."""
    hx, gp, eo = [], [], []
    for b, fl in msg:
        hx.append("%02X" % b)
        if fl & ATN:
            if b in CMD: s = CMD[b]
            elif 0x20 <= b < 0x3F: s = "L" + chr(0x30 + (b - 0x20))     # listen address 0..30; decoder prints chr('0'+addr)
            elif 0x40 <= b < 0x5F: s = "T" + chr(0x30 + (b - 0x40))
            else: s = " "
        else:
            s = chr(b) if 0x20 <= b < 0x7F else {0x0A: "LF", 0x0D: "CR"}.get(b, " ")
        gp.append(s)
        eo.append("EOI" if fl & EOI else " ")
    return hx, gp, eo

class Listener:
    """Three-wire handshake listener on NRFD (P0) / NDAC (P1); logs every byte it latches at the falling edge of DAV."""
    def __init__(self, delays):
        self.state, self.t, self.log, self.n, self.delays = "idle", 0, [], 0, delays
    def __call__(self, b, cyc):
        dav = b.out(1)
        if self.state == "idle":                       # NRFD high (ready), NDAC low
            if dav == 0:
                b.set_pin(0, 0)                        # NRFD low: busy
                d = 0
                for i in range(8):
                    d |= (1 - b.out(8 + i)) << i       # negative logic
                self.log.append((d ^ 0, 0x100 if b.out(2) == 0 else 0, 0x200 if b.out(0) == 0 else 0))
                self.t = cyc + self.delays[self.n % len(self.delays)]; self.n += 1
                self.state = "accept"
        elif self.state == "accept":
            if cyc >= self.t:
                b.set_pin(1, 1)                        # NDAC high: accepted
                self.state = "wait_dav_high"
        elif self.state == "wait_dav_high":
            if dav == 1:
                b.set_pin(1, 0)                        # NDAC low again
                self.t = cyc + 20
                self.state = "ready"
        elif self.state == "ready":
            if cyc >= self.t:
                b.set_pin(0, 1)                        # NRFD high: ready for the next byte
                self.state = "idle"

def main():
    b = Bench()
    b.load(0, open(os.path.join(HERE, "firmware.pws")).read(), step_defs(TICK))
    b.set_pin(0, 1); b.set_pin(1, 0)                   # listener idle: NRFD high, NDAC low
    b.start(0b0001)
    b.run(600)                                         # firmware initialised, bus idle
    t0 = b.cycle
    lis = Listener([40, 10, 300, 70, 25])
    for msg in (M1, M2):
        for i, (byte, fl) in enumerate(msg):
            b.ram_write(i, byte | fl)                  # the payload goes through data memory
        b.send(0, len(msg))                            # and the byte count through the mailbox
        b.run(len(msg) * (3 * TICK + 700) + 500, device=lis)
        assert b.recv(0) == 0x4B00 | len(msg), "firmware did not report the block done"
    t1 = b.cycle
    late = (b.stat() >> 4) & 1
    assert not late, "late flag set: the firmware missed a tick"
    exp_msgs = M1 + M2
    # independent log of the listener model: every byte, ATN, EOI as they were on the pins at DAV falling
    assert lis.log == [(x, f & ATN, f & EOI) for x, f in exp_msgs], (lis.log,)
    # sigrok. The decoder only emits an item when the next DAV falling edge arrives, so the last item of a capture stays pending
    # (its sample_total option loops forever at the end of data, see NOTES.md). The last byte on the bus is therefore a UNT that is
    # checked only through the listener log above; every other byte must be decoded.
    nsamp = t1 - t0
    chans = ([("uio", i) for i in range(8)] + [("uo", 0), ("uo", 1), ("ui", 0), ("ui", 1), ("one", 0), ("one", 0), ("uo", 2), ("one", 0)])
    lines = sigrok_util.decode(b, chans, "gpib", "gpib", t0, t1, RATE)
    assert len(lines) % 3 == 0, lines
    rows = [[], [], []]
    for i, l in enumerate(lines):
        m = re.match(r"^gpib-\d:? ?(.*)$", l)
        assert m, l
        rows[i % 3].append(m.group(1) if m.group(1) != "" else " ")
    hx, gp, eo = expect(exp_msgs[:-1])
    print("decoded bytes :", " ".join(rows[0]))
    print("decoded gpib  :", rows[1])
    print("decoded eoi   :", [x for x in rows[2] if x != " "], "at", [i for i, x in enumerate(rows[2]) if x != " "])
    assert rows[0] == hx, (rows[0], hx)
    assert rows[1] == gp, (rows[1], gp)
    assert rows[2] == eo, (rows[2], eo)
    print("bytes:", len(exp_msgs), "cycles:", nsamp)
    print("PASS")

main()
