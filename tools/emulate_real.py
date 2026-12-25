#!/usr/bin/env python3
"""The chip as the device, against the real host.

A public logic-analyser capture of a real I2C master reading a real device (here the EDID memory of a monitor, from the sigrok-dumps collection) holds
both sides of the conversation on one wire. This tool takes the master's side of it, plays it into the chip with the bus closed in the simulation
(the level the chip sees on SDA is the master's level AND NOT the chip pulling the line low), with the chip running programs/i2c_eeprom_slave.pws and the
data memory holding the device's bytes, and checks the chip answered the way the real device did:

  1. at every clock pulse of the recording that the slave owns (the acknowledge of an address or of a written byte, every data bit of a read) the chip
     pulls SDA low exactly when the recording's SDA is low there;
  2. at every other clock pulse the chip leaves the line alone;
  3. sigrok decodes the bus the simulation produced to exactly the annotations it gives for the recording.

The bytes the device serves come from the recording itself (the decoded data of the read), as one fills an emulator from a dump of the device. The point is
that the chip answers the real host's waveform, with its real timing and its repeated start, correctly and at the right times.

usage: emulate_real.py RECORDING.sr [--scl NAME --sda NAME] [--bin PATH/TO/emul] [--program programs/i2c_eeprom_slave.pws] [--keep DIR]
exit status 0 when all three hold. Needs numpy, sigrok-cli (SIGROK_PREFIX) and the emul binary (tools/gl_fast/build.sh with HARNESS=emul.cpp, for the RTL or the netlist).
"""
import argparse
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "test"))
import pwasm  # noqa: E402
import srfile  # noqa: E402

MIN_HALF_CLOCKS = 250        # the shortest half period of SCL in the simulation, in system clocks


def sigrok(path, spec="i2c:scl=D0:sda=D1", ann="i2c"):
    import sigrok_util as sr
    r = subprocess.run(["sigrok-cli", "-i", path, "-P", spec, "-A", ann], capture_output=True, text=True, env=sr._env(), timeout=600)
    if r.returncode:
        raise SystemExit("sigrok-cli failed: " + r.stderr.strip()[:300])
    return [l.split(": ", 1)[1] if ": " in l else l for l in r.stdout.splitlines() if l.strip()]


def parse_bus(scl, sda):
    """The I2C bus of the recording, bit by bit. Returns (bits, transactions) where each bit is a dict
    {rise: sample of the rising SCL edge, start: sample of the falling edge that opens the bit, end: sample of the falling edge that closes it,
     value: SDA at the rising edge, owner: 'slave' or 'master', byte: index within the transaction, pos: 0..8}."""
    n = len(scl)
    bits = []
    state = "idle"
    pos = 0
    byte = 0
    rw = None
    cur = None
    last_fall = 0
    i = 1
    while i < n:
        s0, s1 = scl[i - 1], scl[i]
        d0, d1 = sda[i - 1], sda[i]
        if s1 == 1 and s0 == 1 and d0 == 1 and d1 == 0:       # START (or repeated START)
            state = "byte"
            pos = 0
            byte = 0
            rw = None
            cur = None
        elif s1 == 1 and s0 == 1 and d0 == 0 and d1 == 1:     # STOP
            state = "idle"
            cur = None
        elif state == "byte":
            if s0 == 0 and s1 == 1:                             # rising edge: this bit's value
                cur = {"rise": i, "start": last_fall, "value": int(d1), "byte": byte, "pos": pos}
            elif s0 == 1 and s1 == 0:                           # falling edge
                if cur is not None:
                    cur["end"] = i
                    if byte == 0:
                        owner = "slave" if pos == 8 else "master"
                        if pos == 7:
                            rw = cur["value"]
                    elif rw == 1:
                        owner = "master" if pos == 8 else "slave"
                    else:
                        owner = "slave" if pos == 8 else "master"
                    cur["owner"] = owner
                    cur["rw"] = rw
                    bits.append(cur)
                    cur = None
                    pos += 1
                    if pos == 9:
                        pos = 0
                        byte += 1
                last_fall = i
        if s0 == 1 and s1 == 0:
            last_fall = i
        i += 1
    return bits


