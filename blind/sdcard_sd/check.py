#!/usr/bin/env python3
"""SD card, native SD bus (CMD + CLK + DAT0): the chip is the host, a Python card model answers, sigrok's `sdcard_sd` decodes the pins.

What must hold for PASS (every expected value is computed here, none in the firmware):
  * sigrok decodes CMD/CLK as exactly the token sequence of the session: the host commands (48-bit frames with CRC-7 made by the
    chip's CRC unit) and the card's responses (R1, R2, R3, R6, R7), bit for bit, and the decoder's own field decode (command index,
    argument, CRC) equals what check.py computed with an independent CRC-7;
  * the chip stored every response it received in data memory, equal to what the card model drove, and its reply word equals the
    number of clocks the card model waited (2, 3, 5, 8, ...);
  * the card model, which samples CMD and DAT0 on rising CLK edges like a card, received every command with a good CRC-7, and two
    data blocks of different length and content (32 and 64 bytes) with a good CRC-16 (computed by binascii.crc_hqx, independent);
  * the clock never ran late (the `late` flag of the thread stays 0) and the CLK frequency is what was asked for.
sigrok's sdcard_sd decoder reads only CMD and CLK: it never looks at DAT0..DAT3, so the data blocks are checked by the card model
(on the same pins), not by sigrok.

    cd blind/sdcard_sd && SIGROK_PREFIX=/tmp/sigrok/root python3 check.py
Environment: SD_TICK (clocks per half CLK period, default 80 -> 375 kHz), SD_DELAY (card output delay after rising CLK, clocks),
SD_MUTATE=cmd|resp|data makes the check fail on purpose, SD_DEBUG=1 prints the decoder output.
"""
import binascii
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
from harness import Bench, step_defs, ROOT  # noqa: E402

DEBUG = bool(os.environ.get("SD_DEBUG"))
TICK = int(os.environ.get("SD_TICK", "80"))            # clocks per half CLK period
DELAY = int(os.environ.get("SD_DELAY", "8"))           # card output delay after the rising CLK edge, in clocks
MUTATE = os.environ.get("SD_MUTATE", "")
CLK_HZ = 60_000_000
P_CLK, P_CMD, P_DAT0 = 1, 8, 9
RESP_BASE = 0xF0


# ---------------------------------------------------------------- independent reference functions (MSB first, bitwise)
def crc7(bits):
    c = 0
    for b in bits:
        fb = ((c >> 6) & 1) ^ b
        c = (c << 1) & 0x7F
        if fb:
            c ^= 0x09
    return c


def crc16(bits):
    c = 0
    for b in bits:
        fb = ((c >> 15) & 1) ^ b
        c = (c << 1) & 0xFFFF
        if fb:
            c ^= 0x1021
    return c


def bits_of(v, n):
    return [(v >> (n - 1 - i)) & 1 for i in range(n)]


def val(bits):
    v = 0
    for b in bits:
        v = (v << 1) | b
    return v


# known SD frames (from the SD physical layer spec examples) pin the reference down
assert crc7(bits_of(0x40, 8) + bits_of(0, 32)) == 0x4A            # CMD0: 40 00 00 00 00 95
assert crc7(bits_of(0x48, 8) + bits_of(0x1AA, 32)) == 0x43        # CMD8: 48 00 00 01 AA 87
assert crc7(bits_of(0x69, 8) + bits_of(0x40000000, 32)) == 0x3B   # ACMD41: 69 40 00 00 00 77
assert crc7(bits_of(0x51, 8) + bits_of(0, 32)) == 0x2A            # CMD17: 51 00 00 00 00 55
assert binascii.crc_hqx(b"123456789", 0) == 0x31C3 == crc16([b for x in b"123456789" for b in bits_of(x, 8)])


def host_frame(idx, arg):
    body = [0, 1] + bits_of(idx, 6) + bits_of(arg, 32)
    return body + bits_of(crc7(body), 7) + [1]


def card_frame(idx, arg32, kind="r1"):
    """Response token bits. r1/r6/r7: command index + 32 bit argument + CRC-7; r3: 0 0 111111 OCR 1111111 1."""
    if kind == "r3":
        return [0, 0] + [1] * 6 + bits_of(arg32, 32) + [1] * 7 + [1]
    body = [0, 0] + bits_of(idx, 6) + bits_of(arg32, 32)
    return body + bits_of(crc7(body), 7) + [1]


