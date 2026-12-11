#!/usr/bin/env python3
"""pwsim: a cycle-accurate model of the whole Pinwheel chip, in plain Python.

Standard library only, so it also runs under Pyodide in a browser.  It is written
from the documentation (docs/isa.md, docs/info.md) and, where the documentation
leaves a corner open, from what the RTL does there.  It is organised by function and
not by Verilog module: a Chip owns four Threads (registers, PC, pipeline slot), four
Lanes (the per-thread bit clock, timed pin outputs, mailbox, serial unit, CRC state
and data pointer), the shared memories, the pin ownership table, the pin synchroniser
and the host link.

The model is exact at the pins.  One call of Chip.step() is one clock.  The pin
outputs of a clock are what the chip drives during that clock, before its rising edge,
which is also what a testbench sees when it samples on the edge.

Timing contract (what makes it cycle-exact)
    The barrel counter makes thread (n % 4) fetch in clock n.  An instruction is
    fetched in clock n, reads its registers and its CSR value in n+1, executes in n+2
    (branch decision, sync, pin tests, CRC state read) and commits in n+3.  The commit
    changes state at the clock edge that ends n+3.  The thread's next instruction is
    fetched in n+4, so for one thread instructions are strictly sequential.  The places
    where the pipeline can be seen are all modelled: a pin edge, a tick or a host
    command that arrives between the read and the commit of an instruction is seen by
    that instruction exactly as the hardware sees it.
    Everything that changes at a clock edge is computed from the state before the edge
    and applied together.  Where two things write the same register in the same edge,
    the order of the statements in Lane.clock() decides: the later one wins.

Typical use
    from pwsim import Chip, Host, assemble_file, step_defs
    chip = Chip()
    host = Host(chip, link=False)      # link=True drives the SPI pins bit by bit
    words, _ = assemble_file("programs/uart_tx.pws", step_defs(64))
    host.write_prog(words)
    host.setpc(0, 0)
    host.run(0b0001)
    chip.step(300)
    host.mbx_send(0, 0x55)
    chip.step(1000)
    open("uart.json", "w").write(chip.trace.to_json())

Command line
    pwsim.py prog.pws [-D NAME=VALUE ...] [--period CLOCKS] [--thread N]
             [--mbx THR:VALUE ...] [-n CYCLES] [--trace out.json]
"""

import json
import os
import sys

M16 = 0xFFFF
M32 = 0xFFFFFFFF

DEFAULT_CLOCK_HZ = 66_666_667

# ---- CSR numbers (docs/isa.md)
(C_STEPL, C_STEPH, C_INIT, C_TCFG, C_TSTAT, C_TID, C_MBXI, C_MBXO, C_MBXS, C_PINS,
 C_SMP, C_POUT, C_POE, C_TOUT, C_TOE, C_TXD, C_TXN, C_TXCFG, C_RXCFG, C_RXD, C_SUS,
 C_CRCPL, C_CRCPH, C_CRCSL, C_CRCSH, C_CRCN, C_CRCIN, C_SCFG, C_DADDR, C_DATA,
 C_DATAN) = range(31)

# ---- host commands (docs/info.md)
H_WRI, H_RUN, H_PCRST, H_PINOWN, H_MBXW, H_MBXR, H_STAT, H_RDREG, H_RDPC, H_CLRLATE, \
    H_SETPC, H_RAMW, H_RAMR, H_RAMP = (0x01, 0x03, 0x04, 0x05, 0x06, 0x07, 0x08, 0x09, 0x0A,
                                       0x0B, 0x0C, 0x0D, 0x0E, 0x0F)
# Reads that are answered in the clock the command takes effect.  RAMR is answered three
# clocks later, by the late strobe.
HOST_READS = (H_MBXR, H_STAT, H_RDREG, H_RDPC)

SCK, MOSI, CSN = 5, 6, 7            # host link pins on ui_in
HALF = 6                            # clocks per half SCK period in Host(link=True)
FRAME_CYCLES = 4 + 32 * 2 * HALF + 4 + 8     # clocks one host frame takes
# A command takes effect this many clocks after its frame began (CS_N rises at clock
# 392 and the command goes through the synchroniser and the pulse register).
FRAME_EFFECT_AT = 4 + 32 * 2 * HALF + 4 + 4


def step_for(period_clocks):
    """Bit-clock step for a tick every period_clocks system clocks."""
    return round((1 << 24) / period_clocks)


def step_defs(period_clocks):
    s = step_for(period_clocks)
    return {"STEP_LO": s & 0xFFFF, "STEP_HI": s >> 16}


def assemble(src, defs=None, base=0):
    """Assemble source text with tools/pwasm.py (which must sit next to this file).
    Returns (words, symbols)."""
    here = os.path.dirname(os.path.abspath(__file__)) if "__file__" in globals() else "."
    if here not in sys.path:
        sys.path.insert(0, here)
    import pwasm
    return pwasm.assemble(src, defs, base)


def assemble_file(path, defs=None, base=0):
    with open(path) as f:
        return assemble(f.read(), defs, base)


def crc_feed(state, poly, value, nbits):
    """Reflected CRC, LSB first, up to 16 bits per feed (the hardware's limit)."""
    for j in range(min(nbits, 16)):
        fb = (state ^ (value >> j)) & 1
        state >>= 1
        if fb:
            state ^= poly
    return state & M32


