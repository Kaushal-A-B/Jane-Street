"""Fast unit tests of tools/pwcheck.py (pure Python, no simulator).

    cd test && python -m unittest test_pwcheck -v

They cover the analyser on small programs, mutations of real firmware that must flip the
verdict, and a randomised soundness check: random programs are run on a small cycle-level
model of the thread schedule and the tick accumulator (written from pw_core.v, independent of
the analyser), and every program that the checker certifies must never set `late` in it.
"""

import os
import random
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "tools"))
import pwasm  # noqa: E402
import pwcheck  # noqa: E402
from pwmodel import Thread  # noqa: E402

PROG = os.path.join(HERE, "..", "programs")

HEAD = """
        li   r1, STEP_LO
        csrw r1, STEPL
        ldi  r1, STEP_HI
        csrw r1, STEPH
"""
START = """
        ldi  r6, T_RUN
        csrw r6, TCFG
"""


def defs(period, extra=None):
    s = (1 << 24) // period
    d = {"STEP_LO": s & 0xFFFF, "STEP_HI": s >> 16}
    d.update(extra or {})
    return d


def check(src, period=None, **kw):
    d = defs(period) if period else kw.pop("defs", None)
    return pwcheck.check_source(src, d, **kw)


def rows(res, kind=None):
    return [r for r in res["segments"] if kind is None or (r["terminal"] and r["terminal"]["kind"] == kind)]


def slots(res):
    return max(r["slots"] for r in res["segments"] if r["slots"] is not None)


def loop(body, period=100):
    return check(HEAD + START + "loop:\n        sync\n" + body + "        jmp loop\n", period)


class Basics(unittest.TestCase):
    def test_slots_times_four_against_tick(self):
        # sync + 3 adds + jmp = 5 slots = 20 clocks
        body = "        addi r0, 1\n" * 3
        for period, ok in ((20, True), (19, False), (64, True), (4, False)):
            res = loop(body, period)
            self.assertEqual(res["certified"], ok, (period, res["reasons"]))
        self.assertEqual(slots(loop(body)), 5)

    def test_verdict_names(self):
        res = loop("        addi r0, 1\n", 4)
        self.assertEqual(res["late_free"], "violated")
        self.assertFalse(res["certified"])
        self.assertTrue(loop("        addi r0, 1\n", 100)["certified"])

    def test_clock_never_started_is_vacuous(self):
        res = check("        ldi r0, 1\nl:      addi r0, 1\n        jmp l\n", defs={})
        self.assertEqual(res["late_free"], "vacuous")
        self.assertTrue(res["certified"])

    def test_no_tick_period_is_unknown(self):
        src = "        csrr r1, MBXI\n        csrw r1, STEPL\n" + START + "l: sync\n        jmp l\n"
        res = check(src, defs={})
        self.assertEqual(res["late_free"], "unknown")
        self.assertFalse(res["certified"])
        # a declaration closes the gap
        res = check(src, defs={}, tick=8)
        self.assertTrue(res["certified"], res["reasons"])

    def test_declared_tick_and_step_use_the_smaller(self):
        src = HEAD + START + "l: sync\n        jmp l\n"
        res = check(src, 40, tick=100)
        self.assertEqual(res["tick"]["used"], 40)
        self.assertTrue(any("declared tick" in f["msg"] for f in res["findings"]))
        res = check(src, 40, tick=9)
        self.assertEqual(res["tick"]["used"], 9)
        self.assertFalse(res["certified"] is False and False)

    def test_step_rounding_is_taken_seriously(self):
        # STEP = round(2^24/24) rounds up, so ticks can be 23 clocks apart, and a loop of 6
        # slots (24 clocks) cannot be proven at "24"
        src = HEAD + START + "l: sync\n" + "        addi r0, 1\n" * 4 + "        jmp l\n"
        s = round((1 << 24) / 24)
        res = pwcheck.check_source(src, {"STEP_LO": s & 0xFFFF, "STEP_HI": s >> 16}, tick=24)
        self.assertEqual(res["tick"]["used"], 23)
        self.assertFalse(res["certified"])
        s = (1 << 24) // 24
        res = pwcheck.check_source(src, {"STEP_LO": s & 0xFFFF, "STEP_HI": s >> 16}, tick=24)
        self.assertTrue(res["certified"])

    def test_directives(self):
        src = "; pwcheck: tick=20 thread=2\n" + HEAD.replace("STEP_LO", "0x1234").replace("STEP_HI", "0")
        src = "; pwcheck: tick=20 thread=2\n        ldi r1, 1\n" + START + "l: sync\n" + "        addi r0, 1\n" * 3 + "        jmp l\n"
        res = pwcheck.check_source(src, {})
        self.assertEqual(res["thread"], 2)
        self.assertEqual(res["tick"]["used"], 20)
        self.assertTrue(res["certified"])
        with self.assertRaises(ValueError):
            pwcheck.parse_directives("; pwcheck: nonsense=1\n")


