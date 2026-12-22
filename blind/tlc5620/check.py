"""TI TLC5620 quad 8-bit DAC, driven by the Pinwheel model and decoded by sigrok `tlc5620`.

Firmware: firmware.pws (new, thread 0, 70 words). CLK = P0, DATA = P1, LOAD = P2, LDAC = P3 (uo[0..3]); sigrok channels clk, data, load, ldac
(the decoder requires clk and data; load and ldac are optional, and all four are given because the voltage annotations need them).
Every operation reaches the pins through the mailbox: a DAC write is one word (11 bits A1 A0 RNG D7..D0), plus words that pulse LDAC or hold it low.
The expected annotations are computed below from the script, with a model of the DAC (registers, gain, LDAC rule) that knows nothing about the firmware.
A second, independent model of the TLC5620 is a hook on the chip's clock: it watches the pins (data taken at CLK falling, register loaded at LOAD falling,
output updated at LDAC falling or at LOAD falling while LDAC is low) and its outputs are compared with the script's expectation too.

Run:  cd /srv/asic-comp/blind/tlc5620 && SIGROK_PREFIX=/tmp/sigrok/root python3 check.py [--tick N] [--probe]
"""
import os
import random
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
from harness import Bench, step_defs  # noqa: E402

TICK = 30                                # clocks per half CLK period: CLK = 60 MHz / 60 = 1 MHz at the demo board's clock
for i, a in enumerate(sys.argv):
    if a == "--tick":
        TICK = int(sys.argv[i + 1])
PROBE = "--probe" in sys.argv
FW = os.path.join(HERE, "firmware.pws")        # --fw FILE runs another firmware (used for the mutation tests in NOTES.md)
for i, a in enumerate(sys.argv):
    if a == "--fw":
        FW = sys.argv[i + 1]
RATE = 60_000_000                        # one chip clock = one sample at 60 MHz: real time
VREF = {"A": 2.5, "B": 3.3, "C": 5.0, "D": 1.8}   # distinct, so the voltage annotations also show which DAC the decoder thinks it is
CLK, DATA, LOAD, LDAC = 0, 1, 2, 3
CMD_LDAC_PULSE = 0x8000
CMD_LDAC_LEVEL = 0x4000                  # | level


def wr(dac, gain, val):
    """The command word of a DAC write: A1 A0 RNG D7..D0 (11 bits, MSB first on the wire)."""
    return (("ABCD".index(dac)) << 9) | ((gain - 1) << 8) | val


# The script: (kind, args). Expected values are computed from it, not from the firmware.
rnd = random.Random(5620)
SCRIPT = [
    ("w", "A", 1, 0x80), ("w", "B", 2, 0xFF), ("w", "C", 1, 0x01), ("w", "D", 2, 0x55),
    ("pulse",),                                                    # all four outputs update together
    ("hold", 0),                                                   # LDAC held low: every LOAD updates at once
    ("w", "A", 1, 0xA5), ("w", "D", 2, 0x10), ("w", "C", 2, 0x00),
    ("hold", 1),                                                   # LDAC released
    ("w", "B", 1, 0x7F),
    ("pulse",),
] + [("w", rnd.choice("ABCD"), rnd.choice((1, 2)), rnd.randrange(256)) for _ in range(6)] + [("pulse",)]


def command(op):
    if op[0] == "w":
        return wr(op[1], op[2], op[3])
    if op[0] == "pulse":
        return CMD_LDAC_PULSE
    return CMD_LDAC_LEVEL | op[1]


class Tlc5620Model:
    """What the chip is: 4 input registers, 4 outputs, LDAC. Returns expected sigrok texts and the DAC outputs after each op."""

    def __init__(self):
        self.reg = {d: None for d in "ABCD"}      # (code, gain) in the input register
        self.out = {d: None for d in "ABCD"}      # (code, gain) at the output
        self.ldac = 1
        self.first = False                        # a write happened since the last output update (the decoder's "ss_dac_first")
        self.events = []                          # expected annotation texts in order
        self.outs = []                            # output state after every op

    @staticmethod
    def volts(d, st):
        return "?" if st is None else "%.2fV" % (VREF[d] * (st[0] / 256) * st[1])

    def write(self, d, gain, val):
        self.events += ["DAC select: DAC%s" % d, "Gain: x%d" % gain, "DAC value: %d" % val]
        a = "ABCD".index(d)
        bits = [(a >> 1) & 1, a & 1, gain - 1] + [(val >> i) & 1 for i in range(7, -1, -1)]
        self.events += ["%d" % b for b in bits]
        self.events.append("Falling edge on LOAD")
        self.reg[d] = (val, gain)
        self.first = True
        if self.ldac == 0:
            self.events.append("Setting DAC%s voltage to %s" % (d, self.volts(d, self.reg[d])))
            self.out[d] = self.reg[d]
        else:
            self.events.append("Setting DAC%s register value to %s" % (d, self.volts(d, self.reg[d])))

    def ldac_fall(self):
        self.events.append("Falling edge on LDAC")
        if self.first:
            self.events.append("Updating voltages: " + " ".join("DAC%s=%s" % (d, self.volts(d, self.reg[d])) for d in "ABCD"))
            self.first = False
        for d in "ABCD":
            self.out[d] = self.reg[d]

    def op(self, op):
        if op[0] == "w":
            self.write(*op[1:])
        elif op[0] == "pulse":
            self.ldac_fall()
        else:
            if op[1] == 0 and self.ldac == 1:
                self.ldac = 0
                self.ldac_fall()
            else:
                self.ldac = op[1]
        self.outs.append(dict(self.out))


