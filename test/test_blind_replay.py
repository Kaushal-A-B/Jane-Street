"""Replay a run of the blind-test bench on the RTL and compare the output pins with the model's, clock by clock.

The blind-test agents wrote their firmware against the cycle-exact Python model. This test takes what the model run did to the chip
(the host frames, and every change of the input pins) from a file written by blind/harness.py (BLIND_DUMP=prefix), plays exactly that
into the RTL simulation, and requires the RTL's output pins (uo_out except MISO, uio_out, uio_oe) to equal the model's at every clock.
Usage: BLIND_DUMP_FILE=/tmp/blinddump/qi.1.json make COCOTB_TEST_MODULES=test_blind_replay"""

import json
import os

import cocotb
from cocotb.triggers import RisingEdge, Timer

from pwtb import Pw


@cocotb.test(skip=not os.environ.get("BLIND_DUMP_FILE"))
async def test_blind_run_matches_on_the_rtl(dut):
    d = json.load(open(os.environ["BLIND_DUMP_FILE"]))
    pw = Pw(dut)
    await pw.start()

    async def until(c):
        # Pw._monitor, which counts the clocks, is another task woken by the same edge. Look at the count only after it has run
        # (1 ns later), or a frame that follows another one at once starts a clock late (that showed as a 1-clock offset
        # in the first I2C runs replayed).
        await Timer(1, unit="ns")
        while pw.cycle < c:
            await RisingEdge(dut.clk)
            await Timer(1, unit="ns")

    async def inputs():
        for c, ui, uio in d["inputs"]:
            await until(c)
            pw.set_ui(0, ui & 1)
            for b in range(1, 5):
                pw.set_ui(b, (ui >> b) & 1)
            pw.uio = uio
            dut.uio_in.value = uio

    cocotb.start_soon(inputs())
    for c, cmd, addr, wdata in d["frames"]:
        await until(c)
        await pw.frame(cmd, addr, wdata)
    await until(d["cycles"])

    def levels(changes, n):
        out, k, cur = [], 0, (0, 0, 0)
        for cyc in range(1, n + 1):
            while k < len(changes) and changes[k][0] <= cyc:
                cur = tuple(changes[k][1:])
                k += 1
            out.append(cur)
        return out
    n = d["cycles"]
    if os.environ.get("BLIND_RTL_OUT"):
        json.dump(pw.log, open(os.environ["BLIND_RTL_OUT"], "w"))
    model = levels([(c, uo & 0x7F, uio, oe) for c, uo, uio, oe in d["outputs"]], n)
    rtl = levels([(c, uo & 0x7F, uio, oe) for c, uo, uio, oe in pw.log], n)
    bad = [i + 1 for i in range(n) if model[i] != rtl[i]]
    if pw.xseen and any(pw.xseen.values()):
        dut._log.info("undefined (X or Z) output bits seen, as bit masks: %s", {k: hex(v) for k, v in pw.xseen.items() if v}); dut._log.info("undefined spans [first, last, bit mask]: %s", {k: v[:12] for k, v in getattr(pw, "xspans", {}).items()}); dut._log.info("first clocks with newly undefined bits: %s", {k: v[:6] for k, v in getattr(pw, "xfirst", {}).items()})
    # an output bit that reads X or Z at any clock (MISO excepted: it is undefined while the host is not reading) is a failure; the comparison
    # above reads it as 0, which must not be able to hide a difference
    # BLIND_X_ALLOW="uo_out=0x8" names output bits that may read X in this run (a bit that depends on a data-memory word the host never wrote:
    # the model reads such a word as 0, the gate-level memory model as X). It must be named, it is reported, and every other clock still has to agree.
    allow = {k: int(v, 0) for k, v in (kv.split("=") for kv in os.environ.get("BLIND_X_ALLOW", "").split(",") if kv)}
    undefined = {k: v & ~allow.get(k, 0) for k, v in pw.xseen.items() if v and not (k == "uo_out" and v == 0x80)}
    undefined = {k: v for k, v in undefined.items() if v}
    if undefined:
        dut._log.info("with the undefined bits read as 0, %d of %d clocks differ from the model%s", len(bad), n, f", first at {bad[0]}" if bad else "")
    assert not undefined, f"output bits read X or Z in the simulation: { {k: hex(v) for k, v in undefined.items()} }"
    assert not bad, f"{len(bad)} of {n} clocks differ, first at clock {bad[0]}: model {model[bad[0] - 1]} rtl {rtl[bad[0] - 1]}"
    dut._log.info("RTL and model agree at all %d clocks, %d output changes", n, len(d["outputs"]))