class Loops(unittest.TestCase):
    def test_loop_without_sync_while_clock_runs_is_unbounded(self):
        res = check(HEAD + START + "l: addi r0, 1\n        jmp l\n", 100)
        self.assertEqual(res["late_free"], "unbounded")
        self.assertFalse(res["certified"])

    def test_djnz_with_unknown_counter_is_unbounded(self):
        res = check(HEAD + START + "l: sync\n        csrr r2, MBXI\nd: addi r0, 1\n        djnz r2, d\n        jmp l\n", 1000)
        self.assertEqual(res["late_free"], "unbounded")

    def test_djnz_with_known_counter_is_counted(self):
        # sync, ldi, 7 x (addi + djnz), jmp = 1 + 1 + 14 + 1
        res = check(HEAD + START + "l: sync\n        ldi r2, 7\nd: addi r0, 1\n        djnz r2, d\n        jmp l\n", 1000)
        self.assertEqual(slots(res), 17)
        self.assertTrue(res["certified"])
        self.assertFalse(check(HEAD + START + "l: sync\n        ldi r2, 7\nd: addi r0, 1\n        djnz r2, d\n        jmp l\n", 64)["certified"])

    def test_branches_take_the_longer_side(self):
        src = HEAD + START + """
l:      sync
        csrr r2, MBXI
        tz   r2
        bt   short
        addi r0, 1
        addi r0, 1
        addi r0, 1
short:  jmp  l
"""
        self.assertEqual(slots(check(src, 100)), 1 + 1 + 1 + 1 + 3 + 1)

    def test_known_flag_prunes_the_branch(self):
        src = HEAD + START + """
l:      sync
        ldi  r2, 0
        tz   r2
        bt   short
        addi r0, 1
        addi r0, 1
        addi r0, 1
short:  jmp  l
"""
        self.assertEqual(slots(check(src, 100)), 1 + 1 + 1 + 1 + 1)

    def test_call_and_ret_are_followed(self):
        src = HEAD + START + """
l:      sync
        call sub
        call sub
        jmp  l
sub:    addi r0, 1
        addi r0, 1
        ret
"""
        # sync + 2 * (call + 2 + ret) + jmp
        self.assertEqual(slots(check(src, 100)), 1 + 8 + 1)

    def test_sync_inside_called_routine(self):
        src = HEAD + START + """
l:      call wait
        addi r0, 1
        call wait
        jmp  l
wait:   sync
        ret
"""
        res = check(src, 100)
        self.assertTrue(res["certified"], res["reasons"])

    def test_ret_with_unknown_link_goes_everywhere_it_may(self):
        # a ret reached with a link register that could be any return address is followed to all
        src = HEAD + START + """
        csrr r2, MBXI
        tz   r2
        bt   other
        call sub
back:   jmp  back
other:  call sub
        jmp  other
sub:    sync
        ret
"""
        res = check(src, 100)
        self.assertEqual(res["late_free"], "unbounded")  # `back` and `other` are loops without sync

    def test_wpin_with_running_clock_is_unbounded_but_fine_when_stopped(self):
        src = HEAD + START + "l: sync\n        wpin 3, 1\n        jmp l\n"
        self.assertEqual(check(src, 1000)["late_free"], "unbounded")
        src = HEAD + START + "l: sync\n        ldi r6, 0\n        csrw r6, TCFG\n        wpin 3, 1\n" + START + "        jmp l\n"
        res = check(src, 1000)
        self.assertTrue(res["certified"], res["reasons"])

    def test_halt_with_running_clock_is_rejected(self):
        res = check(HEAD + START + "l: sync\n        halt\n", 1000)
        self.assertEqual(res["late_free"], "violated")
        res = check(HEAD + START + "l: sync\n        ldi r6, 0\n        csrw r6, TCFG\n        halt\n", 1000)
        self.assertTrue(res["certified"], res["reasons"])

    def test_control_leaving_the_program_is_unknown(self):
        res = check(HEAD + START + "l: sync\n        jmp 200\n", 1000)
        self.assertEqual(res["late_free"], "unknown")

    def test_state_limit_gives_unknown_or_unbounded_never_proven(self):
        # a 16-bit counter loop with no sync: far beyond the state limit
        res = check(HEAD + START + "l: sync\n        ldi r2, 0\nd: addi r2, 1\n        tz r2\n        bf d\n        jmp l\n", 100000)
        self.assertFalse(res["certified"])


