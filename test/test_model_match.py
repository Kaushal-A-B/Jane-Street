"""The cycle model (tools/pwsim.py) against the RTL, cycle for cycle.

Every test here runs an existing test of the other test files unchanged (so with its own
stimulus and its own checks) while the testbench monitor also records the value of every
input pin at every clock.  The recorded inputs are then fed to the model, and the two
pin traces (uo_out, uio_out, uio_oe at every clock) must be identical, and so must the
architectural state at the end (registers, PCs, timers, mailboxes, serial unit, CRC,
data memory) when the RTL's internals can be reached.

The model never sees the RTL: it only sees the pins.  If it agrees for hundreds of
thousands of clocks of real firmware, two independently written descriptions of the
chip agree.
"""

import contextlib
import os
import random
import re
import sys

import cocotb
from cocotb.triggers import ClockCycles, RisingEdge, Timer

from pwtb import Pw, step_defs, load_source  # sets up sys.path
import pwasm  # noqa: E402
import pwsim  # noqa: E402

import test as t_basic  # noqa: E402  (test.py)
import test_serial as t_serial  # noqa: E402
import test_protocols as t_proto  # noqa: E402
import test_memory as t_mem  # noqa: E402
import test_apps as t_apps  # noqa: E402
import test_buses as t_buses  # noqa: E402
import test_replay as t_replay  # noqa: E402
import test_devices as t_devices  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
GL = os.environ.get("GATES") == "yes"
skip_gl = {"skip": GL}

with open(os.path.join(HERE, "..", "src", "pw_core.v")) as f:
    _src = f.read()


def _param(name, default):
    m = re.search(r"localparam\s+%s\s*=\s*(\d+)\s*;" % name, _src)
    return int(m.group(1)) if m else default


IMEM_WORDS = _param("IMEM_WORDS", 160)
RAM_WORDS = _param("RAM_WORDS", 32)
# the data pointer is RAM_AW bits wide (older RTL: 7)
DADDR_BITS = int(os.environ.get("PWSIM_DADDR_BITS", _param("RAM_AW", 7)))


def new_chip():
    return pwsim.Chip(imem_words=IMEM_WORDS, ram_words=RAM_WORDS, daddr_bits=DADDR_BITS)


# --------------------------------------------------------------- recording bench
class RecPw(Pw):
    """The testbench object, plus a log of the input pins as the chip sees them."""

    def __init__(self, dut):
        super().__init__(dut)
        self.inlog = []     # (cycle, ui_in, uio_in) whenever the inputs change

    async def _monitor(self):
        last, last_in, last_full = None, None, None
        dut = self.dut
        while True:
            await RisingEdge(dut.clk)
            self.cycle += 1
            try:
                cur = (int(dut.uo_out.value), int(dut.uio_out.value), int(dut.uio_oe.value))
            except ValueError:
                dut._log.error("cycle %d: undefined output uo=%s uio=%s oe=%s", self.cycle,
                               dut.uo_out.value, dut.uio_out.value, dut.uio_oe.value)
                raise
            if cur != last:
                self.log.append((self.cycle,) + cur)
                last = cur
            inp = (int(dut.ui_in.value), int(dut.uio_in.value))
            if inp != last_in:
                self.inlog.append((self.cycle,) + inp)
                last_in = inp
            full = (inp[0], cur[0], inp[1], cur[1], cur[2])      # what sigrok_util decodes
            if full != last_full:
                self.trace.append((self.cycle,) + full)
                last_full = full


@contextlib.contextmanager
def recording():
    """Make the existing tests build RecPw instead of Pw while this is active."""
    made = []

    class Made(RecPw):
        def __init__(self, dut):
            super().__init__(dut)
            made.append(self)

    mods = [t_basic, t_serial, t_proto, t_mem, t_apps, t_buses, t_replay, t_devices]
    saved = [(m, m.Pw) for m in mods]
    for m in mods:
        m.Pw = Made
    try:
        yield made
    finally:
        for m, p in saved:
            m.Pw = p


