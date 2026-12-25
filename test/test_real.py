"""Recordings of real devices, played into the chip.

The recordings are public logic-analyser captures of real remote controls, lighting controllers, weather sensors, an I2C monitor and so on, from
the sigrok-dumps collection (tools/fetch_real.sh downloads them into realdata/ and checks their sha256; nothing in them is ours).
For each one:
  1. one or more of its channels are cut to a window of at most 120 changes and put on a time scale the chip's bit clock can follow
     (one tick = m samples of the recording; m is the largest one for which sigrok decodes the coarser waveform exactly as it decodes
     the recording itself, so the coarsening is shown not to change what the protocol says);
  2. the window is played into the chip's input pins; capture.pws records every change into the data memory, tick by tick;
     the test requires the recording read back through the host link to equal the stimulus, run by run;
  3. replay.pws plays the recording back on output pins, and sigrok decodes what the chip drove. It must decode to exactly the
     frames sigrok decodes from the recording, and every edge must fall on the tick grid, run for run.
Neither program knows anything about the protocol. This tests that the chip takes in and puts out the waveform of a real device
faithfully enough that the protocol decoder cannot tell, at the speeds a bit clock of the chip can follow.
Missing data files skip their test. REAL_ONLY=name1,name2 runs only some.
"""

import os
import sys
import tempfile

import cocotb
from cocotb.triggers import ClockCycles

import sigrok_util as sr
from pwtb import Pw, step_defs, load_source

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tools"))
import srfile  # noqa: E402

GL = os.environ.get("GATES") == "yes"
ROOT = os.path.join(os.path.dirname(__file__), "..", "realdata")
TICK = 64                    # clocks per tick (the same as test_replay.py)
MAX_RUNS = 120               # entries of the window (the recorder holds 127)
MAX_TICKS = 12000            # per recording; MORE_TICKS names the exceptions
MORE_TICKS = {"nec_matsui_av": 30000}            # simulated ticks per recording

# (name, file, [channel names], decoder spec with the channels as D0, D1, ..., annotation class)
CASES = [
    ("nec_joyit", "ir/nec/joy-it_sbc-irc01/joy_it_sbc_irc01_enter_no_repeat.sr", ["IR"], "ir_nec:ir=D0:polarity=active-low", "ir_nec"),
    ("nec_ceiling", "ir/nec/extended/unknown_ceiling_light.sr", ["IR"], "ir_nec:ir=D0:polarity=active-low", "ir_nec"),
    ("nec_matsui_av", "ir/nec/hama_8in1/tv_matsui_0001/tv_matsui_0001_button_av_hold.sr", ["IR Toy IRRX"], "ir_nec:ir=D0:polarity=active-low", "ir_nec"),
    ("nec_matsui_volume", "ir/nec/hama_8in1/tv_matsui_0001/tv_matsui_0001_buttons_volumeupdown_hold.sr", ["IR Toy IRRX"], "ir_nec:ir=D0:polarity=active-low", "ir_nec"),
    ("rc5_philips_1", "ir/rc-5/hama_8in1/vcr_philips_0082_button1_hold.sr", ["IR Toy IRRX"], "ir_rc5:ir=D0:polarity=active-low", "ir_rc5"),
    ("rc5_philips_standby", "ir/rc-5/hama_8in1/vcr_philips_0082_button_standby_hold.sr", ["IR Toy IRRX"], "ir_rc5:ir=D0:polarity=active-low", "ir_rc5"),
    ("rc6_philips", "ir/rc-6/philips/philips_rc2143604_numbers.sr", ["IR"], "ir_rc6:ir=D0:polarity=active-low", "ir_rc6"),
    ("rc6_kathrein", "ir/rc-6/kathrein/kathrein_rc674_numbers.sr", ["IR"], "ir_rc6:ir=D0:polarity=active-low", "ir_rc6"),
    ("dali_rako", "dali/rako_rsrdali/rako_rsrdali_query_ballast.sr", ["D0"], "dali:dali=D0:polarity=active-low", "dali"),
    # Not run: the four ook/oregon recordings (a frame has 171 changes, the recorder holds 127 entries)
    ("onewire_owdir", "onewire/owfs/owdir.sr", ["0"], "onewire_link:owr=D0,onewire_network", "onewire_network"),
    ("onewire_ds18b20", "onewire/owfs/ds18b20.sr", ["0"], "onewire_link:owr=D0,onewire_network", "onewire_network"),
    ("onewire_ds28ea00", "onewire/owfs/ds28ea00.sr", ["0"], "onewire_link:owr=D0,onewire_network", "onewire_network"),
    ("mdio_lan8720a", "mdio/lan8720a/lan8720a_read_write_read.sr", ["MDC", "MDIO"], "mdio:mdc=D0:mdio=D1", "mdio"),
    ("i2c_edid_samsung", "i2c/edid/samsung_syncmaster203b.sr", ["scl", "sda"], "i2c:scl=D0:sda=D1", "i2c"),
    ("i2c_atsha204a", "i2c/crypto/microchip_atsha204a/atsha204a_snippet.sr", ["D0", "D1"], "i2c:scl=D0:sda=D1", "i2c"),
    ("ps2_keyboard", "ps2/keyboard/ps2_keyboard_asdfgh.sr", ["Clock", "Data"], "ps2:clk=D0:data=D1", "ps2"),
]