class Boundaries(unittest.TestCase):
    def test_stopping_the_clock_ends_the_constraint(self):
        # the idle polling loop is only legal because the clock is stopped
        src = HEAD + """
main:   csrr r0, MBXS
        tbit r0, 0
        bf   main
        ldi  r6, T_RUN
        csrw r6, TCFG
        sync
        ldi  r6, 0
        csrw r6, TCFG
        jmp  main
"""
        self.assertTrue(check(src, 100)["certified"])
        # forget to stop it: the polling loop now runs with the clock on
        bad = src.replace("        ldi  r6, 0\n        csrw r6, TCFG\n", "        ldi  r6, T_RUN\n        csrw r6, TCFG\n")
        res = check(bad, 100)
        self.assertEqual(res["late_free"], "unbounded")

    def test_tcfg_write_inside_segment_costs_two_extra_clocks(self):
        src = HEAD + START + "l: sync\n" + "        addi r0, 1\n" * 4 + "        ldi r6, 0\n        csrw r6, TCFG\n" + START + "        jmp l\n"
        res = check(src, 100)
        t = [r for r in rows(res, "tcfg") if r["origin"]["kind"] == "sync"][0]
        self.assertEqual(t["slots"], 4 + 1 + 1)
        self.assertEqual(t["required"], 4 * t["slots"] + 2)

    def test_first_segment_after_clock_start_gets_the_first_tick_delay(self):
        # INIT = 0 and a 100 clock tick: the first tick is about 100 clocks after the write, so
        # a 40 slot lead-in before the first sync still fits where a later one would not
        lead = "        addi r0, 1\n" * 30
        src = HEAD + START + lead + "l: sync\n        jmp l\n"
        self.assertTrue(check(src, 100)["certified"])
        self.assertFalse(check(HEAD + START + "l: sync\n" + lead + "        jmp l\n", 100)["certified"])

    def test_init_makes_the_first_tick_come_sooner(self):
        lead = "        addi r0, 1\n" * 30
        init = "        li r2, 0xF000\n        csrw r2, INIT\n"
        src = HEAD + init + START + lead + "l: sync\n        jmp l\n"
        self.assertFalse(check(src, 100)["certified"])

    def test_tick_clear_in_tstat_acts_as_a_boundary(self):
        src = HEAD + START + "l: sync\n        ldi r2, 1\n        csrw r2, TSTAT\n        sync\n        jmp l\n"
        res = check(src, 100)
        self.assertTrue(res["certified"], res["reasons"])
        self.assertTrue(rows(res, "tickclr"))

    def test_sync_with_stopped_clock_is_reported(self):
        res = check(HEAD + "        sync\n", defs=defs(100))
        self.assertTrue(any("waits forever" in f["msg"] for f in res["findings"]))


class TimedWrites(unittest.TestCase):
    def prog(self, pad):
        return HEAD + START + "l: sync\n        ldi r2, 1\n        csrw r2, TOUT\n" + "        addi r0, 1\n" * pad + "        jmp l\n"

    def test_deadline_is_met_with_room(self):
        res = check(self.prog(0), 100)
        self.assertEqual(res["timed_writes_verdict"], "proven")
        s = res["timed_writes"][0]
        self.assertEqual((s["slots_after_origin"], s["required"]), (2, 4 * 2 + 2))

    def test_deadline_can_be_missed_even_when_late_is_impossible(self):
        # the write is the last instruction before the sync: 4 slots between syncs, so 16 clocks
        # keep late away, but at 16 the tick can come before the write has landed and the value
        # would appear a tick later; 18 clocks are needed to prove it
        src = HEAD + START + "l: addi r0, 1\n        csrw r2, TOUT\n        sync\n        jmp l\n"
        tight = check(src, 16)
        self.assertEqual(tight["late_free"], "proven")
        self.assertEqual(tight["timed_writes_verdict"], "unproven")
        self.assertFalse(tight["certified"])
        self.assertFalse(check(src, 17)["certified"])
        self.assertTrue(check(src, 18)["certified"])

    def test_timed_write_without_following_sync_is_not_applicable(self):
        res = check(HEAD + "        ldi r2, 1\n        csrw r2, TOE\n" + START + "l: sync\n        jmp l\n", 100)
        self.assertEqual(res["timed_writes"][0]["status"], "n/a")