class PinDevice:
    """A TLC5620 at the pins (independent of sigrok and of the script's bookkeeping): watches CLK, DATA, LOAD, LDAC every clock."""

    def __init__(self):
        self.sr = []
        self.reg = {}
        self.out = {}
        self.prev = None
        self.log = []
        self.errors = []
        self.clk_fall = None

    def __call__(self, b, cyc):
        if cyc < 300:
            return
        p = tuple(b.out(i) for i in range(4))
        if self.prev is None:
            self.prev = p
            return
        pc, pd, pl, pa = self.prev
        c, d, l, a = p
        if pc and not c:                                   # CLK falling: data taken
            self.sr.append(d)
            self.clk_fall = cyc
        if pl and not l:                                   # LOAD falling: register loaded from the last 11 bits
            if c:
                self.errors.append("LOAD fell while CLK was high")
            if len(self.sr) < 11:
                self.errors.append("LOAD with %d bits" % len(self.sr))
            else:
                w = self.sr[-11:]
                dac = "ABCD"[w[0] * 2 + w[1]]
                val = int("".join(map(str, w[3:])), 2)
                self.reg[dac] = (val, 1 + w[2])
                self.log.append(("load", dac, val, 1 + w[2]))
                if a == 0:
                    self.out[dac] = self.reg[dac]
            self.sr = []
        if pa and not a:                                   # LDAC falling: all outputs from the registers
            self.log.append(("ldac",))
            self.out = dict(self.reg)
        self.prev = p


def run():
    b = Bench()
    b.own_pins({i: 0 for i in range(4)})
    fw = open(FW).read()
    b.load(0, fw, step_defs(TICK))
    b.start(0b0001)
    b.run(300)
    dev = PinDevice()
    model = Tlc5620Model()
    frame_clocks = 60 * TICK + 400
    for op in SCRIPT:
        model.op(op)
        b.send(0, command(op))
        b.run(frame_clocks, device=dev)
        ack = b.recv(0)
        assert ack == command(op), "reply %04X for command %04X" % (ack, command(op))
        assert dev.errors == [], dev.errors
        # the pins' own model must agree with the script after every operation
        out = {d: v for d, v in dev.out.items()}
        exp = {d: v for d, v in model.outs[-1].items() if v is not None}
        assert out == exp, "after %r: DAC outputs at the pins %s, expected %s" % (op, out, exp)
    b.run(400, device=dev)
    assert dev.errors == [], dev.errors
    return b, model, dev


def main():
    b, model, dev = run()
    opts = ":".join("vref_%s=%s" % (d.lower(), VREF[d]) for d in "ABCD")
    spec = "tlc5620:clk=0:data=1:load=2:ldac=3:" + opts
    ann = "tlc5620=dac-select:gain:value:data-latch:ldac-fall:bit:reg-write:voltage-update:voltage-update-all:invalid-cmd"
    lines = b.decode([("uo", CLK), ("uo", DATA), ("uo", LOAD), ("uo", LDAC)], spec, ann, RATE)
    got = [l.split(": ", 1)[1] if ": " in l else l for l in lines]
    if PROBE:
        for g in got[:60]:
            print(g)
        print("expected:")
        for g in model.events[:60]:
            print(g)
        return
    assert got == model.events, "sigrok decoded %d annotations, expected %d; first difference at %s" % (
        len(got), len(model.events),
        next((i for i, (x, y) in enumerate(zip(got, model.events)) if x != y), min(len(got), len(model.events))))
    n_write = sum(1 for o in SCRIPT if o[0] == "w")
    n_ldac = sum(1 for e in got if e == "Falling edge on LDAC")
    n_imm = sum(1 for e in got if e.startswith("Setting") and "voltage to" in e)
    n_reg = sum(1 for e in got if e.startswith("Setting") and "register value" in e)
    assert n_write == sum(1 for e in got if e == "Falling edge on LOAD") and n_imm >= 3 and n_reg >= 8 and n_ldac >= 3
    # the late flag of the thread must be clear and the log of the pin model must show every write
    assert (b.stat() >> 4) & 1 == 0 and (b.stat() & 1) == 1, "thread 0 late or not running: %04X" % b.stat()
    assert [e for e in dev.log if e[0] == "load"] == [("load", o[1], o[3], o[2]) for o in SCRIPT if o[0] == "w"]
    print("sigrok decoded %d annotations: %d writes, %d immediate, %d to registers, %d LDAC falls; pin model agrees" % (
        len(got), n_write, n_imm, n_reg, n_ldac))
    print("PASS")


if __name__ == "__main__":
    main()