# ------------------------------------------------------------------- replay
@contextlib.contextmanager
def counting(counts):
    """Count what the model does, to show that a run exercised the hard parts."""
    L = pwsim.Lane
    saved = (L._tx_tick, L._rx_tick, L._csr_write, L.clock)

    def tx_tick(self):
        counts["ticks"] = counts.get("ticks", 0) + 1
        if self.txc or self.nxt_v:
            counts["tx_bits"] = counts.get("tx_bits", 0) + 1
        return saved[0](self)

    def rx_tick(self, ps, full0):
        if self.rxcfg & 1 and not self.rx_eop:
            counts["rx_bits"] = counts.get("rx_bits", 0) + 1
        return saved[1](self, ps, full0)

    def csr_write(self, csr, v, tcfg0):
        k = "csrw_" + CSR_NAMES[csr] if csr < 31 else "csrw_31"
        counts[k] = counts.get(k, 0) + 1
        return saved[2](self, csr, v, tcfg0)

    def clock(self, ps, pd, hc):
        before = (self.late, self.rx_err, self.mbi_v, self.tickp)
        if hc is not None:
            counts["host_%02x" % hc[0]] = counts.get("host_%02x" % hc[0], 0) + 1
        saved[3](self, ps, pd, hc)
        if self.late and not before[0]:
            counts["late_set"] = counts.get("late_set", 0) + 1
        if self.rx_err and not before[1]:
            counts["rx_err_set"] = counts.get("rx_err_set", 0) + 1
        if before[2] and not self.mbi_v and (hc is None or hc[0] != 6):
            counts["mbx_consumed"] = counts.get("mbx_consumed", 0) + 1

    L._tx_tick, L._rx_tick, L._csr_write, L.clock = tx_tick, rx_tick, csr_write, clock
    try:
        yield counts
    finally:
        L._tx_tick, L._rx_tick, L._csr_write, L.clock = saved


def replay(pw, ncycles=None):
    """Run a fresh model on the recorded inputs. Returns the model."""
    chip = new_chip()
    n = pw.cycle if ncycles is None else ncycles
    ins = iter(pw.inlog)
    nxt = next(ins, None)
    for c in range(1, n + 1):
        while nxt is not None and nxt[0] == c:
            chip.ui_in, chip.uio_in = nxt[1], nxt[2]
            nxt = next(ins, None)
        chip.step(1)
    return chip


PIN_NAMES = ["uo_out", "uio_out", "uio_oe"]


def describe(rec):
    return "uo=%02x uio=%02x oe=%02x" % tuple(rec[1:])


def compare_traces(name, rtl_log, model_changes):
    """Assert that both change lists are identical; explain the first difference."""
    rtl = [tuple(r) for r in rtl_log]
    mod = [tuple(r) for r in model_changes]
    if rtl == mod:
        return
    for i in range(min(len(rtl), len(mod))):
        if rtl[i] != mod[i]:
            break
    else:
        i = min(len(rtl), len(mod))
    ctx = []
    for k in range(max(0, i - 3), i + 3):
        a = describe(rtl[k]) + " @%d" % rtl[k][0] if k < len(rtl) else "-"
        b = describe(mod[k]) + " @%d" % mod[k][0] if k < len(mod) else "-"
        ctx.append("   [%d] rtl %s | model %s" % (k, a, b))
    raise AssertionError("%s: pin traces differ at change %d of %d (rtl) / %d (model)\n%s"
                         % (name, i, len(rtl), len(mod), "\n".join(ctx)))


# Names of per-lane registers in the RTL and in the model.
LANE_FIELDS = [
    ("phase", "phase"), ("step", "step"), ("init_r", "init"), ("tcfg", "tcfg"),
    ("tickp", "tickp"), ("late", "late"), ("pend", "pend"), ("smp", "smp"),
    ("pout", "pout"), ("poe", "poe"), ("sout", "tout"), ("soe", "toe"),
    ("mbi", "mbi"), ("mbo", "mbo"), ("mbi_v", "mbi_v"), ("mbo_v", "mbo_v"),
    ("txd", "txd"), ("txdn", "txdn"), ("txc", "txc"), ("txcn", "txcn"),
    ("txcfg", "txcfg"), ("txones", "tx_ones"), ("tx_act", "tx_act"), ("nxt_v", "nxt_v"),
    ("tx_lvl", "tx_lvl"), ("tx_half", "tx_half"), ("txlast", "tx_last"),
    ("rxd", "rxd"), ("rxc", "rxc"), ("rxcfg", "rxcfg"), ("rxones", "rx_ones"),
    ("rx_prev", "rx_prev"), ("rx_full", "rx_full"), ("rx_eop", "rx_eop"),
    ("rx_err", "rx_err"), ("rxlast", "rx_last"), ("crcs", "crcs"), ("crcp", "crcp"),
    ("crcn", "crcn"), ("scfg", "scfg"), ("daddr", "daddr"),
]
BIT_VECTORS = {"tickp", "late", "pend", "mbi_v", "mbo_v", "tx_act", "nxt_v", "tx_lvl",
               "tx_half", "rx_prev", "rx_full", "rx_eop", "rx_err", "txlast", "rxlast"}