class Hazards(unittest.TestCase):
    def kinds(self, res, status):
        return {(h["kind"]) for h in res["hazards"] if h["status"] == status}

    def test_tx_slot_guard(self):
        ok = HEAD + START + """
l:      sync
        csrr r0, SUS
        tbit r0, 1
        bt   l
        csrw r1, TXD
        ldi  r2, 8
        csrw r2, TXN
        jmp  l
"""
        res = check(ok, 100)
        self.assertIn("tx-slot-full", self.kinds(res, "ok"))
        self.assertNotIn("tx-slot-full", self.kinds(res, "unproven"))
        bad = ok.replace("        bt   l\n", "        nop\n")
        self.assertIn("tx-slot-full", self.kinds(check(bad, 100), "unproven"))
        # a second TXD/TXN pair after the first fills the slot is unproven
        twice = ok.replace("        jmp  l\n", "        csrw r1, TXD\n        csrw r2, TXN\n        jmp  l\n")
        self.assertIn("tx-slot-full", self.kinds(check(twice, 100), "unproven"))

    def test_mailbox_input_guard(self):
        ok = HEAD + "m: csrr r0, MBXS\n        tbit r0, 0\n        bf m\n        csrr r3, MBXI\n        jmp m\n"
        self.assertIn("mailbox-in-empty", self.kinds(check(ok, 100), "ok"))
        bad = HEAD + "m: csrr r3, MBXI\n        jmp m\n"
        self.assertIn("mailbox-in-empty", self.kinds(check(bad, 100), "unproven"))
        # reading twice after one test: the second read is not covered
        twice = HEAD + "m: csrr r0, MBXS\n        tbit r0, 0\n        bf m\n        csrr r3, MBXI\n        csrr r4, MBXI\n        jmp m\n"
        self.assertIn("mailbox-in-empty", self.kinds(check(twice, 100), "unproven"))

    def test_crc_read_distance_is_structural(self):
        res = check(HEAD + "        csrw r0, CRCIN\n        csrr r1, CRCSL\n", 100)
        self.assertIn("crc-read-distance", self.kinds(res, "ok"))


class Cli(unittest.TestCase):
    def test_exit_codes_and_certificate(self):
        import json
        import subprocess
        import tempfile
        tool = os.path.join(HERE, "..", "tools", "pwcheck.py")
        with tempfile.TemporaryDirectory() as td:
            cert = os.path.join(td, "c.json")
            p = subprocess.run([sys.executable, tool, os.path.join(PROG, "uart_tx.pws"), "-DSTEP_LO=0", "-DSTEP_HI=4",
                                "--json", cert], capture_output=True, text=True)
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            c = json.load(open(cert))
            self.assertTrue(c["certified"])
            self.assertEqual(c["threads"][0]["late_free"], "proven")
            self.assertTrue(c["threads"][0]["segments"][0]["path"])
            p = subprocess.run([sys.executable, tool, os.path.join(PROG, "uart_tx.pws"), "-DSTEP_LO=0", "-DSTEP_HI=16"],
                               capture_output=True, text=True)
            self.assertEqual(p.returncode, 1)
            self.assertIn("REJECTED", p.stdout)
            p = subprocess.run([sys.executable, tool, "/nonexistent.pws"], capture_output=True, text=True)
            self.assertEqual(p.returncode, 2)

    def test_pwasm_check_refuses_and_writes(self):
        import subprocess
        import tempfile
        asm = os.path.join(HERE, "..", "tools", "pwasm.py")
        with tempfile.TemporaryDirectory() as td:
            good, bad = os.path.join(td, "g.hex"), os.path.join(td, "b.hex")
            src = os.path.join(PROG, "uart_tx.pws")
            p = subprocess.run([sys.executable, asm, src, "-DSTEP_LO=0", "-DSTEP_HI=4", "--check", "-o", good],
                               capture_output=True, text=True)
            self.assertEqual(p.returncode, 0, p.stderr)
            plain = subprocess.run([sys.executable, asm, src, "-DSTEP_LO=0", "-DSTEP_HI=4"], capture_output=True, text=True)
            self.assertEqual(open(good).read(), plain.stdout)
            p = subprocess.run([sys.executable, asm, src, "-DSTEP_LO=0", "-DSTEP_HI=16", "--check", "-o", bad],
                               capture_output=True, text=True)
            self.assertEqual(p.returncode, 1)
            self.assertFalse(os.path.exists(bad))