def card_r2(reg120):
    """R2: 0 0 111111 then the 128-bit register: 120 bits of data, CRC-7, end bit."""
    data = bits_of(reg120, 120)
    return [0, 0] + [1] * 6 + data + bits_of(crc7(data), 7) + [1]


# ---------------------------------------------------------------- the card
class Card:
    """A card model driven by CLK, CMD and DAT0 as the chip's pins show them; a hook on chip.hooks (runs every clock)."""

    def __init__(self, delay, ncrs):
        self.delay, self.ncrs = delay, list(ncrs)
        self.out_cmd = self.out_dat = 1
        self.pending = None               # (cycle, cmd, dat)
        self.clk = 0
        self.state = "idle"
        self.rx = []
        self.log = []                     # (idx, arg, crc_ok, tx_bit, end_bit) of every command received
        self.responses = []               # (idx or None, bits, ncr) of every response driven
        self.resp = None
        self.acmd = False
        self.polls = 0
        self.blocklen = 512
        self.await_block = False
        self.blocks = []                  # (data bytes, crc ok) received
        self.dstate = "idle"
        self.dat_rx = []
        self.dat_tx = []
        self.busy = 0
        self.rca = 0x4567
        self.ncr_used = 0
        self.cid = 0x03534453443332470100001234560100 >> 8      # 120 bits
        self.csd = 0x00260032 << 88 | 0x5B5900003B37 << 40 | 0x7F800A4000 >> 0
        self.csd &= (1 << 120) - 1
        self.ncount = 0
        self.edges = []                   # cycle of every rising CLK edge, for the frequency

    # pin levels on the shared lines, as the bench resolves them (chip drives when its output enable is on)
    def bus(self, chip):
        cmd = chip.pin(P_CMD) if chip.oe(P_CMD) else self.out_cmd
        dat = chip.pin(P_DAT0) if chip.oe(P_DAT0) else self.out_dat
        return cmd, dat

    def __call__(self, chip):
        if self.pending and chip.cycle >= self.pending[0]:
            _, self.out_cmd, self.out_dat = self.pending
            self.pending = None
        clk = chip.pin(P_CLK)
        cmd, dat = self.bus(chip)
        if clk and not self.clk:
            self.edges.append(chip.cycle)
            self.rising(chip, cmd, dat)
        self.clk = clk
        cmd, dat = self.bus(chip)
        chip.set_pin(P_CMD, cmd)
        chip.set_pin(P_DAT0, dat)

    def drive(self, chip, cmd=None, dat=None):
        c = self.out_cmd if self.pending is None else self.pending[1]
        d = self.out_dat if self.pending is None else self.pending[2]
        if cmd is not None:
            c = cmd
        if dat is not None:
            d = dat
        self.pending = (chip.cycle + self.delay, c, d)

    # ---- one rising CLK edge
    def rising(self, chip, cmd, dat):
        # CMD side
        if self.state == "idle":
            if cmd == 0:
                self.rx = [0]
                self.state = "rx"
        elif self.state == "rx":
            self.rx.append(cmd)
            if len(self.rx) == 48:
                self.got_command(chip, self.rx)
        elif self.state == "resp":
            self.step_resp(chip)
        # DAT0 side
        self.dat_edge(chip, dat)

    def got_command(self, chip, bits):
        idx, arg = val(bits[2:8]), val(bits[8:40])
        ok = crc7(bits[:40]) == val(bits[40:47]) and bits[0] == 0 and bits[1] == 1 and bits[47] == 1
        self.log.append((idx, arg, ok, bits[1], bits[47], self.acmd))
        self.state = "idle"
        resp = self.answer(idx, arg) if ok else None
        if resp is None:
            self.responses.append(None)
            return
        bits_out, kind = resp
        ncr = self.ncrs[len(self.responses) % len(self.ncrs)]
        self.resp = [bits_out, 0, ncr - 1, ncr]
        self.responses.append((bits_out, ncr))
        self.state = "resp"
        self.step_resp(chip)

    def step_resp(self, chip):
        bits_out, pos, wait, ncr = self.resp
        if pos >= len(bits_out):
            self.drive(chip, cmd=1)
            self.state = "idle"
            return
        if wait > 0:
            self.resp[2] = wait - 1
            return
        self.drive(chip, cmd=bits_out[pos])
        self.resp[1] = pos + 1

    def status(self, extra=0):
        return 0x00000900 | extra

    def answer(self, idx, arg):
        acmd, self.acmd = self.acmd, False
        if acmd and idx == 41:
            self.polls += 1
            ocr = 0x00FF8000 | (0x80000000 if self.polls >= 2 else 0)
            return card_frame(0x3F, ocr, "r3"), "r3"
        if idx == 0:
            return None
        if idx == 8:
            return card_frame(8, (arg & 0xFFF) | 0, "r1"), "r7"
        if idx == 55:
            self.acmd = True
            return card_frame(55, self.status(0x20), "r1"), "r1"
        if idx == 2:
            return card_r2(self.cid), "r2"
        if idx == 9:
            return card_r2(self.csd), "r2"
        if idx == 3:
            return card_frame(3, (self.rca << 16) | 0x0500, "r1"), "r6"
        if idx == 16:
            self.blocklen = arg
        if idx == 24:
            self.await_block = True
        return card_frame(idx, self.status(), "r1"), "r1"

    # ---- DAT0: a write block from the host, then the CRC status token and busy
    def dat_edge(self, chip, dat):
        if self.dstate == "idle":
            if self.await_block and self.state == "idle" and dat == 0:
                self.dstate, self.dat_rx = "rx", []
        elif self.dstate == "rx":
            self.dat_rx.append(dat)
            n = self.blocklen * 8
            if len(self.dat_rx) == n + 16 + 1:
                data_bits, crc_bits, end = self.dat_rx[:n], self.dat_rx[n:n + 16], self.dat_rx[n + 16]
                data = bytes(val(data_bits[i:i + 8]) for i in range(0, n, 8))
                ok = (val(crc_bits) == binascii.crc_hqx(data, 0)) and end == 1
                self.blocks.append((data, ok))
                self.await_block = False
                self.dat_tx = [0] + ([0, 1, 0] if ok else [1, 0, 1]) + [1]       # start, status 010 = accepted, end
                self.dstate, self.dwait = "tok", 1
        elif self.dstate == "tok":
            if self.dwait > 0:
                self.dwait -= 1
            elif self.dat_tx:
                self.drive(chip, dat=self.dat_tx.pop(0))
            else:
                self.busy = 6
                self.drive(chip, dat=0)                                       # busy: DAT0 low for 6 more clocks
                self.dstate = "busy"
        elif self.dstate == "busy":
            self.busy -= 1
            if self.busy <= 0:
                self.drive(chip, dat=1)
                self.dstate = "idle"


