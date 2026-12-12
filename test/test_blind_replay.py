"""Replay a run of the blind-test bench on the RTL and compare the output pins with the model's, clock by clock.

The blind-test agents wrote their firmware against the cycle-exact Python model. This test takes what the model run did to the chip
(the host frames, and every change of the input pins) from a file written by blind/harness.py (BLIND_DUMP=prefix), plays exactly that
into the RTL simulation, and requires the RTL's output pins (uo_out except MISO, uio_out, uio_oe) to equal the model's at every clock.
Usage: BLIND_DUMP_FILE=/tmp/blinddump/qi.1.json make COCOTB_TEST_MODULES=test_blind_replay"""

import json
import os

import cocotb
from cocotb.triggers import RisingEdge

from pwtb import Pw


@cocotb.test(skip=not os.environ.get("BLIND_DUMP_FILE"))
async def test_blind_run_matches_on_the_rtl(dut):
    d = json.load(open(os.environ["BLIND_DUMP_FILE"]))
    pw = Pw(dut)
    await pw.start()

    async def inputs():
        for c, ui, uio in d["inputs"]:
            while pw.cycle < c:
                await RisingEdge(dut.clk)
            pw.set_ui(0, ui & 1)
            for b in range(1, 5):
                pw.set_ui(b, (ui >> b) & 1)
            pw.uio = uio
            dut.uio_in.value = uio

    cocotb.start_soon(inputs())
    for c, cmd, addr, wdata in d["frames"]:
        while pw.cycle < c:
            await RisingEdge(dut.clk)
        await pw.frame(cmd, addr, wdata)
    while pw.cycle < d["cycles"]:
        await RisingEdge(dut.clk)

    def levels(changes, n):
        out, k, cur = [], 0, (0, 0, 0)
        for cyc in range(1, n + 1):
            while k < len(changes) and changes[k][0] <= cyc:
                cur = tuple(changes[k][1:])
                k += 1
            out.append(cur)
        return out
    n = d["cycles"]
    model = levels([(c, uo & 0x7F, uio, oe) for c, uo, uio, oe in d["outputs"]], n)
    rtl = levels([(c, uo & 0x7F, uio, oe) for c, uo, uio, oe in pw.log], n)
    bad = [i + 1 for i in range(n) if model[i] != rtl[i]]
    assert not bad, f"{len(bad)} of {n} clocks differ, first at clock {bad[0]}: model {model[bad[0] - 1]} rtl {rtl[bad[0] - 1]}"
    dut._log.info("RTL and model agree at all %d clocks, %d output changes", n, len(d["outputs"]))
