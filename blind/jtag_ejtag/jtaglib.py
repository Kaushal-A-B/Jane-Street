"""Shared pieces of the two JTAG checks (an identical copy sits in blind/jtag_ejtag and blind/jtag_stm32):
the host driver over firmware.pws, an IEEE 1149.1 TAP state machine for the device model, and the sigrok helpers.

Nothing here is read from the firmware: the TAP model watches the chip's TCK/TMS/TDI pins every clock and drives TDO
(an input pin of the chip); the host driver turns "shift this IR/DR value" into TMS/TDI bit lists and the expected TDO
values come from the device model's own registers."""
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
from harness import Bench, step_defs, ROOT  # noqa: E402
import sigrok_util  # noqa: E402

TCK, TMS, TDI = 0, 1, 2        # chip output pins P0, P1, P2
TDOPIN = 3                     # chip input pin P3 = TDO
TICK = 64                      # chip clocks per tick; one TCK cycle = two ticks, TCK = 60 MHz / 128 = 469 kHz
CLOCK = 60_000_000

NEXT = {
    "TLR": ("RTI", "TLR"), "RTI": ("RTI", "SELDR"), "SELDR": ("CAPDR", "SELIR"),
    "CAPDR": ("SHDR", "EX1DR"), "SHDR": ("SHDR", "EX1DR"), "EX1DR": ("PAUDR", "UPDR"),
    "PAUDR": ("PAUDR", "EX2DR"), "EX2DR": ("SHDR", "UPDR"), "UPDR": ("RTI", "SELDR"),
    "SELIR": ("CAPIR", "TLR"), "CAPIR": ("SHIR", "EX1IR"), "SHIR": ("SHIR", "EX1IR"),
    "EX1IR": ("PAIR", "UPIR"), "PAIR": ("PAIR", "EX2IR"), "EX2IR": ("SHIR", "UPIR"),
    "UPIR": ("RTI", "SELDR"),
}


class Tap:
    """IEEE 1149.1 TAP. Samples TMS/TDI on rising TCK, changes TDO on falling TCK (as real silicon does).
    A subclass supplies ir_len, ir_capture, dr_info(ir) -> (length, capture value) and dr_update(ir, value)."""
    ir_len = 5
    ir_capture = 0b00001

    def __init__(self, bench):
        self.b = bench
        self.state = "TLR"
        self.tck_p = 0
        self.ir = self.reset_ir()
        self.ir_sr = self.dr_sr = 0
        self.dr_len = 1
        self.tdo = 0
        self.states = []                 # every state entered, for the structural asserts
        bench.chip.hooks.append(self.hook)

    def reset_ir(self):
        raise NotImplementedError

    def hook(self, chip):
        tck = chip.pin(TCK)
        if tck and not self.tck_p:
            self.rising(chip.pin(TMS), chip.pin(TDI))
        elif not tck and self.tck_p:
            self.falling()
        self.tck_p = tck

    def rising(self, tms, tdi):
        st = self.state
        if st == "SHDR":
            self.dr_sr = (self.dr_sr >> 1) | (tdi << (self.dr_len - 1))
        elif st == "SHIR":
            self.ir_sr = (self.ir_sr >> 1) | (tdi << (self.ir_len - 1))
        new = NEXT[st][tms]
        if new == "CAPIR":
            self.ir_sr = self.ir_capture
        elif new == "CAPDR":
            self.dr_len, self.dr_sr = self.dr_info(self.ir)
        elif new == "UPIR":
            self.ir = self.ir_sr
            self.ir_updated()
        elif new == "UPDR":
            self.dr_update(self.ir, self.dr_sr)
        elif new == "TLR":
            self.ir = self.reset_ir()
        self.state = new
        self.states.append(new)

    def falling(self):
        if self.state == "SHDR":
            self.tdo = self.dr_sr & 1
        elif self.state == "SHIR":
            self.tdo = self.ir_sr & 1
        else:
            self.tdo = 0
        self.b.set_pin(TDOPIN, self.tdo)

    def ir_updated(self):
        pass


class Host:
    """Drives firmware.pws: bit lists in, TDO bit lists out. Builds the TAP walks (reset, IR scan, DR scan)."""

    def __init__(self, bench):
        self.b = bench
        self.clocks_sent = 0

    def clock(self, tms, tdi):
        """tms, tdi: lists of 0/1, one per TCK cycle. Returns the TDO bits sampled at each rising edge."""
        out = []
        for i in range(0, len(tms), 16):
            t, d = tms[i:i + 16], tdi[i:i + 16]
            n = len(t)
            self.b.send(0, n)
            self.b.send(0, sum(v << k for k, v in enumerate(t)))
            self.b.send(0, sum(v << k for k, v in enumerate(d)))
            w = self.b.recv(0)
            out += [(w >> k) & 1 for k in range(n)]
            self.clocks_sent += n
        return out

    def reset(self):
        """Five TMS-high clocks reach Test-Logic-Reset from anywhere; one low clock goes to Run-Test/Idle."""
        self.clock([1] * 5 + [0], [0] * 6)

    @staticmethod
    def bits(value, n):
        return [(value >> k) & 1 for k in range(n)]

    def _scan(self, prefix, value, n, tdi_pad=0):
        tms = prefix + [0] * (n - 1) + [1] + [1, 0]            # shift n bits, leave Shift with the last one, Update, Run-Test/Idle
        tdi = [0] * len(prefix) + self.bits(value, n) + [0, 0]
        tdo = self.clock(tms, tdi)
        sh = tdo[len(prefix):len(prefix) + n]
        return sum(v << k for k, v in enumerate(sh))

    def ir(self, value, n):
        """Shift value (n bits) into the IR from Run-Test/Idle. Returns what came out of TDO."""
        return self._scan([1, 1, 0, 0], value, n)

    def dr(self, value, n):
        """Shift value (n bits) through the selected DR from Run-Test/Idle. Returns what came out of TDO."""
        return self._scan([1, 0, 0], value, n)


def new_bench(thread_tick=TICK):
    b = Bench()
    b.own_pins({0: 0, 1: 0, 2: 0})
    s = (1 << 24) // thread_tick                    # floor: the tick is never shorter than thread_tick clocks (see NOTES.md)
    defs = {"STEP_LO": s & 0xFFFF, "STEP_HI": s >> 16, "TDOPIN": TDOPIN}
    src = open(os.path.join(HERE, "firmware.pws")).read()
    b.load(0, src, defs)
    b.start(0b0001)
    b.run(300)
    return b


def sigrok_run(b, spec, ann):
    """Decode TCK, TMS, TDI (chip outputs) and TDO (the bench's input pin) with the stacked decoders; returns [(decoder, text)]."""
    os.environ.setdefault("SIGROK_PREFIX", "/tmp/sigrok/root")
    ch = [("uo", TDI), ("ui", TDOPIN), ("uo", TCK), ("uo", TMS)]     # jtag channels in decoder order: tdi, tdo, tck, tms
    lines = sigrok_util.decode(b, ch, spec, ann, b.t_start + 150, None, CLOCK)
    out = []
    for l in lines:
        d, _, txt = l.partition(": ")
        out.append((d, txt))
    return out
