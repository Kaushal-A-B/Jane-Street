"""Shared host-side code for blind/arm_tpiu and blind/arm_itm: the chip plays the SWO pin of a Cortex-M.

The chip runs the stock programs/stream_tx.pws, unchanged (46 words).  Everything the chip sends is built here on the host as a UART bit
stream (idle high, start bit, 8 data bits LSB first, stop bit, no gap between bytes), written to the data memory as 16-bit chunks and
played out of P0, one bit per tick.  The firmware knows nothing about TPIU or ITM.

What the host builds, from the ARM specs (ARMv7-M ARM, appendix "Debug ITM and DWT"; CoreSight TPIU TRM, formatter):
  * ITM packets (encoders itm_*),
  * TPIU formatter frames (frame_items): 16 bytes, even bytes 0..14 are either data (bit 0 stripped) or a trace-source ID change
    (id<<1 | 1), byte 15 carries the stripped bit 0 of the even bytes or, for an ID byte, "the change applies after the next data byte",
  * the TPIU full sync 0xFF 0xFF 0xFF 0x7F.
Expected values are always computed by the check.py files from the message lists below, never by the firmware.
"""
import os
import re
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
os.environ.setdefault("SIGROK_PREFIX", "/tmp/sigrok/root")
from harness import Bench, step_defs, ROOT  # noqa: E402
import sigrok_util  # noqa: E402

CLOCK = 60_000_000          # the model's clock = real time at 60 MHz
IDLE_BETWEEN_PLAYS = 260    # ticks (= bit times) of idle between plays: more than 16 byte durations of the ITM decoder (16 * 8 = 128 bits)
SYNC = [0xFF, 0xFF, 0xFF, 0x7F]


# ------------------------------------------------------------------ ITM packet encoders (ARMv7-M ARM)
def itm_sync():
    return [0, 0, 0, 0, 0, 0x80]


def itm_overflow():
    return [0x70]


def itm_sw(port, value, size):
    code = {1: 1, 2: 2, 4: 3}[size]
    return [(port << 3) | code] + [(value >> (8 * k)) & 0xFF for k in range(size)]


def itm_ts1(n):                       # local timestamp, format 2 (one byte), n = 1..6 (0x70 would be an overflow)
    assert 1 <= n <= 6
    return [n << 4]


def itm_ts_ext(tc, value):            # local timestamp, format 1: 0b11TT0000, then 7-bit groups, bit 7 = continuation
    groups = []
    while True:
        groups.append(value & 0x7F)
        value >>= 7
        if not value:
            break
    out = [0xC0 | (tc << 4)]
    out += [g | 0x80 for g in groups[:-1]] + [groups[-1]]
    return out


def itm_dwt_event(mask):              # DWT event counter wrap packet, discriminator 0
    return [0x05, mask]


def itm_exc(num, event):              # exception trace, discriminator 1: event 1 enter, 2 exit, 3 return
    return [0x0E, num & 0xFF, (event << 4) | (num >> 8)]


def itm_pc(pc):                       # periodic PC sample, discriminator 2, 4-byte form
    return [0x17] + [(pc >> (8 * k)) & 0xFF for k in range(4)]


def itm_watch_data(comp, write, value, size):    # data trace data value, discriminator 8+comp*2 (+1 for write)
    code = {1: 1, 2: 2, 4: 3}[size]
    return [0x84 | (comp << 4) | (8 if write else 0) | code] + [(value >> (8 * k)) & 0xFF for k in range(size)]