# ============================================================ pin trace recorder
class PinTrace:
    """Records every clock at which (uo_out, uio_out, uio_oe) changes.

    The first sample is always recorded.  Cycle numbers count the clocks stepped since
    the power-on sequence ended; the first clock is cycle 1, the same convention as
    the testbench monitor in test/pwtb.py.  to_json() gives
    {"clock_hz": ..., "changes": [[cycle, uo_out, uio_out, uio_oe], ...]}."""

    def __init__(self, clock_hz=DEFAULT_CLOCK_HZ):
        self.clock_hz = clock_hz
        self.changes = []
        self._last = None

    def sample(self, cycle, uo, uio, oe):
        cur = (uo, uio, oe)
        if cur != self._last:
            self.changes.append([cycle, uo, uio, oe])
            self._last = cur

    def clear(self):
        self.changes = []
        self._last = None

    def to_dict(self):
        return {"clock_hz": self.clock_hz, "changes": self.changes}

    def to_json(self):
        return json.dumps(self.to_dict(), separators=(",", ":"))

    def edges(self, bit, which="uo"):
        """(cycle, new value) for each change of one output bit; which is "uo", "uio"
        or "oe"."""
        idx = {"uo": 1, "uio": 2, "oe": 3}[which]
        out, prev = [], None
        for rec in self.changes:
            v = (rec[idx] >> bit) & 1
            if prev is not None and v != prev:
                out.append((rec[0], v))
            prev = v
        return out


    def level(self, which, bit, cycle):
        idx = {"uo": 1, "uio": 2, "oe": 3}[which]
        v = 0
        for rec in self.changes:
            if rec[0] > cycle:
                break
            v = (rec[idx] >> bit) & 1
        return v

    def wave(self, title, traces, start=None, end=None, limit=20000, note="", first=0):
        """The dictionary that tools/waves.py draws as an SVG timing diagram (the same as
        Pw.wave in the testbench writes). traces: (label, which, bit) or (label, which,
        bit, inverted) with which "uo", "uio" or "oe". With no start the window begins a
        little before the first-th edge of the first trace and lasts limit clocks."""
        traces = [t if len(t) == 4 else tuple(t) + (False,) for t in traces]
        if start is None:
            e = self.edges(traces[0][2], traces[0][1])
            if not e:
                return None
            start = max(e[min(first, len(e) - 1)][0] - 20, 0)
        if end is None:
            end = start + limit
        data = []
        for label, which, bit, inv in traces:
            ed = [[c, v ^ inv] for c, v in self.edges(bit, which) if start <= c <= end]
            data.append({"label": label, "init": self.level(which, bit, start) ^ inv, "edges": ed})
        return {"title": title, "note": note, "start": start, "end": end, "traces": data}


# ================================================================== host link
class HostLink:
    """The SPI slave: two-flop synchronisers on SCK, MOSI and CS_N, a 32-bit shift
    register, the command registers and the 16-bit read result shifted out on MISO.
    A command runs when CS_N rises after exactly 32 SCK rising edges."""

    def __init__(self):
        self.reset()

    def reset(self):
        self.sck_s = [0, 0]
        self.mosi_s = [0, 0]
        self.csn_s = [1, 1]
        self.sck_p = 0
        self.csn_p = 1
        self.shin = 0
        self.shout = 0
        self.cnt = 0
        self.result = 0
        self.pulse = 0      # a command executes at the end of this clock
        self.cmd = 0
        self.addr = 0
        self.wdata = 0

    @property
    def miso(self):
        return (self.shout >> 31) & 1

    def clock(self, sck, mosi, csn, rdata, rd_valid, late=False):
        sck_s1, csn_s1, mosi_s1 = self.sck_s[1], self.csn_s[1], self.mosi_s[1]
        sck_rise = sck_s1 and not self.sck_p
        sck_fall = (not sck_s1) and self.sck_p
        csn_rise = csn_s1 and not self.csn_p
        pulse, cnt, result = self.pulse, self.cnt, self.result
        self.sck_p = sck_s1
        self.csn_p = csn_s1
        self.sck_s = [sck, self.sck_s[0]]
        self.mosi_s = [mosi, self.mosi_s[0]]
        self.csn_s = [csn, self.csn_s[0]]
        self.pulse = 0
        if (pulse and rd_valid) or late:
            self.result = rdata
        if csn_s1:
            self.cnt = 0
            self.shout = result << 16
            if csn_rise and cnt == 32:
                self.pulse = 1
                self.cmd = self.shin >> 24
                self.addr = (self.shin >> 16) & 0xFF
                self.wdata = self.shin & M16
        else:
            if sck_rise:
                self.shin = ((self.shin << 1) | mosi_s1) & M32
                if cnt != 63:
                    self.cnt = cnt + 1
            if sck_fall:
                self.shout = (self.shout << 1) & M32


# ===================================================================== thread
class Thread:
    """Registers, PC, link register, flag, run bit, and the one instruction this thread
    has in the pipeline (a thread never has two)."""

    def __init__(self, tid):
        self.tid = tid
        self.reset()

    def reset(self):
        self.regs = [0] * 8
        self.pc = 0
        self.lr = 0
        self.flag = 0
        self.run = 0
        self.valid = False      # the instruction in flight is real, not a bubble
        self.ir = 0
        self.opd = self.ops = self.csrq = 0
        self.res = 0
        self.npc = 0
        self.we = self.setf = self.fval = self.setlr = False
        self.halt = self.csrw = False
        self.fetched = None     # the program word read for this thread's next fetch


