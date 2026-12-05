"""Reference model of one Pinwheel thread, used to check the RTL.

It covers everything that does not touch pins, timers or mailboxes, which is
what the random lockstep test generates.
"""

M16 = 0xFFFF


class Thread:
    def __init__(self, tid, imem):
        self.tid = tid
        self.imem = imem
        self.r = [0] * 8
        self.pc = 0
        self.f = 0
        self.lr = 0
        self.halted = False
        self.steps = 0

    def step(self):
        w = self.imem[self.pc]
        op, d, s, imm = w >> 11, (w >> 8) & 7, (w >> 5) & 7, w & 0xFF
        r = self.r
        npc = (self.pc + 1) & 0xFF
        sx = imm - 256 if imm & 0x80 else imm
        if op == 0:
            pass
        elif op == 1:
            self.halted = True
        elif op == 2:
            npc = self.lr
        elif op == 4:
            r[d] = imm
        elif op == 5:
            r[d] = (imm << 8) | (r[d] & 0xFF)
        elif op == 6:
            r[d] = (r[d] + sx) & M16
        elif op == 7:
            r[d] = r[d] & imm
        elif op == 8:
            r[d] = r[d] | imm
        elif op == 9:
            r[d] = r[d] ^ imm
        elif op == 10:
            r[d] = r[s]
        elif op == 11:
            r[d] = (r[d] + r[s]) & M16
        elif op == 12:
            r[d] = (r[d] - r[s]) & M16
        elif op == 13:
            r[d] = r[d] & r[s]
        elif op == 14:
            r[d] = r[d] | r[s]
        elif op == 15:
            r[d] = r[d] ^ r[s]
        elif op == 16:
            r[d] = (r[d] << (imm & 15)) & M16
        elif op == 17:
            r[d] = r[d] >> (imm & 15)
        elif op == 18:
            self.f = int(r[d] == 0)
        elif op == 19:
            self.f = (r[d] >> (imm & 15)) & 1
        elif op == 20:
            self.f = int(r[d] == r[s])
        elif op == 21:
            self.f = int(r[d] < r[s])
        elif op == 22:
            self.f = int(r[d] == imm)
        elif op == 24:
            npc = imm
        elif op == 25:
            if self.f:
                npc = imm
        elif op == 26:
            if not self.f:
                npc = imm
        elif op == 27:
            self.lr = (self.pc + 1) & 0xFF
            npc = imm
        elif op == 28:
            r[d] = (r[d] - 1) & M16
            if r[d] != 0:
                npc = imm
        elif op == 30 and (w & 31) == 5:
            r[d] = self.tid
        else:
            raise ValueError(f"model does not handle opcode {op}")
        self.pc = npc
        self.steps += 1

    def run(self, limit=100000):
        while not self.halted and self.steps < limit:
            self.step()
        return self.halted