# ------------------------------------------------------------------ TPIU formatter
def frame_items(items, cur=0):
    """items: list of (stream id, data byte).  Returns (bytes, pos, events): the bytes of whole 16-byte frames, pos[j] = index of item j
    in those bytes; the last stream is always closed with an ID 0 change.
    events as described in the code.  Uses both the immediate and the delayed ID change; a change is never placed at byte 14 as a delayed one (buf[15] is the aux byte)."""
    n = len(items)
    out, pos, events = [], [None] * n, []     # events: (new stream, 'ss' | 'es', byte index): when the decoder sees the stream change
    j = 0
    while True:
        if j >= n and cur == 0:
            break
        frame, aux, i = [], 0, 0
        while i < 15:
            if j >= n:                                   # padding with ID 0 and zero data
                if i % 2 == 0:
                    if cur != 0:
                        events.append((0, "ss", len(out) + len(frame)))
                    frame.append(0x01)
                    cur = 0
                else:
                    assert cur == 0, "padding would be data of a live stream"
                    frame.append(0x00)
                i += 1
            elif i % 2 == 0:
                s0, d0 = items[j]
                nxt = items[j + 1] if j + 1 < n else None
                if s0 != cur:                            # ID change, immediate: the data byte after it is already in the new stream
                    assert 1 <= s0 <= 0x6F
                    events.append((s0, "ss", len(out) + len(frame)))
                    frame.append((s0 << 1) | 1)
                    cur = s0
                    i += 1
                elif (nxt[0] if nxt else 0) != cur and i < 14:
                    new = nxt[0] if nxt else 0           # ID change, delayed: one more byte of the old stream follows
                    frame.append((new << 1) | 1)
                    aux |= 1 << (i // 2)
                    frame.append(d0)
                    pos[j] = len(out) + len(frame) - 1
                    events.append((new, "es", pos[j]))
                    cur = new
                    j += 1
                    i += 2
                else:
                    frame.append(d0 & 0xFE)
                    if d0 & 1:
                        aux |= 1 << (i // 2)
                    pos[j] = len(out) + len(frame) - 1
                    j += 1
                    i += 1
            else:
                s, d = items[j]
                assert s == cur
                frame.append(d)
                pos[j] = len(out) + len(frame) - 1
                j += 1
                i += 1
        frame.append(aux)
        assert len(frame) == 16
        out += frame
    return out, pos, events


def uart_bits(byte):
    return [0] + [(byte >> k) & 1 for k in range(8)] + [1]


def pack(lv):
    chunks = [sum(b << k for k, b in enumerate(lv[i:i + 16])) for i in range(0, len(lv), 16)]
    return chunks, len(lv) - 16 * (len(chunks) - 1)


class Play:
    """One burst of bytes on the SWO pin.  Build with .sync() / .group(items) / .raw(bytes); keeps, for every item, the index of its byte."""

    def __init__(self):
        self.bytes = []
        self.items = []          # (stream, byte, index in self.bytes)
        self.events = []         # (new stream, 'ss' | 'es', index in self.bytes)

    def sync(self):
        self.bytes += SYNC

    def group(self, items):
        data, pos, events = frame_items(items)
        base = len(self.bytes)
        self.events += [(s_, w, base + k) for s_, w, k in events]
        self.bytes += data
        self.items += [(s, d, base + p) for (s, d), p in zip(items, pos)]

    def raw(self, data):
        self.bytes += list(data)


def play_all(plays, tick, mutate=None, junk_first=None):
    """Plays every Play with the chip.  Returns (bench, start_cycle, [first falling edge cycle of each play])."""
    b = Bench()
    b.own_pins({0: 0})
    b.load(0, open(os.path.join(ROOT, "programs", "stream_tx.pws")).read(), step_defs(tick))
    b.start(0b0001)
    b.run(300)
    start = b.cycle
    edges = []
    for pi, p in enumerate(plays):
        lv = [b_ for x in p.bytes for b_ in uart_bits(x)] + [1, 1]
        chunks, last = pack(lv)
        assert len(chunks) <= 255, "does not fit the 256-word data memory"
        if mutate == "ram" and pi == 0:
            chunks[3] ^= 0x0010
        for k, w in enumerate(chunks):                  # the payload reaches the pins through the data memory...
            b.ram_write(k, w)
        mark = len(b.trace)
        b.send(0, len(chunks))                         # ...and the player starts on two mailbox words
        b.send(0, last)
        assert b.recv(0, limit=4_000_000) == 0, "player did not finish"
        edges.append(first_fall(b, mark))
        b.run(IDLE_BETWEEN_PLAYS * tick)
    assert (b.stat() >> 4) & 0xF == 0, "late flag set: a tick deadline was missed"
    return b, start, edges


def first_fall(b, mark):
    prev = 1
    for c, ui, uo, uio_in, uio_out, oe in b.trace[mark:]:
        v = uo & 1
        if prev == 1 and v == 0:
            return c
        prev = v
    raise AssertionError("no start bit on P0")


def sigrok(b, start, tick, spec, ann):
    """Runs sigrok-cli on P0.  Returns [(ss, es, decoder, class, text)] in output order (sample numbers relative to `start`)."""
    data = sigrok_util.samples(b, [("uo", 0)], start, None)
    with tempfile.NamedTemporaryFile(suffix=".bin", delete=False) as fh:
        fh.write(data)
        name = fh.name
    try:
        cmd = ["sigrok-cli", "-I", f"binary:numchannels=1:samplerate={CLOCK}", "-i", name, "-P",
               "uart:rx=0:baudrate=%d,%s" % (CLOCK // tick, spec), "-A", ann, "--protocol-decoder-samplenum"]
        r = subprocess.run(cmd, capture_output=True, text=True, env=sigrok_util._env(), timeout=900)
    finally:
        os.unlink(name)
    assert r.returncode == 0, r.stderr[-400:]
    out = []
    for line in r.stdout.splitlines():
        m = re.match(r"(\d+)-(\d+) ([\w]+)-(\d+): (.*)$", line)
        assert m, "unparsed sigrok line %r" % line
        out.append((int(m.group(1)), int(m.group(2)), m.group(3), int(m.group(4)), m.group(5)))
    return out


def byte_span(edge_rel, tick, k):
    """Sample span sigrok's uart gives to byte number k of a play whose first start bit falls at sample edge_rel: the 8 data bits."""
    ss = edge_rel + (10 * k + 1) * tick
    return ss, ss + 8 * tick


# ------------------------------------------------------------------ the scenario (shared by both checks)
class Msg:
    def __init__(self, kind, data, **kw):
        self.kind, self.data, self.kw = kind, list(data), kw
        self.idx = []            # indices (in the play's byte list) of this message's bytes, filled in by build_scenario
        self.play = None


def _text(port, s):
    return [Msg("text", itm_sw(port, ord(c), 1), port=port, ch=c) for c in s]


def _one(kind, data, **kw):
    return [Msg(kind, data, **kw)]


def scenario_groups():
    """Four plays.  Each play is a list of groups; a group is a list of ("1", [Msg]) / ("2", [bytes]) runs, framed as TPIU frames and
    closed with ID 0 padding; every group is preceded by a TPIU sync.
    Play 1: text on port 0 split by stream-2 bytes, ITM sync, timestamps, a 32-bit value.
    Play 2: a frame cut after the sync and 9 bytes (the decoder must drop it).
    Play 3: overflow, 16-bit value, DWT event, exception enter/exit, PC sample, data watchpoint, text on ports 0 and 4.
    Play 4: IRQ enter/exit, timestamps (extended, tc 1 and 2), a non-printable 1-byte value on port 2."""
    return [
        [[("1", _one("sync", itm_sync()) + _text(0, "Hello ")), ("2", [0x11, 0x22, 0x33, 0x44]),
          ("1", _text(0, "Rotor") + _one("ts", itm_ts1(5), ts=5, tc=0)), ("2", [0x55, 0x66])],
         [("2", [0x77, 0x88, 0x99]), ("1", _one("val", itm_sw(1, 0x2A, 4), port=1, size=4, value=0x2A)), ("2", [0xA1]),
          ("1", _one("ts", itm_ts_ext(0, 300), ts=300, tc=0))]],
        [[("1", _text(0, "ZZZZ")), ("2", [0xEE, 0xEE])]],
        [[("1", _one("overflow", itm_overflow()) + _one("val", itm_sw(3, 0x1234, 2), port=3, size=2, value=0x1234)
                + _one("dwt", itm_dwt_event(0x3F), mask=0x3F) + _one("exc", itm_exc(11, 1), num=11, event=1)),
          ("2", [0x0A, 0x0B, 0x0C, 0x0D, 0x0E]),
          ("1", _one("pc", itm_pc(0x08001234), pc=0x08001234) + _one("exc", itm_exc(11, 2), num=11, event=2)
                + _one("watch", itm_watch_data(2, True, 0xBEEF, 2), comp=2, write=True, value=0xBEEF, size=2))],
         [("1", _text(0, "ok") + _text(4, "dbg") + _text(0, "!")), ("2", [0x5A, 0xA5, 0x5A])]],
        [[("1", _one("exc", itm_exc(21, 1), num=21, event=1) + _one("ts", itm_ts1(2), ts=2, tc=0)
                + _one("exc", itm_exc(21, 2), num=21, event=2)
                + _one("ts", itm_ts_ext(1, 40000), ts=40000, tc=1) + _one("ts", itm_ts_ext(2, 7), ts=7, tc=2)
                + _one("val", itm_sw(2, 0x07, 1), port=2, size=1, value=0x07)),
          ("2", [0xC3, 0x3C])]],
    ]


TRUNCATED = 1          # index of the play that is cut after the sync and 9 bytes


def build_scenario(groups=None):
    """Returns (plays, msgs, s2): plays = [Play]; msgs = the ITM messages of stream 1 that must be decoded, in order (each with .idx, the
    byte indices in its play, and .play); s2 = [(play, byte, index)] of stream 2 that must be decoded."""
    groups = groups or scenario_groups()
    plays, msgs, s2 = [], [], []
    for pi, gl in enumerate(groups):
        p = Play()
        for grp in gl:
            p.sync()
            items, tags = [], []
            for stream, content in grp:
                if stream == "1":
                    for m in content:
                        for k, byte in enumerate(m.data):
                            items.append((1, byte))
                            tags.append((m, k))
                else:
                    for byte in content:
                        items.append((2, byte))
                        tags.append((None, byte))
            n0 = len(p.items)
            p.group(items)
            for (_, d, idx), (m, k) in zip(p.items[n0:], tags):
                if pi == TRUNCATED:
                    continue
                if m is not None:
                    m.idx.append(idx)
                    m.play = pi
                    if k == 0:
                        msgs.append(m)
                else:
                    s2.append((pi, d, idx))
        if pi == TRUNCATED:
            del p.bytes[13:]
            p.events = []
        plays.append(p)
    return plays, msgs, s2


# ------------------------------------------------------------------ expected values common to both checks
def stream_expect(plays, msgs, s2, edges, start, tick):
    """What arm_tpiu must annotate, from the host's lists (not from the firmware): data bytes of stream 1 and stream 2 with their sample
    spans, and the 'Stream N' annotations (from the ID changes the framer made)."""
    rel = [e - start for e in edges]
    d1, d2 = [], []
    for m in msgs:
        for k, byte in enumerate(m.data):
            ss, es = byte_span(rel[m.play], tick, m.idx[k])
            d1.append((m.idx[k] + 100000 * m.play, ss, es, "0x%02x" % byte))
    d1 = [x[1:] for x in sorted(d1)]
    for pi, byte, idx in sorted(s2, key=lambda x: (x[0], x[2])):
        ss, es = byte_span(rel[pi], tick, idx)
        d2.append((ss, es, "0x%02x" % byte))
    ann = []                         # (ss, es, "Stream N"): printed when the stream changes away from N
    cur, t0 = 0, None
    for pi, p in enumerate(plays):
        for s, w, idx in p.events:
            ss, es = byte_span(rel[pi], tick, idx)
            t = ss if w == "ss" else es
            if cur != s:
                if cur != 0:
                    ann.append((t0, t, "Stream %d" % cur))
                cur, t0 = s, t
    assert cur == 0
    return d1, d2, ann


def pick(out, decoder, pred):
    return [(ss, es, text) for ss, es, dec, _, text in out if dec == decoder and pred(text)]