# ======================================================================= lane
class Lane:
    """Everything a thread owns besides its registers."""

    def __init__(self, tid, chip):
        self.tid = tid
        self.chip = chip
        self.tick_cons = self.mbx_cons = self.rxd_cons = False   # set by the execute stage
        self.wr_csr = -1                                         # set by the commit stage
        self.wr_val = 0
        self.reset()

    def reset(self):
        # bit clock
        self.phase = 0
        self.step = 0
        self.init = 0
        self.tcfg = 0
        self.tickp = 0          # tick pending
        self.late = 0
        self.pend = 0           # a timed write is waiting for the next tick
        self.smp = 0
        # pins of this thread: immediate (pout/poe) and timed (tout/toe) values
        self.pout = self.poe = self.tout = self.toe = 0
        # mailbox
        self.mbi = self.mbo = 0
        self.mbi_v = self.mbo_v = 0
        # serial transmitter
        self.txdn = 0           # holding slot data
        self.txcn = 0           # holding slot bit count
        self.nxt_v = 0          # holding slot full
        self.txd = 0            # shifter data
        self.txc = 0            # shifter bit count
        self.txcfg = 0
        self.tx_ones = 0
        self.tx_act = 0
        self.tx_lvl = 0
        self.tx_half = 0
        self.tx_last = 0
        # serial receiver
        self.rxd = 0
        self.rxc = 0
        self.rxcfg = 0
        self.rx_ones = 0
        self.rx_prev = 0
        self.rx_full = self.rx_eop = self.rx_err = 0
        self.rx_last = 0
        # CRC, stuffing options, data pointer
        self.crcs = 0
        self.crcp = 0
        self.crcn = 8
        self.scfg = 0
        self.daddr = 0

    # ------------------------------------------------------------ CSR reads
    def tx_busy(self):
        """Transmit busy: data is queued, or a stuffed bit is still owed."""
        if self.txc or self.nxt_v:
            return 1
        if (self.txcfg & 4) and self.tx_act and (self.txcfg & 3) != 2:
            return int(self.tx_ones >= (5 if self.scfg & 1 else 6))
        return 0

    def csr_read(self, csr, pins_s):
        """The value of a CSR as the read stage sees it (CRC state is read later)."""
        if csr == C_STEPL:
            return self.step & M16
        if csr == C_STEPH:
            return self.step >> 16
        if csr == C_INIT:
            return self.init
        if csr == C_TCFG:
            return self.tcfg
        if csr == C_TSTAT:
            return (self.pend << 2) | (self.late << 1) | self.tickp
        if csr == C_TID:
            return self.tid
        if csr == C_MBXI:
            return self.mbi
        if csr == C_MBXO:
            return self.mbo
        if csr == C_MBXS:
            return (self.mbo_v << 1) | self.mbi_v
        if csr == C_PINS:
            return pins_s
        if csr == C_SMP:
            return self.smp
        if csr == C_POUT:
            return self.pout
        if csr == C_POE:
            return self.poe
        if csr == C_TOUT:
            return self.tout
        if csr == C_TOE:
            return self.toe
        if csr == C_TXD:
            return self.txdn
        if csr == C_TXN:
            return self.txcn
        if csr == C_TXCFG:
            return self.txcfg
        if csr == C_RXCFG:
            return self.rxcfg
        if csr == C_RXD:
            return self.rxd
        if csr == C_SUS:
            return ((self.rxc << 8) | (self.rx_err << 4) | (self.rx_eop << 3) |
                    (self.rx_full << 2) | (self.nxt_v << 1) | self.tx_busy())
        if csr == C_CRCPL:
            return self.crcp & M16
        if csr == C_CRCPH:
            return self.crcp >> 16
        if csr == C_CRCN:
            return self.crcn
        if csr == C_SCFG:
            return self.scfg
        if csr == C_DADDR:
            return self.daddr
        return 0

    # ------------------------------------------------------------- one clock
    def clock(self, ps, pd, hc):
        """Advance this lane by one clock edge.  ps and pd are the synchronised input
        pins and their previous value; hc is the host command executing at this edge
        or None.  Everything below reads the state from before the edge; where two
        statements write the same register the later one wins."""
        cons, mcons, rcons = self.tick_cons, self.mbx_cons, self.rxd_cons
        wr_csr, wr_val = self.wr_csr, self.wr_val
        self.tick_cons = self.mbx_cons = self.rxd_cons = False
        self.wr_csr = -1

        tcfg0 = self.tcfg
        trun = (tcfg0 >> 6) & 1
        total = self.phase + self.step
        tick_ev = trun and (total >> 24)
        edge_ev = 0
        if tcfg0 & 0x30:
            sel = tcfg0 & 15
            rp, rd = (ps >> sel) & 1, (pd >> sel) & 1
            edge_ev = ((tcfg0 & 0x10) and rp and not rd) or ((tcfg0 & 0x20) and rd and not rp)
        tickp0, full0 = self.tickp, self.rx_full

        if rcons:
            self.rx_full = 0

        # the free-running phase accumulator, and a resync edge on the chosen pin
        if edge_ev:
            self.phase = self.init << 8
            self.tickp = 0
            if tcfg0 & 0x80:
                self.tcfg |= 0x40
        elif trun:
            self.phase = total & 0xFFFFFF

        if tick_ev and not edge_ev:
            self.smp = ps
            if self.pend:
                self.pout, self.poe, self.pend = self.tout, self.toe, 0
            busy = self.tx_act or self.nxt_v or (self.rxcfg & 1)
            if tickp0 and not cons and not busy:
                self.late = 1
            self.tickp = 1
            self._tx_tick()
            self._rx_tick(ps, full0)
        elif cons and not edge_ev:
            self.tickp = 0

        # mailbox and host commands that touch this thread
        if mcons:
            self.mbi_v = 0
        if hc is not None:
            cmd, addr, wdata = hc
            sel = (addr & 3) == self.tid
            if cmd == H_MBXR and sel:
                self.mbo_v = 0
            if cmd == H_MBXW and sel:
                self.mbi = wdata
                self.mbi_v = 1
            if cmd == H_CLRLATE and (wdata >> self.tid) & 1:
                self.late = 0

        if wr_csr >= 0:
            self._csr_write(wr_csr, wr_val, tcfg0)

        # host reset of this thread's timing state
        if hc is not None and hc[0] == H_PCRST and (hc[2] >> self.tid) & 1:
            self.tcfg = 0
            self.tickp = self.late = self.pend = 0
            self.txc = self.txcn = self.txcfg = 0
            self.tx_act = self.nxt_v = self.tx_half = 0
            self.rxcfg = self.rxc = 0
            self.rx_full = self.rx_eop = self.rx_err = 0

    # ------------------------------------------------------- serial transmitter
    def _tx_tick(self):
        """One tick of the transmitter."""
        cfg = self.txcfg
        mode = cfg & 3
        stuff = (cfg >> 2) & 1
        man = mode == 2
        have_cur = self.txc != 0
        nxt = self.nxt_v
        start_new = (not have_cur) and nxt
        have_data = have_cur or nxt
        d_src = self.txd if have_cur else self.txdn
        c_src = self.txc if have_cur else self.txcn
        ident = (self.scfg >> 1) & 1
        t_n = 5 if self.scfg & 1 else 6
        act, last0, half = self.tx_act, self.tx_last, self.tx_half
        ones_e = self.tx_ones if act else 0
        ones_sat = 6 if ones_e == 6 else ones_e + 1
        lvl_e = self.tx_lvl if act else (cfg >> 12) & 1
        stuff_now = stuff and act and not man and ones_e >= t_n
        if not (stuff_now or have_data):
            self.tx_act = 0
            return
        if stuff_now:
            bit = (1 - last0) if ident else 0
        else:
            bit = d_src & 1
        if mode == 0:
            lvl = bit
        elif mode == 1:
            lvl = lvl_e if bit else 1 - lvl_e
        else:                       # Manchester (mode 3 is not defined and behaves alike)
            lvl = bit ^ ((cfg >> 13) & 1) ^ half ^ 1
        self.tx_act = 1
        self.tx_lvl = lvl
        pa = (cfg >> 4) & 15
        diff = (cfg >> 3) & 1
        pb = (cfg >> 8) & 15
        self.pout = (self.pout & ~(1 << pa)) | (lvl << pa)
        self.tout = (self.tout & ~(1 << pa)) | (lvl << pa)
        if diff:
            self.pout = (self.pout & ~(1 << pb)) | ((1 - lvl) << pb)
            self.tout = (self.tout & ~(1 << pb)) | ((1 - lvl) << pb)
        if (cfg >> 14) & 1:
            self.poe |= 1 << pa
            self.toe |= 1 << pa
            if diff:
                self.poe |= 1 << pb
                self.toe |= 1 << pb
        if man:
            self.tx_half = half ^ 1
        if (not man) or half:
            if stuff_now:
                self.tx_ones = 1 if ident else 0
                self.tx_last = bit
            else:
                self.tx_last = bit
                self.txd = d_src >> 1
                self.txc = (c_src - 1) & 31
                if start_new:
                    self.nxt_v = 0
                if not stuff:
                    self.tx_ones = 0
                elif ident:
                    self.tx_ones = ones_sat if (act and bit == last0) else 1
                else:
                    self.tx_ones = ones_sat if bit else 0

    # ----------------------------------------------------------- serial receiver
    def _rx_tick(self, ps, full0):
        """One tick of the receiver: sample the pins, shift, destuff, detect EOP."""
        cfg = self.rxcfg
        if not (cfg & 1) or self.rx_eop:
            return
        pa, pb = (cfg >> 4) & 15, (cfg >> 8) & 15
        rl = (ps >> pa) & 1
        if (cfg >> 3) & 1 and not rl and not (ps >> pb) & 1:
            self.rx_eop = 1
            return
        rbit = int(rl == self.rx_prev) if (cfg >> 1) & 1 else rl
        dest = (cfg >> 2) & 1
        ident = (self.scfg >> 3) & 1
        r_n = 5 if (self.scfg >> 2) & 1 else 6
        last0, ones0 = self.rx_last, self.rx_ones
        self.rx_prev = rl
        self.rx_last = rbit
        if dest and ones0 >= r_n:                   # a stuffed bit: dropped, and checked
            self.rx_ones = 1 if ident else 0
            if (rbit == last0) if ident else rbit:
                self.rx_err = 1
            return
        self.rxd = (rbit << 15) | (self.rxd >> 1)
        if not dest:
            self.rx_ones = 0
        elif ident:
            self.rx_ones = (ones0 + 1) & 7 if (ones0 != 0 and rbit == last0) else 1
        else:
            self.rx_ones = (ones0 + 1) & 7 if rbit else 0
        if self.rxc == 15:
            self.rxc = 0
            self.rx_full = 1
            if full0:
                self.rx_err = 1
        else:
            self.rxc += 1

    # ------------------------------------------------------------- CSR writes
    def _csr_write(self, csr, v, tcfg0):
        if csr == C_POUT:
            self.pout = self.tout = v
        elif csr == C_TOUT:
            self.tout = v
            self.pend = 1
        elif csr == C_STEPL:
            self.step = (self.step & 0xFF0000) | v
        elif csr == C_STEPH:
            self.step = ((v & 0xFF) << 16) | (self.step & M16)
        elif csr == C_INIT:
            self.init = v
        elif csr == C_TCFG:
            self.tcfg = v & 0xFF
            self.tickp = 0
            if (v & 0x40) and not (tcfg0 & 0x40):
                self.phase = self.init << 8
        elif csr == C_TSTAT:
            if v & 1:
                self.tickp = 0
            if v & 2:
                self.late = 0
        elif csr == C_MBXO:
            self.mbo = v
            self.mbo_v = 1
        elif csr == C_POE:
            self.poe = self.toe = v
        elif csr == C_TOE:
            self.toe = v
            self.pend = 1
        elif csr == C_TXD:
            self.txdn = v
        elif csr == C_TXN:
            self.txcn = v & 31
            if v & 31:
                self.nxt_v = 1
        elif csr == C_TXCFG:
            self.txcfg = v
        elif csr == C_RXCFG:
            self.rxcfg = v
            self.rx_prev = (v >> 12) & 1
            self.rx_ones = self.rxc = 0
            self.rx_full = self.rx_eop = self.rx_err = 0
        elif csr == C_SUS:
            if v & 4:
                self.rx_full = 0
            if v & 8:
                self.rx_eop = 0
            if v & 16:
                self.rx_err = 0
        elif csr == C_CRCPL:
            self.crcp = (self.crcp & 0xFFFF0000) | v
        elif csr == C_CRCPH:
            self.crcp = (v << 16) | (self.crcp & M16)
        elif csr == C_CRCSL:
            self.crcs = (self.crcs & 0xFFFF0000) | v
        elif csr == C_CRCSH:
            self.crcs = (v << 16) | (self.crcs & M16)
        elif csr == C_CRCN:
            self.crcn = v & 31
        elif csr == C_CRCIN:
            # The hardware does this in three clocks (6, 5, 5 bits) in a shared
            # datapath and the thread's next instruction reads the finished state,
            # so nothing can observe the pieces: the model applies it at once.
            self.crcs = crc_feed(self.crcs, self.crcp, v, self.crcn)
        elif csr == C_SCFG:
            self.scfg = v & 15
        elif csr == C_DADDR:
            self.daddr = v & self.chip.daddr_mask


