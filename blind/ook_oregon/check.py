"""Oregon Scientific 433 MHz weather sensor frames on P0, decoded by sigrok's ook + ook_oregon stack.

Firmware: the existing programs/stream_tx.pws, unchanged (see NOTES.md). The host builds the whole waveform, one level per
tick (a tick is half a Manchester bit), packs it into 16-bit chunks in the data memory and starts the player with two mailbox
words (chunk count, bits in the last chunk). The chip knows nothing about Oregon Scientific; sigrok must read back what the
host meant: sensor type, channel, battery, temperature, humidity and a valid checksum.

The line is the demodulated data pin of a receiver (what the ook decoder sees), so no 433 MHz carrier is generated: the chip
cannot make RF, and the protocol as the decoder sees it is the data line.
"""
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
os.environ.setdefault("SIGROK_PREFIX", "/tmp/sigrok/root")
from harness import Bench, step_defs, ROOT  # noqa: E402
import sigrok_util  # noqa: E402

TICK = 400                      # clocks per half bit (scaled; real time at 60 MHz is 29297 clocks, see --realtime)
HALF_US = 1e6 / 2048            # 488.28 us: Oregon 1024 bit/s Manchester
RATE = round(TICK / (HALF_US * 1e-6))     # decoder samples per second that makes TICK clocks one half bit
IDLE = 8
GAP_TICKS = 40                  # quiet (high) ticks at the end of a frame: the ook decoder needs 5 quiet pulses to close a packet


# ---------------------------------------------------------------- the frame builder (host side)
def checksum(nibbles, v21):
    s = 0
    for n in nibbles:
        s += n
        if s > 255:
            s -= 255
    return s - 10 if v21 else s


