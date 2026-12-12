"""RC-6 check: firmware.pws makes the chip send mode-0 RC-6 frames on P0; sigrok's ir_rc6 decoder must
read back exactly the address, command, toggle bit and field that were handed to the firmware."""
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
os.environ.setdefault("SIGROK_PREFIX", "/tmp/sigrok/root")
from harness import Bench, step_defs  # noqa: E402

TICK = 400                       # clocks per 444 us half bit (scaled: real time at 60 MHz would be 26640)
RATE = 900_000                   # decoder samples per second: halfbit = int(RATE * 0.000889 / 2) = 400 samples


def frame_words(addr, cmd, field, toggle):
    return (addr << 8) | cmd, (field << 13) | (toggle << 12)


# (address, command, field, toggle): both toggle values, last bit 0 and 1, all-ones/all-zeros bytes
FRAMES = [
    (0x00, 0x0C, 0, 0),      # classic Philips TV, power
    (0x0F, 0xA5, 0, 1),
    (0xFF, 0x00, 0, 0),
    (0x5A, 0xFF, 0, 1),
    (0x3C, 0x81, 0, 0),
    (0x80, 0x01, 0, 1),
    (0x26, 0x5E, 6, 1),      # field 6 (mode 6A, address < 0x80: the decoder reads data as the remaining bits)
]


def run_frames(frames, tick=TICK):
    b = Bench()
    b.own_pins({0: 0})
    src = open(os.path.join(HERE, "firmware.pws")).read()
    b.load(0, src, step_defs(tick))
    b.start(0b0001)
    b.run(300)
    for (a, c, f, t) in frames:
        w1, w2 = frame_words(a, c, f, t)
        b.send(0, w1)
        b.send(0, w2)
        b.run(52 * tick + 20 * tick)          # frame, idle gap (decoder needs 6 half bits of quiet)
    late = (b.stat() >> 4) & 0xF
    return b, late


def decode(b, rate=RATE):
    lines = b.decode([("uo", 0)], "ir_rc6", "ir_rc6=sync:startbit:field:togglebit:address:command", rate=rate)
    return lines


def parse(lines):
    """-> list of dicts, one per frame, from the decoder's annotations (in time order).
    The decoder prints the header (sync, start, field, toggle) every time it has seen six bits, which can be
    more than once per frame, so a frame is complete when its Address and Data annotations arrive and takes
    field and toggle from the latest header before them."""
    frames, hdr, addr = [], {}, None
    for ln in lines:
        txt = ln.split(": ", 1)[1].strip()
        if txt.startswith("Synchronisation"):
            hdr, addr = {}, None
        elif txt.startswith("Field:"):
            hdr["field"] = int(txt.split(":")[1])
        elif txt.startswith("Toggle:"):
            hdr["toggle"] = int(txt.split(":")[1])
        elif txt.startswith("Address:"):
            addr = int(txt.split(":")[1], 16)
        elif txt.startswith("Data:"):
            frames.append(dict(address=addr, command=int(txt.split(":")[1], 16), **hdr))
    return frames


if __name__ == "__main__":
    if "--realtime" in sys.argv:
        # one frame at the true 444 us half bit on the 60 MHz demo clock (26640 clocks per tick); slow (~20 s)
        FRAMES = FRAMES[1:2]
        TICK, RATE = 26640, 60_000_000
    b, late = run_frames(FRAMES, TICK)
    lines = decode(b, RATE)
    got = parse(lines)
    if "-v" in sys.argv:
        print("\n".join(lines))
    for g in got:
        print("sigrok:", {k: (hex(v) if k in ("address", "command") else v) for k, v in g.items()})
    want = [dict(address=a, command=c, toggle=t, field=f) for (a, c, f, t) in FRAMES]
    assert len(got) == len(want), f"expected {len(want)} frames, sigrok decoded {len(got)}"
    for i, (g, w) in enumerate(zip(got, want)):
        assert g == w, f"frame {i}: sigrok {g} != sent {w}"
    assert late == 0, f"late flag set: {late:04b}"
    print(f"PASS: {len(want)} RC-6 frames decoded by sigrok ir_rc6 exactly as sent")
