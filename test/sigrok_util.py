"""Decode the chip's pin waveforms with the sigrok protocol decoders.

sigrok is an independent, widely used implementation of the protocol decoders, written by other
people and not by us, so a program that passes here speaks the protocol as the rest of the world
understands it, not just as our own test models do.

The testbench records every change of the chip's boundary signals (Pw.trace). A channel is
(kind, bit[, invert]) and picks one signal as a logic analyser would see it:
    "ui"   an input pin driven by the testbench        (ui_in)
    "uo"   an output pin driven by the chip           (uo_out)
    "bus"  a bidirectional pin as the testbench resolved it (uio_in)
    "uio"  a bidirectional pin as the chip drives it   (uio_out)
    "one"  a channel tied high, for a decoder channel that the bus does not have
sigrok-cli is looked up on PATH. For a copy that was unpacked without root, point SIGROK_PREFIX at
the unpacked tree. REQUIRE_SIGROK=1 turns a missing sigrok-cli into a failure (CI sets it).
"""

import os
import shutil
import subprocess
import tempfile

CLOCK_HZ = 50_000_000  # the testbench clock: 20 ns


def _env():
    env = dict(os.environ)
    pre = os.environ.get("SIGROK_PREFIX")
    if pre:
        env["LD_LIBRARY_PATH"] = os.path.join(pre, "usr/lib/x86_64-linux-gnu") + ":" + env.get("LD_LIBRARY_PATH", "")
        env["SIGROKDECODE_DIR"] = os.path.join(pre, "usr/share/libsigrokdecode/decoders")
        env["PATH"] = os.path.join(pre, "usr/bin") + ":" + env["PATH"]
    return env


def available():
    return shutil.which("sigrok-cli", path=_env()["PATH"]) is not None


_IDX = {"ui": 1, "uo": 2, "bus": 3, "uio": 4}


def samples(pw, channels, start=0, end=None):
    """One sample per system clock, as many bytes as the channels need; bit k is channel k."""
    tr = pw.trace
    if end is None:
        end = pw.cycle
    width = (len(channels) + 7) // 8          # bytes per sample, little endian
    out = bytearray()
    cyc = start
    for i, rec in enumerate(tr):
        nxt = tr[i + 1][0] if i + 1 < len(tr) else end
        lo, hi = max(rec[0], start), min(nxt, end)
        if hi <= lo:
            continue
        v = 0
        for k, ch in enumerate(channels):
            kind, bit = ch[0], ch[1]
            b = 1 if kind == "one" else (rec[_IDX[kind]] >> bit) & 1
            if len(ch) > 2 and ch[2]:
                b ^= 1
            v |= b << k
        out += v.to_bytes(width, "little") * (hi - lo)
    return bytes(out)


def decode(pw, channels, spec, ann, start=0, end=None, rate=CLOCK_HZ, extra=b""):
    """Run sigrok-cli. spec is the -P string (the decoder chain, channels numbered from 0 in the
    order of `channels`), ann the -A string. Returns the output lines."""
    data = samples(pw, channels, start, end) + extra
    with tempfile.NamedTemporaryFile(suffix=".bin", delete=False) as f:
        f.write(data)
        name = f.name
    try:
        cmd = ["sigrok-cli", "-I", f"binary:numchannels={len(channels)}:samplerate={rate}", "-i", name,
               "-P", spec, "-A", ann]
        r = subprocess.run(cmd, capture_output=True, text=True, env=_env(), timeout=600)
    finally:
        os.unlink(name)
    if r.returncode:
        raise AssertionError(f"sigrok-cli failed: {r.stderr.strip()[:300]}")
    return [l.rstrip() for l in r.stdout.splitlines() if l.strip()]


def check(dut, pw, name, channels, spec, ann, expect=None, start=None, end=None, strip=None, rate=CLOCK_HZ, contains=None, extra=b""):
    """Decode and compare with the expected list of annotation texts (after the 'decoder-n: ' prefix).
    Missing sigrok-cli skips the check unless REQUIRE_SIGROK is set."""
    if not available():
        if os.environ.get("REQUIRE_SIGROK") == "1":
            raise AssertionError("sigrok-cli is required but not installed")
        dut._log.warning("sigrok-cli not found, skipping the %s decoder check", name)
        return None
    if start is None:
        start = getattr(pw, "t_run", 0) + 150  # after the program has set its pins to idle
    lines = decode(pw, channels, spec, ann, start, end, rate, extra)
    if expect is None and contains is None:
        if os.environ.get("SR_PROBE") != "1":
            raise AssertionError(f"sigrok {name}: the check has no expected output (SR_PROBE=1 prints what was decoded)")
        dut._log.warning("SIGROK-PROBE %s: %r", name, lines)
        return lines
    got = [l.split(": ", 1)[1] if ": " in l else l for l in lines]
    if strip:
        got = strip(got)
    if contains is not None:
        it = iter(got)
        missing = [c for c in contains if not any(c == g for g in it)]  # an ordered subsequence
        assert not missing, f"sigrok {name}: {missing[0]!r} not found (in order); decoded {got[:60]}"
        dut._log.info("sigrok %s decoder agrees (%d of %d annotations checked)", name, len(contains), len(got))
        return got
    assert got == expect, f"sigrok {name}: expected {expect}, decoded {got}"
    dut._log.info("sigrok %s decoder agrees (%d annotations)", name, len(got))
    return got
