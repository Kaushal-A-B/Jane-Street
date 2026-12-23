"""USB Power Delivery (BMC on the CC line) from the chip, decoded by sigrok's usb_power_delivery decoder.

Firmware: the existing programs/stream_tx.pws, unchanged (46 words, see NOTES.md). The host does ALL the protocol work: it builds the PD
message (header, data objects, CRC-32 from zlib), 4b5b-encodes it with preamble, SOP and EOP K-codes, expands it to biphase-mark (BMC)
half-cells and writes those levels into the data memory; the chip only plays the levels out of P0, one half-cell per tick.
Tick = 100 clocks = 1.667 us at 60 MHz, i.e. a real 300 kbit/s PD link. The chip's CRC unit is NOT used.

Expected values (header words, object words, CRC) are computed here from message fields, never in the firmware.
    SIGROK_PREFIX=/tmp/sigrok/root python3 check.py [--selftest]
"""
import os
import subprocess
import sys
import tempfile
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
os.environ.setdefault("SIGROK_PREFIX", "/tmp/sigrok/root")
from harness import Bench, step_defs, ROOT  # noqa: E402
import sigrok_util  # noqa: E402

TICK = 100                      # clocks per half-cell: 60 MHz / 200 = 300 kbit/s
RATE = 60_000_000               # real time at the chip's 60 MHz
GAP_CLOCKS = 2400               # 40 us between messages (tInterFrameGap is 25 us)

# ---- 4b5b (the PD table; the decoder's DEC4B5B is the inverse, independently written here from the USB PD spec)
ENC4B5B = {0x0: 0b11110, 0x1: 0b01001, 0x2: 0b10100, 0x3: 0b10101, 0x4: 0b01010, 0x5: 0b01011, 0x6: 0b01110, 0x7: 0b01111,
           0x8: 0b10010, 0x9: 0b10011, 0xA: 0b10110, 0xB: 0b10111, 0xC: 0b11010, 0xD: 0b11011, 0xE: 0b11100, 0xF: 0b11101}
SYNC1, SYNC2, SYNC3, RST1, RST2, EOP = 0b11000, 0b10001, 0b00110, 0b00111, 0b11001, 0b01101
SOP = [SYNC1, SYNC1, SYNC1, SYNC2]


# ---- message fields -> words
def header(mtype, nobj, power_role, data_role, rev, msgid):
    """rev: 1 = PD 2.0 (field 0), 2 = PD 3.0 (field 1). power_role 1 = source, data_role 1 = DFP."""
    return mtype | (data_role << 5) | ((rev - 1) << 6) | (power_role << 8) | (msgid << 9) | (nobj << 12)


