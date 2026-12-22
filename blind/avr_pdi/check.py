"""Blind test, protocol avr_pdi: the Atmel AVR XMEGA Program and Debug Interface (PDI), decoded by sigrok `avr_pdi`.

Firmware: firmware.pws (new, thread 0). CLK (= the RESET pin of the XMEGA) is chip output P1, DATA is the bidirectional pin P8 (uio[0]).
The firmware only knows frames: one byte per mailbox command (start, 8 data bits, even parity, two stop bits; parity is built in the
firmware), a RECV command that clocks a device frame in, BREAK and IDLE. The PDI instruction layer (STCS, LDCS, KEY, STS, LDS, ST, LD,
REPEAT) is sequenced on the host, byte by byte.

A Python model of the XMEGA's PDI sits on the two wires (DATA is a wired AND with a pull-up, resolved here). It samples DATA on the rising
edge of CLK, parses the programmer's frames (parity, stop bits, BREAK = 12 low clocks), executes the instruction (control registers, the
NVM key, memory behind STS/LDS/ST/LD with pointer, post increment and REPEAT), and drives its answer frames, changing DATA on the falling
edge, after a guard time. The values the host reads come from that model, so a bad frame on the wire shows up as a wrong read.

Expected sigrok annotations are built here from what the host meant to send and from what the host read back, never from the firmware.

    cd /srv/asic-comp/blind/avr_pdi && SIGROK_PREFIX=/tmp/sigrok/root python3 check.py
Env: PROBE=1 prints the decoder output; MUTATE=1 corrupts one bit on the wire (the check must then fail); TICK=<clocks per half period>.
"""
import os
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
from harness import Bench, step_defs  # noqa: E402

TICK = int(os.environ.get("TICK", "40"))          # chip clocks per half PDI clock; 60 MHz / 80 = 750 kHz PDI clock
CLOCK = 60_000_000
CLK, DATA = 1, 8                                  # P1 (uo[1]), P8 (uio[0])
NVM_KEY = 0x1289AB45CDD888FF                      # sent least significant byte first
OP = {"LDS": 0, "LD": 1, "STS": 2, "ST": 3, "LDCS": 4, "REPEAT": 5, "STCS": 6, "KEY": 7}
CTRL = {"status": 0, "reset": 1, "ctrl": 2}


def patched_sigrok_prefix():
    """The avr_pdi decoder of this libsigrokdecode build raises TypeError ("argument 2 must be int, not None") on every BREAK: in
    handle_bits() it compares the bit value with the string '0' (`if bitval == '0':`), which is never true for the integer bit, so
    break_es is never set and self.put(break_ss, None, ...) fails. Nothing about the chip is involved. A private copy of the decoder with
    that one comparison fixed (`bitval == 0`) is put into a throw-away prefix tree that otherwise links to the real one; the original
    text is asserted first, the real tree is untouched. The unpatched decoder is used for everything that has no BREAK in it."""
    real = os.environ.get("SIGROK_PREFIX", "/tmp/sigrok/root")
    root = tempfile.mkdtemp(prefix="avrpdi_sigrok_")
    dd = os.path.join(real, "usr/share/libsigrokdecode/decoders")
    os.makedirs(os.path.join(root, "usr/share/libsigrokdecode/decoders"))
    for sub in ("usr/lib", "usr/bin"):
        os.symlink(os.path.join(real, sub), os.path.join(root, sub))
    for name in os.listdir(dd):
        if name != "avr_pdi":
            os.symlink(os.path.join(dd, name), os.path.join(root, "usr/share/libsigrokdecode/decoders", name))
    dst = os.path.join(root, "usr/share/libsigrokdecode/decoders/avr_pdi")
    os.makedirs(dst)
    for name in os.listdir(os.path.join(dd, "avr_pdi")):
        if name not in ("pd.py", "__pycache__"):
            shutil.copy(os.path.join(dd, "avr_pdi", name), dst)
    src = open(os.path.join(dd, "avr_pdi", "pd.py")).read()
    a = "            if bitval == '0':\n                self.break_es = es\n                return\n"
    assert src.count(a) == 1, "the avr_pdi decoder is not the version this check was written against"
    open(os.path.join(dst, "pd.py"), "w").write(src.replace(a, a.replace("'0'", "0")))
    return root


def parity(v):
    return bin(v & 0xFF).count("1") & 1


