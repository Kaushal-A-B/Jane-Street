#!/usr/bin/env python3
"""Miller (modified Miller, ISO 14443-2 type A reader-to-card, 106 kbit/s) check.

New firmware.pws line-codes bit strings from the data memory on P0.  sigrok's `miller` decoder (independent code, default options: 106000
baud, falling edge) must decode every frame exactly: start of communication, the bits, end of communication.

    cd blind/miller && SIGROK_PREFIX=/tmp/sigrok/root python3 check.py

Frames (ISO 14443-3 type A, built here by the host, the firmware only line-codes bits): REQA (7-bit short frame), WUPA, a SELECT with
odd parity per byte and CRC_A, HLTA, and a frame of all-zero and all-one bytes.  Expected values are computed here from the payload bytes.
The decoder's quirk (read from pd.py): the first edge is taken as a '0' (the start of communication Z) and the end is a '0' followed by
idle, so for a frame of data bits d the decoder reports  0 + d + 0  (annotated; the binary output packs them LSB first).
Timing: one tick = a quarter of a bit; 141.51 clocks per tick = 566.04 clocks per bit = exactly 106 kbit/s on the 60 MHz clock.
"""
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
os.environ.setdefault("SIGROK_PREFIX", "/tmp/sigrok/root")
from harness import Bench, step_defs  # noqa: E402
import sigrok_util  # noqa: E402

TICK = 141.51                    # clocks per quarter bit
BIT = 4 * TICK                   # 566.04 clocks = 1/106000 s at 60 MHz
RATE = 60_000_000


# ---------------------------------------------------------------- host side: ISO 14443-3 type A frames as bit strings (time order)
def crc_a(data):
    crc = 0x6363
    for b in data:
        b ^= crc & 0xFF
        b = (b ^ (b << 4)) & 0xFF
        crc = (crc >> 8) ^ (b << 8) ^ (b << 3) ^ (b >> 4)
        crc &= 0xFFFF
    return [crc & 0xFF, crc >> 8]


def std_frame(data):
    """bytes, LSB first, each followed by an odd parity bit"""
    bits = []
    for b in data:
        for k in range(8):
            bits.append((b >> k) & 1)
        bits.append(1 - (bin(b).count("1") & 1))
    return bits


def short_frame(v):
    return [(v >> k) & 1 for k in range(7)]


FRAMES = {
    "REQA 26 (7 bits)": short_frame(0x26),
    "WUPA 52 (7 bits)": short_frame(0x52),
    "SELECT 93 70 uid bcc crc": std_frame([0x93, 0x70, 0x88, 0x04, 0x6A, 0xF1, 0x88 ^ 0x04 ^ 0x6A ^ 0xF1] + crc_a([0x93, 0x70, 0x88, 0x04, 0x6A, 0xF1, 0x88 ^ 0x04 ^ 0x6A ^ 0xF1])),
    "HLTA 50 00 crc": std_frame([0x50, 0x00] + crc_a([0x50, 0x00])),
    "00 FF 00 FF 80 01": std_frame([0x00, 0xFF, 0x00, 0xFF, 0x80, 0x01]),
    "single bit 1": [1],
    "single bit 0": [0],
}
assert crc_a([0x50, 0x00]) == [0x57, 0xCD]          # the well-known HLTA frame 50 00 57 CD


def expect_bits(frame_bits):
    return [0] + list(frame_bits) + [0]            # what sigrok's miller reports: start 0, data, end 0


def bitstring(bits):                                # the decoder's annotation: a space after every 4 bits
    s = ""
    for i, v in enumerate(bits, 1):
        s += str(v)
        if i % 4 == 0:
            s += " "
    return s


