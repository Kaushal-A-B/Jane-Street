"""A small bench for writing Pinwheel firmware fast: the cycle-accurate Python model (tools/pwsim.py, which matches the RTL
pin for pin on every test program) plus sigrok decoding of the pin waveforms. No HDL simulator is needed.

    from harness import Bench
    b = Bench()
    b.own_pins({0: 0})                         # pin -> thread (default: thread 0 owns every pin)
    b.load(0, open("programs/uart_tx.pws").read(), {"STEP_LO": .., "STEP_HI": ..})   # thread, source, -D defs
    b.start(0b0001)                            # mask of threads to run
    b.run(300)                                 # clocks
    b.send(0, 0x55)                            # host writes a mailbox word to thread 0
    b.run(2000, device=my_device)              # device(bench, cycle) is called before every clock; it may read
                                               # b.out(pin) / b.oe(pin) and drive inputs with b.set_pin(pin, level)
    lines = b.decode([("uo", 0)], "uart:rx=0:baudrate=...", "uart=rx-data", rate=clock_hz_equivalent)

Pins: input pins P0..P4 = ui_in[4:0] (host link uses ui_in[7:5]), P8..P15 = uio[7:0] (bidirectional). Outputs: P0..P6 =
uo_out[6:0] (push-pull), P8..P15 = uio_out[7:0] with an output enable (P8..P15 can be open drain).
Decoder channels for decode(): ("uo", bit) a chip output, ("ui", bit) an input pin driven by the bench, ("uio", bit) the
level the chip drives on a bidirectional pin, ("bus", bit) the level on a bidirectional pin as the bench drives it into the
chip (for an open-drain bus the bench must resolve the wired-AND itself, see the examples), ("one", 0) a constant 1.
rate = samples per second of the decoder's capture: the chip's clock cycles are the samples, so rate is the number of
clocks that make one real second in your scenario (the model runs at 60 MHz on the demo board: rate=60_000_000 means real
time at 60 MHz; scale it when a test runs the protocol faster than real time).
"""

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.join(HERE, "..")
sys.path.insert(0, os.path.join(ROOT, "tools"))
sys.path.insert(0, os.path.join(ROOT, "test"))

import pwsim  # noqa: E402
import sigrok_util  # noqa: E402

step_defs = pwsim.step_defs      # step_defs(clocks_per_tick) -> {"STEP_LO": .., "STEP_HI": ..}


class _RecorderLast(list):
    """The chip's hook list, iterated with the pin recorder last. A device model that an agent adds with chip.hooks.append(...) after the
    bench exists would otherwise run after the recorder, and its pin changes would be logged one clock late; replayed on the RTL, the input
    would then arrive one clock after the model saw it (this showed up as a constant 4-clock offset in the first I2C runs replayed)."""

    def __init__(self, recorder):
        super().__init__()
        self.recorder = recorder

    def __iter__(self):
        for h in list.__iter__(self):
            if h != self.recorder:
                yield h
        yield self.recorder


class Bench:
    def __init__(self):
        self.chip = pwsim.Chip()
        self.host = pwsim.Host(self.chip, link=False)
        self.trace = []                  # (cycle, ui_in, uo_out, uio_in, uio_out, uio_oe) at every change
        self._last = None
        self._device = None
        self.chip.hooks = _RecorderLast(self._hook)    # the recorder must see what every other hook did in this clock (see _RecorderLast)
        self.chip.hooks.append(self._hook)
        self.frames = []                 # (cycle, cmd, addr, wdata): every host frame, for replaying on the RTL
        orig = self.host.frame

        def logged(cmd, addr=0, wdata=0):
            self.frames.append((self.chip.cycle, cmd, addr, wdata))
            return orig(cmd, addr, wdata)
        self.host.frame = logged
        if os.environ.get("BLIND_DUMP"):         # write the run out when the process ends (see test/test_blind_replay.py)
            import atexit
            Bench._count = getattr(Bench, "_count", 0) + 1
            n = Bench._count
            atexit.register(self.dump, "%s.%d.json" % (os.environ["BLIND_DUMP"], n))

    @property
    def cycle(self):
        return self.chip.cycle

    def _hook(self, chip):
        if self._device:
            self._device(self, chip.cycle)
        cur = (chip.ui_in, chip.uo_out, chip.uio_in, chip.uio_out, chip.uio_oe)
        if cur != self._last:
            self.trace.append((chip.cycle,) + cur)
            self._last = cur

    # ---- the pins
    def set_pin(self, pin, level):
        self.chip.set_pin(pin, level)

    def out(self, pin):
        return self.chip.pin(pin)

    def oe(self, pin):
        return self.chip.oe(pin)

    # ---- host side
    def own_pins(self, owners):
        self.host.own_pins(owners)

    def load(self, thread, src, defs=None, base=0):
        return self.host.load_asm(thread, src, defs, base)

    def start(self, mask):
        self.host.run(mask)
        self.t_start = self.chip.cycle

    def send(self, thread, word):
        self.host.mbx_send(thread, word)

    def recv(self, thread, limit=400):
        return self.host.mbx_recv(thread, limit)

    def ram_write(self, addr, word):
        self.host.ram_write(addr, word)

    def ram_read(self, addr):
        return self.host.ram_read(addr)

    def reg(self, thread, r):
        return self.host.reg(thread, r)

    def stat(self):
        return self.host.stat()

    def run(self, clocks, device=None):
        self._device = device
        for _ in range(clocks):
            self.chip.step(1)
        self._device = None

    # ---- sigrok
    def decode(self, channels, spec, ann, rate, start=None, end=None):
        """Run sigrok-cli on the recorded pins. Returns the decoder's output lines."""
        os.environ.setdefault("SIGROK_PREFIX", "/tmp/sigrok/root")
        if start is None:
            start = getattr(self, "t_start", 0) + 150
        return sigrok_util.decode(self, channels, spec, ann, start, end, rate)

    def dump(self, path):
        """The host frames, the input pins and the output pins of the run, for test/test_blind_replay.py."""
        import json
        ins = [(c, ui, uio_in) for c, ui, uo, uio_in, uio_out, oe in self.trace]
        outs = [(c, uo, uio_out, oe) for c, ui, uo, uio_in, uio_out, oe in self.trace]
        json.dump({"frames": self.frames, "inputs": ins, "outputs": outs, "cycles": self.chip.cycle}, open(path, "w"))