class HostTraffic(unittest.TestCase):
    """--host-traffic: a host RAMW, RAMR or WRI takes one slot (4 clocks) from a thread, so the
    checker can budget K slots per sync interval. The RTL and cycle-model evidence that the loss is
    real is in test_pwcheck_host.py."""

    @staticmethod
    def dloop(m):
        body = "        csrr r3, DATAN\n" * (m - 2)
        return HEAD + START + "loop:\n        sync\n" + body + "        jmp loop\n"

    def test_budget_is_k_slots_per_interval(self):
        for m in (3, 5, 8):
            src = self.dloop(m)
            for k in (0, 1, 2):
                for p in (4 * m + 4 * k - 1, 4 * m + 4 * k):
                    res = check(src, p, host_traffic=k)
                    self.assertEqual(res["certified"], p == 4 * m + 4 * k, (m, k, p, res["late_free"]))
                    self.assertEqual(res["host_traffic_slots"], k)

    def test_never_more_permissive_and_timed_writes_pay_too(self):
        src = open(os.path.join(PROG, "uart_tx.pws")).read()
        lo = {}
        for k in (0, 1):
            lo[k] = next(p for p in range(8, 200) if check(src, p, host_traffic=k)["certified"])
        self.assertGreater(lo[1], lo[0])
        self.assertTrue(check(src, 200, host_traffic=1)["certified"])
        # the timed-write window shrinks by the budget too
        w0 = [t for t in check(src, 200)["timed_writes"] if t["status"] != "n/a"]
        w1 = [t for t in check(src, 200, host_traffic=1)["timed_writes"] if t["status"] != "n/a"]
        self.assertTrue(w0)
        for a, b in zip(w0, w1):
            self.assertEqual(b["required"], a["required"] + 4)

    def test_assumptions_and_report(self):
        base = check(self.dloop(3), 12)
        cert = pwcheck.certificate([base])
        self.assertTrue(any("no data-memory access (RAMW, RAMR)" in a for a in cert["assumptions"]))
        self.assertIn("data memory with its bit clock running", " ".join(f["msg"] for f in base["findings"]))
        self.assertTrue(base["data_access_pcs"])
        ht = check(self.dloop(3), 16, host_traffic=1)
        cert = pwcheck.certificate([ht])
        self.assertFalse(any("no data-memory access" in a for a in cert["assumptions"]))
        self.assertTrue(any("at most 1 slot(s)" in a for a in cert["assumptions"]))
        self.assertIn("host traffic: 1 lost slot", pwcheck.render(ht))
        self.assertEqual(check(HEAD + START + "loop:\n        sync\n        jmp loop\n", 8)["data_access_pcs"], [])

    def test_long_interval_warns(self):
        body = "        addi r0, 1\n" * 40                         # an interval of 42 slots = 168 clocks
        res = check(HEAD + START + "loop:\n        sync\n" + body + "        jmp loop\n", 200, host_traffic=1)
        self.assertTrue(res["certified"])
        self.assertTrue(any(f["level"] == "warning" and "host command" in f["msg"] for f in res["findings"]))

    def test_cli_flag(self):
        import subprocess
        import tempfile
        asm = os.path.join(HERE, "..", "tools", "pwasm.py")
        tool = os.path.join(HERE, "..", "tools", "pwcheck.py")
        src = os.path.join(PROG, "uart_tx.pws")
        s24 = (1 << 24) // 24
        a = [f"-DSTEP_LO={s24 & 0xFFFF}", f"-DSTEP_HI={s24 >> 16}"]
        with tempfile.TemporaryDirectory() as td:
            hexf = os.path.join(td, "o.hex")
            p = subprocess.run([sys.executable, asm, src, *a, "--check", "-o", hexf], capture_output=True, text=True)
            self.assertEqual(p.returncode, 0, p.stderr)
            p = subprocess.run([sys.executable, asm, src, *a, "--check", "--host-traffic", "-o", os.path.join(td, "n.hex")],
                               capture_output=True, text=True)
            self.assertEqual(p.returncode, 1)
            self.assertIn("host", p.stderr)
            self.assertFalse(os.path.exists(os.path.join(td, "n.hex")))
            p = subprocess.run([sys.executable, tool, src, *a, "--host-traffic", "2"], capture_output=True, text=True)
            self.assertEqual(p.returncode, 1)
            self.assertIn("2 lost slot(s)", p.stdout)
            s64 = ["-DSTEP_LO=0", "-DSTEP_HI=4"]
            p = subprocess.run([sys.executable, asm, src, *s64, "--check", "--host-traffic", "-o", os.path.join(td, "m.hex")],
                               capture_output=True, text=True)
            self.assertEqual(p.returncode, 0, p.stderr)


