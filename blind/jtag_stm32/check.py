"""Blind test, protocol jtag_stm32 (the STM32F1 JTAG chain: boundary-scan TAP + Cortex-M3 debug TAP, seen by sigrok's jtag_stm32 decoder).

firmware.pws is a general JTAG host engine (the host gives TMS/TDI bit lists; the chip clocks them out on TCK/TMS/TDI and returns what TDO
did). The chain is modelled here as a debugger sees it: TDI -> boundary-scan TAP (5-bit IR, in BYPASS) -> Cortex-M3 JTAG-DP (4-bit IR) -> TDO,
a 9-bit IR scan and, for the DP's registers, one extra bypass bit in every DR scan. The device model implements the ADIv5 JTAG-DP semantics
(DPACC, APACC, IDCODE, ABORT, BYPASS; a posted-read pipeline; CTRL/STAT, SELECT, RDBUFF; a MEM-AP with CSW, TAR, DRW, IDR and some memory).
The probe powers up the debug domain, writes memory through the AP and reads it back; sigrok must decode exactly that.

    cd /srv/asic-comp/blind/jtag_stm32 && SIGROK_PREFIX=/tmp/sigrok/root python3 check.py
Env: MUTATE=1 changes one expected value (the check must then fail), PROBE=1 prints every annotation instead of asserting.
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from jtaglib import Tap, Host, new_bench, sigrok_run, TICK  # noqa: E402

# ---- ARM ADIv5 JTAG-DP facts (Cortex-M3 TRM / ADIv5), written here, not taken from the decoder
M3_IDCODE = 0x3BA00477          # version 3, part 0xBA00 (JTAG-DP), JEDEC ARM (continuation 4, code 0x3B), bit 0 = 1
IR_BYPASS_BS = 0b11111          # the boundary-scan TAP is left in BYPASS
M3_IR = {"ABORT": 0b1000, "DPACC": 0b1010, "APACC": 0b1011, "IDCODE": 0b1110, "BYPASS": 0b1111}
IR9 = {n: (IR_BYPASS_BS << 4) | v for n, v in M3_IR.items()}
ACK_OK = 0b010
DP_CTRLSTAT, DP_SELECT, DP_RDBUFF = 0b01, 0b10, 0b11
AP_CSW, AP_TAR, AP_DRW, AP_IDR = 0x00, 0x04, 0x0C, 0xFC
AHB_AP_IDR = 0x14770011
DP_NAME = {0b01: "DP CTRL/STAT", 0b10: "DP SELECT", 0b11: "DP RDBUFF"}


class Stm32Chain(Tap):
    ir_len = 9
    ir_capture = (0b00001 << 4) | 0b0001            # both TAPs capture ...01

    def __init__(self, bench):
        super().__init__(bench)
        self.ctrlstat = 0
        self.select = 0
        self.csw = 0x23000040
        self.tar = 0
        self.mem = {}
        self.result = 0                              # data of the previous DPACC/APACC request (returned by the next scan)
        self.abort_seen = 0
        self.requests = []                           # every DPACC/APACC request the DP executed: (kind, a, rnw, data)

    def reset_ir(self):
        return (0b00001 << 4) | M3_IR["IDCODE"]      # after Test-Logic-Reset both TAPs select IDCODE

    def dr_info(self, ir):
        m3 = ir & 0xF
        if m3 == M3_IR["IDCODE"]:
            cap, n = M3_IDCODE, 32
        elif m3 in (M3_IR["DPACC"], M3_IR["APACC"]):
            cap, n = (self.result << 3) | ACK_OK, 35
        elif m3 == M3_IR["ABORT"]:
            cap, n = 0, 35
        else:
            cap, n = 0, 1                             # BYPASS
        return n + 1, cap                             # + the boundary-scan TAP's bypass bit

    def dr_update(self, ir, v):
        m3 = ir & 0xF
        if m3 == M3_IR["ABORT"]:
            self.abort_seen = (v >> 0) & 1
            return
        if m3 not in (M3_IR["DPACC"], M3_IR["APACC"]):
            return
        v &= (1 << 35) - 1
        rnw, a, d = v & 1, (v >> 1) & 3, v >> 3
        kind = "DPACC" if m3 == M3_IR["DPACC"] else "APACC"
        self.requests.append((kind, a, rnw, d))
        res = 0
        if kind == "DPACC":
            if a == DP_CTRLSTAT:
                if rnw:
                    res = self.ctrlstat
                else:      # CDBGPWRUPREQ (28) -> CDBGPWRUPACK (29), CSYSPWRUPREQ (30) -> CSYSPWRUPACK (31)
                    self.ctrlstat = (d & 0x50000000) | ((d >> 28 & 1) << 29) | ((d >> 30 & 1) << 31)
            elif a == DP_SELECT and not rnw:
                self.select = d
            elif a == DP_RDBUFF and rnw:
                res = self.result                     # RDBUFF returns the posted read without starting a new one
        else:
            off = ((self.select >> 4 & 0xF) << 4) | (a << 2)
            if off == AP_CSW:
                if rnw:
                    res = self.csw
                else:
                    self.csw = d
            elif off == AP_TAR:
                if rnw:
                    res = self.tar
                else:
                    self.tar = d
            elif off == AP_DRW:
                if rnw:
                    res = self.mem.get(self.tar, 0)
                else:
                    self.mem[self.tar] = d
                if (self.csw >> 4) & 3 == 1:          # auto-increment single
                    self.tar = (self.tar + 4) & 0xFFFFFFFF
            elif off == AP_IDR and rnw:
                res = AHB_AP_IDR
        self.result = res if rnw else 0


class Probe:
    """What a debugger does. Keeps the expected jtag-layer and jtag_stm32-layer annotations, computed from its own plan."""

    def __init__(self, host):
        self.h = host
        self.prev = 0                  # data the previous request delivers to the next scan
        self.log = []                  # expected jtag layer: (kind, n, tdi, tdo)
        self.cmds = []                 # expected jtag_stm32 'command' annotations, in order
        self.items = []                # expected 'item' annotations (IDCODE's continuation/identity code, BYPASS data)
        self.nreq = 0

    def _ir(self, name):
        got = self.h.ir(IR9[name], 9)
        assert got == Stm32Chain.ir_capture, f"IR capture {got:#x}"
        self.log.append(("IR", 9, IR9[name], got))
        self.cmds.append("IR: " + name)

    def idcode(self):
        self._ir("IDCODE")
        got = self.h.dr(0, 33)
        assert got == M3_IDCODE, f"IDCODE {got:#x}"
        self.log.append(("DR", 33, 0, got))
        self.cmds.append("IDCODE: 0x%x (ARM Ltd.: JTAG-DP/JTAG-DP)" % M3_IDCODE)
        self.items += ["Continuation code: 0x%x" % (M3_IDCODE >> 8 & 0xF), "Identity code: 0x%x" % (M3_IDCODE >> 1 & 0x7F)]

    def bypass(self, bits2):
        self._ir("BYPASS")
        got = self.h.dr(bits2, 2)
        assert got == 0, f"BYPASS TDO {got:#x}"
        self.log.append(("DR", 2, bits2, got))
        self.items.append("BYPASS: " + format(bits2, "02b"))       # the decoder prints the bit string, last bit shifted first

    def abort(self, value):
        self._ir("ABORT")
        got = self.h.dr(value, 36)
        assert got == 0
        self.log.append(("DR", 36, value, got))
        # sigrok's ABORT handler looks at the TDO bits (all 0 here), not at what was written: see NOTES.md
        self.cmds.append("DAPABORT = 0: No DAP abort generated")

    def req(self, kind, a, rnw, data, result=0):
        """One DPACC/APACC scan. `result` is the value a read request will deliver in the next scan (the plan knows it, the model computes it)."""
        self._ir(kind)
        v = (data << 3) | (a << 1) | rnw
        got = self.h.dr(v, 36)
        want = (self.prev << 3) | ACK_OK
        assert got == want, f"{kind} scan {self.nreq}: TDO {got:#x}, expected {want:#x}"
        self.log.append(("DR", 36, v, got))
        reg = DP_NAME.get(a, "Reserved") if kind == "DPACC" else format(a, "02b")
        self.cmds.append("New transaction: DATA: 0x%x, A: %s, RnW: %s" % (data, reg, "Read request" if rnw else "Write request"))
        self.cmds.append("Previous transaction result: DATA: 0x%x, ACK: OK/FAULT" % self.prev)
        self.prev = result if rnw else 0
        self.nreq += 1

    # DP / AP helpers
    def dp_write(self, a, d):
        self.req("DPACC", a, 0, d)

    def dp_read(self, a, result):
        self.req("DPACC", a, 1, 0, result)

    def ap_write(self, off, d):
        self.req("APACC", (off >> 2) & 3, 0, d)

    def ap_read(self, off, result):
        self.req("APACC", (off >> 2) & 3, 1, 0, result)


def run():
    b = new_bench()
    chain = Stm32Chain(b)
    h = Host(b)
    p = Probe(h)
    h.reset()

    # 1. who is there
    p.idcode()
    # 2. power up the debug domain: write CTRL/STAT, read it back through the read pipeline (request, then RDBUFF)
    PWR = 0x50000000
    p.dp_write(DP_CTRLSTAT, PWR)
    p.dp_read(DP_CTRLSTAT, PWR | 0xA0000000)       # the DP answers with the ACK bits set
    p.dp_read(DP_RDBUFF, PWR | 0xA0000000)         # this scan returns CTRL/STAT; this request returns it again
    # 3. memory through the AHB-AP: CSW word size with auto-increment, TAR, two DRW writes, TAR again, two posted DRW reads, RDBUFF
    p.dp_write(DP_SELECT, 0x00000000)
    p.ap_write(AP_CSW, 0x23000052)
    p.ap_write(AP_TAR, 0x20000000)
    p.ap_write(AP_DRW, 0xDEADBEEF)
    p.ap_write(AP_DRW, 0x01234567)
    p.ap_write(AP_TAR, 0x20000000)
    p.ap_read(AP_DRW, 0xDEADBEEF)
    p.ap_read(AP_DRW, 0x01234567)                   # this scan delivers 0xDEADBEEF
    p.dp_read(DP_RDBUFF, 0x01234567)                # this scan delivers 0x01234567
    # 4. the AP identification register (bank 0xF, A = 0b11)
    p.dp_write(DP_SELECT, 0x000000F0)
    p.ap_read(AP_IDR, AHB_AP_IDR)
    p.dp_read(DP_RDBUFF, AHB_AP_IDR)
    p.dp_read(DP_RDBUFF, 0)                         # delivers the IDR
    # 5. the DP's other instructions
    p.bypass(0b01)
    p.abort(1)
    p.idcode()                                       # a second IDCODE scan after all the traffic

    # the device saw exactly what the probe meant
    assert chain.mem == {0x20000000: 0xDEADBEEF, 0x20000004: 0x01234567}, chain.mem
    assert chain.ctrlstat == 0xF0000000 and chain.select == 0xF0 and chain.csw == 0x23000052 and chain.abort_seen == 1
    assert len(chain.requests) == p.nreq
    assert b.stat() & 0xF0 == 0, "late flag set"
    return b, p, chain


def main():
    mutate = os.environ.get("MUTATE") == "1"
    b, p, chain = run()
    spec = "jtag:tck=2:tms=3:tdi=0:tdo=1,jtag_stm32"

    def get(ann, dec):
        return [t for d, t in sigrok_run(b, spec, ann) if d.startswith(dec)]

    if os.environ.get("PROBE") == "1":
        for cls in ("item", "field", "command", "warning"):
            print(cls, get("jtag_stm32=" + cls, "jtag_stm32"))
        return

    # 1. jtag layer: every IR and DR bit string, in order
    want = []
    for k, (kind, n, tdi, tdo) in enumerate(p.log):
        if mutate and k == 9:
            tdi ^= 1 << 3
        want += [f"{kind} TDI: {tdi:0{n}b} (0x{tdi:x}), {n} bits", f"{kind} TDO: {tdo:0{n}b} (0x{tdo:x}), {n} bits"]
    got = get("jtag=bitstring-tdi:bitstring-tdo", "jtag-")
    assert got == want, f"jtag layer differs:\n got  {got[:6]}\n want {want[:6]}"

    # 2. the jtag_stm32 layer: instruction names, IDCODE with manufacturer, every DPACC/APACC request and result, BYPASS, ABORT
    cmds = get("jtag_stm32=command", "jtag_stm32")
    assert cmds == p.cmds, "\\n".join(["command annotations differ"] + [f"{a!r:70} {b_!r}" for a, b_ in zip(cmds, p.cmds) if a != b_][:5]) + f" ({len(cmds)} vs {len(p.cmds)})"
    # fields: the two TAPs' IR halves and the IDCODE fields
    fields = get("jtag_stm32=field", "jtag_stm32")
    assert fields.count("IR (BS TAP): BYPASS") == sum(1 for c in p.cmds if c.startswith("IR: "))
    for name in ("IDCODE", "DPACC", "APACC", "BYPASS", "ABORT"):
        assert ("IR (M3 TAP): " + name) in fields, name
    assert fields.count("Manufacturer: ARM Ltd.") == 2 and fields.count("Part: JTAG-DP") == 2 and fields.count("Version: JTAG-DP") == 2, fields
    assert get("jtag_stm32=item", "jtag_stm32") == p.items, get("jtag_stm32=item", "jtag_stm32")
    # the decoder's ABORT handler compares 34 characters with a 31-character string, so every ABORT scan raises this warning (decoder bug)
    assert get("jtag_stm32=warning", "jtag_stm32") == ["WARNING: DAPABORT[31:1] reserved!"]
    print("PASS: jtag_stm32: %d scans, %d DPACC/APACC requests, %d commands decoded, TCK 60 MHz/%d" % (len(p.log), p.nreq, len(cmds), 2 * TICK))


if __name__ == "__main__":
    main()