def fixed_pdo(mv, ma, flags=0):
    return flags | ((mv // 50) << 10) | (ma // 10)


def pps_apdo(min_mv, max_mv, ma):
    return (3 << 30) | ((max_mv // 100) << 17) | ((min_mv // 100) << 8) | (ma // 50)


def rdo(pos, op_ma, max_ma, flags=0):
    return (pos << 28) | flags | ((op_ma // 10) << 10) | (max_ma // 10)


def crc32_of(head, objs):
    raw = head.to_bytes(2, "little") + b"".join(o.to_bytes(4, "little") for o in objs)
    return zlib.crc32(raw)


def symbols(head, objs):
    syms = list(SOP)
    words = [(head, 16)] + [(o, 32) for o in objs] + [(crc32_of(head, objs), 32)]
    for w, nbits in words:
        for k in range(0, nbits, 4):
            syms.append(ENC4B5B[(w >> k) & 0xF])
    syms.append(EOP)
    return syms


def message_bits(head, objs):
    bits = [i & 1 for i in range(64)]                     # preamble: 64 alternating bits starting with 0
    for s in symbols(head, objs):
        bits += [(s >> k) & 1 for k in range(5)]          # a 5-bit code goes out LSB first
    return bits


def bmc_levels(bits):
    """Biphase mark: a transition at the start of every bit, another in the middle of a 1. One level per half-cell.
    Starts from the idle level 1 (the player idles high). A last transition closes the final 0 bit (EOP ends in a 0 bit; the decoder
    sees a bit's end only as the next edge)."""
    lv, cur = [], 1
    for b in bits:
        cur ^= 1
        lv.append(cur)
        if b:
            cur ^= 1
        lv.append(cur)
    cur ^= 1
    lv.append(cur)
    return lv


# ---- the chip
def pack(lv):
    chunks = [sum(b << k for k, b in enumerate(lv[i:i + 16])) for i in range(0, len(lv), 16)]
    return chunks, len(lv) - 16 * (len(chunks) - 1)


def play(messages, mutate=None):
    b = Bench()
    b.own_pins({0: 0})
    b.load(0, open(os.path.join(ROOT, "programs", "stream_tx.pws")).read(), step_defs(TICK))
    b.start(0b0001)
    b.run(300)
    start = None
    for mi, (head, objs) in enumerate(messages):
        chunks, last = pack(bmc_levels(message_bits(head, objs)))
        assert len(chunks) < 150
        if mutate == "ram" and mi == 1:
            chunks[10] ^= 0x0004                          # one half-cell wrong in the data memory
        for k, w in enumerate(chunks):                    # the message reaches the pins through the data memory...
            b.ram_write(k, w)
        if start is None:
            start = b.cycle - 50
        b.send(0, len(chunks))                            # ...and the player starts on two mailbox words
        b.send(0, last)
        assert b.recv(0, limit=2_000_000) == 0, "player did not finish"
        b.run(GAP_CLOCKS)
    b.run(70_000)                                         # the decoder closes the last packet after 1 ms of silence
    assert (b.stat() >> 4) & 0xF == 0, "late flag set: a tick deadline was missed"
    return b, start


CLASSES = ["preamble", "sop", "header", "data", "crc", "eop", "warnings", "payload", "src", "snk", "type"]


def sigrok(b, start):
    """One sigrok-cli run per annotation class; returns {class: [text, ...]} in time order."""
    data = sigrok_util.samples(b, [("uo", 0)], start, None)
    with tempfile.NamedTemporaryFile(suffix=".bin", delete=False) as fh:
        fh.write(data)
        name = fh.name
    out = {}
    try:
        for c in CLASSES:
            cmd = ["sigrok-cli", "-I", f"binary:numchannels=1:samplerate={RATE}", "-i", name, "-P", "usb_power_delivery:fulltext=no",
                   "-A", "usb_power_delivery=" + c]
            r = subprocess.run(cmd, capture_output=True, text=True, env=sigrok_util._env(), timeout=900)
            assert r.returncode == 0, r.stderr[:300]
            out[c] = [l.split(": ", 1)[1] for l in r.stdout.splitlines() if l.strip()]
    finally:
        os.unlink(name)
    return out


def main():
    selftest = "--selftest" in sys.argv
    SRC, SNK = 1, 0
    # three source caps objects, GoodCRC from the sink, Request for the 9 V object, Accept, PS_RDY, a second Source_Capabilities
    src_caps = [fixed_pdo(5000, 3000, (1 << 29) | (1 << 26) | (1 << 25) | (1 << 24)), fixed_pdo(9000, 3000), pps_apdo(3300, 11000, 3000)]
    caps2 = [fixed_pdo(5000, 1500), fixed_pdo(12000, 2250)]
    msgs = [
        (header(1, 3, SRC, 1, 2, 0), src_caps),                      # Source_Capabilities, id 0
        (header(1, 0, SNK, 0, 2, 0), []),                            # GoodCRC (control, no objects), id 0
        (header(2, 1, SNK, 0, 2, 1), [rdo(2, 1500, 3000, 1 << 25)]),  # Request: object 2, 1.5 A operating, 3 A max, comm_cap
        (header(1, 0, SRC, 1, 2, 1), []),                            # GoodCRC from the source, id 1
        (header(3, 0, SRC, 1, 2, 2), []),                            # Accept
        (header(6, 0, SRC, 1, 2, 3), []),                            # PS_RDY
        (header(1, 2, SRC, 1, 1, 4), caps2),                         # Source_Capabilities, PD 2.0 header, id 4
    ]
    b, start = play(msgs, "ram" if selftest else None)
    got = sigrok(b, start)
    n = len(msgs)
    assert got["warnings"] == [], "sigrok warnings: %r" % got["warnings"]
    for c in ("preamble", "sop", "header", "crc", "eop"):
        assert len(got[c]) == n, f"sigrok found {len(got[c])} {c} annotations, sent {n} messages"
    assert got["sop"] == ["SOP"] * n, got["sop"]
    assert got["eop"] == ["EOP"] * n, got["eop"]
    assert got["header"] == ["H:%04x" % h for h, _ in msgs], got["header"]
    assert got["crc"] == ["CRC:%08x" % crc32_of(h, o) for h, o in msgs], got["crc"]
    assert got["data"] == ["[%d]%08x" % (k, o) for _, os_ in msgs for k, o in enumerate(os_)], got["data"]
    names = {(1, 0): "SOURCE CAP", (2, 0): "REQUEST", (1, 1): "GOOD CRC", (3, 1): "ACCEPT", (6, 1): "PS RDY"}
    exp_types = []
    for h, os_ in msgs:
        mt, cnt = h & 0xF, (h >> 12) & 7
        who = "SRC" if (h >> 8) & 1 else "SNK"
        exp_types.append("(r%d) %s[%d]: %s" % (((h >> 6) & 3) + 1, who, (h >> 9) & 7, names[(mt, 0 if cnt else 1)]))
    got_types = got["src"] + got["snk"]
    assert sorted(got_types) == sorted(exp_types), f"types {got_types} != {exp_types}"
    assert got["payload"] == [
        "[1] [Fixed] 5V 3A (15W) [dual_role_power] [comm_cap] [dual_role_data] [unchunked]",
        "[2] [Fixed] 9V 3A (27W)",
        "[3] [Programmable|PPS] 3.3/11V 3A",
        "[1] (PDO #2: Fixed 9V) 1.5A (operating) / 3A (max) [comm_cap]",
        "[1] [Fixed] 5V 1.5A (7.5W)",
        "[2] [Fixed] 12V 2.25A (27W)"], got["payload"]
    for i, (h, os_) in enumerate(msgs):
        print("  msg %d: %-40s head %04x  %d object(s)  CRC %08x" % (i, exp_types[i], h, len(os_), crc32_of(h, os_)))
    print("PASS: %d PD messages (2 Source_Capabilities incl. a PPS APDO, 2 GoodCRC, Accept, PS_RDY, 1 Request) at 300 kbit/s, decoded exactly" % len(msgs))


if __name__ == "__main__":
    main()
