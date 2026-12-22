"""AM230x / DHT22 / DHT11 sensor on the Pinwheel model (the chip is the sensor), decoded by sigrok's am230x decoder.

Firmware: new, firmware.pws (the chip answers a host start pulse with the response and the 40 data bits). The host MCU is a small
model in this file: it pulls the bus low for the start pulse, releases it, and the open-drain bus is the wired-AND of the host and
the chip's output enable (P8). The measured values (humidity word, temperature word) and a checksum error mask reach the pin through
the data memory (RAMW), the checksum is computed by the firmware. Expected sigrok text and the wire timing windows are computed here.

Reads in one run: four AM2302 values (positive, negative temperature, all zeros, 100 % / 80 C), a DHT11 value, an AM2302 read with
a deliberately wrong checksum, with different start pulse lengths. The whole capture is decoded twice, with device=am230x/rht and
with device=dht11, and each decode is compared annotation by annotation. The real rate is used: 60 MHz, 120 clocks per 2 us tick.

Run:  cd /srv/asic-comp/blind/am230x && SIGROK_PREFIX=/tmp/sigrok/root python3 check.py
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
from harness import Bench, step_defs  # noqa: E402

CLK = 60_000_000
US = CLK // 1_000_000                       # clocks per microsecond: real time at 60 MHz
TICK = 120                                  # clocks per 2 us tick

# (label, humidity word, temperature word, checksum error mask, host start pulse in us, device option that suits the data)
READS = [
    ("AM2302 65.2 %RH 35.1 C",        652,             351,                0x00, 1000, "am230x/rht"),
    ("AM2302 99.9 %RH -10.3 C",       999,             0x8000 | 103,       0x00, 2000, "am230x/rht"),
    ("AM2302 0.0 %RH 0.0 C",          0,               0,                  0x00, 1000, "am230x/rht"),
    ("AM2302 100.0 %RH 80.0 C",       1000,            800,                0x00, 3000, "am230x/rht"),
    ("DHT11 45 %RH 23 C",             45 << 8,         23 << 8,            0x00, 18000 // 6, "dht11"),
    ("AM2302 bad checksum",           403,             0x8000 | 5,         0x5A, 1000, "am230x/rht"),
]


# ---------------------------------------------------------------- expected values, computed here (not by the firmware)
def wire_bytes(rh, t, mask):
    b = [rh >> 8, rh & 255, t >> 8, t & 255]
    return b + [(sum(b) & 255) ^ mask]


def expected(reads, device):
    """The annotations the am230x decoder prints for the reads, as its source defines them (sigrok-cli -A am230x)."""
    out = []
    for (_, rh, t, mask, _, _) in reads:
        by = wire_bytes(rh, t, mask)
        out += ["Start", "Response"]
        for i, v in enumerate(by):
            for k in range(7, -1, -1):
                out.append("Bit: %d" % ((v >> k) & 1))
            out.append("Byte: %#04x" % v)
            if i == 1:
                h = by[0] if device == "dht11" else ((by[0] << 8) | by[1]) / 10
                out.append("Humidity: %.1f %%" % h)
            if i == 3:
                if device == "dht11":
                    tv = by[2]
                else:
                    tv = (((by[2] & 0x7F) << 8) | by[3]) / 10
                    if by[2] & 0x80:
                        tv = -tv
                out.append("Temperature: %.1f °C" % tv)
            if i == 4:
                out.append("Checksum: OK" if (sum(by[:4]) & 255) == by[4] else "Checksum: not OK")
        out.append("End")
    return out


# ---------------------------------------------------------------- the host MCU and the bus
class Bus:
    """Open-drain bus on P8: low when the host pulls it or the chip enables its output (POUT is 0). The pull-up is the 1."""

    def __init__(self):
        self.host_low_from = None
        self.host_low_to = None

    def __call__(self, b, cyc):
        host = 0 if (self.host_low_from is not None and self.host_low_from <= cyc < self.host_low_to) else 1
        chip = 0 if (b.oe(8) and not b.out(8)) else 1
        b.set_pin(8, host & chip)


def edges(b):
    """(cycle, level) of every change of the bus as the chip sees it."""
    out, last = [], None
    for rec in b.trace:
        lvl = rec[3] & 1
        if lvl != last:
            out.append((rec[0], lvl))
            last = lvl
    return out


def check_wire(b, reads, t0):
    """Datasheet-style windows on the measured pulse widths (microseconds), independent of the decoder's own windows."""
    ed = [e for e in edges(b) if e[0] > t0]
    i = 0
    for (label, rh, t, mask, start_us, _) in reads:
        # find the host start pulse: a low of start_us
        while not (ed[i][1] == 0 and (ed[i + 1][0] - ed[i][0]) // US >= 800):
            i += 1
        assert abs((ed[i + 1][0] - ed[i][0]) // US - start_us) <= 1, label
        j = i + 1                                 # rising edge: host released
        w = lambda k: (ed[k + 1][0] - ed[k][0]) / US     # width of the level that starts at edge k
        assert 20 <= w(j) <= 40, (label, "host release to sensor response", w(j))
        assert 75 <= w(j + 1) <= 85, (label, "response low", w(j + 1))
        assert 75 <= w(j + 2) <= 85, (label, "response high", w(j + 2))
        k = j + 3
        bits = []
        for n in range(40):
            assert 48 <= w(k) <= 55, (label, n, "bit low", w(k))
            hi = w(k + 1)
            if 22 <= hi <= 30:
                bits.append(0)
            elif 68 <= hi <= 75:
                bits.append(1)
            else:
                raise AssertionError((label, n, "bit high width out of the 0/1 windows", hi))
            k += 2
        assert 48 <= w(k) <= 55, (label, "end of transmission low", w(k))
        got = [sum(bits[8 * a + c] << (7 - c) for c in range(8)) for a in range(5)]
        assert got == wire_bytes(rh, t, mask), (label, got)
        i = k + 1


def main():
    b = Bench()
    b.own_pins({8: 0})
    step = step_defs(TICK)
    b.load(0, open(os.environ.get("AM230X_FIRMWARE", os.path.join(HERE, "firmware.pws"))).read(), step)
    b.start(0b0001)
    bus = Bus()
    b.set_pin(8, 1)
    b.run(600, device=bus)
    t0 = b.cycle
    for (label, rh, t, mask, start_us, _) in READS:
        b.ram_write(0, rh)                       # the measured values reach the firmware through the data memory
        b.ram_write(1, t)
        b.ram_write(2, mask)
        b.run(2000, device=bus)
        bus.host_low_from = b.cycle + 100
        bus.host_low_to = bus.host_low_from + start_us * US
        b.run(start_us * US + 100 + 6000 * US, device=bus)          # the longest answer takes under 5 ms
        assert b.stat() & 0x1 == 1, "thread 0 stopped"
    assert b.stat() & 0x10 == 0, "thread 0 reported late"     # STAT bit 4 = late[0]
    check_wire(b, READS, t0)
    print("wire timing within the datasheet windows for all %d reads" % len(READS))

    for device in ("am230x/rht", "dht11"):
        lines = b.decode([("bus", 0)], "am230x:device=%s" % device, "am230x", rate=CLK, start=t0)
        got = [l.split(": ", 1)[1] for l in lines]
        exp = expected(READS, device)
        assert got == exp, "device=%s\n got %s\n exp %s" % (device, got[:60], exp[:60])
        print("sigrok am230x device=%s: %d annotations identical to the expected ones" % (device, len(got)))
        for s in [l for l in got if l.startswith(("Humidity", "Temperature", "Checksum"))]:
            print("   ", s)
    # the decoder's own default (its value 'am230x' is not in its option list: see NOTES.md)
    lines = b.decode([("bus", 0)], "am230x", "am230x", rate=CLK, start=t0)
    assert [l.split(": ", 1)[1] for l in lines] == expected(READS, "am230x/rht")
    print("PASS")


if __name__ == "__main__":
    main()