class PdiDevice:
    """The XMEGA end of the two wires. Called before every chip clock."""

    def __init__(self, guard=3):
        self.guard = guard                 # clocks (falling edges) between the release of DATA and the start bit
        self.mem = {}
        self.regs = [0] * 16
        self.ptr = 0
        self.rep = 0
        self.low = False                   # the device pulls DATA low
        self.clk = 0
        self.line = 1
        self.zero_run = 0
        self.frame = None                  # sampled bits of the frame being received
        self.insn = None
        self.txq = []                      # bytes still to send
        self.txbits = []
        self.gcount = 0
        self.collisions = 0
        self.rx_errors = []                # frames with bad parity or stop bits
        self.breaks = 0
        self.log = []                      # (what the device executed)
        self.slow = 0

    # ---- wires
    def __call__(self, bench, cycle):
        oe = bool(bench.oe(DATA))
        if oe and self.low:
            self.collisions += 1
        self.line = bench.out(DATA) if oe else (0 if self.low else 1)
        bench.set_pin(DATA, self.line)
        clk = bench.out(CLK)
        if clk != self.clk:
            self.clk = clk
            (self.rise if clk else self.fall)(oe)

    def rise(self, oe):
        if not oe:
            return                          # the programmer is listening
        s = self.line
        self.zero_run = self.zero_run + 1 if s == 0 else 0
        if self.zero_run == 12:             # BREAK
            self.breaks += 1
            self.frame = None
            self.insn = None
            self.rep = 0
            self.txq = []
            self.log.append("BREAK")
            return
        if self.zero_run > 12:
            return
        if self.frame is None:
            if s == 0:
                self.frame = [0]
            return
        self.frame.append(s)
        if len(self.frame) == 12:
            f, self.frame = self.frame, None
            data = sum(b << i for i, b in enumerate(f[1:9]))
            if parity(data) != f[9] or f[10] != 1 or f[11] != 1:
                self.rx_errors.append((data, f))
                return
            self.feed(data)

    def fall(self, oe):
        if oe:
            if self.txbits:                 # the programmer drives while the device is in the middle of a frame
                self.collisions += 1
                self.txbits, self.txq = [], []
            self.low = False
            self.gcount = 0
            return
        if not self.txbits and self.txq:
            if self.gcount < self.guard and not self.started:
                self.gcount += 1
            else:
                b = self.txq.pop(0)
                self.txbits = [0] + [(b >> i) & 1 for i in range(8)] + [parity(b), 1, 1]
        if self.txbits:
            self.low = self.txbits.pop(0) == 0
            self.started = True
        else:
            self.low = False
            self.started = False
            if not self.txq:
                self.gcount = 0

    started = False

    # ---- the instruction layer
    def feed(self, v):
        if self.insn is None:
            op, a32, a10 = v >> 5, (v >> 2) & 3, v & 3
            need = {OP["LDS"]: a32 + 1, OP["LD"]: 0, OP["STS"]: a32 + 1 + a10 + 1,
                    OP["ST"]: (a10 + 1) * (self.rep + 1), OP["LDCS"]: 0, OP["STCS"]: 1, OP["REPEAT"]: a10 + 1, OP["KEY"]: 8}[op]
            self.insn = (op, v, [], need)
        else:
            self.insn[2].append(v)
        op, v, args, need = self.insn
        if len(args) < need:
            return
        self.insn = None
        a32, a10, a30 = (v >> 2) & 3, v & 3, v & 15
        n = a10 + 1
        le = lambda bs: sum(b << (8 * i) for i, b in enumerate(bs))
        nvm = bool(self.regs[0] & 2)

        def rd(addr, size):
            return [self.mem.get(addr + i, 0xFF) if nvm else 0x00 for i in range(size)]

        def wr(addr, bs):
            if nvm:
                for i, b in enumerate(bs):
                    self.mem[addr + i] = b
        if op == OP["LDCS"]:
            self.txq += [self.regs[a30]]
            self.log.append(("LDCS", a30))
        elif op == OP["STCS"]:
            self.regs[a30] = args[0] if a30 != 0 else self.regs[0]
            self.log.append(("STCS", a30, args[0]))
        elif op == OP["KEY"]:
            if le(args) == NVM_KEY:
                self.regs[0] |= 2
            self.log.append(("KEY", le(args)))
        elif op == OP["REPEAT"]:
            self.rep = le(args)
            self.log.append(("REPEAT", self.rep))
        elif op == OP["STS"]:
            addr = le(args[:a32 + 1])
            wr(addr, args[a32 + 1:])
            self.log.append(("STS", addr, args[a32 + 1:]))
        elif op == OP["LDS"]:
            addr = le(args)
            self.txq += rd(addr, n)
            self.log.append(("LDS", addr, n))
        elif op == OP["ST"]:
            reps, self.rep = self.rep + 1, 0
            if a32 == 2:                    # ST ptr: load the pointer
                self.ptr = le(args[:n]) | (self.ptr & ~((1 << (8 * n)) - 1))
                self.log.append(("ST ptr", self.ptr))
            else:
                for r in range(reps):
                    wr(self.ptr, args[r * n:(r + 1) * n])
                    if a32 == 1:
                        self.ptr += n
                self.log.append(("ST", a32, args))
        elif op == OP["LD"]:
            reps, self.rep = self.rep + 1, 0
            if a32 == 2:
                self.txq += [(self.ptr >> (8 * i)) & 255 for i in range(n)]
            else:
                for r in range(reps):
                    self.txq += rd(self.ptr, n)
                    if a32 == 1:
                        self.ptr += n
            self.log.append(("LD", a32, n * reps))