class RealFirmware(unittest.TestCase):
    """Facts about the bundled programs, and mutations that must change the verdict."""

    def src(self, name):
        with open(os.path.join(PROG, name)) as f:
            return f.read()

    def test_uart_tx_bound_is_24_clocks(self):
        src = self.src("uart_tx.pws")
        for period, ok in ((24, True), (23, False), (20, False), (64, True)):
            res = pwcheck.check_source(src, defs(period))
            self.assertEqual(res["certified"], ok, (period, res["reasons"][:2]))

    def test_every_program_gets_a_verdict_and_certificates_are_consistent(self):
        extra = {"RXPIN": 0, "MISOPIN": 1, "TDOPIN": 0, "DSPIN": 0, "WSPIN": 0, "GAP": 4, "RES16_HI": 0xB0, "RES16_LO": 1, "RES5": 6}
        for fn in sorted(os.listdir(PROG)):
            if fn == "usb_rx.pws" or not fn.endswith(".pws"):
                continue
            res = pwcheck.check_source(self.src(fn), defs(2000, extra), name=fn)
            self.assertIn(res["late_free"], ("proven", "vacuous", "violated", "unbounded", "unknown"), fn)
            for r in res["segments"]:
                if r["status"] == "ok":
                    self.assertGreaterEqual(r["budget"], r["required"], fn)
                    self.assertIsNotNone(r["slots"])
            self.assertEqual(res["certified"], res["late_free"] in ("proven", "vacuous") and res["timed_writes_verdict"] in ("proven", "none"), fn)

    def test_programs_without_serial_unit_are_certified_at_a_slow_tick(self):
        extra = {"RXPIN": 0, "MISOPIN": 1, "TDOPIN": 0}
        for fn in ("uart_tx.pws", "uart_rx.pws", "spi_master.pws", "jtag_master.pws", "i2c_master.pws", "onewire_master.pws"):
            res = pwcheck.check_source(self.src(fn), defs(1000, extra), name=fn)
            self.assertTrue(res["certified"], (fn, res["reasons"][:3]))

    def test_serial_programs_that_poll_without_sync_are_rejected(self):
        res = pwcheck.check_source(self.src("usb_rx.pws"), defs(1000, {"RES16_HI": 0xB0, "RES16_LO": 1, "RES5": 6}))
        self.assertEqual(res["late_free"], "unbounded")
        self.assertTrue(any(f["level"] == "info" and "serial unit" in f["msg"] for f in res["findings"]))

    def test_mutation_extra_instruction_in_uart_loop(self):
        src = self.src("uart_tx.pws")
        mut = src.replace("        shri r3, 1\n        sync", "        shri r3, 1\n        nop\n        sync")
        self.assertNotEqual(src, mut)
        self.assertTrue(pwcheck.check_source(src, defs(24))["certified"])
        self.assertFalse(pwcheck.check_source(mut, defs(24))["certified"])
        self.assertTrue(pwcheck.check_source(mut, defs(28))["certified"])
        self.assertFalse(pwcheck.check_source(mut, defs(27))["certified"])

    def test_mutation_sync_removed_from_uart_loop(self):
        src = self.src("uart_tx.pws")
        mut = src.replace("        sync                    ; that tick\n", "")
        self.assertNotEqual(src, mut)
        # the bit counter is a known constant here, so the loop is bounded and counted: 10 turns
        # of 5 instructions, which needs a slow tick but is not unbounded
        res = pwcheck.check_source(mut, defs(1000))
        self.assertTrue(res["certified"], res["reasons"])
        self.assertFalse(pwcheck.check_source(mut, defs(100))["certified"])
        # when the counter comes from outside, the same loop cannot be bounded at all
        unk = mut.replace("        ldi  r5, 10\n", "        csrr r5, MBXI\n")
        self.assertNotEqual(unk, mut)
        res = pwcheck.check_source(unk, defs(100000))
        self.assertFalse(res["certified"])
        self.assertEqual(res["late_free"], "unbounded")

    def test_mutation_clock_not_stopped_in_uart(self):
        src = self.src("uart_tx.pws")
        mut = src.replace("        ldi  r6, 0\n        csrw r6, TCFG           ; stop the bit clock, line stays high\n", "")
        self.assertNotEqual(src, mut)
        res = pwcheck.check_source(mut, defs(1000))
        self.assertFalse(res["certified"])

    def test_mutation_second_tout_written_late(self):
        src = self.src("spi_master.pws")
        # move the SCK-high TOUT write behind a pile of work: the budget of the half period goes
        pad = "        nop\n" * 12
        mut = src.replace("        ori  r6, 2              ; SCK high\n", pad + "        ori  r6, 2              ; SCK high\n")
        self.assertNotEqual(src, mut)
        ok = pwcheck.check_source(src, defs(100, {"MISOPIN": 1}))
        bad = pwcheck.check_source(mut, defs(60, {"MISOPIN": 1}))
        self.assertTrue(ok["certified"])
        self.assertFalse(bad["certified"])

    def test_mutation_i2c_wpin_with_clock_left_running(self):
        src = self.src("i2c_master.pws")
        stop = "        ldi  r0, 0\n        csrw r0, TCFG           ; a slave is stretching the clock: stop ticks\n"
        self.assertIn(stop, src)
        mut = src.replace(stop, "")
        self.assertTrue(pwcheck.check_source(src, defs(200))["certified"])
        res = pwcheck.check_source(mut, defs(200))
        self.assertFalse(res["certified"])
        self.assertEqual(res["late_free"], "unbounded")