# ======================================================================= chip
class Chip:
    """The whole chip.  Drive the input pins with ui_in / uio_in (or set_pin), call
    step(), read the output pins with uo_out / uio_out / uio_oe, or use the recorded
    trace.  Pin numbers P0..P15: P0..P4 are ui_in[4:0], P8..P15 are uio[7:0].

    Parameters follow the RTL's memory sizes: imem_words program words (at most 256, the
    PC is 8 bits), ram_words data words (a power of two), daddr_bits is the width of each
    thread's data pointer register (the pointer is masked to ram_words when it is used).
    The defaults are the RTL's: 160 program words (latches) and one 256 x 16 SRAM macro.

    Both memories have one port and a registered address, which shows in two places.  A
    host command that uses a port (WRI for the program memory, RAMW and RAMR for the data
    memory) takes it for one clock, and the thread whose access falls in that clock does
    not get it: a fetch or a data access (CSRR / CSRW of DATA or DATAN) is dropped and the
    thread issues the same instruction again in its next slot, so it is 4 clocks late.
    The other threads are not affected."""

    def __init__(self, imem_words=160, ram_words=256, daddr_bits=8,
                 clock_hz=DEFAULT_CLOCK_HZ, power_on=True):
        assert ram_words & (ram_words - 1) == 0, "ram_words must be a power of two"
        self.imem_words = imem_words
        self.ram_words = ram_words
        self.ram_mask = ram_words - 1
        self.daddr_bits = daddr_bits
        self.daddr_mask = (1 << daddr_bits) - 1
        self.clock_hz = clock_hz
        self.imem = [None] * imem_words          # None: never written (undefined)
        self.ram = [None] * ram_words
        self.undefined_fetches = 0               # fetches of a program word never written
        self.undefined_ram_reads = 0             # reads of a data word never written
        self.threads = [Thread(t) for t in range(4)]
        self.lanes = [Lane(t, self) for t in range(4)]
        self.host = HostLink()
        self.trace = PinTrace(clock_hz)
        self.hooks = []                          # called before every clock, may set pins
        self.ui_in = 1 << CSN                    # CS_N idles high
        self.uio_in = 0
        self.rst_n = 1
        self.rst_s = [0, 0]
        self.cycle = 0
        self._reset_state()
        self.uo_out = self.uio_out = self.uio_oe = 0
        self.rst_s = [0, 0]
        if power_on:
            self.power_on()

    # ------------------------------------------------------------ pin access
    def set_ui(self, bit, val):
        self.ui_in = (self.ui_in & ~(1 << bit)) | (val << bit)

    def set_uio(self, bit, val):
        self.uio_in = (self.uio_in & ~(1 << bit)) | (val << bit)

    def set_pin(self, pin, val):
        """Drive input pin P<pin> (0..4, or 8..15)."""
        if pin < 8:
            self.set_ui(pin, val)
        else:
            self.set_uio(pin - 8, val)

    def pin(self, pin):
        """Level the chip drives on output pin P<pin> (P0..P6, P8..P15), as of the last clock."""
        if pin < 7:
            return (self.uo_out >> pin) & 1
        return (self.uio_out >> (pin - 8)) & 1

    def oe(self, pin):
        """Output enable of P8..P15 as of the last clock."""
        return (self.uio_oe >> (pin - 8)) & 1

    @property
    def miso(self):
        return (self.uo_out >> 7) & 1

    # ------------------------------------------------------------- memories
    def ram_read(self, addr):
        v = self.ram[addr & self.ram_mask]
        if v is None:
            self.undefined_ram_reads += 1
            return 0
        return v

    def host_ram_addr(self, addr, wdata):
        """Which data word a host RAMW/RAMR addresses: the page register RAMP gives the
        upper bits, the command's address field the lower 8."""
        return ((self.hpage << 8) | addr) & self.ram_mask

    def load(self, words, base=0):
        """Back-door program load (no host frames, no clocks)."""
        for i, w in enumerate(words):
            if base + i < self.imem_words:
                self.imem[base + i] = w

    # ---------------------------------------------------------------- reset
    def _reset_state(self):
        for t in self.threads:
            t.reset()
        for l in self.lanes:
            l.reset()
        self.host.reset()
        self.pins_a = self.pins_s = self.pins_d = 0
        self.own = [0xFFFF, 0, 0, 0]             # per thread: mask of the pins it owns
        self.own_lo = self.own_hi = 0
        self.ph = 0
        self._idle = 0
        self.hpage = 0                           # RAMP: upper address bits of host RAM accesses
        self.hr_go = self.hr_we = 0              # host data access takes the data port this clock
        self.hr_rd2 = self.hr_rd3 = 0            # RAMR: answered, then handed to the host link
        self.hq = 0                              # RAMR answer waiting for the host link
        self.dram_q = 0                          # what the data memory last read out
        self.iw_go = self.iw_d = 0               # host program write: port taken, then fetch dropped

    def power_on(self, low=10, high=5):
        """The reset sequence of the testbench: reset low for `low` clocks, then high
        for `high` clocks.  Afterwards the cycle counter and the trace start over."""
        self.rst_n = 0
        for _ in range(low):
            self._cycle()
        self.rst_n = 1
        for _ in range(high):
            self._cycle()
        self.cycle = 0
        self.trace.clear()

    # ----------------------------------------------------------------- outputs
    def _outputs(self):
        po = oe = 0
        lanes, own = self.lanes, self.own
        for t in range(4):
            m = own[t]
            if m:
                po |= lanes[t].pout & m
                oe |= lanes[t].poe & m
        return (self.host.miso << 7) | (po & 0x7F), (po >> 8) & 0xFF, (oe >> 8) & 0xFF

    # --------------------------------------------------------------------- run
    def step(self, n=1):
        for _ in range(n):
            self._cycle()

    def quiescent(self):
        """True when nothing can happen until the inputs change or a host command
        arrives: no thread running, no bit clock running, pipeline and synchronisers
        drained, host link idle."""
        h = self.host
        return (self._idle >= 4 and not h.pulse and h.csn_s == [1, 1] and h.csn_p == 1
                and not (self.hr_go or self.hr_rd2 or self.hr_rd3 or self.iw_go or self.iw_d)
                and self.ui_in & (1 << CSN) and self.rst_s == [1, 1]
                and self.pins_a == self.pins_s == self.pins_d ==
                (((self.uio_in & 0xFF) << 8) | (self.ui_in & 0xFF))
                and not any(l.tcfg & 0x40 for l in self.lanes)
                and h.sck_s == [self.ui_in >> SCK & 1] * 2 == [h.sck_p] * 2
                and h.mosi_s == [self.ui_in >> MOSI & 1] * 2)

    def idle(self, n):
        """step(n), but jumps over the clocks in which nothing can happen."""
        while n > 0:
            if n > 8 and self.quiescent():
                self.cycle += n
                self.ph = (self.ph + n) & 3
                self.host.shout = self.host.result << 16
                return
            self._cycle()
            n -= 1

    def inject(self, cmd, addr=0, wdata=0):
        """Present a host command to the core as if the link had just decoded it: it
        takes effect at the end of the next clock."""
        h = self.host
        h.cmd, h.addr, h.wdata, h.pulse = cmd, addr, wdata & M16, 1

    def _cycle(self):
        for hook in self.hooks:
            hook(self)
        ui, uio = self.ui_in, self.uio_in
        h = self.host

        # what the pins show during this clock
        uo, uo_hi, uo_oe = self._outputs()
        self.uo_out, self.uio_out, self.uio_oe = uo, uo_hi, uo_oe
        self.cycle += 1
        self.trace.sample(self.cycle, uo, uo_hi, uo_oe)

        rst_q = self.rst_s[1]
        self.rst_s = [self.rst_n, self.rst_s[0]]
        if not rst_q:
            self._reset_state()
            return

        ps, pd = self.pins_s, self.pins_d
        ph = self.ph
        threads, lanes = self.threads, self.lanes
        th_a, th_b = threads[ph], threads[(ph - 1) & 3]
        th_c, th_d = threads[(ph - 2) & 3], threads[(ph - 3) & 3]

        hc = None
        rdata, rd_valid = 0, h.cmd in HOST_READS
        if h.pulse:
            hc = (h.cmd, h.addr, h.wdata)
            if rd_valid:
                rdata = self._host_read(h.cmd, h.addr)
        late = self.hr_rd3
        if late:
            rdata = self.hq
        hr_go, iw_go, iw_d = self.hr_go, self.iw_go, self.iw_d
        if self.hr_rd2:
            self.hq = self.dram_q                        # the answer to a host RAMR

        # The data port: a host access takes it for this clock.
        if hr_go:
            a = self.host_ram_addr(h.addr, h.wdata)
            if self.hr_we:
                self.ram[a] = h.wdata
            else:
                self.dram_q = self.ram_read(a)

        # stage by stage, readers before writers
        if th_b.valid:                                   # read
            ir = th_b.ir
            regs = th_b.regs
            th_b.opd = regs[(ir >> 8) & 7]
            th_b.ops = regs[(ir >> 5) & 7]
            op = ir >> 11
            if op == 30 or op == 31:
                csr = ir & 31
                if csr == C_DATA or csr == C_DATAN:
                    # a data access is issued here, and a read is answered in the next stage
                    if hr_go:
                        th_b.valid = False               # dropped: the thread issues it again
                    else:
                        lane = lanes[th_b.tid]
                        a = lane.daddr & self.ram_mask
                        if op == 31:
                            self.ram[a] = th_b.opd
                        else:
                            th_b.csrq = self.dram_q = self.ram_read(a)
                        if csr == C_DATA:
                            lane.daddr = (lane.daddr + 1) & self.daddr_mask
                elif op == 30:
                    th_b.csrq = lanes[th_b.tid].csr_read(csr, ps)
        if th_c.valid:                                   # execute
            self._execute(th_c, lanes[th_c.tid], ps)
        # fetch: the word was read from the program memory in the clock before, with the
        # address the thread's PC has after its commit
        if th_a.run and not iw_d:
            w = th_a.fetched
            if w is None:
                self.undefined_fetches += 1
                w = 0
            th_a.ir = w
            th_a.valid = True
        else:
            th_a.valid = False
        # the program memory read for the next fetch of the thread that commits now
        if iw_go:                                        # a host write has the port
            th_d.fetched = None
            if h.addr < self.imem_words:
                self.imem[h.addr] = h.wdata
        else:
            fpc = th_d.npc if th_d.valid else th_d.pc
            th_d.fetched = self.imem[fpc] if fpc < self.imem_words else None
        if th_d.valid:                                   # commit
            self._commit(th_d, lanes[th_d.tid])

        if any(t.run for t in threads):
            self._idle = 0
        else:
            self._idle += 1

        if hc is not None:
            self._host_effect(hc)
        self.hr_rd3 = self.hr_rd2
        self.hr_rd2 = self.hr_go and not self.hr_we
        self.hr_go = self.hr_we = 0
        self.iw_d = iw_go
        self.iw_go = 0
        if hc is not None:
            if hc[0] == H_RAMW or hc[0] == H_RAMR:
                self.hr_go = 1
                self.hr_we = int(hc[0] == H_RAMW)
            elif hc[0] == H_WRI:
                self.iw_go = 1

        for l in lanes:
            l.clock(ps, pd, hc)

        # pin synchroniser, host link, barrel counter
        self.pins_d = ps
        self.pins_s = self.pins_a
        self.pins_a = ((uio & 0xFF) << 8) | (ui & 0xFF)
        h.clock((ui >> SCK) & 1, (ui >> MOSI) & 1, (ui >> CSN) & 1, rdata, rd_valid, late)
        self.ph = (ph + 1) & 3

    # ------------------------------------------------------- pipeline stages
    def _execute(self, th, lane, ps):
        ir = th.ir
        op = ir >> 11
        d = (ir >> 8) & 7
        s = (ir >> 5) & 7
        imm = ir & 255
        pc = th.pc
        npc = (pc + 1) & 255
        opd, ops = th.opd, th.ops
        res = 0
        we = setf = setlr = halt = csrw = False
        fval = 0
        if op == 0:
            pass
        elif op == 1:
            halt = True
        elif op == 2:
            npc = th.lr
        elif op == 3:                                    # sync
            if lane.tickp:
                lane.tick_cons = True
            else:
                npc = pc
        elif op == 4:
            res, we = imm, True
        elif op == 5:
            res, we = (imm << 8) | (opd & 0xFF), True
        elif op == 6:
            res, we = (opd + (imm - 256 if imm & 0x80 else imm)) & M16, True
        elif op == 7:
            res, we = opd & imm, True
        elif op == 8:
            res, we = opd | imm, True
        elif op == 9:
            res, we = opd ^ imm, True
        elif op == 10:
            res, we = ops, True
        elif op == 11:
            res, we = (opd + ops) & M16, True
        elif op == 12:
            res, we = (opd - ops) & M16, True
        elif op == 13:
            res, we = opd & ops, True
        elif op == 14:
            res, we = opd | ops, True
        elif op == 15:
            res, we = opd ^ ops, True
        elif op == 16:
            res, we = (opd << (imm & 15)) & M16, True
        elif op == 17:
            res, we = opd >> (imm & 15), True
        elif op == 18:
            setf, fval = True, int(opd == 0)
        elif op == 19:
            setf, fval = True, (opd >> (imm & 15)) & 1
        elif op == 20:
            setf, fval = True, int(opd == ops)
        elif op == 21:
            setf, fval = True, int(opd < ops)
        elif op == 22:
            setf, fval = True, int(opd == imm)
        elif op == 23:                                   # tpin
            setf, fval = True, int(((ps >> (imm & 15)) & 1) == ((imm >> 4) & 1))
        elif op == 24:
            npc = imm
        elif op == 25:
            if th.flag:
                npc = imm
        elif op == 26:
            if not th.flag:
                npc = imm
        elif op == 27:
            setlr, npc = True, imm
        elif op == 28:
            res, we = (opd - 1) & M16, True
            if res != 0:
                npc = imm
        elif op == 29:                                   # wpin: retry until the level
            if ((ps >> (imm & 15)) & 1) != ((imm >> 4) & 1):
                npc = pc
        elif op == 30:                                   # csrr
            csr = ir & 31
            we = True
            if csr == C_CRCSL:
                res = lane.crcs & M16                    # read now, after the last CRC piece
            elif csr == C_CRCSH:
                res = lane.crcs >> 16
            else:
                res = th.csrq
            if csr == C_MBXI:
                lane.mbx_cons = True
            elif csr == C_RXD:
                lane.rxd_cons = True
        else:                                            # csrw
            res, csrw = opd, True
        th.res, th.npc = res, npc
        th.we, th.setf, th.fval, th.setlr = we, setf, fval, setlr
        th.halt, th.csrw = halt, csrw

    def _commit(self, th, lane):
        """The commit stage: registers, PC, flag, link register and CSR writes change
        at the end of this clock."""
        ir = th.ir
        if th.we:
            th.regs[(ir >> 8) & 7] = th.res
        pc = th.pc
        th.pc = th.npc
        if th.setf:
            th.flag = th.fval
        if th.setlr:
            th.lr = (pc + 1) & 255
        if th.halt:
            th.run = 0
        if th.csrw:
            lane.wr_csr, lane.wr_val = ir & 31, th.res

    # --------------------------------------------------------- host commands
    def _host_read(self, cmd, addr):
        if cmd == H_MBXR:
            return self.lanes[addr & 3].mbo
        if cmd == H_STAT:
            ls = self.lanes
            return (sum(l.mbo_v << (12 + l.tid) | l.mbi_v << (8 + l.tid) | l.late << (4 + l.tid)
                        for l in ls) | sum(t.run << t.tid for t in self.threads))
        if cmd == H_RDREG:
            return self.threads[(addr >> 3) & 3].regs[addr & 7]
        if cmd == H_RDPC:
            t = self.threads[addr & 3]
            return (t.flag << 8) | t.pc
        return 0

    def _host_effect(self, hc):
        """The parts of a host command that are not per-thread (those are in Lane.clock).
        They land after the commit stage, so they win over a simultaneous commit.  WRI, RAMW
        and RAMR only claim a memory port here; the access is made in the next clock."""
        cmd, addr, wdata = hc
        if cmd == H_RUN:
            for t in self.threads:
                t.run = (wdata >> t.tid) & 1
        elif cmd == H_PCRST:
            for t in self.threads:
                if (wdata >> t.tid) & 1:
                    t.pc = t.lr = t.flag = 0
        elif cmd == H_SETPC:
            self.threads[addr & 3].pc = wdata & 0xFF
        elif cmd == H_PINOWN:
            if addr & 1:
                self.own_hi = wdata
            else:
                self.own_lo = wdata
            own = self.own_hi << 16 | self.own_lo
            self.own = [sum(1 << p for p in range(16) if (own >> (2 * p)) & 3 == t)
                        for t in range(4)]
        elif cmd == H_RAMP:
            self.hpage = wdata & 3

    # --------------------------------------------------------------- inspection
    def arch_state(self):
        """A plain dict of the architectural state, for comparing with another model
        or with the RTL."""
        return {
            "regs": [list(t.regs) for t in self.threads],
            "pc": [t.pc for t in self.threads],
            "lr": [t.lr for t in self.threads],
            "flag": [t.flag for t in self.threads],
            "run": [t.run for t in self.threads],
            "lanes": [{k: v for k, v in vars(l).items() if k not in ("chip", "tid")}
                      for l in self.lanes],
            "ram": list(self.ram),
            "imem": list(self.imem),
            "hpage": self.hpage,
        }