def _val(handle):
    v = handle.value
    return int(v) if v.is_resolvable else None


def rtl_state(dut):
    """The RTL's architectural state, by hierarchical reference; None where unreachable."""
    core = dut.user_project.core
    st = {"missing": []}

    def get(name):
        try:
            return getattr(core, name)
        except AttributeError:
            st["missing"].append(name)
            return None

    h = get("regs")
    st["regs"] = [[_val(h[8 * t + r]) for r in range(8)]
                  for t in range(4)] if h is not None else None
    for rname, key in (("pc", "pc"), ("lr", "lr")):
        h = get(rname)
        st[key] = [_val(h[t]) for t in range(4)] if h is not None else None
    for rname in ("flag", "run"):
        h = get(rname)
        v = _val(h) if h is not None else None
        st[rname] = [(v >> t) & 1 for t in range(4)] if v is not None else None
    lanes = [dict() for _ in range(4)]
    for rname, key in LANE_FIELDS:
        h = get(rname)
        if h is None:
            continue
        if rname in BIT_VECTORS:
            v = _val(h)
            for t in range(4):
                lanes[t][key] = (v >> t) & 1 if v is not None else None
        else:
            for t in range(4):
                lanes[t][key] = _val(h[t])
    st["lanes"] = lanes
    # data and program memory: the SRAM macros' behavioural arrays (older RTL: ram_flat latches)
    for key, inst in (("ram", "dram"), ("imem", "imem")):
        try:
            mem = getattr(getattr(core, inst), "sram").i_SRAM_1P_behavioral_bm_bist.memory
            st[key] = [_val(mem[i]) for i in range(len(mem))]
        except AttributeError:
            st["missing"].append(key)
    h = get("hpage")
    st["hpage"] = _val(h) if h is not None else None
    return st


def compare_state(name, chip, st):
    errs = []
    if st["regs"] is not None:
        for t in range(4):
            for r in range(8):
                if st["regs"][t][r] != chip.threads[t].regs[r]:
                    errs.append("thread %d r%d rtl %s model %04x" % (
                        t, r, "undefined" if st["regs"][t][r] is None else "%04x" % st["regs"][t][r],
                        chip.threads[t].regs[r]))
    for key, attr in (("pc", "pc"), ("lr", "lr"), ("flag", "flag"), ("run", "run")):
        if st[key] is None:
            continue
        for t in range(4):
            if st[key][t] != getattr(chip.threads[t], attr):
                errs.append("thread %d %s rtl %s model %s" % (t, key, st[key][t],
                                                              getattr(chip.threads[t], attr)))
    for t in range(4):
        for key, v in st["lanes"][t].items():
            m = getattr(chip.lanes[t], key)
            if v != m:
                errs.append("lane %d %s rtl %s model %s" % (t, key, v, m))
    for key in ("ram", "imem"):
        if key in st:
            for i, (a, b) in enumerate(zip(st[key], getattr(chip, key))):
                if a is not None and b is not None and a != b:
                    errs.append("%s[%d] rtl %04x model %04x" % (key, i, a, b))
                elif a is None and b is not None:
                    errs.append("%s[%d] defined in the model only" % (key, i))
                # (the macros' simulation models start with zeros, the model with "undefined")
    if st.get("hpage") is not None and st["hpage"] != chip.hpage:
        errs.append("hpage rtl %s model %s" % (st["hpage"], chip.hpage))
    if errs:
        raise AssertionError("%s: architectural state differs:\n  %s" % (name, "\n  ".join(errs[:30])))


async def check(dut, name, pw):
    """Compare the model with the RTL for the whole life of pw."""
    await Timer(5, unit="ns")       # past the last clock edge: monitor and state are settled
    n = pw.cycle
    log = list(pw.log)
    chip = replay(pw, n)
    compare_traces(name, log, chip.trace.changes)
    try:
        st = rtl_state(dut)
    except Exception as e:     # hierarchy not reachable (gate level, other layout)
        dut._log.warning("%s: RTL state not compared: %r", name, e)
        st = None
    if st is not None:
        if st["missing"]:
            dut._log.warning("%s: RTL names not found: %s", name, st["missing"])
        compare_state(name, chip, st)
    dut._log.info("%s: %d clocks, %d pin changes identical, final state identical",
                  name, n, len(log))
    return chip