def frame_nibbles(sensor_id, ch_nib, rolling, flags, temp_tenths, hum, kind, v21, bad_checksum=False):
    """The nibble list of one frame, in transmission order (each nibble goes out LSB first)."""
    t = abs(temp_tenths)
    n = [(sensor_id >> s) & 0xF for s in (12, 8, 4, 0)]
    n += [ch_nib, rolling >> 4, rolling & 0xF, flags]
    n += [t % 10, (t // 10) % 10, t // 100, 8 if temp_tenths < 0 else 0]
    if kind == "Temp_Hum":
        n += [hum % 10, hum // 10, 0]
    c = checksum(n, v21)
    if bad_checksum:
        c ^= 0x21
    return n + [c & 0xF, (c >> 4) & 0xF]


def levels(nibbles, v21):
    """One level per tick. The data line is active low (decoder option invert=yes): a 1 is low then high."""
    bits = [1] * 24                                   # preamble
    body = [0, 1, 0, 1] + [(x >> k) & 1 for x in nibbles for k in range(4)]     # sync nibble, then data
    if v21:                                           # v2.1: every bit is sent twice, as (not b, b); sync reads 10011001
        body = [y for b in body for y in (1 - b, b)]
    bits += body
    lv = []
    for b in bits:
        lv += [1 - b, b]
    # The line idles high between frames (the player leaves it at the last level). The ook decoder starts a packet at the
    # edge that ends the long idle, which is the first edge of the preamble.
    return lv + [1] * GAP_TICKS


def pack(lv):
    chunks = [sum(b << k for k, b in enumerate(lv[i:i + 16])) for i in range(0, len(lv), 16)]
    return chunks, len(lv) - 16 * (len(chunks) - 1)


# ---------------------------------------------------------------- what the decoder must say: see expected_lines() below


def run(frames, tick=TICK, rate=RATE):
    b = Bench()
    b.own_pins({0: 0})
    b.load(0, open(os.path.join(ROOT, "programs", "stream_tx.pws")).read(), step_defs(tick))
    b.start(0b0001)
    b.run(300)
    marks = []
    for f in frames:
        nib = frame_nibbles(f["id"], f["ch"], f["roll"], f["flags"], f["temp"], f.get("hum", 0), f["kind"], f["v21"],
                            f.get("bad", False))
        f["nibbles"] = nib
        chunks, last = pack(levels(nib, f["v21"]))
        assert len(chunks) < 200
        for k, w in enumerate(chunks):                # the payload goes to the data memory...
            b.ram_write(k, w)
        marks.append(b.cycle)
        b.send(0, len(chunks))                        # ...and the player starts on two mailbox words
        b.send(0, last)
        assert b.recv(0, limit=60000) == 0, "player did not finish"
        b.run(IDLE * tick)                             # line idles high between frames
    late = (b.stat() >> 4) & 0xF
    assert late == 0, "late flag set: a tick deadline was missed"
    return b, marks[0] - 50


def sigrok(b, start, rate, ann=None, binary=None):
    data = sigrok_util.samples(b, [("uo", 0)], start, None)
    with tempfile.NamedTemporaryFile(suffix=".bin", delete=False) as fh:
        fh.write(data)
        name = fh.name
    try:
        cmd = ["sigrok-cli", "-I", f"binary:numchannels=1:samplerate={rate}", "-i", name,
               "-P", "ook:invert=yes,ook_oregon"]
        cmd += ["-A", ann] if ann else ["-B", binary]
        r = subprocess.run(cmd, capture_output=True, text=True, env=sigrok_util._env(), timeout=600)
    finally:
        os.unlink(name)
    assert r.returncode == 0, r.stderr[:300]
    return r


FRAMES = [
    # Temp_Hum (THGN800), v3, negative temperature, battery low
    dict(id=0xF824, ch=1, roll=0xA5, flags=0x4, temp=-123, hum=45, kind="Temp_Hum", v21=False, name="THGN800,THGN801,THGR810"),
    # Temp only (THWR800), v3, warm
    dict(id=0xC844, ch=3, roll=0x5C, flags=0x0, temp=237, hum=0, kind="Temp", v21=False, name="THWR800"),
    # Temp_Hum (THGR328N), v2.1: doubled bits, channel is a bit mask (2 = channel 2), checksum minus 10
    dict(id=0xCC23, ch=2, roll=0x9E, flags=0x0, temp=50, hum=99, kind="Temp_Hum", v21=True, name="THGR328N"),
    # another v3 Temp_Hum, 0.0 degrees and humidity 0 (zero digits, '%g' formatting)
    dict(id=0xF824, ch=2, roll=0x00, flags=0x0, temp=0, hum=7, kind="Temp_Hum", v21=False, name="THGN800,THGN801,THGR810"),
]
BAD = dict(id=0xC844, ch=1, roll=0x11, flags=0x0, temp=211, hum=0, kind="Temp", v21=False, bad=True, name="THWR800")


def expected_lines(frames):
    out = []
    for f in frames:
        ver = "v2.1" if f["v21"] else "v3"
        nib = f["nibbles"]
        out += [f"Oregon {ver} Preamble", "Sync", f"SensorID: {f['id']:04x}", f"Ch: {f['ch']:x}",
                f"RollingCode: {f['roll']:02x}", f"Flags1: {f['flags']:x}"]
        out += [format(x, "x") for x in nib[8:]]
        out.append(f"{f['name']} - {f['kind']}")
        ch = f["ch"] if not f["v21"] else (f["ch"].bit_length())     # v2.1 channel nibble is a one-hot mask
        out.append(f"Ch {ch}")
        out.append("Batt Low" if f["flags"] & 4 else "Batt OK")
        t = abs(f["temp"]) / 10
        out.append(("-" if f["temp"] < 0 else "+") + ("%g" % t) + "℃")
        if f["kind"] == "Temp_Hum":
            out.append(f"Hum {f['hum']}%")
        n = len(nib) - 2
        s = sum(nib[:n])
        s = s - 10 if f["v21"] else s
        s = s if s <= 255 else s - 255
        rx = nib[n + 1] * 16 + nib[n]
        out.append(f"Checksum {'OK' if rx == s else 'BAD'} Calc {s:X} Rx {rx:02X} ")
    return out


def main(realtime=False):
    tick, rate = (29297, 60_000_000) if realtime else (TICK, RATE)
    frames = [dict(f) for f in (FRAMES[:1] if realtime else FRAMES + [BAD])]
    b, start = run(frames, tick, rate)
    r = sigrok(b, start, rate, "ook_oregon=field:l2:pre:syn")
    got = [l.split(": ", 1)[1] for l in r.stdout.splitlines() if l.strip()]
    exp = expected_lines(frames)
    assert got == exp, f"\nexpected {exp}\n     got {got}"
    # the decoder's own hex dump (binary output) holds every nibble that was sent, in order
    hx = sigrok(b, start, rate, binary="ook_oregon=data-hex").stdout
    for f in frames:
        want = 'Oregon %s "%s"' % ("v2.1" if f["v21"] else "v3", "".join(format(x, "x") for x in f["nibbles"]).upper())
        assert want in hx, f"{want!r} not in decoder hex dump {hx!r}"
    print("PASS: %d frames, %d annotations decoded exactly (%s)" % (len(frames), len(got),
          ", ".join(f"{f['name'].split(',')[0]}/{'v2.1' if f['v21'] else 'v3'}" for f in frames)))


if __name__ == "__main__":
    main("--realtime" in sys.argv)