# ===================================================================== host API
class Host:
    """The host microcontroller's side of the link.

    link=True drives SCK, MOSI and CS_N bit by bit (12 clocks per bit, as the
    testbench does: a frame takes FRAME_CYCLES clocks) and reads MISO, so the pin
    trace has the link activity in it.  link=False hands each command to the chip at
    the same clock the link would have, and skips the clocks in which the chip is idle,
    which is much faster; only the MISO wiggle is missing from the trace."""

    def __init__(self, chip, link=True):
        self.chip = chip
        self.link = link
        self._page = 0              # the chip's page register is 0 after reset

    def frame(self, cmd, addr=0, wdata=0):
        """One 32-bit frame. Returns the 32 bits shifted out on MISO."""
        c = self.chip
        if not self.link:
            prev = c.host.result << 16
            c.idle(FRAME_EFFECT_AT - 1)
            c.inject(cmd, addr, wdata)
            c.step(1)
            c.idle(FRAME_CYCLES - FRAME_EFFECT_AT)
            return prev
        word = (cmd << 24) | (addr << 16) | (wdata & M16)
        c.set_ui(CSN, 0)
        c.step(4)
        rx = 0
        for i in range(32):
            c.set_ui(MOSI, (word >> (31 - i)) & 1)
            c.set_ui(SCK, 0)
            c.step(HALF)
            rx = (rx << 1) | c.miso
            c.set_ui(SCK, 1)
            c.step(HALF)
        c.set_ui(SCK, 0)
        c.step(4)
        c.set_ui(CSN, 1)
        c.step(8)
        return rx

    def read(self, cmd, addr=0):
        self.frame(cmd, addr)
        return self.frame(0x00) >> 16

    def write_prog(self, words, base=0):
        for i, w in enumerate(words):
            self.frame(H_WRI, base + i, w)

    def run(self, mask):
        self.frame(H_RUN, 0, mask)

    def pcrst(self, mask):
        self.frame(H_PCRST, 0, mask)

    def setpc(self, thr, pc):
        self.frame(H_SETPC, thr, pc)

    def clrlate(self, mask):
        self.frame(H_CLRLATE, 0, mask)

    def stat(self):
        """{mailbox out valid[3:0], in valid[3:0], late[3:0], running[3:0]}"""
        return self.read(H_STAT)

    def wait_halt(self, mask, limit=200):
        for _ in range(limit):
            if self.stat() & mask == 0:
                return
        raise AssertionError("threads did not halt")

    def reg(self, thr, r):
        return self.read(H_RDREG, (thr << 3) | r)

    def pc(self, thr):
        """{flag, pc} of a thread."""
        return self.read(H_RDPC, thr)

    def mbx_send(self, thr, value):
        self.frame(H_MBXW, thr, value)

    def mbx_recv(self, thr, limit=400):
        for _ in range(limit):
            if self.stat() & (0x1000 << thr):
                return self.read(H_MBXR, thr)
        raise AssertionError("no mailbox data")

    def ram_page(self, page):
        """Select the page (address bits 9:8) of host RAM accesses with RAMP, if needed."""
        if self._page != page:
            self.frame(H_RAMP, 0, page)
            self._page = page

    def ram_write(self, addr, value):
        self.ram_page(addr >> 8)
        self.frame(H_RAMW, addr & 255, value)

    def ram_read(self, addr):
        self.ram_page(addr >> 8)
        return self.read(H_RAMR, addr & 255)

    def own_pins(self, owners):
        """owners: dict pin -> thread; unlisted pins stay with thread 0."""
        lo = hi = 0
        for pin, t in owners.items():
            if pin < 8:
                lo |= t << (2 * pin)
            else:
                hi |= t << (2 * (pin - 8))
        self.frame(H_PINOWN, 0, lo)
        self.frame(H_PINOWN, 1, hi)

    def load_asm(self, thr, src, defs=None, base=0):
        """Assemble, write the words and point thread thr at them. Returns the symbols."""
        words, syms = assemble(src, defs, base)
        self.write_prog(words, base)
        self.setpc(thr, base)
        return syms

    def idle(self, n):
        if self.link:
            self.chip.step(n)
        else:
            self.chip.idle(n)