async def match(dut, test_obj, name=None):
    """Run an existing test unchanged and compare its whole run with the model."""
    name = name or test_obj.name
    with recording() as made:
        await test_obj.func(dut)
    assert made, "%s did not create a testbench" % name
    await check(dut, name, made[0])


# ------------------------------------------------------ the 22 programs
PROGRAM_TESTS = [
    ("uart_tx", t_basic.test_uart_tx_exact_timing),
    ("uart_rx", t_basic.test_uart_rx),
    ("spi_master", t_basic.test_spi_master),
    ("i2c_master", t_basic.test_i2c_master),
    ("usb_tx", t_serial.test_usb_low_speed_transmit),
    ("usb_rx", t_serial.test_usb_low_speed_receive),
    ("eth_tx", t_serial.test_ethernet_frame_transmit),
    ("ws2812", t_proto.test_ws2812_strip),
    ("jtag_master", t_proto.test_jtag_idcode),
    ("ps2_rx", t_proto.test_ps2_receive),
    ("modbus_rtu", t_proto.test_modbus_rtu_request),
    ("dshot", t_proto.test_dshot_frames),
    ("onewire_master", t_proto.test_onewire_read_rom),
    ("spi_flash_slave", t_proto.test_spi_flash_emulation),
    ("i2c_sensor_slave", t_proto.test_i2c_sensor_emulation),
    ("rc5_ir", t_proto.test_rc5_manchester_frames),
    ("dmx512", t_proto.test_dmx512_packets),
    ("midi_out", t_proto.test_midi_running_status),
    ("lin_master", t_proto.test_lin_master_frames),
    ("nec_ir", t_proto.test_nec_ir_frames),
    ("can_tx", t_proto.test_can_transmit_frames),
    ("hdlc_tx", t_proto.test_hdlc_frames),
    ("spi_host", t_apps.test_spi_host_all_four_modes),
    ("spi_host_max7219", t_apps.test_max7219_display_driver),
    ("i2c_master_eeprom", t_apps.test_i2c_eeprom_page_write_and_sequential_read),
    ("sync2wire_swd", t_buses.test_swd_debug_port_access),
    ("sync2wire_mdio", t_buses.test_mdio_phy_registers),
    ("i2s_tx", t_buses.test_i2s_audio_frames),
    ("wiegand_tx", t_buses.test_wiegand_card_reader),
    ("ps2_keyboard", t_buses.test_ps2_keyboard_sends_scan_codes),
    ("uart_cfg", t_buses.test_uart_any_frame_format),
    ("dali_tx", t_buses.test_dali_forward_frames),
    ("capture_replay", t_replay.test_record_and_replay_uart),
    ("parallel_tx", t_devices.test_parallel_bus_writes),
    ("cec_tx", t_devices.test_hdmi_cec_messages),
    ("stream_tx", t_devices.test_flexray_static_frame),
    ("iec_tx", t_devices.test_commodore_iec_bus),
]


def _make(name, tobj):
    async def run(dut):
        await match(dut, tobj, name)
    run.__name__ = run.__qualname__ = "test_match_" + name
    run.__doc__ = "programs/%s.pws: %s, RTL against the model" % (name, tobj.name)
    return cocotb.test(**skip_gl)(run)


for _name, _t in PROGRAM_TESTS:
    globals()["test_match_" + _name] = _make(_name, _t)
del _name, _t   # a leftover test object here would be run again as a test of this module


# ================================================== the other tests of the suite
EXTRA_TESTS = [
    ("uart_tx_too_fast", t_basic.test_uart_tx_too_fast_sets_late),
    ("uart_tx_fractional", t_basic.test_uart_tx_fractional_baud),
    ("late_flag", t_basic.test_late_flag),
    ("i2c_stretching", t_basic.test_i2c_clock_stretching),
    ("four_at_once", t_basic.test_four_protocols_at_once),
    ("crc_unit", t_serial.test_crc_unit),
    ("stuffing_after_last_bit", t_serial.test_stuffing_after_the_last_bit),
    ("stuffing_transmit", t_serial.test_stuffing_modes_transmit),
    ("stuffing_receive", t_serial.test_stuffing_modes_receive),
    ("can_stuff_error", t_serial.test_can_stuff_error_is_flagged),
    ("onewire_no_device", t_proto.test_onewire_no_device),
    ("memory_host_write", t_mem.test_host_write_program_read),
    ("memory_program_write", t_mem.test_program_write_host_read),
    ("memory_pointer_modes", t_mem.test_pointer_modes_and_thread_isolation),
    ("memory_four_threads", t_mem.test_four_threads_write_and_read_together),
    ("memory_all_pages", t_mem.test_host_writes_all_pages),
    ("memory_host_while_streaming", t_mem.test_host_access_while_threads_stream),
    ("memory_program_write_while_running", t_mem.test_program_write_while_another_thread_runs),
]

