"""ADF4350/ADF4351 PLL synthesizer: 32-bit register writes (CLK, DATA, LE) from the Pinwheel model, decoded by sigrok spi -> adf435x.

Firmware: programs/spi_host.pws, UNCHANGED (130 words), SPI mode 0, SCK = P1, MOSI = P2, LE = chip select = P3 (low while shifting, the rising
edge is the latch). Every 32-bit word is: chip select (mailbox cmd 1), four byte transfers (cmd 2, MSB first), release (cmd 3).

The register words are built HERE from synthesizer parameters (reference, R, INT, FRAC, MOD, RF divider, charge pump ...) with my own bit packing
from the datasheet; the expected sigrok annotations are built from the parameters, not from the words and not from the decoder.
Three independent checks: (1) a pin-level model of the ADF4351 input shift register (data taken at SCK rising, latched at LE rising) must see
exactly the words; (2) the output frequency computed from the latched words equals the intended frequency; (3) sigrok decodes the annotations.

Run:  cd /srv/asic-comp/blind/adf435x && SIGROK_PREFIX=/tmp/sigrok/root python3 check.py
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
from harness import Bench, step_defs, ROOT  # noqa: E402

TICK = 60                      # clocks per half SCK period: SCK = 500 kHz at 60 MHz (certified down to 58)
RATE = 60_000_000
SCK, MOSI, LE = 1, 2, 3
CP_MA = [0.31, 0.63, 0.94, 1.25, 1.56, 1.88, 2.19, 2.50, 2.81, 3.13, 3.44, 3.75, 4.06, 4.38, 4.69, 5.00]
MUX = ["Three-State Output", "DVdd", "DGND", "R Counter Output", "N Divider Output", "Analog Lock Detect", "Digital Lock Detect", "Reserved"]
LOWN = ["Low Noise Mode", "Reserved", "Reserved", "Low Spur Mode"]
LD = ["Low", "Digital Lock Detect", "Low", "High"]
DBM = [-4, -1, 2, 5]


def onoff(v):
    return "Enabled" if v else "Disabled"


# ---------------------------------------------------------------- one synthesizer configuration -> six words and the expected annotations
def build(p):
    """p: dict of datasheet parameters. Returns (words R0..R5 as ints, expected annotation texts per register, achieved fout in Hz)."""
    w = {}
    w[0] = (p["INT"] << 15) | (p["FRAC"] << 3) | 0
    w[1] = (p["padj"] << 28) | (p["presc"] << 27) | (p["phase"] << 15) | (p["MOD"] << 3) | 1
    w[2] = ((p["lown"] << 29) | (p["mux"] << 26) | (p["rdbl"] << 25) | (p["rdiv2"] << 24) | (p["R"] << 14) | (p["dbuf"] << 13) | (p["cp"] << 9)
            | (p["ldf"] << 8) | (p["ldp"] << 7) | (p["pdpol"] << 6) | (p["pd"] << 5) | (p["cptri"] << 4) | (p["cntrst"] << 3) | 2)
    w[3] = ((p["bsclkmode"] << 23) | (p["abp"] << 22) | (p["cc"] << 21) | (p["csr"] << 18) | (p["cdmode"] << 15) | (p["cdiv"] << 3) | 3)
    w[4] = ((p["fb"] << 23) | (p["rfdiv"] << 20) | (p["bsdiv"] << 12) | (p["vcopd"] << 11) | (p["mtld"] << 10) | (p["auxen"] << 9)
            | (p["auxsel"] << 8) | (p["auxpwr"] << 6) | (p["outen"] << 5) | (p["outpwr"] << 3) | 4)
    w[5] = (p["ld"] << 22) | (3 << 19) | 5
    a = {}
    a[0] = ["FRAC: %d" % p["FRAC"], "INT: %d" % p["INT"]]
    a[1] = ["MOD: %d" % p["MOD"], "Phase: %d" % p["phase"], "Prescalar: " + ["4/5", "8/9"][p["presc"]], "Phase Adjust: " + ["Off", "On"][p["padj"]]]
    a[2] = ["Counter Reset: " + onoff(p["cntrst"]), "Charge Pump Three-State: " + onoff(p["cptri"]), "Power-Down: " + onoff(p["pd"]),
            "PD Polarity: " + ["Negative", "Positive"][p["pdpol"]], "LDP: " + ["10ns", "6ns"][p["ldp"]], "LDF: " + ["FRAC-N", "INT-N"][p["ldf"]],
            "Charge Pump Current Setting: %0.2fmA @ 5.1kΩ" % CP_MA[p["cp"]], "Double Buffer: " + onoff(p["dbuf"]), "R Counter: %d" % p["R"],
            "RDIV2: " + onoff(p["rdiv2"]), "Reference Doubler: " + onoff(p["rdbl"]), "MUXOUT: " + MUX[p["mux"]],
            "Low Noise and Low Spur Modes: " + LOWN[p["lown"]]]
    a[3] = ["Clock Divider: %d" % p["cdiv"], "Clock Divider Mode: " + ["Clock Divider Off", "Fast Lock Enable", "Resync Enable", "Reserved"][p["cdmode"]],
            "CSR Enable: " + onoff(p["csr"]), "Charge Cancellation: " + onoff(p["cc"]), "ABP: " + ["6ns (FRAC-N)", "3ns (INT-N)"][p["abp"]],
            "Band Select Clock Mode: " + ["Low", "High"][p["bsclkmode"]]]
    a[4] = ["Output Power: %+ddBm" % DBM[p["outpwr"]], "Output Enable: " + onoff(p["outen"]), "AUX Output Power: %+ddBm" % DBM[p["auxpwr"]],
            "AUX Output Select: " + ["Divided Output", "Fundamental"][p["auxsel"]], "AUX Output Enable: " + onoff(p["auxen"]), "MTLD: " + onoff(p["mtld"]),
            "VCO Power-Down: VCO Powered " + ("Down" if p["vcopd"] else "Up"), "Band Select Clock Divider: %d" % p["bsdiv"],
            "RF Divider Select: ÷%d" % (2 ** p["rfdiv"]), "Feedback Select: " + ["Divided", "Fundamental"][p["fb"]]]
    a[5] = ["LD Pin Mode: " + LD[p["ld"]]]
    # RFout = fPFD * (INT + FRAC/MOD) / RFdiv ; fPFD = REFin * (1 + D) / (R * (1 + T))   (datasheet equations 1 and 2)
    fpfd = p["ref"] * (1 + p["rdbl"]) / (p["R"] * (1 + p["rdiv2"]))
    fout = fpfd * (p["INT"] + p["FRAC"] / p["MOD"]) / (2 ** p["rfdiv"])
    return w, a, fout


BASE = dict(INT=0, FRAC=0, MOD=2, phase=1, presc=1, padj=0, lown=0, mux=0, rdbl=0, rdiv2=0, R=1, dbuf=0, cp=7, ldf=0, ldp=0, pdpol=1, pd=0, cptri=0,
            cntrst=0, bsclkmode=0, abp=0, cc=0, csr=0, cdmode=0, cdiv=150, fb=1, rfdiv=0, bsdiv=200, vcopd=0, mtld=0, auxen=0, auxsel=0, auxpwr=0,
            outen=1, outpwr=3, ld=1, ref=25e6)
# A: 2437.1 MHz Wi-Fi channel 6 area, fractional-N, 25 MHz reference, 100 kHz channel step (MOD = 25e6/100e3 = 250), prescaler 8/9
CFG_A = dict(BASE, name="2437.1 MHz frac-N", INT=97, FRAC=121, MOD=250, presc=1, cp=7, ldf=0, mux=6, lown=0, rfdiv=0, outpwr=3, auxen=1, auxpwr=1,
             auxsel=1, bsdiv=200, cdiv=150, ld=1)
# B: 433.92 MHz ISM, VCO at 8 x 433.92 = 3471.36 MHz, divider /8, 25 MHz reference, MOD 1250 (20 kHz VCO step), low spur mode, different pump / power / mux
CFG_B = dict(BASE, name="433.92 MHz frac-N /8", INT=138, FRAC=1068, MOD=1250, presc=1, cp=11, mux=4, lown=3, rfdiv=3, outpwr=1, auxen=0, auxpwr=2,
             bsdiv=100, cdiv=75, cdmode=1, ld=3, padj=1, phase=500, abp=0, cc=1)
# C: 2400 MHz integer-N, 20 MHz reference doubled to fPFD 40 MHz (needs prescaler 4/5: N = 60 <= 75), INT-N lock detect and 3 ns ABP
CFG_C = dict(BASE, name="2400 MHz INT-N 4/5", INT=60, FRAC=0, MOD=2, presc=0, cp=15, ldf=1, ldp=1, abp=1, lown=3, mux=1, rdbl=1, rdiv2=0, R=1,
             ref=20e6, rfdiv=0, outpwr=2, outen=1, bsdiv=250, cdiv=1000, csr=1, cdmode=2, bsclkmode=1, dbuf=1, ld=0)
# D: a frequency hop on config A: only R1 and R0 change (new channel 2462.0 MHz: N = 98.48), the way a real tuner re-tunes
CFG_D = dict(CFG_A, name="hop to 2462.0 MHz", INT=98, FRAC=120, MOD=250)

SEQ = [(CFG_A, [5, 4, 3, 2, 1, 0], 2437.1e6), (CFG_D, [1, 0], 2462.0e6), (CFG_B, [5, 4, 3, 2, 1, 0], 433.92e6), (CFG_C, [5, 4, 3, 2, 1, 0], 2400e6)]


# ---------------------------------------------------------------- pin-level model of the ADF4351 input register (independent of sigrok)
class Adf4351Pins:
    def __init__(self):
        self.prev = None
        self.sr = []
        self.latched = []
        self.errors = []
        self.relatch = 0

    def __call__(self, b, cyc):
        p = (b.out(SCK), b.out(MOSI), b.out(LE))
        if self.prev is not None:
            sck0, _, le0 = self.prev
            sck, mosi, le = p
            if not le and sck and not sck0:           # data clocked in on the rising CLK edge while LE is low
                self.sr.append(mosi)
            if le and not le0:                        # LE rising: latch the last 32 bits
                if len(self.sr) == 0:                 # LE pulse with no clocks: the real part re-latches what its shift register still holds
                    self.relatch += 1
                elif len(self.sr) != 32:
                    self.errors.append("LE rose after %d clocks" % len(self.sr))
                else:
                    self.latched.append(int("".join(map(str, self.sr)), 2))
                self.sr = []
            if le0 and not le:
                self.sr = []
            if le and sck != sck0:
                self.errors.append("CLK moved while LE high")
        self.prev = p


def cmd(b, c, d=0):
    b.send(0, (c << 8) | d)
    for _ in range(400):
        b.run(40)
        if b.stat() & 0x1000:
            return b.recv(0)
    raise AssertionError("firmware did not answer command %d" % c)


def write32(b, word):
    cmd(b, 1)
    for k in (3, 2, 1, 0):
        cmd(b, 2, (word >> (8 * k)) & 0xFF)
    cmd(b, 3)


def run(trailer=True):
    b = Bench()
    b.own_pins({SCK: 0, MOSI: 0, LE: 0})
    defs = step_defs(TICK)
    defs["MISOPIN"] = 4                      # not used (write-only part); a real pin number keeps the program's shift valid
    b.load(0, open(os.path.join(ROOT, "programs", "spi_host.pws")).read(), defs)
    b.start(0b0001)
    b.run(300)
    dev = Adf4351Pins()
    b.chip.hooks.append(lambda chip: dev(b, chip.cycle))
    sent, expect_ann, freqs = [], [], []
    state = {}                               # register -> latest word (the device's view)
    for cfg, regs, f_want in SEQ:
        words, anns, fout = build(cfg)
        assert abs(fout - f_want) < 1.0, (cfg["name"], fout, f_want)      # the parameters really give the intended frequency
        for r in regs:
            write32(b, words[r])
            sent.append(words[r])
            state[r] = words[r]
            expect_ann += ["Register: %d" % r] + anns[r]
        # frequency the device would produce from the registers it holds, recovered from the words alone
        freqs.append(freq_from_words(state, cfg["ref"]))
    if trailer:                              # see NOTES: the decoder only decodes a word when the NEXT chip select falls
        cmd(b, 1)
        cmd(b, 3)
    b.run(400)
    assert (b.stat() >> 4) & 1 == 0, "late flag"
    return b, dev, sent, expect_ann, freqs


def freq_from_words(st, ref):
    """Recover the output frequency from the register words (datasheet formulas), independent of build()."""
    INT, FRAC, MOD = (st[0] >> 15) & 0xFFFF, (st[0] >> 3) & 0xFFF, (st[1] >> 3) & 0xFFF
    R, D, T = (st[2] >> 14) & 0x3FF, (st[2] >> 25) & 1, (st[2] >> 24) & 1
    div = 1 << ((st[4] >> 20) & 7)
    return ref * (1 + D) / (R * (1 + T)) * (INT + FRAC / MOD) / div


def main():
    b, dev, sent, expect_ann, freqs = run()
    assert dev.errors == [], dev.errors
    assert dev.relatch == 1                  # only the trailer pulse (see NOTES)
    assert dev.latched == sent, "pin model latched %s, sent %s" % (["%08X" % x for x in dev.latched], ["%08X" % x for x in sent])
    for f, (cfg, regs, f_want) in zip(freqs, SEQ):
        assert abs(f - f_want) < 1.0, (cfg["name"], f, f_want)
    # every register address in the low 3 bits is the right one, and the sequence has the 3 distinct payloads plus a retune
    assert [w & 7 for w in sent] == [5, 4, 3, 2, 1, 0, 1, 0] + [5, 4, 3, 2, 1, 0] * 2
    assert len(set(sent)) == len(sent) - 1       # the retune rewrites R1 with the same value (only R0 differs)

    ch = [("uo", SCK), ("uo", MOSI), ("uo", LE)]
    spec = "spi:clk=0:mosi=1:cs=2:cpol=0:cpha=0:bitorder=msb-first:wordsize=8:cs_polarity=active-low,adf435x"
    lines = b.decode(ch, spec, "adf435x", RATE)
    got = [l.split(": ", 1)[1] if ": " in l else l for l in lines]
    if os.environ.get("PROBE"):
        print("\n".join(lines[:40]))
    assert got == expect_ann, next(((i, g, e) for i, (g, e) in enumerate(zip(got, expect_ann)) if g != e), (len(got), len(expect_ann)))
    # the decoder's own register numbers, in order: 5 4 3 2 1 0 (x3), 1 0
    regs = [int(g.split(": ")[1]) for g in got if g.startswith("Register: ")]
    assert regs == [w & 7 for w in sent]
    print("firmware ran %d clocks; %d words latched at LE (pin model), frequencies %s MHz; sigrok decoded %d annotations over %d registers"
          % (b.cycle, len(dev.latched), ", ".join("%.2f" % (f / 1e6) for f in freqs), len(got), len(regs)))
    print("PASS")


if __name__ == "__main__":
    main()