def parse_mdio(mdc, mdio, phyad):
    """The MDIO frames of the recording (clause 22). Returns (bits, regs): one dict per MDC rising edge that belongs to a frame for phyad
    ({rise, start (the rising edge before), end (= rise), value, owner}) and {register: value} of what the PHY returned in the read frames."""
    n = len(mdc)
    rises = [i for i in range(1, n) if mdc[i - 1] == 0 and mdc[i] == 1]
    val = [mdio[i] for i in rises]
    bits, regs = [], {}
    k = 1
    while k + 32 <= len(val):
        if val[k - 1] == 1 and val[k] == 0 and val[k + 1] == 1:       # ones, then 0 1: the start of a frame
            w = val[k:k + 32]
            op = w[2] * 2 + w[3]
            ph = int("".join(map(str, w[4:9])), 2)
            rg = int("".join(map(str, w[9:14])), 2)
            if ph == phyad:
                for j in range(32):
                    idx = k + j
                    slave = op == 2 and j >= 15            # read: the second bit of TA and the 16 data bits are the PHY's
                    bits.append({"rise": rises[idx], "start": rises[idx - 1], "end": rises[idx], "value": val[idx], "owner": "slave" if slave else "master", "byte": 0, "pos": j})
                if op == 2:
                    regs.setdefault(rg, int("".join(map(str, w[16:32])), 2))      # the first value seen is what the device held to begin with
            k += 32
        else:
            k += 1
    return bits, regs


