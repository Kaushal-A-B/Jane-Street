"""Blind test, protocol swim: firmware.pws makes the chip an STM8 SWIM host; this file is the target and the judge.

A small Python target sits on the open-drain wire (wired AND with the chip, resolved here), recognises the entry
sequence, answers with a synchronisation frame, ACKs or NACKs frames after checking their parity, stores WOTF data
and serves ROTF data. sigrok's `swim` decoder then decodes the resolved wire and the check compares what it decoded
with the payloads that were given to the firmware through the mailbox.

    cd /srv/asic-comp/blind/swim && SIGROK_PREFIX=/tmp/sigrok/root python3 check.py
"""
import os
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
from harness import Bench, step_defs  # noqa: E402

CLOCK = 60_000_000          # the chip clock of the scenario; 1 SWIM clock (HSI/2 = 4 MHz) = 15 chip clocks
U = 15                      # chip clocks per SWIM clock
TICK = 2 * U                # one firmware tick
WIRE = 8                    # P8 = uio[0]


def patched_sigrok_prefix():
    """The swim decoder of this libsigrokdecode build raises AttributeError in start(): it reads self.samplerate there,
    but the samplerate only arrives through metadata() after start(). Nothing about the chip is involved. A private copy
    of the decoder with that one lifecycle problem fixed (the timing set-up moves from start() to the first line of
    decode(); the decoding logic is untouched) is put into a throw-away prefix tree that otherwise links to the real one."""
    real = os.environ.get("SIGROK_PREFIX", "/tmp/sigrok/root")
    root = tempfile.mkdtemp(prefix="swim_sigrok_")
    os.makedirs(os.path.join(root, "usr/share/libsigrokdecode/decoders"))
    for sub in ("usr/lib", "usr/bin"):
        os.symlink(os.path.join(real, sub), os.path.join(root, sub))
    dd = os.path.join(real, "usr/share/libsigrokdecode/decoders")
    for name in os.listdir(dd):
        if name != "swim":
            os.symlink(os.path.join(dd, name), os.path.join(root, "usr/share/libsigrokdecode/decoders", name))
    os.makedirs(os.path.join(root, "usr/share/libsigrokdecode/decoders/swim"))
    for name in os.listdir(os.path.join(dd, "swim")):
        if name != "pd.py" and name != "__pycache__":
            shutil.copy(os.path.join(dd, "swim", name), os.path.join(root, "usr/share/libsigrokdecode/decoders/swim", name))
    src = open(os.path.join(dd, "swim", "pd.py")).read()
    a = "        if not self.samplerate:\n            raise SamplerateError('Cannot decode without samplerate.')\n"
    b = "    def decode(self):\n        while True:"
    assert a in src and b in src, "the swim decoder is not the version this check was written against"
    src = src.replace(a, "\n    def late_start(self):\n" + a, 1)
    src = src.replace(b, "    def decode(self):\n        self.late_start()\n        while True:", 1)
    open(os.path.join(root, "usr/share/libsigrokdecode/decoders/swim/pd.py"), "w").write(src)
    return root


def parity(v):
    return bin(v).count("1") & 1


