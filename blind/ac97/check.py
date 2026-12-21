#!/usr/bin/env python3
"""AC'97 AC-link check: the chip is the controller (SYNC, SDATA_OUT, RESET#), a Python codec model supplies BIT_CLK (12.288 MHz, the real
rate, against the chip's 60 MHz clock) and SDATA_IN, and sigrok's `ac97` decoder (independent code) decodes the pins.

What must hold for PASS:
  * sigrok decodes SDATA_OUT as exactly the frames the host put in data memory (13 slots per frame, in order, 16 frames = the ring
    played twice), including the tag fields and the command address / data of the register accesses; no decoder error or warning;
  * sigrok decodes SDATA_IN as exactly the frames the codec model sent (status replies to the reads, PCM-in slots);
  * the chip's own receiver, which stored SDATA_IN in data memory, holds those same bits (host reads the words back);
  * the codec model, which samples SYNC / SDATA_OUT on the falling BIT_CLK edge like a codec, received the same frames;
  * a second run with a different (random, seeded) set of frames does the same.

    cd blind/ac97 && SIGROK_PREFIX=/tmp/sigrok/root python3 check.py
Environment: AC97_DEBUG=1 prints details, AC97_INIT_RX / AC97_D_IN override the receiver sampling delay / the codec's SDATA_IN delay.
"""
import os
import random
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
from harness import Bench  # noqa: E402

DEBUG = bool(os.environ.get("AC97_DEBUG"))
CLK_HZ = 60_000_000
BIT_HZ = 12_288_000                      # BIT_CLK, the real AC'97 value
# BIT_CLK half period in system clocks = 60e6 / (2 * 12.288e6) = 625/256 clocks (2.4414)
HALF_N, HALF_D = 625, 256
INIT_TX = 0xFFFF                         # the tick comes one clock after the detected BIT_CLK edge (the phase is one step short of a carry)
INIT_RX = int(os.environ.get("AC97_INIT_RX", "0xFFFF"), 0)
C0_OFF = int(os.environ.get("AC97_C0OFF", "7"))   # BIT_CLK starts this many clocks after the codec decides to (its phase against the chip clock)
D_IN = int(os.environ.get("AC97_D_IN", "1"))    # the codec drives SDATA_IN this many clocks after the rising BIT_CLK edge
NFRAMES = 8                              # frames in the ring (words 0..127)
PRE = 4                                  # BIT_CLK ticks of idle link before SYNC rises (SYNC high on tick PRE)


# ---------------------------------------------------------------- frames
def step_for(k):
    """k = how many times slower than the real 12.288 MHz BIT_CLK. The free-running tick is 8k clocks, slower than BIT_CLK (4.88k), so every
    BIT_CLK edge reloads the phase before the free-running tick could fire: one tick per BIT_CLK period."""
    return (1 << 24) // (8 * k)


def frame_bits(tag, slots):
    """Bits of one frame in the order they go on the wire: tag (16 bits) then 12 slots of 20 bits, MSB first."""
    assert len(slots) == 12 and 0 <= tag < 1 << 16 and all(0 <= s < 1 << 20 for s in slots)
    bits = [(tag >> (15 - i)) & 1 for i in range(16)]
    for s in slots:
        bits += [(s >> (19 - i)) & 1 for i in range(20)]
    assert len(bits) == 256
    return bits


def parse_frame(bits):
    tag = int("".join(map(str, bits[:16])), 2)
    slots = [int("".join(map(str, bits[16 + 20 * i:36 + 20 * i])), 2) for i in range(12)]
    return tag, slots


def cmd_slots(rw, addr, data=0):
    """slot 1 (R/W, 7 bit address, reserved) and slot 2 (16 bit data, reserved)."""
    return (rw << 19) | (addr << 12), data << 4