def device_bytes(bits):
    """what the slave sent in the reads of the recording: {address: byte}, from the pointer set by the writes and the bytes read after them"""
    mem = {}
    ptr = 0
    groups = []                      # the bits of each transaction (from a START to the next one)
    for b in bits:
        if b["byte"] == 0 and b["pos"] == 0:
            groups.append([])
        if groups:
            groups[-1].append(b)
    for g in groups:
        by_byte = {}
        for b in g:
            by_byte.setdefault(b["byte"], []).append(b)
        rw = next((b["value"] for b in g if b["byte"] == 0 and b["pos"] == 7), None)
        if rw == 0 and len(by_byte.get(1, [])) >= 8:
            ptr = sum(b["value"] << (7 - b["pos"]) for b in by_byte[1][:8])
        if rw == 1:
            for k in sorted(by_byte):
                if k and len(by_byte[k]) >= 8:
                    mem[ptr & 255] = sum(b["value"] << (7 - b["pos"]) for b in by_byte[k][:8])
                    ptr += 1
    return mem


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("recording")
    ap.add_argument("--kind", choices=("i2c", "mdio"), default="i2c")
    ap.add_argument("--phyad", type=int, default=1, help="mdio: the PHY address the recording talks to (and programs/mdio_phy_slave.pws is built for)")
    ap.add_argument("--scl", help="the clock channel (default scl, or MDC)")
    ap.add_argument("--sda", help="the data channel (default sda, or MDIO)")
    ap.add_argument("--bin", default=os.path.join(HERE, "..", "gl", "vl", "emul_rtl", "replay"))
    ap.add_argument("--program")
    ap.add_argument("--keep")
    a = ap.parse_args()
    mdio = a.kind == "mdio"
    a.scl = a.scl or ("MDC" if mdio else "scl")
    a.sda = a.sda or ("MDIO" if mdio else "sda")
    a.program = a.program or os.path.join(HERE, "..", "programs", "mdio_phy_slave.pws" if mdio else "i2c_eeprom_slave.pws")
    d = srfile.read_sr(a.recording)
    scl = [(int(x) >> d["probes"][a.scl]) & 1 for x in d["samples"]]
    sda = [(int(x) >> d["probes"][a.sda]) & 1 for x in d["samples"]]
    if mdio:
        bits, mem = parse_mdio(scl, sda, a.phyad)
    else:
        bits = parse_bus(scl, sda)
        mem = device_bytes(bits)
    if not bits or not mem:
        raise SystemExit("no read of the device found in the recording")
    # time scale: clocks per sample, so that the shortest half period of SCL is at least MIN_HALF_CLOCKS
    runs = [n for _, n in srfile.runs(d["samples"], d["probes"][a.scl])]
    runs.sort()
    shortest = max(1, runs[len(runs) // 20])
    cps = -(-MIN_HALF_CLOCKS // shortest)
    work = a.keep or tempfile.mkdtemp(prefix="emul_")
    os.makedirs(work, exist_ok=True)
    # the program and its data
    words, _ = pwasm.assemble(open(a.program).read(), {"PHYAD": a.phyad} if mdio else {}, 0)
    frames = [(0x05, 0, 0), (0x05, 1, 0x000A)]                 # P8 and P9 belong to thread 2
    frames += [(0x01, i, w) for i, w in enumerate(words)]
    frames += [(0x0C, 2, 0)]                                    # thread 2 starts at 0
    frames += [(0x0F, 0, 0)] + [(0x0D, addr, mem.get(addr, 0)) for addr in range(256)]
    frames += [(0x03, 0, 0b0100)]
    t0 = 400 * len(frames) + 5000
    lines = ["M %d" % (1 if mdio else 0)]
    c = 0
    for cmd, addr, w in frames:
        lines.append("F %d %d %d %d" % (c, cmd, addr, w))
        c += 400
    # the master: the recording's SCL, and its SDA with the slave's turns released
    sda_m = list(sda)
    for b in bits:
        if b["owner"] == "slave":
            for k in range(b["start"], b["end"] + 1):
                if k < len(sda_m):
                    sda_m[k] = 1
    # one sample of the recording is cps clocks. When SCL and SDA change in the same sample the recording cannot say which came first; the bus is
    # specified so that SDA follows SCL's falling edge (data hold) and precedes its rising edge (setup), so that is the order used, SKEW clocks apart.
    SKEW = 10
    ev = []
    cur = (1, 1)
    for i in range(len(scl)):
        new = (scl[i], sda_m[i])
        if new == cur:
            continue
        t = t0 + i * cps
        if new[0] != cur[0] and new[1] != cur[1]:
            if new[0] == 0:      # SCL falls: SDA changes a little later
                ev += [(t, new[0], cur[1]), (t + SKEW, new[0], new[1])]
            else:                # SCL rises: SDA is already there
                ev += [(t - SKEW, cur[0], new[1]), (t, new[0], new[1])]
        else:
            ev.append((t, new[0], new[1]))
        cur = new
    for t, v_scl, v_sda in sorted(ev):
        lines.append("W %d %d %d" % (t, v_scl, v_sda))
    total = t0 + (len(scl) + 20) * cps
    lines.append("C %d" % total)
    scen = os.path.join(work, "scenario.txt")
    open(scen, "w").write("\n".join(lines) + "\n")
    outp = os.path.join(work, "bus.txt")
    subprocess.run([a.bin, scen, outp], check=True)
    # the bus as the simulation produced it, one value per sample of the recording, read OFF clocks after the sample starts (after the master's own
    # edges of that sample, before the chip can have reacted to them)
    OFF = 14
    ev = [tuple(int(x) for x in l.split()) for l in open(outp)]
    bus_scl, bus_sda, pull = [], [], []
    k = 0
    cur = (1, 1, 0)
    for i in range(len(scl)):
        tsamp = t0 + i * cps + OFF
        while k < len(ev) and ev[k][0] <= tsamp:
            cur = ev[k][1:]
            k += 1
        bus_scl.append(cur[0])
        bus_sda.append(cur[1])
        pull.append(cur[2])
    bad = []
    # 1 and 2: at the rising edge of each clock pulse the chip drives the line exactly when the recording says the device does (I2C: pulls it low for a 0, lets it
    # go for a 1; MDIO: drives it, with the level the PHY had), and never in the master's turns
    chk = 0
    for b in bits:
        r = b["rise"]
        if mdio:
            want = 1 if b["owner"] == "slave" else 0
        else:
            want = 1 if (b["owner"] == "slave" and b["value"] == 0) else 0
        got = pull[r]
        chk += 1
        if got != want:
            bad.append("bit %d of a frame or byte (%s, recording %d): chip drive %d, expected %d" % (b["pos"], b["owner"], b["value"], got, want))
        elif mdio and b["owner"] == "slave" and bus_sda[r] != b["value"]:
            bad.append("bit %d (slave): chip drove %d, the PHY drove %d" % (b["pos"], bus_sda[r], b["value"]))
    # 3: sigrok on the recording and on the simulated bus
    orig = os.path.join(work, "orig.sr")
    sim = os.path.join(work, "sim.sr")
    srfile.write_sr(orig, d["samplerate"], [scl, sda])
    srfile.write_sr(sim, d["samplerate"], [bus_scl, bus_sda])
    spec, ann = ("mdio:mdc=D0:mdio=D1", "mdio") if mdio else ("i2c:scl=D0:sda=D1", "i2c")
    want = sigrok(orig, spec, ann)
    got = sigrok(sim, spec, ann)
    print("recording %s: %d samples at %d Hz, %d clock pulses of the bus, %d %s of the device served, %d clocks per sample" % (os.path.basename(a.recording), len(scl), d["samplerate"], len(bits), len(mem), "registers" if mdio else "bytes", cps))
    print("  chip's answer at the %d clock pulses: %d differences" % (chk, len(bad)))
    for l in bad[:5]:
        print("   ", l)
    same = want == got
    print("  sigrok annotations: recording %d, simulated bus %d, %s" % (len(want), len(got), "IDENTICAL" if same else "DIFFERENT"))
    if not same:
        for x, y in zip(want, got):
            if x != y:
                print("   first difference:", x, "|", y)
                break
    ok = not bad and same and len(want) > 0
    print("  " + ("PASS" if ok else "FAIL"))
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