class Host:
    """Mailbox side. Remembers what it meant to send as the expected sigrok text."""

    def __init__(self, bench, dev):
        self.b, self.dev = bench, dev
        self.exp = []                       # expected PDI command annotations
        self.cur = None                     # parts of the instruction in flight
        self.mutate = os.environ.get("MUTATE")
        self.sent_bytes = 0

    def _word(self, w):
        for _ in range(400):
            if not self.b.stat() & 0x100:
                break
            self.b.run(20)
        else:
            raise AssertionError("mailbox stuck")
        self.b.send(0, w)

    def _reply(self):
        for _ in range(3000):
            self.b.run(40)
            if self.b.stat() & 0x1000:
                return self.b.recv(0)
        raise AssertionError("firmware did not reply")

    def frame_byte(self, v):
        self._word((1 << 8))
        self.sent_bytes += 1
        w = v ^ (0x10 if self.mutate and self.sent_bytes == 9 else 0)       # MUTATE: one wrong data bit on the wire
        self._word(w)
        assert self._reply() == 0

    def brk(self, n=12):
        self._word((3 << 8) | n)
        assert self._reply() == 0

    def idle(self, n):
        self._word((4 << 8) | n)
        assert self._reply() == 0

    def recv_byte(self, wait=60):
        self._word((2 << 8) | wait)
        r = self._reply()
        return r

    def recv(self, n):
        out = []
        for _ in range(n):
            r = self.recv_byte()
            assert not r & 0x8000, "no answer from the device"
            data = r & 255
            assert (r >> 8) & 1 == parity(data), "parity error in a device frame"
            assert (r >> 9) == 3, "stop bits of a device frame wrong"
            out.append(data)
        return out

    # ---- instruction layer: expected texts follow what the decoder documents (nice form)
    def end(self):
        if self.cur:
            self.exp.append(" ".join(self.cur))
        self.cur = None

    def start(self, parts):
        self.end()
        self.cur = list(parts)

    @staticmethod
    def hx(v, nbytes):
        return "0x%0*x" % (2 * nbytes, v)

    def le(self, v, n):
        return [(v >> (8 * i)) & 255 for i in range(n)]

    def send_bytes(self, bs):
        for x in bs:
            self.frame_byte(x)

    def stcs(self, reg, v):
        self.start(["STCS", {0: "status", 1: "reset", 2: "ctrl"}.get(reg, "r%d" % reg), self.hx(v, 1)])
        self.send_bytes([0xC0 | reg, v])

    def ldcs(self, reg):
        self.start(["LDCS", {0: "status", 1: "reset", 2: "ctrl"}.get(reg, "r%d" % reg)])
        self.send_bytes([0x80 | reg])
        v, = self.recv(1)
        self.cur.append(self.hx(v, 1))
        return v

    def key(self, k):
        self.start(["KEY", self.hx(k, 8)])
        self.send_bytes([0xE0] + self.le(k, 8))

    def repeat(self, n):
        self.start(["REPEAT", self.hx(n, 1)])
        self.send_bytes([0xA0, n])

    def sts(self, addr, an, data, dn):
        self.start(["STS", self.hx(addr, an), self.hx(data, dn)])
        self.send_bytes([0x40 | ((an - 1) << 2) | (dn - 1)] + self.le(addr, an) + self.le(data, dn))

    def lds(self, addr, an, dn):
        self.start(["LDS", self.hx(addr, an)])
        self.send_bytes([((an - 1) << 2) | (dn - 1)] + self.le(addr, an))
        bs = self.recv(dn)
        v = sum(x << (8 * i) for i, x in enumerate(bs))
        self.cur.append(self.hx(v, dn))
        return v

    PTR = ["*(ptr)", "*(ptr++)", "ptr"]

    def st_ptr(self, v, n=4):
        self.start(["ST", "ptr", self.hx(v, n)])
        self.send_bytes([0x60 | (2 << 2) | (n - 1)] + self.le(v, n))

    def st(self, mode, items, n):
        """items: the data values, one per repeat count (REPEAT must have been sent for more than one)."""
        self.start(["ST", self.PTR[mode]] + [self.hx(v, n) for v in items])
        self.send_bytes([0x60 | (mode << 2) | (n - 1)] + [b for v in items for b in self.le(v, n)])

    def ld(self, mode, count, n):
        self.start(["LD", self.PTR[mode]])
        self.send_bytes([0x20 | (mode << 2) | (n - 1)])
        vals = []
        for _ in range(count):
            bs = self.recv(n)
            v = sum(x << (8 * i) for i, x in enumerate(bs))
            vals.append(v)
            self.cur.append(self.hx(v, n))
        return vals