# ================================================================== command line
def main(argv):
    import argparse
    ap = argparse.ArgumentParser(description="Run a Pinwheel program in the cycle model "
                                 "and write its pin trace.")
    ap.add_argument("source")
    ap.add_argument("-D", action="append", default=[], metavar="NAME=VALUE")
    ap.add_argument("--period", type=float, help="bit period in clocks, sets STEP_LO/STEP_HI")
    ap.add_argument("--thread", type=int, default=0)
    ap.add_argument("--mbx", action="append", default=[], metavar="THR:VALUE",
                    help="mailbox word to send after the program has started, in order")
    ap.add_argument("-n", "--cycles", type=int, default=20000, help="clocks to run after the start")
    ap.add_argument("--trace", help="write the pin trace as JSON")
    ap.add_argument("--clock-hz", type=int, default=DEFAULT_CLOCK_HZ)
    a = ap.parse_args(argv)
    defs = step_defs(a.period) if a.period else {}
    for d in a.D:
        k, v = d.split("=", 1)
        defs[k] = int(v, 0)
    chip = Chip(clock_hz=a.clock_hz)
    host = Host(chip, link=False)
    host.load_asm(a.thread, open(a.source).read(), defs)
    host.run(1 << a.thread)
    chip.step(300)
    for m in a.mbx:
        t, v = m.split(":")
        host.mbx_send(int(t, 0), int(v, 0))
        chip.step(50)
    chip.step(a.cycles)
    print(f"{chip.cycle} clocks, {len(chip.trace.changes)} pin changes, "
          f"STAT={host.stat():04x}")
    if a.trace:
        with open(a.trace, "w") as f:
            f.write(chip.trace.to_json())
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