for _name, _t in EXTRA_TESTS:
    globals()["test_match_" + _name] = _make(_name, _t)
del _name, _t


# ============================== deadline monitor: every alignment of tick and sync
SWEEP = """
        li   r1, STEP_LO
        csrw r1, STEPL
        ldi  r1, STEP_HI
        csrw r1, STEPH
        ldi  r6, T_RUN
        csrw r6, TCFG
loop:
        sync
{work}
        jmp  loop
"""


@cocotb.test(**skip_gl)
async def test_late_flag_alignment_sweep(dut):
    """A loop that is a little too slow, or just fast enough, for its tick, over many tick
    periods and work lengths, so that a `sync` meets a new tick at every possible clock of
    the barrel.  The late flag (read with STAT after each run) and the timed behaviour of
    the thread must agree with the model."""
    pw = RecPw(dut)
    await pw.start()
    for k in (1, 2, 3, 5, 7):
        # the loop takes 4k+8 clocks: periods around that value make the tick slide against the sync
        for period in (4 * k + 5, 4 * k + 7.5, 4 * k + 7.8, 4 * k + 8, 4 * k + 8.2, 4 * k + 8.5, 4 * k + 10):
            await pw.frame(0x03, 0, 0)
            await pw.frame(0x04, 0, 0xF)
            await pw.frame(0x0B, 0, 0xF)
            work = "\n".join("        addi r0, 1" for _ in range(k))
            await pw.load_asm(1, SWEEP.format(work=work), step_defs(period))
            await pw.run(0b0010)
            await ClockCycles(dut.clk, 2500)
            await pw.stat()
    await check(dut, "late flag sweep", pw)


# ============ one port per memory: host accesses take it from running threads
HAMMER = """
        csrr r7, TID
        shli r7, 4
        csrw r7, DADDR
        csrr r6, TID
        ldi  r2, 0
loop:
        csrw r7, DADDR
        csrr r1, DATA
        xori r2, 1
        csrw r2, POUT              ; the pin shows when this thread got through
        csrw r1, DATAN
        addi r1, 1
        csrw r1, DATA
        xori r2, 1
        csrw r2, POUT
        csrr r3, DATAN
        jmp  loop
"""


@cocotb.test(**skip_gl)
async def test_port_collisions_show_in_pin_timing(dut):
    """Four threads hammer the data memory and toggle a pin each, while the host mixes RAMW,
    RAMR, RAMP and WRI at random.  A dropped data access or fetch costs its thread 4 clocks, which
    moves that thread's pin edges, so the pins show every collision."""
    pw = RecPw(dut)
    await pw.start()
    rng = random.Random(42)
    await pw.own_pins({p: p % 4 for p in range(8, 12)})
    # the memory starts undefined: define the words the threads use (and a few more)
    await pw.load_asm(0, """
        ldi r1, 0
        csrw r1, DADDR
        ldi r2, 80
fill:   csrw r2, DATA
        djnz r2, fill
        halt""", base=100)
    await pw.run(1)
    await pw.wait_halt(1, limit=200)
    words, _ = pwasm.assemble(HAMMER)
    await pw.write_prog(words, 0)
    await pw.frame(0x03, 0, 0)
    for t in range(4):
        await pw.frame(0x0C, t, 0)
    await pw.frame(0x0C, 0, 0)
    await pw.frame(0x03, 0, 0xF)
    for _ in range(40):
        k = rng.random()
        if k < 0.35:
            await pw.ram_write(rng.randrange(RAM_WORDS), rng.getrandbits(16))
        elif k < 0.6:
            await pw.ram_read(rng.randrange(80))                      # a word that is defined
        elif k < 0.8:
            await pw.frame(0x01, 150 + rng.randrange(40), 0x0000)       # WRI into unused words
        else:
            i = rng.randrange(len(words))
            await pw.frame(0x01, i, words[i])                            # rewrite the same code
        if rng.random() < 0.3:
            await ClockCycles(dut.clk, rng.randrange(1, 30))
    await check(dut, "port collisions", pw)


