#!/usr/bin/env python3
"""Account for every protocol decoder in sigrok: each one is either run on the chip (with a check that sigrok decodes it) or is a tool that
decodes nothing on a wire. Fails if a decoder has no entry, or if an entry points at something that is not in the repository.

    SIGROK_PREFIX=/tmp/sigrok/root tools/sigrok_accounting.py --check
    tools/sigrok_accounting.py --sigrok-dir /usr/share/libsigrokdecode/decoders --write docs/sigrok_accounting.md
"""
import argparse
import glob
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import draw_protocols as d  # noqa: E402

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")

# not protocols on a wire: they measure, filter or help other decoders
TOOLS = {
    "common": "shared helper code, no decoder of its own",
    "counter": "counts edges or time on a pin (a measurement)",
    "guess_bitrate": "estimates a bit rate from a capture (a measurement)",
    "jitter": "measures jitter between two edges (a measurement)",
    "timing": "measures the time between edges (a measurement)",
    "signature": "computes a signature of a capture (a measurement)",
    "i2cdemux": "splits one I2C stream by address (a filter on decoder output)",
    "i2cfilter": "keeps or drops I2C packets by address (a filter on decoder output)",
}


# decoders that are in the hand-written table but not decoded by their own sigrok decoder
PARTIAL = {"mlx90614": "checked at the I2C layer only: sigrok's own mlx90614 decoder is unfinished (`docs/decoders.md`)"}


_TOK = None


def spec_tokens():
    """Every decoder id that appears in a string literal of the tests (the specs handed to sigrok-cli look like "i2c,eeprom24xx:addr=..")."""
    global _TOK
    if _TOK is None:
        _TOK = set()
        for f in glob.glob(os.path.join(ROOT, "test", "*.py")):
            for m in re.finditer(r'"([^"\n]*)"|\'([^\'\n]*)\'', open(f).read()):
                _TOK.update(re.split(r"[,:]", m.group(1) if m.group(1) is not None else m.group(2)))
    return _TOK


# caveats of the blind runs that the table should show (see blind/RESULTS.md)
BLIND_NOTES = {
    "swim": "decoder needed a private patched copy", "amulet_ascii": "decoder needed a private patched copy", "avr_pdi": "decoder needed a private patched copy",
    "rfm12": "decoder needed a private patched copy", "qi": "avoids a header the decoder crashes on",
    "lpc": "decoder reads START one clock late: sigrok run uses a waveform that is not strict LPC, the strict one is checked by our own monitor",
    "miller": "decoder reports every frame as 0 d 0", "graycode": "decoder has no index input: the index pulse is checked on the pins only",
    "seven_segment": "decoder has no digit-select input: selects are checked on the pins only",
    "z80": "needs two external address latches, modelled in the check", "em4305": "firmware follows the decoder's timing windows, which disagree with the datasheet",
    "t55xx": "firmware follows the decoder's timing windows, which disagree with the datasheet",
    "usb_power_delivery": "host builds the message, the chip plays the bits", "arm_tpiu": "host builds the frames, the chip plays the bits",
    "arm_itm": "host builds the packets, the chip plays the bits", "arm_etmv3": "host builds the packets, the chip plays the bits",
}


def classify(ids):
    rows = []
    for i in ids:
        blind = os.path.join(ROOT, "blind", i)
        if i in TOOLS:
            rows.append((i, "tool", TOOLS[i], None))
        elif os.path.isfile(os.path.join(blind, "check.py")) and i in open(os.path.join(blind, "check.py")).read():
            batch = ("1" if i in d.BLIND_ONE else "2" if i in d.BLIND_TWO else "3 or 4" if i in d.BLIND_THREE else "5" if i in d.BLIND_FIVE else "?")
            rows.append((i, "blind", f"run by a separate agent (batch {batch}), `blind/{i}/`" + (f"; {BLIND_NOTES[i]}" if i in BLIND_NOTES else ""), batch))
        elif i in d.COVERED or i in d.FIRST_DRAW:
            if i in PARTIAL:
                rows.append((i, "table", PARTIAL[i], None))
            elif i in spec_tokens():
                rows.append((i, "table", "in the table of `docs/decoders.md`, decoded in `test/`", None))
            else:
                rows.append((i, "missing", "listed as covered but no test in test/ passes it to sigrok", None))
        else:
            rows.append((i, "missing", "no entry", None))
    return rows


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--sigrok-dir")
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--write")
    a = ap.parse_args()
    pre = os.environ.get("SIGROK_PREFIX", "")
    cands = [pre + "/usr/share/libsigrokdecode/decoders", pre + "/share/libsigrokdecode/decoders", "/usr/share/libsigrokdecode/decoders"]
    sd = a.sigrok_dir or next((c for c in cands if os.path.isdir(c)), None)
    if not sd:
        sys.exit("no sigrok decoders found: install sigrok-cli, or set SIGROK_PREFIX, or pass --sigrok-dir")
    installed = sorted(x for x in os.listdir(sd) if os.path.isdir(os.path.join(sd, x)))
    # the decoders of libsigrokdecode 0.5.3 (docs/sigrok_pool.txt plus `common`); a newer sigrok with extra decoders only warns
    pinned = set(l.strip() for l in open(os.path.join(ROOT, "docs", "sigrok_pool.txt")) if l.strip()) | {"common"}
    ids = [i for i in installed if i in pinned]
    for extra in sorted(set(installed) - pinned):
        print("WARNING: decoder not in libsigrokdecode 0.5.3, not counted:", extra)
    rows = classify(ids)
    bad = [r for r in rows if r[1] == "missing" or "MISSING" in r[2] or r[3] == "?"]
    n = {k: sum(1 for r in rows if r[1] == k) for k in ("table", "blind", "tool", "missing")}
    summary = (f"{len(ids)} decoders in sigrok: {n['table']} in the hand-written test table, {n['blind']} run blind by separate agents, "
               f"{n['tool']} are measurement or filter tools, {n['missing']} unaccounted for")
    print(summary)
    for r in bad:
        print("PROBLEM:", r[0], r[2])
    if a.write:
        with open(a.write, "w") as f:
            f.write("# Every sigrok decoder, accounted for\n\nGenerated by `tools/sigrok_accounting.py` (it fails if a decoder has no entry).\n\n"
                    + summary + ".\n\n| Decoder | How it is covered |\n|---|---|\n")
            for i, k, why, _ in rows:
                f.write(f"| {i} | {why} |\n")
    if a.check and bad:
        sys.exit(1)


if __name__ == "__main__":
    main()