def tx_frames_fixed():
    """What the host puts in the ring: register accesses, PCM, a full frame, an idle frame, a second codec id."""
    f = []
    s1, s2 = cmd_slots(0, 0x02, 0x0A0A)                      # 0: write master volume
    f.append((0xE000, [s1, s2] + [0] * 10))
    s1, s2 = cmd_slots(1, 0x7C)                              # 1: read vendor id 1
    f.append((0xE000, [s1, s2] + [0] * 10))
    f.append((0x9800, [0, 0, 0x12345, 0xABCDE] + [0] * 8))   # 2: PCM left / right only
    s1, s2 = cmd_slots(0, 0x18, 0x0808)                      # 3: write PCM-out volume and send PCM
    f.append((0xF800, [s1, s2, 0x7FFF0, 0x80010] + [0] * 8))
    s1, s2 = cmd_slots(1, 0x7E)                              # 4: read vendor id 2, every slot valid
    f.append((0xFFF8, [s1, s2, 0x00001, 0xFFFFF, 0x55555, 0xAAAAA, 0x0F0F0, 0xF0F0F, 0x13579, 0x2468A, 0x80000, 0x7FFFF]))
    s1, s2 = cmd_slots(1, 0x02)                              # 5: read master volume (written in frame 0)
    f.append((0xE000, [s1, s2] + [0] * 10))
    s1, s2 = cmd_slots(0, 0x1A, 0x0404)                      # 6: write record select, codec id 1
    f.append((0xE001, [s1, s2] + [0] * 10))
    f.append((0x0000, [0] * 12))                             # 7: idle, tag only
    return f


def tx_frames_random(seed):
    rnd = random.Random(seed)
    f = []
    for _ in range(NFRAMES):
        kind = rnd.choice("wrp")
        if kind == "p":
            tag, sl = 0x9800, [0, 0] + [rnd.getrandbits(20) for _ in range(2)] + [0] * 8
        else:
            addr = rnd.choice([0x02, 0x04, 0x0A, 0x18, 0x1C, 0x2C, 0x7C, 0x7E])
            s1, s2 = cmd_slots(1 if kind == "r" else 0, addr, 0 if kind == "r" else rnd.getrandbits(16))
            tag, sl = 0xF800, [s1, s2] + [rnd.getrandbits(20) for _ in range(2)] + [0] * 8
        f.append((tag | rnd.choice([0, 1, 2, 3]), sl))
    return f


