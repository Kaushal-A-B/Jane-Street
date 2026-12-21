"""DSI (the Digital Serial Interface lighting bus that sigrok's `dsi` decoder reads, NOT MIPI DSI): firmware.pws sends
backward frames (start bit + 8 data bits) and forward frames (start bit + 16 data bits), Manchester coded, on P1.
sigrok's dsi decoder must return exactly the bits and (for 9-bit frames) the data byte and level that were handed to the
firmware through the mailbox.

    cd /srv/asic-comp/blind/dsi && SIGROK_PREFIX=/tmp/sigrok/root python3 check.py            (scaled: 400 clocks per half bit)
    ... python3 check.py --realtime      (the real rate on the 60 MHz demo clock: 833 us half bit = ~49932 clocks; slow)
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
os.environ.setdefault("SIGROK_PREFIX", "/tmp/sigrok/root")
from harness import Bench, step_defs  # noqa: E402

DECODER = os.path.join(os.environ["SIGROK_PREFIX"], "usr/share/libsigrokdecode/decoders/dsi/pd.py")

# (data bits, value): backward frames (8) and forward frames (16); extremes, single bits, mixed patterns
FRAMES = [
    (8, 0xA5), (8, 0x3C), (8, 0xFF), (8, 0x00), (8, 0x01), (8, 0x80),
    (16, 0x1234), (16, 0xFFFF), (16, 0x8001), (16, 0xA55A),
    (8, 0x7E),                                  # a backward frame after forward ones
]


def rate_for(tick):
    """Decoder sample rate such that its half bit, int(rate * 0.0016667 / 2), is exactly `tick` samples."""
    r = int(tick / 0.00083335)
    while int(r * 0.0016667 / 2) < tick:
        r += 1
    assert int(r * 0.0016667 / 2) == tick
    return r


def run(frames, tick):
    b = Bench()
    b.own_pins({0: 0})
    src = open(os.path.join(HERE, "firmware.pws")).read()
    b.load(0, src, step_defs(tick))
    b.start(0b0001)
    b.run(300)
    for n, v in frames:
        b.send(0, n)                              # number of data bits
        b.send(0, v)                              # the data
        b.run((2 * (n + 1) + 10) * tick + 400)     # frame, then idle (the decoder needs a quiet tail to see the stop bit)
    return b


def parse(lines):
    """-> list of frames from the decoder's annotations: each has the raw bits (start bit first), and for a 9-bit frame the
    Data and Level texts. The decoder prints every bit, then 'Startbit' twice (fields and raw rows), then Data and Level."""
    frames, bits, cur = [], [], None
    for ln in lines:
        txt = ln.split(": ", 1)[1].strip()
        if txt in ("0", "1"):
            if cur is not None:
                frames.append(cur)
                cur = None
            bits.append(int(txt))
        elif txt.startswith("Startbit"):
            if cur is None:
                cur = {"bits": bits, "data": None, "level": None}
                bits = []
        elif txt.startswith("Data:"):
            cur["data"] = int(txt.split(":")[1], 16)
        elif txt.startswith("Level:"):
            cur["level"] = txt.split(":")[1].strip()
    if cur is not None:
        frames.append(cur)
    assert not bits, f"stray bits without a frame end: {bits}"
    return frames


def main():
    realtime = "--realtime" in sys.argv
    frames = [(8, 0xA5), (16, 0x1234)] if realtime else FRAMES
    tick = 49932 if realtime else 400
    # the decoder's own text: this is the lighting protocol, one wire, 1666.7 us per bit (not MIPI DSI)
    pd = open(DECODER).read()
    assert "Digital Serial Interface (DSI) lighting protocol" in pd and "0.0016667" in pd
    rate = rate_for(tick)
    b = run(frames, tick)
    lines = b.decode([("uo", 1)], "dsi:polarity=active-low", "dsi=bits:raw:fields", rate=rate)
    got = parse(lines)
    if "-v" in sys.argv:
        print("\n".join(lines))
    assert len(got) == len(frames), f"expected {len(frames)} frames, sigrok decoded {len(got)}"
    for i, ((n, v), g) in enumerate(zip(frames, got)):
        want_bits = [0] + [(v >> (n - 1 - k)) & 1 for k in range(n)]      # start bit 0, then the data MSB first
        assert g["bits"] == want_bits, f"frame {i}: sigrok bits {g['bits']} != sent {want_bits}"
        if n == 8:                                                        # the decoder reports data and level for 9-bit frames only
            assert g["data"] == v, f"frame {i}: sigrok data {g['data']} != sent {v:#04x}"
            assert g["level"] == "%d%%" % (v / 2.55), f"frame {i}: level {g['level']}"
        else:
            assert g["data"] is None, f"frame {i}: the decoder reported data for a {n + 1}-bit frame"
        print(f"frame {i}: {n} data bits {v:#0{n // 4 + 2}x}  sigrok bits {''.join(map(str, g['bits']))}"
              + (f"  Data {g['data']:02X}  Level {g['level']}" if g["data"] is not None else "  (forward frame: bits only)"))
    # the pin itself: every pulse is one or two half bits long, to the clock; a trailing 0 bit's last half is stretched by up to
    # 16 clocks (the program's latency before it drives the idle level)
    edges, last = [], None
    for c, ui, uo, uio_in, uio_out, oe in b.trace:
        v = (uo >> 1) & 1
        if v != last:
            edges.append((c, v))
            last = v
    widths = [b2[0] - a[0] for a, b2 in zip(edges, edges[1:])]
    first = next(i for i, (c, v) in enumerate(edges) if c > b.t_start + 150)
    inframe = [w for w in widths[first:] if w < 8 * tick]                  # drop the idle gaps between frames
    assert min(inframe) >= tick - 1, f"a pulse shorter than a half bit: {min(inframe)} < {tick}"
    assert all(-1 <= w - tick <= 16 or abs(w - 2 * tick) <= 2 for w in inframe), f"pulse width not 1 or 2 half bits: {sorted(set(inframe))}"
    late = (b.stat() >> 4) & 0xF
    assert late == 0, f"late flag set: {late:04b}"
    print(f"half bit {tick} clocks, decoder rate {rate} Hz; pulses {min(inframe)}..{max(inframe)} clocks")
    print(f"PASS: {len(frames)} DSI frames ({sum(1 for n, _ in frames if n == 8)} backward, {sum(1 for n, _ in frames if n == 16)} forward) "
          f"decoded by sigrok dsi exactly as sent")


if __name__ == "__main__":
    main()