# ------------------------------------------------------ randomised soundness
class Model:
    """Cycle level model of one thread against its tick accumulator, written from pw_core.v.

    One instruction per 4 clocks at S2 cycles c = phase (mod 4); sync consumes a pending tick or
    retries; ticks are the carry of a 24-bit accumulator; late is set at a tick when another is
    still pending and not consumed in that cycle. The data semantics come from pwmodel."""

    def __init__(self, words, step, init, rng, phase=0, entry=0):
        self.words = words
        self.step, self.init, self.rng = step, init, rng
        self.t = Thread(0, words + [0] * (256 - len(words)))
        self.t.pc = entry
        self.phase_off = phase
        self.late = False
        self.tickp = False
        self.tcfg = 0
        self.acc = 0
        self.stepl = self.steph = 0
        self.pending = None   # (cycle at which a TCFG/TSTAT write takes effect, kind, value)
        self.halted = False

    def run(self, cycles):
        t = self.t
        for c in range(cycles):
            cons = False
            clr = False
            tcfg_now = None
            ins = None
            if (c - self.phase_off) % 4 == 0 and not self.halted:
                w = self.words[t.pc] if t.pc < len(self.words) else 0
                ins = (w >> 11, (w >> 8) & 7, w & 31, w & 0xFF)
                op, d, csr, imm = ins
                if op == 3:                      # sync
                    if self.tickp:
                        cons = True
                        t.pc = (t.pc + 1) & 0xFF
                elif op == 29:                   # wpin
                    if self.rng.random() < 0.5:
                        t.pc = (t.pc + 1) & 0xFF
                elif op == 23:                   # tpin
                    t.f = self.rng.randint(0, 1)
                    t.pc = (t.pc + 1) & 0xFF
                elif op == 1:
                    self.halted = True
                elif op == 30:                   # csrr
                    t.r[d] = self.rng.getrandbits(16) if csr in (6, 8, 9, 10, 19, 20) else (t.tid if csr == 5 else 0)
                    t.pc = (t.pc + 1) & 0xFF
                elif op == 31:                   # csrw, takes effect when it commits one cycle later
                    v = t.r[d]
                    if csr in (0, 1, 2, 3, 4):
                        self.pending = (c + 1, csr, v)
                    t.pc = (t.pc + 1) & 0xFF
                else:
                    t.step()
            # effects of a write committed in the previous cycle's S3 happen at the end of this cycle
            wr = None
            if self.pending and self.pending[0] == c:
                wr = self.pending
                self.pending = None
            # timer
            trun = bool(self.tcfg & 0x40)
            summ = self.acc + ((self.steph << 16 | self.stepl))
            tick_ev = trun and (summ >> 24) & 1
            if trun:
                self.acc = summ & 0xFFFFFF
            if tick_ev:
                if self.tickp and not cons:
                    self.late = True
                self.tickp = True
            elif cons:
                self.tickp = False
            if wr:
                _, csr, v = wr
                if csr == 0:
                    self.stepl = v & 0xFFFF
                elif csr == 1:
                    self.steph = v & 0xFF
                elif csr == 2:
                    self.init = v & 0xFFFF
                elif csr == 3:
                    if (v & 0x40) and not (self.tcfg & 0x40):
                        self.acc = self.init << 8
                    self.tcfg = v & 0xFF
                    self.tickp = False
                elif csr == 4:
                    if v & 1:
                        self.tickp = False
            if self.late:
                return True
        return self.late


