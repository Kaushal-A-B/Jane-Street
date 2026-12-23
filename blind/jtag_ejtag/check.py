"""Blind test, protocol jtag_ejtag (MIPS EJTAG on top of sigrok's jtag decoder).

firmware.pws is a general JTAG host engine (host gives TMS/TDI bit lists, the chip clocks them out on TCK/TMS/TDI and returns what
TDO did). Everything EJTAG is here, on the host side and in the device: an EJTAG TAP model (5-bit IR, IDCODE, IMPCODE, ADDRESS,
DATA, CONTROL, FASTDATA) with a processor that posts accesses (a store the probe must read, instruction fetches the probe must
supply), and the probe sequences that serve them. sigrok's `jtag` decoder + `jtag_ejtag` must decode exactly what was shifted.

    cd /srv/asic-comp/blind/jtag_ejtag && SIGROK_PREFIX=/tmp/sigrok/root python3 check.py
Env: MUTATE=1 changes one expected value (the check must then fail), PROBE=1 prints every annotation instead of asserting.
"""
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from jtaglib import Tap, Host, new_bench, sigrok_run, TICK  # noqa: E402

# ---- EJTAG facts (MIPS EJTAG specification), written here, not taken from the decoder
IR_LEN = 5
IR = {"IDCODE": 0x01, "IMPCODE": 0x03, "ADDRESS": 0x08, "DATA": 0x09, "CONTROL": 0x0A, "FASTDATA": 0x0E}
PRACC, PRNW = 1 << 18, 1 << 19
CTRL_BASE = 0x4000C008          # Psz = word, ProbEn, ProbTrap, DM (in debug mode)
CTRL_KEEP = 0x8004C000          # probe writes: Rocc=1 (no effect), ProbEn, ProbTrap, PrAcc=1 (do not finish the access yet)
CTRL_FINISH = 0x8000C000        # same with PrAcc=0: finish the processor access


class EjtagTap(Tap):
    ir_len = IR_LEN
    ir_capture = 0b00001
    IDCODE = 0x2A0E114F         # version 2, part 0xA0E1, manufacturer 0x0A7 (MIPS), bit 0 = 1
    IMPCODE = 0x61004000        # EJTAG 3.1, DINT supported, MIPS32, no DMA

    def __init__(self, bench):
        super().__init__(bench)
        self.address = self.data = 0
        self.pending = []       # processor accesses waiting for the probe: (write, address, data)
        self.done = []          # what the processor saw completed: ("store", addr, data) / ("fetch", addr, data supplied by the probe)

    def reset_ir(self):
        return IR["IDCODE"]

    # --- the processor side
    def post(self, write, addr, data=0):
        self.pending.append((write, addr, data))
        if len(self.pending) == 1:
            self._load()

    def _load(self):
        w, a, d = self.pending[0]
        self.address, self.data = a, (d if w else 0)

    def _finish(self):
        w, a, d = self.pending.pop(0)
        self.done.append(("store", a, d) if w else ("fetch", a, self.data))
        if self.pending:
            self._load()

    def control(self):
        v = CTRL_BASE
        if self.pending:
            v |= PRACC | (PRNW if self.pending[0][0] else 0)
        return v

    # --- the TAP
    def dr_info(self, ir):
        if ir == IR["IDCODE"]:
            return 32, self.IDCODE
        if ir == IR["IMPCODE"]:
            return 32, self.IMPCODE
        if ir == IR["ADDRESS"]:
            return 32, self.address
        if ir == IR["DATA"]:
            return 32, self.data
        if ir == IR["CONTROL"]:
            return 32, self.control()
        if ir == IR["FASTDATA"]:        # bit 0 = SPrAcc (1 = an access was pending and served), bits 32:1 = data
            return 33, ((self.data << 1) | 1) if self.pending else 0
        return 1, 0                     # BYPASS

    def dr_update(self, ir, v):
        if ir == IR["ADDRESS"]:
            self.address = v
        elif ir == IR["DATA"]:
            self.data = v
        elif ir == IR["CONTROL"]:
            if self.pending and not v & PRACC:
                self._finish()
        elif ir == IR["FASTDATA"]:
            if self.pending and not v & 1:      # SPrAcc written 0: complete the access, data (32:1) is what the probe supplies
                if not self.pending[0][0]:
                    self.data = v >> 1
                self._finish()


