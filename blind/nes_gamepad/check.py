"""NES gamepad on Pinwheel: the chip is the controller, the bench is the console. Decoded by sigrok `nes_gamepad` stacked on `spi`.

Firmware: firmware.pws (new, 35 words, thread 0). The console side (LATCH = P2, CLOCK = P3, real NES timing: 12 us latch pulse,
12 us clock period, 6 us high) is driven by this file. The pressed-button byte reaches DATA (P8) through the mailbox and the
firmware's shift register, nothing else. Expected values are computed here.

Run:  cd /srv/asic-comp/blind/nes_gamepad && SIGROK_PREFIX=/tmp/sigrok/root python3 check.py
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
from harness import Bench  # noqa: E402

LATCH, CLOCK, DATA = 2, 3, 8
RATE = 60_000_000            # real time at 60 MHz: 60 clocks per microsecond
US = 60
NAMES = ["A", "B", "Select", "Start", "North", "South", "West", "East"]   # bit 7 .. bit 0 of the pressed mask


def annotation(pressed):
    """What the sigrok nes_gamepad decoder prints for a given pressed-button mask (bit 7 = A ... bit 0 = East)."""
    raw = ~pressed & 0xFF                      # wire level: 0 = pressed
    if raw == 0xFF:
        return "No button is pressed"
    if raw == 0x00:
        return "Gamepad is not connected"
    return " + ".join(n for i, n in enumerate(NAMES) if pressed >> (7 - i) & 1)


b = Bench()
b.own_pins({0: 0})
b.load(0, open(os.path.join(HERE, "firmware.pws")).read(), {})
b.start(0b0001)
b.set_pin(LATCH, 0)
b.set_pin(CLOCK, 0)
b.run(400)

seen = []                                     # (what the console model read on its own, per poll)


def poll(nclk=8):
    """One console poll: latch pulse, then nclk clock pulses. The console model also reads DATA itself at every rising CLOCK edge
    (before the edge, as the real console does) and returns those bits; that is a second check beside sigrok."""
    b.set_pin(LATCH, 1)
    b.run(12 * US)
    b.set_pin(LATCH, 0)
    b.run(6 * US)
    bits = []
    for _ in range(nclk):
        bits.append(b.out(DATA))               # sample DATA just before the rising clock edge
        b.set_pin(CLOCK, 1)
        b.run(6 * US)
        b.set_pin(CLOCK, 0)
        b.run(6 * US)
    b.run(20 * US)
    return bits


def to_byte(bits):
    v = 0
    for x in bits[:8]:
        v = v << 1 | x
    return v


# (pressed mask sent through the mailbox or None = leave as is, number of clocks in the poll)
script = [
    (0x00, 8),        # nothing pressed
    (0x80, 8),        # A
    (0x30, 8),        # Select + Start
    (None, 8),        # no new word: the pad keeps the old state, Select + Start again
    (0x5A, 8),        # B + Start + Down + West
    (0xFF, 8),        # every button: the decoder calls this 'not connected'
    (0x01, 8),        # East only
    (0xA5, 16),       # sixteen clocks: the second byte must read 0xFF (the register is fed with ones)
    (0x00, 8),
]
state = 0
expected = []
for word, n in script:
    if word is not None:
        b.send(0, word)
        b.run(100)
        state = word
    bits = poll(n)
    wire = to_byte(bits)
    assert wire == (~state & 0xFF), f"console model read {wire:02X}, expected {~state & 0xFF:02X} for pressed {state:02X}"
    if n > 8:
        assert all(x == 1 for x in bits[8:]), f"bits after the eighth must be 1, got {bits[8:]}"
    expected.append(annotation(state))
    if n > 8:
        expected.append(annotation(0x00))      # second byte, all ones
    seen.append(wire)

# an aborted poll: only 3 clocks, then the next latch pulse reloads; the decoder sees no byte for it, the next poll is complete
b.send(0, 0x42)
b.run(100)
poll(3)
bits = poll(8)
assert to_byte(bits) == (~0x42 & 0xFF), "after an aborted poll the next poll must still read the new state"
expected.append(annotation(0x42))

lines = b.decode([("ui", CLOCK), ("uio", 0), ("ui", LATCH)],
                 "spi:clk=0:miso=1:cs=2:cs_polarity=active-low:cpol=0:cpha=0:wordsize=8,nes_gamepad",
                 "nes_gamepad", RATE, start=300)
got = [l.split(": ", 1)[1] for l in lines]
print("sigrok decoded:")
for g in got:
    print("  ", g)
assert got == expected, f"expected {expected}, sigrok decoded {got}"
print("PASS: %d polls, %d decoder annotations, console-model bits agree" % (len(script) + 2, len(got)))