def _sigrok(path, spec, ann):
    import subprocess
    r = subprocess.run(["sigrok-cli", "-i", path, "-P", spec, "-A", ann], capture_output=True, text=True, env=sr._env(), timeout=300)
    if r.returncode:
        raise AssertionError(f"sigrok-cli failed: {r.stderr.strip()[:300]}")
    return [l.split(": ", 1)[1] if ": " in l else l for l in r.stdout.splitlines() if l.strip()]


def _expand(runs, nch):
    chans = [[] for _ in range(nch)]
    for lv, n in runs:
        for k in range(nch):
            chans[k] += [(lv >> k) & 1] * n
    return chans


def plan(case):
    """Window, time scale and the decoder's verdict for one recording. Returns (runs_in_ticks, m, fs, idle_levels, expected_annotations)."""
    name, file, chans, spec, ann = case
    d = srfile.read_sr(os.path.join(ROOT, file))
    bits = [d["probes"][c] for c in chans]
    allruns = srfile.runs(d["samples"], bits)
    # The window is as many whole runs as fit (MAX_RUNS), cut just before a long pause so that the last frame in it is complete,
    # and followed by that pause. The leading idle stretch is shortened so that the simulation stays short.
    med = sorted(n for _, n in allruns[1:MAX_RUNS])[len(allruns[1:MAX_RUNS]) // 2]
    cut = min(len(allruns) - 1, MAX_RUNS)
    for i in range(cut, 3, -1):
        if allruns[i][1] >= 6 * med:
            cut = i
            break
    window = allruns[:cut + 1] if cut < len(allruns) else allruns
    inner = [n for _, n in window[1:-1]] or [n for _, n in window]
    inner.sort()
    shortest = max(1, inner[len(inner) // 10])      # the 10th percentile: a one-sample glitch must not set the time scale
    idle_cap = 24 * med
    window = [(lv, min(n, idle_cap)) for lv, n in window]
    best = None
    tmp = tempfile.mkdtemp(prefix="real_")
    orig = os.path.join(tmp, "orig.sr")
    srfile.write_sr(orig, d["samplerate"], _expand(window, len(chans)))
    want = _sigrok(orig, spec, ann)
    for k in (4, 6, 8, 12, 16, 24, 32, 48, 64, 96, 128):
        m = max(1, shortest // k)
        q = [(lv, max(1, round(n / m))) for lv, n in window]
        if sum(n for _, n in q) > MORE_TICKS.get(name, MAX_TICKS):
            continue
        coarse = os.path.join(tmp, "coarse.sr")
        srfile.write_sr(coarse, max(1, round(d["samplerate"] / m)), _expand(q, len(chans)))
        got = _sigrok(coarse, spec, ann)
        if got == want and want:
            best = (q, m, d["samplerate"], want)
            break
    return best


def make_test(case):
    name, file, chans, spec, ann = case

    async def body(dut):
        if not os.path.exists(os.path.join(ROOT, file)):
            dut._log.warning("%s: realdata/%s is missing (tools/fetch_real.sh), skipped", name, file)
            return
        only = os.environ.get("REAL_ONLY")
        if only and name not in only.split(","):
            return
        if not sr.available():
            dut._log.warning("sigrok-cli not found, skipped")
            return
        best = plan(case)
        assert best, f"{name}: no time scale gives the same sigrok decoding for the window and the coarser waveform"
        runs, m, fs, want = best
        nch = len(chans)
        pw = Pw(dut)
        await pw.start()
        idle = runs[0][0]
        for k in range(nch):
            pw.set_ui(k, (idle >> k) & 1)
        await pw.own_pins({k: 2 for k in range(nch)})
        await pw.load_asm(1, load_source("capture.pws"), step_defs(TICK), base=0)
        await pw.load_asm(2, load_source("replay.pws"), step_defs(TICK), base=40)
        await pw.run(0b0010)
        await ClockCycles(dut.clk, 300)
        # The recorder stores an entry when the pins change. The first run is at the idle level, so it merges with the time before the stimulus
        # starts and is stored as entry 0 (its length there is not ours to compare); the runs after it are entries 1 ...; one more change at the
        # end closes the last run.
        n = len(runs)
        assert n <= 127
        await pw.mbx_send(1, n)
        await ClockCycles(dut.clk, 3 * TICK)
        for lv, ticks in runs:
            for k in range(nch):
                pw.set_ui(k, (lv >> k) & 1)
            await ClockCycles(dut.clk, ticks * TICK)
        for k in range(nch):          # one change more, so that the last run is recorded
            pw.set_ui(k, 1 - ((runs[-1][0] >> k) & 1))
        await ClockCycles(dut.clk, 2 * TICK)
        for k in range(nch):
            pw.set_ui(k, (idle >> k) & 1)
        got = await pw.mbx_recv(1, limit=3000)
        assert got == n, (got, n)
        words = [await pw.ram_read(a) for a in range(2 * n)]
        rec = [(words[2 * i], words[2 * i + 1]) for i in range(n)]
        mask = (1 << nch) - 1
        assert (rec[0][0] & mask) == runs[0][0], f"{name}: first entry has the wrong levels"
        for i, ((lv, cnt), (wlv, wcnt)) in enumerate(zip(rec[1:], runs[1:]), 1):
            assert (lv & mask) == wlv and cnt == wcnt, f"{name}: run {i}: recorded levels {lv & mask:#x} for {cnt} ticks, recording has {wlv:#x} for {wcnt}"
        # play it back and decode the pins
        await pw.run(0b0100)
        mark = pw.cycle
        await pw.mbx_send(2, n)
        await ClockCycles(dut.clk, sum(c for _, c in rec) * TICK + 20 * TICK)
        assert await pw.mbx_recv(2, limit=3000) == 0
        assert (await pw.stat()) & 0xF0 == 0, "late flag set"
        # every output edge falls on the tick grid, and the levels per run are the recorded ones
        t0 = mark
        edges = sorted({c for k in range(nch) for c, _ in pw.edges(k) if c > mark})
        assert all((b - a) % TICK == 0 for a, b in zip(edges, edges[1:])), f"{name}: replay edges are off the tick grid"
        rate = max(1, round(fs / m * TICK))
        chs = [("uo", k) for k in range(nch)]
        first = mark + 200            # after the player has set the first levels, which is within the first (long) run
        lines = sr.decode(pw, chs, spec, ann, start=first, end=pw.cycle, rate=rate)
        got_ann = [l.split(": ", 1)[1] if ": " in l else l for l in lines]
        assert got_ann == want, f"{name}: sigrok decodes the chip's replay differently from the recording\n recording: {want[:12]}\n chip:      {got_ann[:12]}"
        dut._log.info("%s: %d runs, %d ticks (1 tick = %d samples of %d Hz), %d sigrok annotations identical to the recording's", name, n, sum(c for _, c in runs), m, fs, len(want))

    body.__name__ = "test_real_" + name
    body.__qualname__ = body.__name__
    return cocotb.test(skip=GL, name="test_real_" + name)(body)


for _case in CASES:
    globals()["test_real_" + _case[0]] = make_test(_case)