# ---------------------------------------------------------------- the host side
def wire(v, n):
    """Wire order: the first bit sent is bit 0."""
    return val(bits_of(v, n)[::-1]) if n else 0


def block_words(data):
    bits = [b for x in data for b in bits_of(x, 8)]
    assert len(bits) % 16 == 0
    return [sum(bits[16 * k + i] << i for i in range(16)) for k in range(len(bits) // 16)]


class Session:
    def __init__(self, b, card):
        self.b, self.card = b, card
        self.expected = []                # [("host"|"card", kind, bits)] in bus order (what sigrok must decode)
        self.t = 0

    def reply(self):
        return self.b.recv(0, limit=4000)

    def wait(self):
        self.b.send(0, 2 << 8)
        assert self.reply() == 0

    def cmd(self, idx, arg, resp):
        b, card = self.b, self.card
        nlog, nresp = len(card.log), len(card.responses)
        b.send(0, (1 << 8) | wire(idx, 6) | (resp << 6))
        b.send(0, wire(arg >> 16, 16))
        b.send(0, wire(arg & 0xFFFF, 16))
        r = self.reply()
        assert len(card.log) == nlog + 1, "the card did not see exactly one command"
        got = card.log[-1]
        assert got[:3] == (idx, arg, True), "card model received %r, sent %r" % (got, (idx, arg))
        assert got[3] == 1 and got[4] == 1                       # transmission bit (host) and end bit
        self.expected.append(("host", idx, host_frame(idx, arg if MUTATE != "cmd" else arg ^ 1)))
        out = card.responses[-1]
        if resp == 0:
            assert out is None and r == 0, (out, r)
            self.wait()                                          # 8 or more clocks after a frame; sigrok's decoder also needs them
            return None
        assert out is not None, "the card model did not answer CMD%d" % idx
        bits_out, ncr = out
        assert r == ncr, "chip counted %d clocks to the start bit, the card waited %d" % (r, ncr)
        assert len(bits_out) == (48 if resp == 1 else 136)
        # the chip's copy of the response in data memory
        n = len(bits_out)
        words = [b.ram_read(RESP_BASE + k) for k in range((n + 15) // 16)]
        want = [val(bits_out[16 * k:16 * k + 16]) for k in range(n // 16)]
        if n % 16:
            want.append(val(bits_out[16 * (n // 16):]))                   # last partial word right aligned
        if MUTATE == "resp":
            want[0] ^= 1
        assert words == want, "chip stored %s, card drove %s" % ([hex(w) for w in words], [hex(w) for w in want])
        self.expected.append(("card", idx, bits_out))
        self.wait()                                              # at least 8 clocks before the next command (N_CC)
        return bits_out

    def block(self, data):
        card, b = self.card, self.b
        words = block_words(data)
        for k, w in enumerate(words):
            b.ram_write(k, w)
        nb = len(card.blocks)
        b.send(0, (3 << 8) | len(words))
        assert self.reply() == 0
        self.wait()                                              # clocks for the status token and busy
        assert len(card.blocks) == nb + 1, "the card model saw no block"
        got, ok = card.blocks[-1]
        if MUTATE == "data":
            data = bytes([data[0] ^ 1]) + data[1:]
        assert got == data, "card received %s, sent %s" % (got.hex(), data.hex())
        assert ok, "CRC-16 of the block was wrong"


# ---------------------------------------------------------------- sigrok
CLASSES = ["bits", "field-cmd", "field-arg", "field-crc", "field-transmission"] + ["cmd%d" % i for i in range(64)] + ["acmd%d" % i for i in range(64)]


def decode(b):
    chans = [("bus", P_CMD - 8), ("uo", P_CLK), ("bus", P_DAT0 - 8), ("one", 0), ("one", 0), ("one", 0)]
    spec = "sdcard_sd:cmd=0:clk=1:dat0=2:dat1=3:dat2=4:dat3=5"
    lines = b.decode(chans, spec, "sdcard_sd=" + ":".join(CLASSES), rate=CLK_HZ)
    if DEBUG:
        print("\n".join(lines))
    return lines


def parse(lines):
    """The annotation texts in order, as (0, 0, text): sigrok-cli prints `sdcard_sd-1: text`."""
    out = []
    for ln in lines:
        m = re.match(r"sdcard_sd(?:-\d+)?:\s*(.*)$", ln.strip())
        if m:
            out.append((0, 0, m.group(1).strip()))
    return out


def main():
    b = Bench()
    b.own_pins({})                                               # thread 0 owns every pin
    syms = b.load(0, open(os.path.join(HERE, "firmware.pws")).read(), step_defs(TICK))
    b.start(0b0001)
    ncrs = [2, 3, 5, 8, 4, 2, 13, 6]
    card = Card(DELAY, ncrs)
    b.chip.hooks.append(card)
    b.run(300)
    s = Session(b, card)

    # power-up: at least 74 clocks with CMD high (two waits of 64), then the identification sequence
    s.wait()
    s.wait()
    s.cmd(0, 0, 0)                                               # GO_IDLE_STATE, no response
    s.cmd(8, 0x1AA, 1)                                           # SEND_IF_COND -> R7
    s.cmd(55, 0, 1)                                              # APP_CMD
    s.cmd(41, 0x00FF8000, 1)                                     # SD_SEND_OP_COND -> R3, card still busy
    s.cmd(55, 0, 1)
    s.cmd(41, 0x00FF8000, 1)                                     # R3, card ready
    s.cmd(2, 0, 2)                                               # ALL_SEND_CID -> R2 (136 bits)
    s.cmd(3, 0, 1)                                               # SEND_RELATIVE_ADDR -> R6
    rca = card.rca << 16
    s.cmd(9, rca, 2)                                             # SEND_CSD -> R2
    s.cmd(7, rca, 1)                                             # SELECT_CARD
    s.cmd(13, rca, 1)                                            # SEND_STATUS
    # write two blocks of different length and content (SDSC: the block length is set with CMD16)
    pay1 = bytes((0x30 + 7 * i) & 0xFF for i in range(32))
    pay2 = bytes([0xFF, 0x00, 0xA5, 0x5A] * 16)
    s.cmd(16, 32, 1)
    s.cmd(24, 0x200, 1)
    s.block(pay1)
    s.cmd(13, rca, 1)
    s.cmd(16, 64, 1)
    s.cmd(24, 0x400, 1)
    s.block(pay2)
    s.cmd(13, rca, 1)
    b.run(2000)

    stat = b.stat()
    late = (stat >> 4) & 0xF
    assert late & 1 == 0, "thread 0 reported a missed deadline (late)"

    # ---- the clock the chip generated
    e = card.edges
    per = [y - x for x, y in zip(e, e[1:])]
    run = [p for p in per if p < 1000]                                    # periods inside a command (gaps between commands are longer)
    assert set(run) == {2 * TICK}, "CLK periods %s, wanted %d clocks" % (sorted(set(run))[:6], 2 * TICK)
    f_clk = CLK_HZ / (2 * TICK)

    # ---- sigrok
    lines = parse(decode(b))
    assert lines, "sigrok decoded nothing"
    bits = [int(t) for _, _, t in lines if t in ("0", "1")]
    exp_bits = [x for _, _, bb in s.expected for x in bb]
    assert bits == exp_bits, "decoded %d bits, expected %d; first difference at bit %s" % (
        len(bits), len(exp_bits), next((i for i, (x, y) in enumerate(zip(bits, exp_bits)) if x != y), "end"))
    # the decoder's own field decode of every 48-bit token that it parses (host commands, R1, R6, R7)
    f_cmd = [t for _, _, t in lines if t.startswith("Command: ")]
    f_arg = [t for _, _, t in lines if t.startswith("Argument: 0x")]
    f_crc = [t for _, _, t in lines if t.startswith("CRC: 0x")]
    f_tx = [t for _, _, t in lines if t.startswith("Transmission: ")]
    want_cmd, want_arg, want_crc, want_tx = [], [], [], []
    cmd_names = {}
    nr3 = nr2 = 0
    for who, idx, bb in s.expected:
        want_tx.append("Transmission: " + ("host" if who == "host" else "card"))      # every token has one, R2 and R3 too
        if len(bb) == 136:
            nr2 += 1
            continue
        if bb[2:8] == [1] * 6 and who == "card" and bb[40:47] == [1] * 7:             # R3 has no fields
            nr3 += 1
            continue
        want_cmd.append(val(bb[2:8]))
        want_arg.append("Argument: 0x%08x" % val(bb[8:40]))
        want_crc.append("CRC: 0x%x" % val(bb[40:47]))
    got_cmd = [int(re.search(r"\((\d+)\)$", t).group(1)) for t in f_cmd]
    assert got_cmd == want_cmd, "decoder command indices %s, expected %s" % (got_cmd, want_cmd)
    assert f_arg == want_arg, "decoder arguments differ:\n%s\n%s" % (f_arg, want_arg)
    assert f_crc == want_crc, "decoder CRC fields differ:\n%s\n%s" % (f_crc, want_crc)
    assert f_tx == want_tx, "decoder transmission bits differ"
    # command names the decoder printed, in order, against what was sent; replies by type
    cmd_txt = [t for _, _, t in lines if re.match(r"A?CMD\d+ \(", t)]
    host = [(idx, bb) for who, idx, bb in s.expected if who == "host"]
    acmd_next = False
    want_names = []
    for idx, bb in host:
        want_names.append(("ACMD" if acmd_next else "CMD") + str(idx))
        acmd_next = idx == 55
    got_names = [re.match(r"(A?CMD\d+) \(", t).group(1) for t in cmd_txt]
    assert got_names == want_names, "decoder command names %s, expected %s" % (got_names, want_names)
    replies = [t for _, _, t in lines if t.startswith("Reply: ") or t == "R2"]
    assert replies.count("R2") == nr2 == 2 and sum(t == "Reply: R3" for t in replies) == nr3 == 2, replies
    # (the decoder's own text for CMD16 does not carry the block length: CMD16 is missing from its dispatch list, so the
    # argument is checked through the field decode above)
    # R7 echoes the check pattern and voltage: bits of the token
    r7 = [bb for who, idx, bb in s.expected if who == "card" and idx == 8][0]
    assert val(r7[8:40]) == 0x1AA

    # ---- the two data blocks
    assert [d for d, ok in card.blocks] == [pay1, pay2] and all(ok for _, ok in card.blocks)
    # the CRC-16 on the wire is the independent one (the card model compared it with binascii.crc_hqx; check the bit level too)
    assert [crc16([x for byte in d for x in bits_of(byte, 8)]) for d, _ in card.blocks] == [binascii.crc_hqx(d, 0) for d, _ in card.blocks]

    print("host commands %d, card responses %d (R1/R3/R6/R7: %d tokens of 48 bits, R2: %d of 136), blocks %d (%d and %d bytes)" % (
        len(host), len(s.expected) - len(host), len(s.expected) - len(host) - nr2, nr2, len(card.blocks), len(pay1), len(pay2)))
    print("CLK %.1f kHz (half period %d clocks), card response delays %s clocks, no late" % (f_clk / 1e3, TICK, sorted(set(ncrs))))
    print("PASS")


if __name__ == "__main__":
    main()