def main():
    b = Bench()
    b.own_pins({CLK: 0, DATA: 0})
    b.load(0, open(os.path.join(HERE, "firmware.pws")).read(), step_defs(TICK))
    b.start(0b0001)
    b.run(300)
    dev = PdiDevice(guard=3)
    b.chip.hooks.append(lambda chip: dev(b, chip.cycle))      # the device sees every clock, also during host frames
    h = Host(b, dev)

    # ---- 1. enable, control registers
    h.idle(24)                                  # DATA high with the clock running: the enable sequence
    h.stcs(CTRL["ctrl"], 0x03)                  # guard time
    assert h.ldcs(CTRL["ctrl"]) == 0x03
    assert h.ldcs(CTRL["status"]) == 0x00       # NVM not enabled yet
    # ---- 2. the NVM key, then the status says NVMEN
    h.key(NVM_KEY)
    assert h.ldcs(CTRL["status"]) == 0x02
    # ---- 3. direct memory: STS / LDS with 4, 2 and 3 byte addresses and 1, 2, 4 byte data
    h.sts(0x01000040, 4, 0x5A, 1)
    h.sts(0x2010, 2, 0xA55AC33C, 4)
    h.sts(0x010203, 3, 0x7E81, 2)
    assert h.lds(0x01000040, 4, 1) == 0x5A
    assert h.lds(0x2010, 2, 4) == 0xA55AC33C
    assert h.lds(0x2011, 2, 1) == 0xC3
    assert h.lds(0x010203, 3, 2) == 0x7E81
    assert h.lds(0x2020, 2, 1) == 0xFF          # never written
    # ---- 4. pointer: ST ptr, REPEAT + ST *(ptr++), LD with REPEAT, LD ptr
    h.st_ptr(0x00803F00)
    h.repeat(3)
    h.st(1, [0x11, 0x22, 0x33, 0x44], 1)        # four bytes, pointer ends at ..04
    h.st(0, [0xEE], 1)                          # *(ptr) at ..04, pointer does not move
    h.st_ptr(0x00803F00)
    h.repeat(4)
    assert h.ld(1, 5, 1) == [0x11, 0x22, 0x33, 0x44, 0xEE]
    assert dev.ptr == 0x00803F05
    h.st_ptr(0x00803F00)
    assert h.ld(0, 1, 1) == [0x11]
    h.repeat(1)
    assert h.ld(1, 2, 2) == [0x2211, 0x4433]    # 16 bit items
    assert h.ld(2, 1, 4) == [0x00803F04]        # LD ptr: the pointer itself, 4 bytes
    # ---- 5. a BREAK in the middle of an instruction aborts it; the device answers nothing; the next instruction works
    h.stop_exp = len(h.exp) + (1 if h.cur else 0)          # everything up to here has no BREAK in it
    h.t_nobreak = b.cycle
    h.start(["LDS"])
    h.send_bytes([0x00])                        # LDS a1 m1: the address byte never follows
    h.cur.append("BREAK")
    h.brk(12)
    h.idle(12)
    assert dev.insn is None
    assert h.lds(0x2010, 2, 1) == 0x3C
    h.start(["STS", h.hx(0x2000, 2)])           # STS a2 i1: address sent, the data byte never follows
    h.send_bytes([0x44] + h.le(0x2000, 2))
    h.cur.append("BREAK")
    h.brk(14)                                   # longer than 12 clocks is still a BREAK
    h.idle(12)
    assert dev.insn is None and dev.mem.get(0x2000) is None
    assert h.lds(0x2000, 2, 1) == 0xFF
    # ---- 6. nothing to read: RECV with a short time-out must report "no answer", not hang
    assert h.recv_byte(wait=7) == 0x8000
    h.stcs(CTRL["reset"], 0x00)
    h.ldcs(CTRL["reset"])
    # ---- 7. a slower device (more guard clocks) and a byte with the all-zero and all-one patterns
    dev.guard = 9
    h.sts(0x4000, 2, 0x00, 1)
    h.sts(0x4001, 2, 0xFF, 1)
    assert h.lds(0x4000, 2, 1) == 0x00 and h.lds(0x4001, 2, 1) == 0xFF
    h.end()
    h.idle(12)
    stat = b.stat()
    print(f"firmware ran {b.cycle} clocks; {len(h.exp)} PDI commands expected; {h.sent_bytes} bytes sent")

    # ---- what the model device saw on the pins must be what the host meant (independent of sigrok)
    assert dev.collisions == 0, "bus collision"
    assert dev.rx_errors == [], dev.rx_errors
    assert dev.breaks == 2 and h.stop_exp > 10
    assert dev.mem[0x01000040] == 0x5A and dev.mem[0x2010] == 0x3C and dev.mem[0x2013] == 0xA5 and dev.mem[0x00803F04] == 0xEE
    assert [dev.mem[0x00803F00 + i] for i in range(4)] == [0x11, 0x22, 0x33, 0x44]
    assert stat & 0xF0 == 0, "late flag set"

    # ---- sigrok
    ch = [("uo", CLK), ("bus", 0)]
    spec = "avr_pdi:reset=0:data=1"
    # (a) the stock decoder on the part of the run before the first BREAK
    stock = b.decode(ch, spec, "avr_pdi=pdi_cmds", rate=CLOCK, end=h.t_nobreak)
    gs = [l.split(": ", 1)[1] for l in stock]
    assert gs == h.exp[:h.stop_exp], (gs, h.exp[:h.stop_exp])
    # (b) the whole run with the private copy that fixes the BREAK crash
    os.environ["SIGROK_PREFIX"] = patched_sigrok_prefix()
    cmds = b.decode(ch, spec, "avr_pdi=pdi_cmds", rate=CLOCK)
    uart = b.decode(ch, spec, "avr_pdi=uart_fields", rate=CLOCK)
    if os.environ.get("PROBE"):
        print("\n".join(cmds))
        print("--- uart fields")
        print("\n".join(uart[:40]))
    got = [l.split(": ", 1)[1] if ": " in l else l for l in cmds]
    bad = [g for g in got if "arning" in g or "rror" in g or "Traceback" in g]
    assert not bad, bad
    assert got == h.exp, next(((i, g, e) for i, (g, e) in enumerate(zip(got, h.exp)) if g != e), (len(got), len(h.exp)))
    # the UART layer: no stop-bit or parity error anywhere, one BREAK annotation per BREAK sent
    ugot = [l.split(": ", 1)[1] for l in uart]
    assert not [u for u in ugot if u in ("Stop bit error", "Stop ERR", "TE", "Parity error", "Par ERR", "PE")], "frame error"
    nbrk = [u for u in ugot if u in ("Break condition", "BREAK", "BRK")]
    assert len(nbrk) == dev.breaks, len(nbrk)
    # named facts
    for t in ("KEY 0x1289abcdd888ff", "STS 0x01000040 0x5a", "STS 0x2010 0xa55ac33c", "LDS 0x2010 0xa55ac33c", "ST ptr 0x00803f00",
              "REPEAT 0x03", "LD *(ptr++) 0x11 0x22 0x33 0x44 0xee", "LD ptr 0x00803f04", "LDS BREAK", "STS 0x2000 BREAK", "LDCS status 0x02",
              "STCS ctrl 0x03"):
        if t.startswith("KEY"):
            t = "KEY 0x1289ab45cdd888ff"
        assert t in got, t
    print("PASS")


if __name__ == "__main__":
    main()