def pack(bits):                                     # the decoder's binary output: LSB first
    v = sum(b << i for i, b in enumerate(bits))
    return v.to_bytes((len(bits) + 7) // 8, "little")


def words(bits):
    out = []
    for i in range(0, len(bits), 16):
        w = 0
        for k, bt in enumerate(bits[i:i + 16]):
            w |= bt << k
        out.append(w)
    return out


# ---------------------------------------------------------------- the chip
def run(frames, mutate=None):
    b = Bench()
    b.own_pins({0: 0})
    b.load(0, open(os.path.join(HERE, "firmware.pws")).read(), step_defs(TICK))
    b.start(0b0001)
    b.run(300)
    for i, bits in enumerate(frames):
        ws = words(bits)
        if mutate == "ram" and i == 2:
            ws[1] ^= 0x0010                          # one bit wrong in the data memory
        for k, w in enumerate(ws):                   # the payload reaches the pins through the data memory
            b.ram_write(k, w)
        b.send(0, len(bits))                         # and the frame starts on one mailbox word
        b.run(int((len(bits) + 4) * BIT) + 400)
        assert b.recv(0) == 0, "firmware did not report the end of the frame"
        b.run(int(12 * BIT))                         # frame guard time and idle for the decoder
    assert (b.stat() >> 4) & 0xF == 0, "late flag set"
    return b


def sigrok(b, spec_opts=""):
    start = b.t_start + 150
    ann_lines = b.decode([("uo", 0)], "miller" + spec_opts, "miller=bit:bitstring", rate=RATE)
    data = sigrok_util.samples(b, [("uo", 0)], start, None)
    with tempfile.NamedTemporaryFile(suffix=".bin", delete=False) as fh:
        fh.write(data)
        name = fh.name
    try:
        r = subprocess.run(["sigrok-cli", "-I", f"binary:numchannels=1:samplerate={RATE}", "-i", name, "-P", "miller" + spec_opts, "-B", "miller=raw"],
                           capture_output=True, env=sigrok_util._env(), timeout=300)
    finally:
        os.unlink(name)
    return ann_lines, r.stdout


def parse(ann_lines):
    """-> (list of per-bit annotations in order, list of bitstring annotations)"""
    bits, strings = [], []
    for ln in ann_lines:
        row, txt = ln.split(": ", 1)
        txt = txt.strip()
        assert row.startswith("miller"), ln
        # sigrok-cli names both annotation rows alike; a per-bit annotation is one character, a bitstring has at least start + end + 1 bit
        (bits if len(txt) == 1 else strings).append(txt)
    return bits, strings


def check(b, frames, label):
    ann, raw = sigrok(b)
    bits, strings = parse(ann)
    assert "ERROR" not in bits, "decoder reported ERROR: " + str(bits)
    want = [expect_bits(f) for f in frames]
    assert bits == [str(v) for w in want for v in w], "per-bit annotations differ"
    assert strings == [bitstring(w).strip() for w in want], f"bitstrings differ:\n{strings}\n{[bitstring(w).strip() for w in want]}"
    print(f"{label}: {len(frames)} frames, {sum(len(w) for w in want)} bits decoded, bitstrings equal")
    return raw, want


def waveform_facts(b, frames):
    """Independent of sigrok: every level change sits on the quarter-bit grid; pauses are exactly one tick (141 or 142 clocks) wide."""
    last, t_last, widths, spacing = 1, None, set(), set()
    ev = [(rec[0], rec[2] & 1) for rec in b.trace if rec[0] >= b.t_start + 150]       # after the line has settled at its idle level
    prev_fall = None
    for c, v in ev:
        if v == last:
            continue
        if v == 0:
            if prev_fall is not None and c - prev_fall < 6 * BIT:
                spacing.add(round((c - prev_fall) / TICK))
            prev_fall = c
            t_last = c
        else:
            widths.add(c - t_last)
        last = v
    assert widths <= {141, 142}, f"pause widths {widths}"
    assert spacing <= {4, 6, 8}, f"falling-edge spacings in ticks {spacing}"     # 1.0, 1.5, 2.0 bits: the three intervals the decoder knows
    return widths, spacing


def main():
    names = list(FRAMES)
    frames = [FRAMES[n] for n in names]
    b = run(frames)
    raw, want = check(b, frames, "run 1 (7 frames)")
    # binary output: concatenation of the packed messages
    exp_raw = b"".join(pack(w) for w in want)
    assert raw == exp_raw, f"binary output {raw.hex()} != {exp_raw.hex()}"
    print("binary output equal:", exp_raw.hex())
    w, s = waveform_facts(b, frames)
    print(f"waveform: pause widths {sorted(w)} clocks, falling-edge spacings {sorted(s)} ticks")
    # second run, different order / payloads (a different stream through the same firmware)
    f2 = [short_frame(0x7F), std_frame([0xE0, 0x80] + crc_a([0xE0, 0x80])), std_frame([0xFF] * 4), std_frame([0x00] * 4), std_frame([0x12, 0x34, 0x56, 0x78, 0x9A, 0xBC, 0xDE, 0xF0, 0x0F] * 3)]
    b2 = run(f2)
    check(b2, f2, "run 2 (5 frames, 16+ bit multi-word)")
    # negative controls: they must fail
    try:
        check(run(frames, mutate="ram"), frames, "neg")
    except AssertionError:
        print("negative control 1: one bit changed in the data memory is detected")
    else:
        raise SystemExit("negative control 1 FAILED: wrong data accepted")
    ann, _ = sigrok(b)
    bits, strings = parse(ann)
    wrong = [list(f) for f in frames]
    wrong[3][5] ^= 1
    assert strings != [bitstring(expect_bits(w)).strip() for w in wrong]
    print("negative control 2: a wrong expectation differs from what sigrok decoded")
    # edge option 'either' and the wrong baud rate must not give the same answer (the decoder really reads the timing)
    ann_bad, _ = sigrok(b, ":baudrate=212000")
    assert parse(ann_bad)[1] != strings
    print("negative control 3: decoding at the wrong baud rate does not give the same bits")
    print(f"PASS: {len(frames) + len(f2)} Miller frames line-coded by the firmware from data memory, decoded exactly by sigrok `miller`")


if __name__ == "__main__":
    main()