class Target:
    """The STM8 side of the wire. It is a per-clock coroutine; the wire level is the AND of the chip's pull-down
    (output enable set, output 0) and the target's own pull-down."""

    def __init__(self, mem):
        self.mem = dict(mem)
        self.low = False
        self.line = 1
        self.t = 0
        self.gen = self.run()
        self.log = []                 # what the target itself understood
        self.nack_frames = 0          # fault injection: NACK this many frames whatever their parity

    def __call__(self, bench, cycle):
        self.t = cycle
        chip_low = bool(bench.oe(WIRE)) and not bench.out(WIRE)
        self.line = 0 if (chip_low or self.low) else 1
        bench.set_pin(WIRE, self.line)
        next(self.gen)

    # ---- coroutine helpers
    def until(self, lvl):
        yield
        while self.line != lvl:
            yield

    def idle_until(self, t):
        while self.t < t:
            yield

    def pull(self, n):
        self.low = True
        for _ in range(n):
            yield
        self.low = False

    # ---- the protocol
    def run(self):
        rises = []
        while True:                   # entry sequence: 4 equal periods, then 4 of half the length (as the spec says)
            yield from self.until(0)
            yield from self.until(1)
            rises = (rises + [self.t])[-9:]
            if len(rises) == 9:
                p = [rises[i + 1] - rises[i] for i in range(8)]
                if all(abs(x - p[0]) <= 3 for x in p[:4]) and all(abs(x - p[0] / 2) <= 3 for x in p[4:]):
                    break
        self.log.append(("enter", p[0], p[4]))
        yield from self.idle_until(self.t + 20 * U)
        yield from self.pull(128 * U)  # synchronisation frame: low for 128 SWIM clocks
        self.log.append("sync")
        while True:
            ok, cmd = yield from self.rx_frame(3)
            if not ok:
                continue
            self.log.append(("cmd", cmd))
            if cmd == 0:
                continue
            n = yield from self.rx_byte()
            a = 0
            for _ in range(3):
                a = (a << 8) | (yield from self.rx_byte())
            self.log.append(("n/addr", n, a))
            for i in range(n):
                if cmd == 2:
                    self.mem[a + i] = yield from self.rx_byte()
                    self.log.append(("wr", a + i, self.mem[a + i]))
                else:
                    yield from self.idle_until(self.t + 40 * U)
                    while not (yield from self.tx_frame(self.mem.get(a + i, 0xFF))):
                        pass
                    self.log.append(("rd", a + i, self.mem.get(a + i, 0xFF)))

    def rx_byte(self):
        while True:
            ok, v = yield from self.rx_frame(8)
            if ok:
                return v

    def rx_frame(self, n):
        """A frame from the host: start bit 0, n data bits, parity. The target drives the ACK bit."""
        bits = []
        for _ in range(n + 2):
            yield from self.until(0)
            tf = self.t
            yield from self.until(1)
            bits.append(1 if self.t - tf < 11 * U else 0)     # low < 11 SWIM clocks is a 1
        yield from self.idle_until(tf + 22 * U)                # the ACK slot follows the parity bit
        val = int("".join(map(str, bits[1:-1])), 2)
        ok = bits[0] == 0 and (sum(bits[1:]) & 1) == 0 and not self.nack_frames
        if self.nack_frames:
            self.nack_frames -= 1
        yield from self.pull((2 if ok else 20) * U)
        return ok, val

    def tx_frame(self, val):
        """A frame to the host: start bit 1, 8 data bits, parity. Returns whether the host ACKed it."""
        bits = [1] + [(val >> i) & 1 for i in range(7, -1, -1)] + [parity(val)]
        t0 = self.t
        for k, bit in enumerate(bits):
            yield from self.idle_until(t0 + 22 * U * k)
            yield from self.pull((2 if bit else 20) * U)
        tp = t0 + 22 * U * (len(bits) - 1)                     # the parity bit began here
        yield from self.idle_until(tp + 21 * U)
        end = tp + 22 * U + 12 * U
        while self.line == 1 and self.t < end:
            yield
        ack = False
        if self.line == 0:
            tf = self.t
            yield from self.until(1)
            ack = self.t - tf < 11 * U
        yield from self.idle_until(tp + 44 * U)
        return ack


CMD_TEXT = {0: "system reset", 1: "read on-the-fly", 2: "write on-the-fly"}


def expected_annotations(wire):
    """What a correct decoder prints for the frames on the wire. wire = [(kind, value, acked)] in time order, kind
    'cmd' (host command frame), 'byte' (host byte frame) or 'rbyte' (byte frame from the target). The decoder passes a
    frame up only if it was ACKed (a NACK is just 'nack'); sigrok prints 'ack' before the frame's own annotation."""
    out = ["enter sequence", "synchronization frame"]
    state, count, addr = "CMD", 0, 0
    for kind, v, acked in wire:
        if not acked:
            out.append("nack")
            continue
        out.append("ack")
        if state == "CMD":
            assert kind == "cmd"
            out.append(CMD_TEXT[v])
            state = "N" if v else "CMD"
        elif state == "N":
            out.append("byte count 0x%02x" % v)
            count, addr, state = v, 0, "A1"
        elif state in ("A1", "A2", "A3"):
            addr = (addr << 8) | v
            if state == "A3":
                out.append("address 0x%06x" % addr)
                state = "D"
            else:
                state = "A2" if state == "A1" else "A3"
        else:
            out.append("0x%02x" % v)
            count -= 1
            if count == 0:
                state = "CMD"
    return out


# the payloads: everything the target sees comes from here, through the firmware
PRESET = {0x5003: 0x7E}                     # target memory before the test
WOTF1 = (0x007F80, [0xA1, 0x3C])            # write two bytes at the SWIM_CSR address
WOTF2 = (0x005000, [0xDE, 0xAD, 0x81])      # write three bytes
ROTF = (0x005000, 4)                        # read four bytes back (three written, one preset)
LAST = (0x0100F0, [0x5A])                   # a write after a NACKed frame