# ======================================== random whole-chip lockstep against the model
CSR_NAMES = ["STEPL", "STEPH", "INIT", "TCFG", "TSTAT", "TID", "MBXI", "MBXO", "MBXS", "PINS",
             "SMP", "POUT", "POE", "TOUT", "TOE", "TXD", "TXN", "TXCFG", "RXCFG", "RXD", "SUS",
             "CRCPL", "CRCPH", "CRCSL", "CRCSH", "CRCN", "CRCIN", "SCFG", "DADDR", "DATA",
             "DATAN"]
READABLE = [c for c in range(31) if c not in (23, 24)] + [23, 24]
ALU_RR = ["mov", "add", "sub", "and", "or", "xor"]
ALU_RI = ["ldi", "ldh", "andi", "ori", "xori"]


class ChipProgram:
    """Random firmware for one thread: it touches every CSR, sleeps on ticks and pins, and
    loops forever.  Branch targets stay inside the thread's own words."""

    def __init__(self, rng, base, tid, size=34):
        self.rng, self.base, self.tid = rng, base, tid
        self.lines = []
        self.nlab = 0
        self.size = size

    def lab(self):
        self.nlab += 1
        return "t%d_l%d" % (self.tid, self.nlab)

    def r(self, excl=()):
        return self.rng.choice([x for x in range(8) if x not in excl])

    def sane(self, csr):
        g = self.rng
        if csr == "TCFG":
            return g.choice([0x40, 0x40 | 0x10 | g.randrange(16), 0x40 | 0x20 | g.randrange(16),
                             0x80 | 0x20 | g.randrange(16), 0x80 | 0x10 | g.randrange(16), 0, 0x40 | 0x30 | g.randrange(16)])
        if csr == "STEPL":
            return g.choice([pwsim.step_for(p) & 0xFFFF for p in (7, 12, 20, 33, 64, 97)])
        if csr == "STEPH":
            return g.choice([0, 0, 1, 2])
        if csr == "INIT":
            return g.choice([0, 0x8000, g.getrandbits(16)])
        if csr == "TXCFG":
            return (g.randrange(3) | g.getrandbits(1) << 2 | g.getrandbits(1) << 3 | g.randrange(16) << 4
                    | g.randrange(16) << 8 | g.getrandbits(1) << 12 | g.getrandbits(1) << 13 | g.getrandbits(1) << 14)
        if csr == "RXCFG":
            return (1 | g.getrandbits(1) << 1 | g.getrandbits(1) << 2 | g.getrandbits(1) << 3
                    | g.randrange(16) << 4 | g.randrange(16) << 8 | g.getrandbits(1) << 12)
        if csr == "SCFG":
            return g.randrange(16)
        if csr == "CRCN":
            return g.choice([1, 5, 8, 11, 16, 16, 3])
        if csr in ("CRCPL", "CRCSL"):
            return g.choice([0xA001, 0x8408, 0x14, g.getrandbits(16)])
        if csr in ("CRCPH", "CRCSH"):
            return g.choice([0, 0xEDB8, g.getrandbits(16)])
        if csr == "DADDR":
            return g.randrange(RAM_WORDS)
        if csr == "TXN":
            return g.choice([0, 1, 7, 8, 16, 16])
        return g.getrandbits(16)

    def emit_sane(self, csr):
        v = self.sane(csr)
        k = self.r()
        self.lines += ["li r%d, %d" % (k, v), "csrw r%d, %s" % (k, csr)]

    def prologue(self):
        for c in ("STEPL", "STEPH", "TXCFG", "RXCFG", "SCFG", "TCFG"):
            self.emit_sane(c)

    def alu(self, excl=()):
        g = self.rng
        k = g.random()
        d = self.r(excl)
        if k < 0.3:
            return "%s r%d, %d" % (g.choice(ALU_RI), d, g.randrange(256))
        if k < 0.4:
            return "addi r%d, %d" % (d, g.randrange(-128, 128))
        if k < 0.5:
            return "%s r%d, %d" % (g.choice(["shli", "shri"]), d, g.randrange(16))
        return "%s r%d, r%d" % (g.choice(ALU_RR), d, self.r())

    def body_item(self):
        g, L = self.rng, self.lines
        x = g.random()
        if x < 0.22:
            L.append(self.alu())
        elif x < 0.28:
            # data memory access, now and then followed by a pin write that shows its timing
            k = self.r()
            L.append(g.choice(["csrr r%d, DATA", "csrr r%d, DATAN", "csrw r%d, DATA", "csrw r%d, DATAN"]) % k)
            if g.random() < 0.5:
                L.append("csrw r%d, %s" % (k, g.choice(["POUT", "TOUT"])))
        elif x < 0.36:
            L.append(self.test_instr())
            l = self.lab()
            L.append("%s %s" % (g.choice(["bt", "bf"]), l))
            for _ in range(g.randrange(1, 3)):
                L.append(self.alu())
            L.append(l + ":")
        elif x < 0.50:
            L.append("csrr r%d, %s" % (self.r(), CSR_NAMES[g.choice(READABLE)]))
        elif x < 0.60:
            self.emit_sane(g.choice(["TCFG", "STEPL", "STEPH", "INIT", "TXCFG", "RXCFG", "SCFG", "CRCN",
                                     "CRCPL", "CRCPH", "CRCSL", "CRCSH", "DADDR", "TXN", "TOUT", "TOE",
                                     "POUT", "POE", "MBXO", "TXD", "CRCIN", "DATA", "DATAN", "TSTAT", "SUS"]))
        elif x < 0.66:
            # queue a transmit chunk
            k = self.r()
            L += ["li r%d, %d" % (k, g.getrandbits(16)), "csrw r%d, TXD" % k,
                  "ldi r%d, %d" % (k, g.choice([1, 3, 8, 9, 16])), "csrw r%d, TXN" % k]
        elif x < 0.70:
            L.append("csrw r%d, %s" % (self.r(), CSR_NAMES[g.choice([c for c in range(31) if c not in (5, 9)])]))
        elif x < 0.76:
            L.append("sync")
        elif x < 0.80:
            L.append("%s %d, %d" % (g.choice(["tpin", "wpin"]) if g.random() < 0.7 else "tpin",
                                    g.choice([0, 1, 2, 3, 4, 8, 9, 10, 11, 12, 13, 14, 15]), g.randrange(2)))
        elif x < 0.88:
            k = self.r(excl=(7,))
            l = self.lab()
            L += ["ldi r7, %d" % g.randrange(1, 5), l + ":"]
            for _ in range(g.randrange(1, 3)):
                L.append(self.alu(excl=(7,)))
            L.append("csrr r%d, %s" % (k, g.choice(["SUS", "TSTAT", "MBXS", "RXD", "SMP", "PINS"])))
            L.append("djnz r7, " + l)
        elif x < 0.93:
            L.append("call t%d_sub" % self.tid)
        elif x < 0.96:
            L.append("csrw r%d, TOUT" % self.r())
            L.append("sync")
        elif x < 0.98:
            L.append("csrr r%d, MBXI" % self.r())
        else:
            L.append("halt")

    def test_instr(self):
        g = self.rng
        k = g.choice(["tz", "tbit", "teq", "tltu", "teqi"])
        a, b = self.r(), self.r()
        if k == "tz":
            return "tz r%d" % a
        if k == "tbit":
            return "tbit r%d, %d" % (a, g.randrange(16))
        if k == "teqi":
            return "teqi r%d, %d" % (a, g.randrange(256))
        return "%s r%d, r%d" % (k, a, b)

    def source(self):
        self.lines = []
        top = "t%d_top" % self.tid
        self.prologue()
        self.lines.append(top + ":")
        while len(self.lines) < self.size - 6:
            self.body_item()
        self.lines += ["jmp " + top, "t%d_sub:" % self.tid, self.alu(excl=(7,)),
                       "csrr r%d, DATA" % self.r(excl=(7,)), "ret"]
        return "\n".join(self.lines)

    def words(self):
        while True:
            src = self.source()
            try:
                w, _ = pwasm.assemble(src, base=self.base)
            except pwasm.AsmError:
                continue
            if len(w) <= 38:
                return w


