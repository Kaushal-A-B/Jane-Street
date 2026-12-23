"""Intel MCS-48 external program memory bus on the chip, decoded by sigrok's `mcs48` decoder.

firmware.pws makes the chip the CPU side of an 8048 system: it fetches opcodes and operands over the multiplexed bus (ALE, /PSEN, port 0 =
low address then data, port 2 low nibble = A8..A11) from a ROM that is a Python model on the pins (class Rom below), follows the program
counter through JMP, DJNZ loops and MOVP table reads, and keeps A and R0..R7. Which address comes next depends on what the ROM answered and on
the ALU (ADD A,#n then MOVP A,@A reads a table at an address the chip computed).

Expected values come from an independent model of the instruction subset (run_reference below), not from the firmware.

    cd /srv/asic-comp/blind/mcs48 && SIGROK_PREFIX=/tmp/sigrok/root python3 check.py
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
os.environ.setdefault("SIGROK_PREFIX", "/tmp/sigrok/root")
from harness import Bench  # noqa: E402

RATE = 60_000_000
FW = os.environ.get("MCS48_FW", os.path.join(HERE, "firmware.pws"))


# ------------------------------------------------------------------------------------------ reference model
def assemble(prog):
    """prog: list of (address, mnemonic, operand(s)). Returns {address: byte}."""
    mem = {}
    for addr, mn, *args in prog:
        if mn == "NOP":
            b = [0x00]
        elif mn == "INC A":
            b = [0x17]
        elif mn == "CLR A":
            b = [0x27]
        elif mn == "MOVP A,@A":
            b = [0xA3]
        elif mn == "MOV A,#":
            b = [0x23, args[0]]
        elif mn == "ADD A,#":
            b = [0x03, args[0]]
        elif mn == "MOV R,A":
            b = [0xA8 + args[0]]
        elif mn == "MOV A,R":
            b = [0xF8 + args[0]]
        elif mn == "MOV R,#":
            b = [0xB8 + args[0], args[1]]
        elif mn == "DJNZ":
            b = [0xE8 + args[0], args[1] & 0xFF]
        elif mn == "JMP":
            b = [((args[0] >> 8) << 5) | 0x04, args[0] & 0xFF]
        else:
            raise ValueError(mn)
        for i, v in enumerate(b):
            assert addr + i not in mem
            mem[addr + i] = v
    return mem


def run_reference(rom, start, count):
    """What an 8048 does for `count` instructions from `start`. Returns ([(address, byte) of every program memory read], A)."""
    cycles = []
    pc, a, r = start, 0, {}

    def rd(addr):
        cycles.append((addr, rom[addr]))
        return rom[addr]
    for _ in range(count):
        here = pc
        op = rd(pc)
        pc += 1
        if op == 0x00:
            pass
        elif op == 0x17:
            a = (a + 1) & 255
        elif op == 0x27:
            a = 0
        elif op == 0xA3:
            assert (here & 0xFF) != 0xFF, "MOVP in the last byte of a page: the 8048 reads the next page, not modelled"
            a = rd((here & 0xF00) | a)
        elif 0xA8 <= op <= 0xAF:
            r[op & 7] = a
        elif 0xF8 <= op <= 0xFF:
            a = r[op & 7]
        else:
            n = rd(pc)
            pc += 1
            if op == 0x23:
                a = n
            elif op == 0x03:
                a = (a + n) & 255
            elif 0xB8 <= op <= 0xBF:
                r[op & 7] = n
            elif 0xE8 <= op <= 0xEF:
                assert (pc - 1) & 0xFF != 0xFF
                r[op & 7] = (r[op & 7] - 1) & 255
                if r[op & 7]:
                    pc = ((pc - 1) & 0xF00) | n          # short jump inside the page of the operand byte
            elif op & 0x1F == 0x04:
                pc = ((op >> 5) << 8) | n
            else:
                raise ValueError("opcode %02X" % op)
    return cycles, a


# ------------------------------------------------------------------------------------------ the ROM on the chip's pins
class Rom:
    HOLD = 2          # clocks the ROM keeps its output after /PSEN rises

    def __init__(self, image):
        self.image = image
        self.lo = 0
        self.prev_ale = 0
        self.drive, self.drive_t = None, -10
        self.t_enable = 10 ** 12
        self.reads = []                       # (address, byte) at every rising /PSEN edge
        self.prev_psen = 1
        self.addr = 0

    def __call__(self, b, cyc):
        if cyc < self.t_enable:               # reset: the chip's pins are not yet in their idle state
            for k in range(8):
                b.set_pin(8 + k, 1)
            return
        ale, psen = b.out(0), b.out(1)
        a_hi = sum(b.out(2 + k) << k for k in range(4))           # P2..P5 = A8..A11
        bus = sum((b.out(8 + k) if b.oe(8 + k) else 1) << k for k in range(8))
        driving = any(b.oe(8 + k) for k in range(8))
        if self.prev_ale and not ale:                             # an external address latch (8212) closes on the falling ALE
            self.lo = bus
        addr = a_hi << 8 | self.lo
        if psen == 0:
            self.drive, self.drive_t = self.image.get(addr, 0xFF), cyc
        elif cyc - self.drive_t > self.HOLD:
            self.drive = None
        if self.prev_psen == 0 and psen == 1:
            self.reads.append((self.addr, self.drive))
        level = bus if driving else (self.drive if self.drive is not None else 0xFF)
        for k in range(8):
            b.set_pin(8 + k, (level >> k) & 1)
        self.prev_ale, self.prev_psen, self.addr = ale, psen, addr


def main():
    # two different programs (different pages, loop counts, tables); a table byte is stored at the address MOVP will compute
    A = assemble([
        (0x000, "MOV A,#", 0x05), (0x002, "ADD A,#", 0x0C), (0x004, "MOV R,#", 1, 3), (0x006, "INC A"), (0x007, "DJNZ", 1, 0x06),
        (0x009, "MOVP A,@A"), (0x00A, "MOV R,A", 2), (0x00B, "JMP", 0x520),
        (0x520, "CLR A"), (0x521, "MOV A,R", 2), (0x522, "ADD A,#", 0x01), (0x524, "NOP")])
    A[0x014] = 0x5C                                    # table entry that MOVP A,@A fetches when A = 0x14
    B = assemble([
        (0x37C, "MOV R,#", 0, 4), (0x37E, "CLR A"), (0x37F, "ADD A,#", 0x07), (0x381, "DJNZ", 0, 0x7F),
        (0x383, "MOV R,A", 3), (0x384, "MOV A,#", 0x90), (0x386, "MOVP A,@A"), (0x387, "INC A"), (0x388, "JMP", 0x400),
        (0x400, "MOV A,R", 3), (0x401, "ADD A,#", 0xE5), (0x403, "MOV R,A", 6), (0x404, "NOP")])
    B[0x390] = 0xA7                                    # table in page 3
    rom = {}
    rom.update(A)
    rom.update(B)
    runs = [(0x000, 15), (0x37C, 18)]                  # (start PC, instructions to execute)
    ref = [run_reference(rom, s, n) for s, n in runs]

    board = Rom(rom)
    b = Bench()
    b.own_pins({})
    b.load(0, open(FW).read(), {})
    b.chip.hooks.append(lambda chip: board(b, chip.cycle))      # the ROM is on the pins also while a host frame is clocked
    b.start(0b0001)
    board.t_enable = b.t_start + 150
    b.run(300)
    got_a = []
    for (start, n) in runs:
        b.send(0, start)
        b.send(0, n)
        for _ in range(600):
            b.run(100)
            if b.stat() & 0x1000:
                break
        else:
            raise AssertionError("the chip never finished the run")
        got_a.append(b.recv(0))
        b.run(300)

    chans = [("uo", 0), ("uo", 1)] + [("bus", k) for k in range(8)] + [("uo", 2 + k) for k in range(4)]
    spec = "mcs48:ale=0:psen=1:" + ":".join("d%d=%d" % (k, 2 + k) for k in range(8)) + ":" + ":".join("a%d=%d" % (8 + k, 10 + k) for k in range(4))
    lines = b.decode(chans, spec, "mcs48=romdata", RATE)
    got = [l.split(": ", 1)[1] for l in lines]
    exp = ["%04X:%02X" % (a, d) for r in ref for a, d in r[0]]
    assert got == exp, "sigrok mcs48:\n got %s\n exp %s" % (got, exp)
    assert got_a == [r[1] for r in ref], (got_a, [r[1] for r in ref])
    assert [(a, d) for a, d in board.reads] == [c for r in ref for c in r[0]], "the ROM model saw different reads than the reference"
    print("program memory reads decoded:", len(got), "  A at the end:", ["%02X" % a for a in got_a])
    print("PASS")


if __name__ == "__main__":
    main()