# ---- the probe side: what a debugger does, on top of Host.ir / Host.dr
class Probe:
    def __init__(self, host, tap):
        self.h, self.tap = host, tap
        self.log = []           # expected jtag-layer annotations, in order
        self.ins = []           # expected instruction names, in order

    def _ir(self, name):
        got = self.h.ir(IR[name], IR_LEN)
        assert got == 0b00001, f"IR capture {got:#x}"
        self.log.append(("IR", IR_LEN, IR[name], 0b00001))
        self.ins.append(name)

    def scan(self, name, value, expect_tdo, n=32):
        self._ir(name)
        got = self.h.dr(value, n)
        assert got == expect_tdo, f"{name}: TDO read through the chip {got:#x}, device sent {expect_tdo:#x}"
        self.log.append(("DR", n, value, got))
        return got

    def serve_store(self, addr, data):
        """The processor stores `data` to `addr` (in the probe's memory window): the probe reads address and data, then finishes the access."""
        self.tap.post(True, addr, data)
        self.scan("CONTROL", CTRL_KEEP, CTRL_BASE | PRACC | PRNW)        # pending store (PrAcc=1, PRnW=1)
        self.scan("ADDRESS", 0, addr)
        self.scan("DATA", 0, data)
        self.scan("CONTROL", CTRL_FINISH, CTRL_BASE | PRACC | PRNW)      # still pending as captured, finished by this Update
        self.scan("CONTROL", CTRL_KEEP, CTRL_BASE)                        # poll: nothing pending any more

    def serve_fetch(self, addr, opcode):
        """The processor fetches from `addr`: the probe supplies `opcode` through DATA."""
        self.tap.post(False, addr)
        self.scan("CONTROL", CTRL_KEEP, CTRL_BASE | PRACC)                # pending load/fetch (PRnW=0)
        self.scan("ADDRESS", 0, addr)
        self.scan("DATA", opcode, 0)
        self.scan("CONTROL", CTRL_FINISH, CTRL_BASE | PRACC)
        self.scan("CONTROL", CTRL_KEEP, CTRL_BASE)

    def fast_store(self, addr, data):
        self.tap.post(True, addr, data)
        self.scan("FASTDATA", 0, (data << 1) | 1, n=33)                   # SPrAcc=0 written: complete; data read from the processor

    def fast_fetch(self, addr, opcode):
        self.tap.post(False, addr)
        self.scan("FASTDATA", opcode << 1, 1, n=33)                        # supply the opcode, SPrAcc=0: complete


STORE = (0xA0001F00, 0xCAF0F00D)       # data has bit 18 clear: the decoder tests every scanned value against the PrAcc bit
FETCH = (0xFF200200, 0x3C08BF80)       # lui t0, 0xbf80
FAST_STORE = (0xA0002000, 0x12345678)
FAST_FETCH = [(0xFF200200, 0x3C09A000), (0xFF200204, 0x35290010), (0xFF200208, 0xAD280000)]   # lui t1,0xa000 / ori t1,t1,0x10 / sw t0,0(t1)


def run():
    b = new_bench()
    tap = EjtagTap(b)
    h = Host(b)
    p = Probe(h, tap)
    h.reset()

    # 1. identify the part
    p.scan("IDCODE", 0, EjtagTap.IDCODE)
    p.scan("IMPCODE", 0, EjtagTap.IMPCODE)
    # 2. processor accesses served through CONTROL / ADDRESS / DATA
    p.serve_store(*STORE)
    p.serve_fetch(*FETCH)
    # 3. and through FASTDATA
    p.fast_store(*FAST_STORE)
    for a, op in FAST_FETCH:
        p.fast_fetch(a, op)

    # the device saw exactly what the probe meant (this checks TDI, TMS and TCK through the chip)
    want = [("store",) + STORE, ("fetch",) + FETCH, ("store",) + FAST_STORE] + [("fetch", a, op) for a, op in FAST_FETCH]
    assert tap.done == want, f"processor side saw {tap.done}, expected {want}"
    assert not tap.pending
    assert b.stat() & 0xF0 == 0, "late flag set"
    return b, p, tap


def jtag_expected(log, mutate):
    out = []
    for k, (kind, n, tdi, tdo) in enumerate(log):
        if mutate and k == 6:
            tdo ^= 1 << 5
        out.append(f"{kind} TDI: {tdi:0{n}b} (0x{tdi:x}), {n} bits")
        out.append(f"{kind} TDO: {tdo:0{n}b} (0x{tdo:x}), {n} bits")
    return out