def main():
    b = Bench()
    src = open(os.path.join(HERE, "firmware.pws")).read()
    b.load(0, src, step_defs(TICK))
    b.start(0b0001)
    dev = Target(PRESET)

    def hosted(fn, *a):                  # host link traffic takes clocks too: keep the target running meanwhile
        b._device = dev
        try:
            return fn(*a)
        finally:
            b._device = None

    def reply(limit=3_000_000):
        for _ in range(limit // 200):
            b.run(200, dev)
            if hosted(b.stat) & 0x1000:
                return hosted(b.recv, 0)
        raise AssertionError("the firmware never answered")

    late = {}

    def late_flag():
        return (hosted(b.stat) >> 4) & 1

    def op(word):
        hosted(b.send, 0, word)
        r = reply()
        late.setdefault(("rx" if word >> 12 == 3 else "tx" if word >> 12 == 2 else "enter"), late_flag())
        return r

    wire = []

    def cmd(c):
        r = op(0x2000 | 3 << 8 | c)
        wire.append(("cmd", c, r == 1))
        return r

    def byte(v):
        r = op(0x2000 | 8 << 8 | v)
        wire.append(("byte", v, r == 1))
        return r

    def head(c, n, addr):
        rs = [cmd(c), byte(n)] + [byte((addr >> sh) & 255) for sh in (16, 8, 0)]
        return rs

    b.run(300, dev)
    nticks = op(0x1000)
    assert 62 <= nticks <= 66, f"the firmware measured the sync frame as {nticks} ticks (64 expected)"

    late_after_enter = late_flag()
    rs = head(2, len(WOTF1[1]), WOTF1[0]) + [byte(v) for v in WOTF1[1]]
    rs += head(2, len(WOTF2[1]), WOTF2[0]) + [byte(v) for v in WOTF2[1]]
    assert rs == [1] * len(rs), f"a frame was not acknowledged: {rs}"

    late_before_rotf = late_flag()
    # ROTF: the read request is queued behind the last address byte, as a real target starts answering at once
    shadow = dict(PRESET)
    for a, data in (WOTF1, WOTF2):
        for i, v in enumerate(data):
            shadow[a + i] = v
    addr, n = ROTF
    rs = [cmd(1), byte(n)] + [byte((addr >> sh) & 255) for sh in (16, 8)]
    hosted(b.send, 0, 0x2000 | 8 << 8 | (addr & 255))
    hosted(b.send, 0, 0x3000 | n)
    rs.append(reply())
    wire.append(("byte", addr & 255, rs[-1] == 1))
    stored = reply()
    late_after_rx = late_flag()
    assert rs == [1] * 5, rs
    assert stored == n, f"the firmware reports {stored:#x} bytes stored"
    want = [shadow.get(addr + i, 0xFF) for i in range(n)]
    read = [hosted(b.ram_read, i) for i in range(n)]
    assert read == want, f"the firmware read {read}, the target held {want}"
    wire.extend(("rbyte", v, True) for v in read)

    assert cmd(0) == 1                    # SRST
    dev.nack_frames = 1                   # the target refuses one frame (as for a parity error), then accepts the retry
    assert cmd(2) == 0, "the NACK was not reported"
    assert head(2, len(LAST[1]), LAST[0])[0] == 1
    rs = [byte(v) for v in LAST[1]]
    assert rs == [1]
    b.run(3000, dev)                      # let the last ACK slot finish

    # what the target itself understood (it checks the parity of every frame, which the decoder does not)
    assert dev.log[:2] == [("enter", dev.log[0][1], dev.log[0][2]), "sync"]
    assert abs(dev.log[0][1] - 2 * dev.log[0][2]) <= 2
    assert ("wr", 0x7F80, 0xA1) in dev.log and ("wr", 0x5002, 0x81) in dev.log and ("wr", 0x100F0, 0x5A) in dev.log
    assert [x[2] for x in dev.log if x[0] == "rd"] == want

    real_prefix = os.environ.get("SIGROK_PREFIX", "/tmp/sigrok/root")
    os.environ["SIGROK_PREFIX"] = patched_sigrok_prefix()
    try:
        lines = b.decode([("bus", 0)], "swim", "swim=enterseq:cmd:bytes:address:data-write:data-read:ack:nack",
                         rate=CLOCK)
    finally:
        shutil.rmtree(os.environ["SIGROK_PREFIX"], ignore_errors=True)
        os.environ["SIGROK_PREFIX"] = real_prefix
    got = [l.split(": ", 1)[1] for l in lines]
    exp = expected_annotations(wire)
    assert got == exp, "sigrok decoded:\n  " + "\n  ".join(got) + "\nexpected:\n  " + "\n  ".join(exp)
    nframes = sum(1 for g in got if g in ("ack", "nack"))
    print(f"sync frame {nticks} ticks; sigrok swim decoded {len(got)} annotations ({nframes} frames, "
          f"1 NACK) exactly as sent; {b.cycle} clocks")
    print(f"late flag of the thread: after the entry sequence {late_after_enter}, after the host-to-target frames "
          f"{late_before_rotf}, after the first target-to-host frames {late_after_rx}")
    print("PASS")


main()