async def chaos_inputs(pw, rng, stop):
    """Random input pins P0..P4 and P8..P15 (never the host link pins)."""
    while not stop[0]:
        await ClockCycles(pw.dut.clk, rng.randrange(7, 260))
        for b in rng.sample(range(5), rng.randrange(0, 3)):
            pw.set_ui(b, rng.getrandbits(1))
        for b in rng.sample(range(8), rng.randrange(0, 4)):
            pw.set_uio(b, rng.getrandbits(1))


async def chaos_host(pw, rng, nwords, ncmds):
    """Random host traffic while the threads run."""
    for _ in range(ncmds):
        k = rng.random()
        t = rng.randrange(4)
        if k < 0.14:
            await pw.mbx_send(t, rng.getrandbits(16))
        elif k < 0.26:
            await pw.read(0x08)                                  # STAT
        elif k < 0.34:
            await pw.read(0x07, t)                               # MBXR
        elif k < 0.44:
            await pw.read(0x09, rng.randrange(32))               # RDREG
        elif k < 0.50:
            await pw.read(0x0A, t)                               # RDPC
        elif k < 0.58:
            await pw.ram_write(rng.randrange(RAM_WORDS), rng.getrandbits(16))     # RAMP, RAMW
        elif k < 0.64:
            await pw.ram_read(rng.randrange(RAM_WORDS))          # RAMP, RAMR
        elif k < 0.70:
            await pw.frame(0x0B, 0, rng.randrange(16))           # CLRLATE
        elif k < 0.77:
            await pw.frame(0x0C, t, rng.choice(nwords))          # SETPC
        elif k < 0.83:
            await pw.frame(0x04, 0, rng.randrange(16))           # PCRST
        elif k < 0.91:
            await pw.frame(0x03, 0, rng.randrange(16) | rng.choice([0, 0, 0xF]))   # RUN
        elif k < 0.95:
            await pw.frame(0x05, rng.randrange(2), rng.getrandbits(16))          # PINOWN
        else:
            # overwrite one instruction with a random one that cannot jump (so that the thread
            # never runs into program words that were never written)
            op = rng.choice([0, 3] + list(range(4, 23)))
            await pw.frame(0x01, rng.choice(nwords), (op << 11) | rng.getrandbits(11))