def main():
    mutate = os.environ.get("MUTATE") == "1"
    b, p, tap = run()
    spec = "jtag:tck=2:tms=3:tdi=0:tdo=1,jtag_ejtag"

    def get(ann, dec):
        return [t for d, t in sigrok_run(b, spec, ann) if d.startswith(dec)]

    if os.environ.get("PROBE") == "1":
        for cls in ("instruction", "device_id", "implementation", "data", "address", "control", "fastdata", "control_field_in",
                    "control_field_out", "pracc"):
            print(cls, get("jtag_ejtag=" + cls, "jtag_ejtag"))
        return

    # 1. the jtag layer: every IR and DR bit string, TDI and TDO, in order (values, lengths, order)
    got = get("jtag=bitstring-tdi:bitstring-tdo", "jtag-")
    want = jtag_expected(p.log, mutate)
    assert got == want, f"jtag layer differs:\n got  {got[:8]}...\n want {want[:8]}..."

    # 2. instruction names with their IR codes, one per IR scan
    ins = get("jtag_ejtag=instruction", "jtag_ejtag")
    assert len(ins) == len(p.ins), (len(ins), len(p.ins))
    for text, name in zip(ins, p.ins):
        assert re.fullmatch(rf"{name}: .+ \(0x{IR[name]:02X}\)", text), f"instruction annotation {text!r}, expected {name} 0x{IR[name]:02X}"
    assert {t.split(":")[0] for t in ins} == set(IR), "not every instruction used"

    # 3. the processor accesses as the decoder reports them: after the finishing CONTROL scan and the poll that follows it
    pracc = get("jtag_ejtag=pracc", "jtag_ejtag")
    assert pracc == [f"PrAcc: Store, A: 0x{STORE[0]:08X}, D: 0x{STORE[1]:08X}",
                     f"PrAcc: Load/Fetch, A: 0x{FETCH[0]:08X}, D: 0x{FETCH[1]:08X}"], pracc

    # 4. FASTDATA: data and SPrAcc, probe to chip (in) and chip to probe (out)
    fin = get("jtag_ejtag=control_field_in", "jtag_ejtag")
    fout = get("jtag_ejtag=control_field_out", "jtag_ejtag")
    fast_in = [t for t in fin if t.startswith("0x") and len(t) == 10]
    fast_out = [t for t in fout if t.startswith("0x") and len(t) == 10]
    assert fast_in == ["0x00000000"] + [f"0x{op:08X}" for _, op in FAST_FETCH], fast_in
    assert fast_out == [f"0x{FAST_STORE[1]:08X}"] + ["0x00000000"] * 3, fast_out
    # SPrAcc: written as 0 (request completion) in each of the four FASTDATA scans, read back as 1 (success) in each
    assert [t for t in fin if t in ("0", "1")] == ["0"] * 4 and [t for t in fout if t in ("0", "1")] == ["1"] * 4, (fin[-8:], fout[-8:])

    # 5. register labels. The decoder prints the label of a DR scan when the NEXT DR scan reaches Update-DR (the jtag layer announces
    #    UPDATE-DR before it sends the scan's bits), and names it after the register selected at that moment. So the k-th label is the
    #    name of the register of scan k+1; the check states that rule instead of pretending the labels are aligned (see NOTES.md).
    label = {"IDCODE": "DEVICE_ID", "IMPCODE": "IMPLEMENTATION", "ADDRESS": "ADDRESS", "DATA": "DATA", "CONTROL": "CONTROL",
             "FASTDATA": "FASTDATA"}
    regs = get("jtag_ejtag=device_id:implementation:address:data:control:fastdata", "jtag_ejtag")
    assert regs == [label[n] for n in p.ins[1:]], f"register labels {regs}"
    # 6. control register fields, from the CONTROL scans that are followed by another CONTROL scan: the finishing scan of the store
    #    (write access, pending) and the polls
    assert "Pending processor access" in fout and "Write processor access" in fout and "Finish processor access" in fin, (fout, fin)
    assert "Don't finish processor access" in fin
    print("PASS: jtag_ejtag: %d IR/DR scans, %d instructions decoded, %d PrAcc reports, TCK 60 MHz/%d" % (len(p.log), len(ins), len(pracc), 2 * TICK))


if __name__ == "__main__":
    main()