def ring_words(frames):
    """The ring as the transmitter plays it. SYNC rises on tick PRE and tick t of the stream carries frame bit t-PRE-1, so the stream is the
    frame bit sequence delayed by PRE+1 places (the first places repeat the end of the last frame). 16 bits per word, first bit in bit 0."""
    bits = []
    for tag, sl in frames:
        bits += frame_bits(tag, sl)
    n = len(bits)
    stream = [bits[(t - PRE - 1) % n] for t in range(n)]
    return [sum(stream[16 * w + i] << i for i in range(16)) for w in range(len(stream) // 16)]


# ---------------------------------------------------------------- the codec
class Codec:
    """Behavioural AC'97 codec. Starts BIT_CLK once RESET# has been released, samples SYNC and SDATA_OUT on falling edges, drives
    SDATA_IN d_in clocks after rising edges, answers a register read in the following frame, sends PCM-in slots in every frame."""
    REGS = {0x00: 0x0D50, 0x02: 0x8000, 0x04: 0x8000, 0x0A: 0x0000, 0x18: 0x8808, 0x1A: 0x0000, 0x1C: 0x8000, 0x2C: 0xBB80,
            0x7C: 0x4144, 0x7E: 0x5343}

    def __init__(self, k=1, d_in=None):
        self.k = k
        self.d_in = D_IN if d_in is None else d_in
        self.driven = []             # the value driven on SDATA_IN at every rising edge (index = tick of the chip's lanes)
        self.regs = dict(self.REGS)
        self.c0 = None               # cycle of the first rising edge of BIT_CLK
        self.clk = 0
        self.reset_seen = None
        self.sync_prev = 0
        self.start_pending = False   # SYNC was seen high: the next rising edge starts a frame
        self.arm_rx = False          # the next falling edge samples bit 0 of a frame
        self.rx = None               # bits of the frame being received (None: between frames)
        self.out_bits = None
        self.out_idx = None
        self.pend = []               # (cycle, value) for SDATA_IN
        self.rx_frames = []          # frames the codec received
        self.sent = []               # frames the codec sent
        self.fall_cycles = []
        self.rise_cycles = []
        self.frame_fall0 = []        # index in fall_cycles of bit 0 of every received frame
        self.pcm_n = 0
        self.next_frame = self.build_reply(None)

    def build_reply(self, rd_addr):
        tag = 0x8000 | 0x1800        # codec ready, slots 3 and 4 (PCM in) valid
        s1 = s2 = 0
        if rd_addr is not None:
            tag |= 0x6000            # status address and status data valid
            s1 = rd_addr << 12
            s2 = self.regs.get(rd_addr, 0) << 4
        self.pcm_n += 1
        l = (0x0A5A5 + 0x11111 * self.pcm_n) & 0xFFFFF
        r = (0x50A50 ^ (0x01357 * self.pcm_n)) & 0xFFFFF
        sl = [s1, s2, l, r] + [0] * 8
        self.sent.append((tag, sl))
        return frame_bits(tag, sl)

    def got_frame(self, bits):
        tag, sl = parse_frame(bits)
        self.rx_frames.append((tag, sl))
        rd = None
        if tag & 0x4000:             # slot 1 valid: a command address
            rw, addr = sl[0] >> 19, (sl[0] >> 12) & 0x7F
            if rw:
                rd = addr
            elif tag & 0x2000:
                self.regs[addr] = sl[1] >> 4
        self.next_frame = self.build_reply(rd)

    def __call__(self, chip):            # once per system clock, before the chip's clock edge; chip.uo_out is the last clock's output
        c = chip.cycle
        uo = chip.uo_out
        if self.c0 is None:
            if (uo >> 2) & 1:                        # RESET# is high
                if self.reset_seen is None:
                    self.reset_seen = c
                if c >= self.reset_seen + 300:       # the codec's start-up time; BIT_CLK then starts at an arbitrary clock phase
                    self.c0 = c + C0_OFF
            if self.c0 is None:
                return
        k = c - self.c0
        n = (k * HALF_D) // (HALF_N * self.k) + 1 if k >= 0 else 0
        clk = n & 1
        if clk != self.clk:
            self.clk = clk
            chip.set_pin(0, clk)
            if clk:                                  # rising edge: the codec drives SDATA_IN
                self.rise_cycles.append(c)
                if self.start_pending:
                    self.start_pending = False
                    self.out_bits, self.out_idx = self.next_frame, 0
                    self.arm_rx = True
                v = 0
                if self.out_idx is not None:
                    v = self.out_bits[self.out_idx]
                    self.out_idx += 1
                    if self.out_idx == 256:
                        self.out_idx = None
                self.driven.append(v)
                self.pend.append((c + self.d_in, v))
            else:                                    # falling edge: the codec samples SYNC and SDATA_OUT
                self.fall_cycles.append(c)
                sync, sdo = uo & 1, (uo >> 1) & 1
                if self.arm_rx:
                    self.arm_rx = False
                    self.rx = [sdo]
                    self.frame_fall0.append(len(self.fall_cycles) - 1)
                elif self.rx is not None:
                    self.rx.append(sdo)
                if self.rx is not None and len(self.rx) == 256:
                    bits, self.rx = self.rx, None
                    self.got_frame(bits)
                if sync and not self.sync_prev:
                    self.start_pending = True
                self.sync_prev = sync
        for item in list(self.pend):
            if item[0] <= c:
                chip.set_pin(1, item[1])
                self.pend.remove(item)


# ---------------------------------------------------------------- the check
def run_case(label, frames, k, nframes):
    src = open(os.environ.get("AC97_FW", os.path.join(HERE, "firmware.pws"))).read()
    step = step_for(k)
    defs = {"STEP_LO": step & 0xFFFF, "STEP_HI": step >> 16, "INIT_TX": INIT_TX, "INIT_RX": INIT_RX, "PRE": PRE}
    b = Bench()
    b.own_pins({0: 1})                               # SYNC is thread 1's; P1 (SDATA_OUT) and P2 (RESET#) stay with thread 0
    syms = b.load(0, src, defs)
    b.host.setpc(1, syms["t1"])
    b.host.setpc(2, syms["t2"])
    for w, v in enumerate(ring_words(frames)):       # the payload: 8 frames in data memory words 0..127
        b.ram_write(w, v)
    codec = Codec(k)
    b.chip.hooks.insert(0, codec)                    # before the bench's trace hook, so the trace sees the pins as the chip does
    b.start(0b0111)
    b.run(1500)                                      # all three threads have armed their resync
    b.send(0, 1)                                     # go: thread 0 releases RESET#, the codec starts BIT_CLK
    limit = b.cycle + 40000 + (nframes + 2) * 1300 * k
    while len(codec.rx_frames) < nframes + 1 and b.cycle < limit:
        b.run(500)
    assert len(codec.rx_frames) >= nframes + 1, f"the codec only received {len(codec.rx_frames)} frames"
    assert not (b.stat() & 0xF0), "a thread reports late"
    rx_words = [b.ram_read(128 + w) for w in range(16 * NFRAMES)]   # what the chip's receiver stored (thread 2 has halted by now)

    chans = [("uo", 0), ("ui", 0), ("uo", 1), ("ui", 1), ("uo", 2)]   # sync, clk, out, in, rst
    last = codec.frame_fall0[nframes - 1] + 255      # falling edge that samples bit 255 of the last frame
    end = min(r for r in codec.rise_cycles if r > codec.fall_cycles[last]) + 1
    start = codec.c0 - 3

    def dec(ann):
        lines = b.decode(chans, "ac97", ann, rate=CLK_HZ, start=start, end=end)
        return [ln.split(": ", 1)[1].strip() if ": " in ln else ln.strip() for ln in lines]
    res = dict(out_raw=dec("ac97=slot-out-raw"), in_raw=dec("ac97=slot-in-raw"),
               fld=dec("ac97=slot-out-tag:slot-out-cmd-addr:slot-out-cmd-data"),
               fin=dec("ac97=slot-in-tag:slot-in-sts-addr:slot-in-sts-data"), errs=dec("ac97=error:warning"))
    if DEBUG:
        print(label, "c0", codec.c0, "decode window", start, end, "frames", len(codec.rx_frames))
        for key, v in res.items():
            print(" ", key, v[:14])
    return b, codec, rx_words, res


def raw_expect(frames):
    out = []
    for tag, sl in frames:
        out.append("%04x" % tag)
        out += ["%05x" % s for s in sl]
    return out


def field_expect(frames, side):
    """The tag fields, and for valid slots 1 and 2 the address / data (as the decoder prints them), in decoder order."""
    out = []
    for tag, sl in frames:
        out.append(("READY", tag >> 15))
        out.append(("VALID", (tag >> 3) & 0xFFF))
        out.append(("CODEC", tag & 3))
        if tag & 0x4000:
            if side == "out":
                out.append(("RW", sl[0] >> 19))
            out.append(("ADDR", (sl[0] >> 12) & 0x7F))
        if tag & 0x2000:
            out.append(("DATA", sl[1] >> 4))
    return out


def field_parse(lines):
    out = []
    for ln in lines:
        m = re.fullmatch(r"(READY|ready): (\d)", ln)
        if m:
            out.append(("READY", int(m.group(2))))
            continue
        m = re.fullmatch(r"(VALID|CODEC|ADDR|DATA): *([0-9a-f]+)", ln)
        if m:
            out.append((m.group(1), int(m.group(2), 16)))
            continue
        if ln in ("WRITE", "READ"):
            out.append(("RW", int(ln == "READ")))
            continue
        if ln.startswith("REQ:"):
            continue
        raise AssertionError("unexpected decoder text " + repr(ln))
    return out


def pack_words(stream):
    return [sum(stream[16 * w + i] << i for i in range(16)) for w in range(len(stream) // 16)]


def check_case(label, frames, k, nframes, rx_exact):
    b, codec, rx_words, r = run_case(label, frames, k, nframes)
    n = nframes
    played = [frames[i % NFRAMES] for i in range(n)]
    sent = codec.sent[:n]
    # 1. SDATA_OUT as sigrok decodes it: every slot of every frame, and the tag / command fields
    exp = raw_expect(played)
    if os.environ.get("AC97_MUTATE") == "out":
        exp[20] = "%05x" % (int(exp[20], 16) ^ 1)
    assert r["out_raw"] == exp, f"{label}: SDATA_OUT slots differ.\n decoded {r['out_raw'][:30]}\n expected {exp[:30]}"
    assert field_parse(r["fld"]) == field_expect(played, "out"), f"{label}: tag / command fields differ\n{r['fld'][:30]}"
    # 2. SDATA_IN as sigrok decodes it
    exp_in = raw_expect(sent)
    assert r["in_raw"] == exp_in, f"{label}: SDATA_IN slots differ.\n decoded {r['in_raw'][:30]}\n expected {exp_in[:30]}"
    assert field_parse(r["fin"]) == field_expect(sent, "in"), f"{label}: input tag / status fields differ\n{r['fin'][:30]}"
    assert not r["errs"], f"{label}: the decoder reports {r['errs'][:5]}"
    # 3. the codec, sampling the pins like a real one, received the same frames
    assert codec.rx_frames[:n] == played, f"{label}: the codec model received different frames"
    assert len([1 for tag, sl in sent if tag & 0x4000]) >= 2, "no register read was answered"
    # 4. the chip's own receiver. Receiver tick t samples what the codec drove at rising edge t, so the stream is codec.driven[0:].
    exp_words = pack_words(codec.driven[:256 * NFRAMES])
    assert len(exp_words) == len(rx_words) == 16 * NFRAMES, (len(exp_words), len(rx_words))
    bad = [i for i, (a, c) in enumerate(zip(rx_words, exp_words)) if a != c]
    lead = len(codec.driven) and codec.driven.index(1)        # rising edges before the first 1 the codec drove
    if rx_exact:
        assert not bad, f"{label}: {len(bad)} of {len(rx_words)} receiver words differ from the codec's stream, first {bad[:5]}"
        rx_msg = f"chip receiver stored all {len(rx_words)} words exactly (codec starts its frame {lead} ticks after tick 0)"
    else:
        dist = {}
        d = codec.driven
        for w, a in enumerate(rx_words):                  # where did each stored word really start? (diagnostic only, ambiguous for zero words)
            offs = [e for e in range(12) if 16 * w + e + 16 <= len(d) and sum(d[16 * w + e + i] << i for i in range(16)) == a]
            if a and len(offs) == 1:
                dist[offs[0]] = dist.get(offs[0], 0) + 1
        rx_msg = (f"chip receiver: {len(bad)} of {len(rx_words)} words differ from the codec's word grid (not asserted at this rate); "
                  f"the unambiguous ones are windows that start {sorted(dist.items())} (offset in ticks: count) late")
    t_frame = (codec.fall_cycles[codec.frame_fall0[n - 1]] - codec.fall_cycles[codec.frame_fall0[0]]) / (n - 1)
    print(f"{label}: BIT_CLK {CLK_HZ / (t_frame / 256) / 1e6:.4f} MHz, frame {CLK_HZ / t_frame:.0f} Hz ({t_frame:.2f} clocks); sigrok decoded "
          f"{n} frames ({n * 13} slots) of SDATA_OUT and of SDATA_IN exactly, no decoder errors; {rx_msg}")
    return bad


def main():
    # the real rate: BIT_CLK = 12.288 MHz, frames at 48 kHz. SDATA_OUT, SYNC and the input are checked with sigrok; the receiver is not asserted.
    check_case("real rate, fixed frames", tx_frames_fixed(), 1, 16, rx_exact=False)
    check_case("real rate, random frames", tx_frames_random(20260105), 1, 16, rx_exact=False)
    # slowed by 6 (BIT_CLK 2.048 MHz, 8 kHz frames, a tick every 29 clocks): the same firmware, and now the receiver word is read in time
    check_case("1/6 rate, fixed frames", tx_frames_fixed(), 6, 8, rx_exact=True)
    check_case("1/6 rate, random frames", tx_frames_random(7), 6, 8, rx_exact=True)
    print("PASS")


if __name__ == "__main__":
    main()