async def random_chip(dut, seed, iterations):
    rng = random.Random(seed)
    pw = RecPw(dut)
    await pw.start()
    # program memory and data memory start undefined in the RTL: define what the run may touch
    # (a thread does it: a host frame per word would take 400 clocks each)
    fill = """
        ldi  r1, 0
        csrw r1, DADDR
        li   r2, %d
        li   r3, %d
fill:
        csrw r3, DATA
        addi r3, 29
        djnz r2, fill
        halt
""" % (RAM_WORDS, rng.getrandbits(16))
    await pw.load_asm(0, fill)
    await pw.run(1)
    await pw.wait_halt(1, limit=400)
    stop = [False]
    cocotb.start_soon(chaos_inputs(pw, rng, stop))
    for it in range(iterations):
        await pw.frame(0x03, 0, 0)
        await pw.frame(0x04, 0, 0xF)
        await pw.frame(0x0B, 0, 0xF)
        progs, starts = [], []
        for t in range(4):
            p = ChipProgram(rng, 40 * t, t)
            w = p.words()
            progs.append(w)
            starts.append(40 * t)
            await pw.write_prog(w, 40 * t)
            await pw.frame(0x01, 40 * t + len(w), (24 << 11) | (40 * t))   # run-off guard: jmp base
            await pw.frame(0x0C, t, 40 * t)
        owners = {p: rng.randrange(4) for p in range(16) if rng.random() < 0.7}
        await pw.own_pins(owners)
        for t in range(4):
            if rng.random() < 0.5:
                await pw.mbx_send(t, rng.getrandbits(16))
        nwords = [40 * t + i for t in range(4) for i in range(len(progs[t]))]
        await pw.run(rng.choice([0xF, 0xF, 0xF, rng.randrange(1, 16)]))
        await chaos_host(pw, rng, nwords, 20)
        await ClockCycles(dut.clk, 1500)
    stop[0] = True
    return pw


@cocotb.test(**skip_gl)
async def test_random_chip_against_model(dut):
    """Random programs that use every CSR, random input pins and random host traffic,
    in the RTL and in the model: the pin traces and the final state must be identical."""
    seed = int(os.environ.get("PWSIM_SEED", "20260101"))
    iters = int(os.environ.get("PWSIM_ITERS", "3"))
    pw = await random_chip(dut, seed, iters)
    counts = {}
    with counting(counts):
        await check(dut, "random chip seed %d" % seed, pw)
    dut._log.info("model activity in the random run: %s", sorted(counts.items()))
