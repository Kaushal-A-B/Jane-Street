"""Morse code keying on P0, decoded by sigrok's `morse` decoder (no other decoder stacked).

Firmware: firmware.pws (new, thread 0). One bit-clock tick is one Morse unit. The firmware knows no letters: the host turns the text
into one mailbox word per character (elements + end marker; word 0 = word gap), see the header of the firmware. The message texts and
the Morse table are in this file; the expected decode is the text itself, computed here, never in the firmware.

Several runs: different messages, different unit lengths (the decoder's timeunit option is set to the real unit, and a run with a
wrong first guess shows its adaptation works on the chip's waveform). A mutation run shows the check fails when it should.

Run:  cd /srv/asic-comp/blind/morse && SIGROK_PREFIX=/tmp/sigrok/root python3 check.py
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
os.environ.setdefault("SIGROK_PREFIX", "/tmp/sigrok/root")
from harness import Bench, step_defs  # noqa: E402

# International Morse code (ITU-R M.1677-1), typed here from the recommendation, not copied from the decoder.
MORSE = {
    "a": ".-", "b": "-...", "c": "-.-.", "d": "-..", "e": ".", "f": "..-.", "g": "--.", "h": "....", "i": "..", "j": ".---",
    "k": "-.-", "l": ".-..", "m": "--", "n": "-.", "o": "---", "p": ".--.", "q": "--.-", "r": ".-.", "s": "...", "t": "-",
    "u": "..-", "v": "...-", "w": ".--", "x": "-..-", "y": "-.--", "z": "--..",
    "1": ".----", "2": "..---", "3": "...--", "4": "....-", "5": ".....", "6": "-....", "7": "--...", "8": "---..", "9": "----.",
    "0": "-----",
}


def chars_for(text):
    """(code, gap_before) per character of the text. A space is not a mailbox word: it becomes the gap flag of the next character."""
    out, gap = [], False
    for ch in text:
        if ch == " ":
            assert out and not gap, "a text may not start with a space or contain two"
            gap = True
            continue
        out.append((MORSE[ch], gap))
        gap = False
    return out


def words_for(text):
    """Mailbox words, one per character: element k is bit k (1 = dah), an end marker 1 above the last element, bit 7 = word gap first."""
    out = []
    for code, gap in chars_for(text):
        w = 1 << len(code)
        for k, e in enumerate(code):
            if e == "-":
                w |= 1 << k
        out.append(w | (0x80 if gap else 0))
    return out


def durations(text):
    """Units each character occupies on the wire (word gap first, elements with their gaps, 2 more for the letter gap)."""
    return [(4 if gap else 0) + sum(4 if e == "-" else 2 for e in code) + 2 for code, gap in chars_for(text)]


def expected_runs(text):
    """The waveform the ITU says, as (level, units) runs from the first dit on, ending with the last dah/dit (no trailing low)."""
    runs = []
    for code, gap in chars_for(text):
        if gap:
            runs.append((0, 7))
        elif runs:
            runs.append((0, 3))
        for i, e in enumerate(code):
            if i:
                runs.append((0, 1))
            runs.append((1, 3 if e == "-" else 1))
    return runs


def units_for(text):
    return sum(durations(text))


def run(text, unit_clk, guess=None, tail_units=12, verbose=True):
    """Key `text` with one unit = unit_clk clocks. Returns (letters, words) as sigrok decoded them."""
    b = Bench()
    b.own_pins({0: 0})
    b.load(0, open(os.path.join(HERE, "firmware.pws")).read(), step_defs(unit_clk))
    b.start(0b0001)
    b.run(300)
    t0 = b.cycle
    mbx, durs = words_for(text), durations(text)
    # The host link takes 400 clocks per frame, so the host cannot poll and send inside one character at a short unit. It sends by time
    # instead: the first word is taken at once, the first dit shows E0 on the pin, and every later word is written in the middle of the
    # character before it (the mailbox is one word deep; the firmware takes word k+1 when character k ends).
    b.send(0, mbx[0])
    while not b.out(0):
        b.run(1)
        assert b.cycle - t0 < 20 * unit_clk, "no key-down"
    E0 = b.cycle
    P = unit_clk
    C = E0 - P                                       # the firmware takes word 0 one unit before its first key-down
    for k in range(1, len(mbx)):
        mid = C + durs[k - 1] * P / 2                 # middle of character k-1
        start = int(mid) - 200                        # a frame is 400 clocks long
        assert start >= b.cycle, "host link too slow for this unit: %d clocks" % unit_clk
        b.run(start - b.cycle)
        b.send(0, mbx[k])
        assert b.cycle < C + durs[k - 1] * P - 40, "word arrived late"
        C += durs[k - 1] * P
    b.run(max(0, int(C + durs[-1] * P) - b.cycle) + unit_clk * (8 + tail_units))
    late = b.stat() >> 4 & 1
    assert late == 0, "thread 0 reported a missed tick"
    # pick sigrok's unit from a clock rate that makes one unit 0.1 s by default; "guess" is the decoder's first guess of the unit
    rate = unit_clk * 10                            # samples per second so that one unit = 0.1 s
    opt = 0.1 if guess is None else guess
    spec = "morse:timeunit=%s" % opt
    letters = [l.split(": ", 1)[1] for l in b.decode([("uo", 0)], spec, "morse=letter", rate, start=t0 - 100)]
    dwords = [l.split(": ", 1)[1] for l in b.decode([("uo", 0)], spec, "morse=word", rate, start=t0 - 100)]
    # waveform check independent of sigrok: run lengths of the pin, in units
    tr = [(c, uo & 1) for (c, ui, uo, uio_in, uio_out, uio_oe) in b.trace]
    runs, last_c, last_v = [], None, None
    for c, v in tr:
        if v != last_v:
            if last_c is not None:
                runs.append((last_v, c - last_c))
            last_c, last_v = c, v
    first_high = next(i for i, (v, r) in enumerate(runs) if v == 1)
    runs = runs[first_high:]                      # drop the idle time before the first dit
    got = [(v, r / unit_clk) for v, r in runs]
    exp = expected_runs(text)
    for (gv, gu), (ev, eu) in zip(got, exp):
        assert gv == ev and abs(gu - eu) < 0.02, "waveform differs from ITU spacing: got %r expected %r" % ((gv, round(gu, 3)), (ev, eu))
    assert len(got) == len(exp), "run count %d, expected %d" % (len(got), len(exp))
    if verbose:
        print("  %-22r unit=%d clk, %d units on air" % (text, unit_clk, units_for(text)))
    return letters, dwords


def expect(text):
    return list(text.replace(" ", "")), text.split()


def check(text, unit_clk, guess=None):
    letters, words = run(text, unit_clk, guess)
    el, ew = expect(text)
    assert letters == el, "letters: expected %r, sigrok decoded %r" % (el, letters)
    assert words == ew, "words: expected %r, sigrok decoded %r" % (ew, words)
    print("    sigrok decoded words %r  letters ok" % words)


if __name__ == "__main__":
    # different payloads, letters + digits + word gaps
    check("sos 73", 200)
    check("cq cq de rotor 2027", 200)
    check("hello world 0123456789", 128)
    check("quick brown fox jumps 8 lazy dogs", 96)                  # shortest unit the timing certifier proves; no letter e (4 units), see NOTES
    check("pinwheel 4 thread barrel cpu", 400, guess=0.11)        # decoder starts with a unit 10 percent too long and has to adapt (a 30 percent error loses the first letter: decoder limit)
    # the check can fail: a wrong expectation must be caught
    letters, dwords = run("sos 73", 200, verbose=False)
    assert dwords == ["sos", "73"]
    assert dwords != ["sos", "37"], "mutation would pass"
    print("  mutation: decoded %r differs from the wrong expectation ['sos', '37'], so the check would fail" % dwords)
    print("PASS")
