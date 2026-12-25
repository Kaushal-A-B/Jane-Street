#!/usr/bin/env python3
"""Read a sigrok session file (.sr, a zip archive with a `metadata` text file and `logic-1-N` sample chunks) without sigrok.

    read_sr(path) -> dict(samplerate=Hz, probes={name: index}, samples=[int per sample, bit k is probe k+1])
    runs(samples, bit) -> [(level, length_in_samples)]
    write_sr(path, samplerate, channels)   one 0/1 list per channel, written as a session file that sigrok-cli reads
"""
import configparser
import io
import re
import sys
import zipfile


def _rate(text):
    m = re.fullmatch(r"\s*([\d.]+)\s*([kMG]?)Hz\s*", text, re.I)
    if not m:
        return int(text)
    return int(float(m.group(1)) * {"": 1, "k": 1e3, "m": 1e6, "g": 1e9}[m.group(2).lower()])


def read_sr(path):
    z = zipfile.ZipFile(path)
    cp = configparser.ConfigParser(strict=False)
    cp.read_string(z.read("metadata").decode())
    dev = cp["device 1"]
    unit = int(dev.get("unitsize", (int(dev["total probes"]) + 7) // 8))
    probes = {}
    for k, v in dev.items():
        m = re.fullmatch(r"probe(\d+)", k)
        if m:
            probes[v.split("\n")[0].strip()] = int(m.group(1)) - 1
    chunks = sorted((n for n in z.namelist() if n.startswith("logic-1")), key=lambda n: int(n.rsplit("-", 1)[1]) if n.rsplit("-", 1)[1].isdigit() else 0)
    raw = b"".join(z.read(n) for n in chunks)
    import numpy as np
    n = len(raw) // unit
    a = np.frombuffer(raw[:n * unit], dtype=np.uint8).reshape(n, unit)
    samples = np.zeros(n, dtype=np.uint32)
    for b in range(unit):
        samples |= a[:, b].astype(np.uint32) << (8 * b)
    return {"samplerate": _rate(dev["samplerate"]), "probes": probes, "samples": samples}


def runs(samples, bits):
    """[(levels, length)]: one entry per stretch over which none of the probes in `bits` (a bit number or a list of them) changes;
    levels is the tuple of their values."""
    import numpy as np
    if isinstance(bits, int):
        bits = [bits]
    v = np.zeros(len(samples), dtype=np.uint32)
    for k, b in enumerate(bits):
        v |= ((samples >> b) & 1).astype(np.uint32) << k
    change = np.flatnonzero(v[1:] != v[:-1]) + 1
    starts = np.concatenate(([0], change))
    lens = np.diff(np.concatenate((starts, [len(v)])))
    return [(int(v[a]) if len(bits) > 1 else int(v[a]) & 1, int(n)) for a, n in zip(starts, lens)]


def write_sr(path, samplerate, channels):
    n = max(len(c) for c in channels)
    raw = bytearray()
    for i in range(n):
        v = 0
        for k, c in enumerate(channels):
            v |= (c[i] if i < len(c) else c[-1]) << k
        raw += v.to_bytes((len(channels) + 7) // 8, "little")
    meta = "[global]\nsigrok version=0.5.3\n\n[device 1]\ncapturefile=logic-1\ntotal probes=%d\nsamplerate=%d Hz\ntotal analog=0\n" % (len(channels), samplerate)
    for k in range(len(channels)):
        meta += "probe%d=D%d\n" % (k + 1, k)
    meta += "unitsize=%d\n" % ((len(channels) + 7) // 8)
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("version", "2")
        z.writestr("metadata", meta)
        z.writestr("logic-1-1", bytes(raw))


if __name__ == "__main__":
    for p in sys.argv[1:]:
        d = read_sr(p)
        print(p, "rate", d["samplerate"], "samples", len(d["samples"]), "probes", d["probes"],
              {name: len(runs(d["samples"], b)) for name, b in d["probes"].items()})