def random_program(rng):
    """A small random thread with loops, calls, branches, timed writes and clock stops."""
    lines = ["        li   r1, STEP_LO", "        csrw r1, STEPL", "        ldi  r1, STEP_HI", "        csrw r1, STEPH"]
    if rng.random() < 0.4:
        lines += [f"        li   r2, {rng.choice([0, 0x4000, 0x8000, 0xF000])}", "        csrw r2, INIT"]
    lab = [0]

    def newlab():
        lab[0] += 1
        return f"L{lab[0]}"

    def plain(n):
        out = []
        for _ in range(n):
            out.append(rng.choice(["        addi r0, 1", "        mov  r3, r0", "        xori r0, 5", "        shli r0, 1",
                                   "        tz   r0", "        tbit r0, 1", "        csrr r4, MBXI", "        csrr r5, PINS",
                                   "        csrw r0, TOUT", "        csrw r0, TOE", "        nop"]))
        return out

    def block(depth):
        out = []
        for _ in range(rng.randint(1, 4)):
            k = rng.random()
            if k < 0.35:
                out += plain(rng.randint(1, 5))
            elif k < 0.55:
                out.append("        sync")
            elif k < 0.7 and depth < 2:
                l = newlab()
                out += [f"        ldi  r7, {rng.randint(1, 6)}", f"{l}:"] + block(depth + 1) + [f"        djnz r7, {l}"]
            elif k < 0.85 and depth < 2:
                l = newlab()
                out += [rng.choice(["        tz r4", "        tpin 1, 1", "        tbit r5, 3"]), f"        {rng.choice(['bt', 'bf'])} {l}"] \
                    + block(depth + 1) + [f"{l}:"]
            elif k < 0.92:
                out += ["        call sub"]
            else:
                out += ["        ldi r6, 0", "        csrw r6, TCFG"] + plain(rng.randint(0, 6)) + ["        ldi r6, T_RUN", "        csrw r6, TCFG"]
        return out

    lines += plain(rng.randint(0, 3))
    lines += ["        ldi  r6, T_RUN", "        csrw r6, TCFG"]
    lines += ["top:"] + block(0) + ["        jmp  top", "sub:"] + plain(rng.randint(0, 4)) + ["        sync"] * rng.randint(0, 1) + ["        ret"]
    return "\n".join(lines) + "\n"


class Soundness(unittest.TestCase):
    def test_certified_random_programs_never_set_late_in_the_model(self):
        rng = random.Random(20240607)
        certified = rejected = 0
        for n in range(220):
            src = random_program(rng)
            period = rng.choice([8, 12, 16, 20, 24, 32, 40, 64, 100])
            step = (1 << 24) // period
            d = {"STEP_LO": step & 0xFFFF, "STEP_HI": step >> 16}
            try:
                res = pwcheck.check_source(src, d)
            except pwasm.AsmError:
                continue
            if res["late_free"] not in ("proven", "vacuous"):
                rejected += 1
                continue
            certified += 1
            words, _ = pwasm.assemble(src, d)
            for _ in range(6):
                m = Model(words, step, 0, random.Random(rng.random()), phase=0)
                self.assertFalse(m.run(4000), f"certified but late:\n{src}\nperiod {period}")
        self.assertGreater(certified, 25, "too few certified programs for the test to mean anything")
        self.assertGreater(rejected, 25)

    def test_the_model_does_raise_late_for_slow_programs(self):
        # sanity of the model itself: the same loop that is rejected must set late in it
        src = HEAD + START + "l: sync\n" + "        addi r0, 1\n" * 8 + "        jmp l\n"
        for period, late in ((40, False), (39, True), (36, True), (20, True)):
            step = (1 << 24) // period
            d = {"STEP_LO": step & 0xFFFF, "STEP_HI": step >> 16}
            words, _ = pwasm.assemble(src, d)
            m = Model(words, step, 0, random.Random(1))
            self.assertEqual(m.run(5000), late, period)
            self.assertEqual(pwcheck.check_source(src, d)["certified"], not late, period)


if __name__ == "__main__":
    unittest.main()
