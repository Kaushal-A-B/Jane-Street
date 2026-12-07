#!/usr/bin/env python3
"""Render the waveform dumps written by the tests (WAVES=dir make) as SVG timing diagrams.

Usage: waves.py DUMPDIR OUTDIR [CLOCK_HZ]
"""

import json
import os
import sys

ROW, LEFT, RIGHT, TOP = 34, 130, 20, 44


def nice_step(span):
    for step in (1, 2, 5):
        pass
    import math
    raw = span / 8
    mag = 10 ** math.floor(math.log10(raw))
    for m in (1, 2, 5, 10):
        if raw <= m * mag:
            return m * mag
    return 10 * mag


def render(d, clk_hz):
    w = 940
    t0, t1 = d["start"], d["end"]
    span = max(t1 - t0, 1)
    px = (w - LEFT - RIGHT) / span
    n = len(d["traces"])
    h = TOP + n * ROW + 40
    unit, scale = ("us", 1e6 / clk_hz) if span / clk_hz < 5e-3 else ("ms", 1e3 / clk_hz)
    step = nice_step(span * scale) / scale
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}" '
           f'font-family="Helvetica,Arial,sans-serif" font-size="12">',
           f'<rect width="{w}" height="{h}" fill="#ffffff"/>',
           f'<text x="10" y="20" font-size="14" font-weight="bold" fill="#1a1a1a">{d["title"]}</text>']
    k = 0
    while k * step <= span:
        x = LEFT + k * step * px
        out.append(f'<line x1="{x:.1f}" y1="{TOP - 6}" x2="{x:.1f}" y2="{TOP + n * ROW}" stroke="#e3e3e3"/>')
        out.append(f'<text x="{x:.1f}" y="{TOP + n * ROW + 16}" text-anchor="middle" fill="#555">'
                   f'{k * step * scale:g}</text>')
        k += 1
    out.append(f'<text x="{w - RIGHT}" y="{h - 8}" text-anchor="end" fill="#555">{unit} at '
               f'{clk_hz / 1e6:g} MHz</text>')
    if d.get("note"):
        out.append(f'<text x="10" y="{h - 8}" fill="#555">{d["note"]}</text>')
    for i, tr in enumerate(d["traces"]):
        y_hi, y_lo = TOP + i * ROW + 6, TOP + i * ROW + ROW - 8
        out.append(f'<text x="{LEFT - 8}" y="{(y_hi + y_lo) / 2 + 4:.1f}" text-anchor="end" fill="#1a1a1a">'
                   f'{tr["label"]}</text>')
        lv = tr["init"]
        x = LEFT
        pts = [f"{x:.1f},{y_hi if lv else y_lo}"]
        for c, v in tr["edges"]:
            x = LEFT + (c - t0) * px
            pts.append(f"{x:.1f},{y_hi if lv else y_lo}")
            pts.append(f"{x:.1f},{y_hi if v else y_lo}")
            lv = v
        pts.append(f"{w - RIGHT},{y_hi if lv else y_lo}")
        out.append(f'<polyline points="{" ".join(pts)}" fill="none" stroke="#0b6bcb" stroke-width="1.6"/>')
    out.append("</svg>")
    return "\n".join(out)


def main():
    src, dst = sys.argv[1], sys.argv[2]
    clk = float(sys.argv[3]) if len(sys.argv) > 3 else 35e6
    os.makedirs(dst, exist_ok=True)
    for name in sorted(os.listdir(src)):
        if name.endswith(".json"):
            with open(os.path.join(src, name)) as f:
                d = json.load(f)
            with open(os.path.join(dst, name[:-5] + ".svg"), "w") as f:
                f.write(render(d, clk))
            print("wrote", name[:-5] + ".svg")


if __name__ == "__main__":
    main()
