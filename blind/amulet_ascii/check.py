"""Blind test, protocol amulet_ascii: the Amulet Technologies LCD "ASCII" serial protocol (host -> display), spoken by the chip.

Firmware: the EXISTING programs/uart_tx.pws, unchanged (a UART transmitter fed one byte per mailbox word).  The Amulet
ASCII protocol is plain 8N1 serial carrying command frames, so the work is on the host side: this file builds the command
frames (set byte / set word / set string variable, page change with checksum, get-variable requests) and pushes every byte
through the mailbox; the chip puts them on P0 at 115200 baud in real time (60 MHz clock).

Judge: sigrok `uart` stacked under `amulet_ascii` (the Amulet decoder).  Expected values are computed here, not in the firmware.
Three runs:
  1. SBV / SWV / SSV frames, 115200 baud, decoded by amulet_ascii as shipped; the decoded command, address and value must be
     exactly the payloads.  The raw bytes seen by the uart decoder must be exactly the bytes built here, with no framing errors.
  2. a second baud rate (38400) with different payloads, same judgement.
  3. page-change frames (A0 02 hi lo checksum): the shipped amulet_ascii crashes inside handle_page (it indexes self.page which is never
     created, calls putf() with two arguments and emit_cmd_end() with a bare int), killing the decode.  A private copy of the decoder with only those call
     signatures corrected (original text asserted first, decoding logic untouched) decodes the page index and checks the
     checksum itself.  Get-variable requests (D0..D4, DD, DE) are only compared at the byte level: the decoder ends them after
     the command byte (a decoder logic bug), so its output for them is not usable.

    cd /srv/asic-comp/blind/amulet_ascii && SIGROK_PREFIX=/tmp/sigrok/root python3 check.py
"""
import os
import re
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
os.environ.setdefault("SIGROK_PREFIX", "/tmp/sigrok/root")
from harness import Bench, step_defs, ROOT  # noqa: E402

CLOCK = 60_000_000      # the chip clock of the scenario; sigrok sample rate = real time at this clock
CMD = {"PAGE": 0xA0, "GBV": 0xD0, "GWV": 0xD1, "GSV": 0xD2, "GLV": 0xD3, "SBV": 0xD5, "SWV": 0xD6, "SSV": 0xD7,
       "GBVA": 0xDD, "GWVA": 0xDE}


# ---------------------------------------------------------------- the protocol, as the host builds it
def h2(v):
    return [ord(c) for c in "%02X" % v]


def h4(v):
    return [ord(c) for c in "%04X" % v]


def sbv(addr, val):
    return [CMD["SBV"]] + h2(addr) + h2(val)


def swv(addr, val):
    return [CMD["SWV"]] + h2(addr) + h4(val)


def ssv(addr, text):
    return [CMD["SSV"]] + h2(addr) + [ord(c) for c in text] + [0x00]


def get(name, addr):
    return [CMD[name]] + h2(addr)


def page(idx):
    body = [CMD["PAGE"], 0x02] + h2(idx)
    return body + [(-sum(body)) & 0xFF]            # the frame sums to 0 modulo 256


# ---------------------------------------------------------------- the bench
def transmit(stream, baud):
    """Push the bytes through the mailbox of the unchanged uart_tx.pws.  Returns the bench and the tick length."""
    tick = CLOCK / baud
    b = Bench()
    b.own_pins({0: 0})
    b.load(0, open(os.path.join(ROOT, "programs", "uart_tx.pws")).read(), step_defs(tick))
    b.start(0b0001)
    b.run(300)
    for byte in stream:
        b.send(0, byte)
        b.run(int(10 * tick) + 30)               # 10 bit times, plus a little slack: the stop bit is stretched slightly
    b.run(int(12 * tick))
    return b


def sigrok_lines(b, baud, stack, ann, prefix=None):
    old = os.environ["SIGROK_PREFIX"]
    if prefix:
        os.environ["SIGROK_PREFIX"] = prefix
    try:
        return [re.sub(r"^\S+:( |$)", "", l) for l in b.decode([("uo", 0)], "uart:rx=0:baudrate=%d%s" % (baud, stack), ann, rate=CLOCK)]
    finally:
        os.environ["SIGROK_PREFIX"] = old


def wire_bytes(b, baud):
    """The raw bytes the plain uart decoder sees on P0, and its warnings (framing errors etc.)."""
    lines = b.decode([("uo", 0)], "uart:rx=0:baudrate=%d:format=hex" % baud, "uart=rx-data:rx-warnings", rate=CLOCK)
    got, warn = [], []
    for l in lines:
        t = l.split(": ", 1)[1]
        (got if len(t) == 2 and all(c in "0123456789ABCDEF" for c in t) else warn).append(t)
    return [int(t, 16) for t in got], warn


# ---------------------------------------------------------------- parse amulet_ascii output into commands
BAD = ("Unknown", "aborted", "Illegal", "error", "not decoded", "not implemented", "Undocumented")


def parse(lines):
    """-> [(name, address, value)] from the annotations; asserts no warning text and that every command is opened and closed."""
    out, cur = [], None
    for t in lines:
        assert not any(w in t for w in BAD), "decoder warning: %r in %r" % (t, lines)
        if t.startswith("Command: "):
            name = t[t.rindex("(") + 1:-1]
            if cur is None:
                cur = {"name": name}
            else:                                   # the closing annotation of the command row
                assert cur["name"] == name and "val" in cur, (cur, t)
                out.append((name, cur["addr"], cur["val"]))
                cur = None
        elif t.startswith("Address: "):
            cur["addr"] = int(t.split(": ")[1], 16)
        elif t.startswith("Value:"):
            v = t.split(":", 1)[1].strip()      # (the harness strips trailing blanks, so no payload ends in a space)
            cur["val"] = int(v, 16) if cur["name"] in ("SBV", "SWV") else v
        elif t.startswith("Page index: "):
            cur["addr"] = None
            cur["val"] = int(t.split(": 0x")[1], 16)
        elif t == "Checksum OK":
            cur["cs_ok"] = True
    assert cur is None, "a command was left open: %r" % cur
    return out


def run_clean(baud, cmds):
    """cmds: list of (name, addr, value).  Builds the frames, sends them, and compares both sigrok levels."""
    frames = []
    for name, addr, val in cmds:
        frames.append({"SBV": sbv, "SWV": swv, "SSV": ssv}[name](addr, val))
    stream = [x for f in frames for x in f]
    b = transmit(stream, baud)
    got, warn = wire_bytes(b, baud)
    assert not warn, "uart decoder warnings: %r" % warn
    assert got == stream, "wire bytes differ:\n sent %r\n got  %r" % (stream, got)
    dec = parse(sigrok_lines(b, baud, ",amulet_ascii", "amulet_ascii"))
    assert dec == cmds, "amulet_ascii decoded\n %r\nexpected\n %r" % (dec, cmds)
    return len(stream), b


# ---------------------------------------------------------------- private patched decoder for the page change (crash fix only)
PATCHES = [
    ("        self.cmdstate = None\n", "        self.cmdstate = None\n        self.page = [0, 0]\n"),      # PAGE: self.page is never created
    ("self.putf(Ann.WARN, ['Soft reset', 'Reset'])", "self.putf([Ann.WARN, ['Soft reset', 'Reset']])"),
    ("self.putf(Ann.FIELD, ['Page index: 0x%s' % page,\n                                      'Page: 0x%s' % page, '0x%s' % page])",
     "self.putf([Ann.FIELD, ['Page index: 0x%s' % page,\n                                      'Page: 0x%s' % page, '0x%s' % page]])"),
    ("self.emit_cmd_end(Ann.PAGE)", "self.emit_cmd_end([Ann.PAGE, self.cmd_ann_list()])"),    # emit_cmd_end() wants [class, texts]
]


def patched_prefix():
    real = os.environ["SIGROK_PREFIX"]
    root = tempfile.mkdtemp(prefix="amulet_sigrok_")
    dd_new = os.path.join(root, "usr/share/libsigrokdecode/decoders")
    os.makedirs(dd_new)
    for sub in ("usr/lib", "usr/bin"):
        os.symlink(os.path.join(real, sub), os.path.join(root, sub))
    dd = os.path.join(real, "usr/share/libsigrokdecode/decoders")
    for name in os.listdir(dd):
        if name != "amulet_ascii":
            os.symlink(os.path.join(dd, name), os.path.join(dd_new, name))
    os.makedirs(os.path.join(dd_new, "amulet_ascii"))
    for name in os.listdir(os.path.join(dd, "amulet_ascii")):
        if name not in ("pd.py", "__pycache__"):
            shutil.copy(os.path.join(dd, "amulet_ascii", name), os.path.join(dd_new, "amulet_ascii", name))
    src = open(os.path.join(dd, "amulet_ascii", "pd.py")).read()
    for old, new in PATCHES:
        assert src.count(old) == 1, "the amulet_ascii decoder is not the version this check was written against: %r" % old
        src = src.replace(old, new)
    open(os.path.join(dd_new, "amulet_ascii", "pd.py"), "w").write(src)
    return root


def run_pages(baud, idxs, reads):
    stream = []
    for i in idxs:
        stream += page(i)
    for name, addr in reads:
        stream += get(name, addr)
    b = transmit(stream, baud)
    got, warn = wire_bytes(b, baud)
    assert not warn, "uart decoder warnings: %r" % warn
    assert got == stream, "wire bytes differ:\n sent %r\n got  %r" % (stream, got)
    return stream, b


def main():
    # 1. real time at 115200 baud, as shipped decoder
    cmds1 = [
        ("SBV", 0x12, 0xAB),
        ("SWV", 0x20, 0xBEEF),
        ("SSV", 0x30, "Hello, Amulet!"),
        ("SBV", 0xFF, 0x00),
        ("SWV", 0x00, 0x0001),
        ("SSV", 0x41, "T=23.5C"),
        ("SSV", 0x42, ""),                    # empty string: just the terminator
        ("SBV", 0x7E, 0x5A),
        ("SWV", 0x80, 0xFFFF),
    ]
    n1, b1 = run_clean(115200, cmds1)
    print("run 1: 115200 baud, %d bytes, %d commands: sigrok amulet_ascii agrees" % (n1, len(cmds1)))
    # control: the check must be able to fail (expected value mutated -> the comparison must differ)
    dec = parse(sigrok_lines(b1, 115200, ",amulet_ascii", "amulet_ascii"))
    assert dec != cmds1[:2] + [("SSV", 0x30, "Hello, Amulet?")] + cmds1[3:], "mutation not detected"
    assert dec != cmds1[:-1], "dropped command not detected"

    # 2. another baud rate and other payloads
    cmds2 = [
        ("SSV", 0x10, "Pinwheel"),
        ("SWV", 0x11, 0x1234),
        ("SBV", 0x12, 0xC3),
        ("SSV", 0xA5, "0123456789"),
    ]
    n2, _ = run_clean(38400, cmds2)
    print("run 2: 38400 baud, %d bytes, %d commands: sigrok amulet_ascii agrees" % (n2, len(cmds2)))

    # 3. page changes (patched decoder) and get-variable requests (byte level)
    idxs = [0x01, 0x2A, 0xFE]
    reads = [("GBV", 0x12), ("GWV", 0x20), ("GSV", 0x30), ("GLV", 0x31), ("GBVA", 0x40), ("GWVA", 0x50)]
    stream, b3 = run_pages(115200, idxs, reads)
    pre = patched_prefix()
    try:
        lines = sigrok_lines(b3, 115200, ",amulet_ascii", "amulet_ascii=field:warning", prefix=pre)
    finally:
        shutil.rmtree(pre, ignore_errors=True)
    pages = [l for l in lines if l.startswith("Page index: ")]
    assert pages == ["Page index: 0x%02X" % i for i in idxs], pages
    assert lines.count("Checksum OK") == len(idxs), lines
    assert not any("Checksum error" in l for l in lines), lines
    # control: a page frame with a wrong checksum byte must be reported by the decoder
    bad = page(0x07)
    bad[-1] ^= 0x10
    b4 = transmit(bad, 115200)
    pre = patched_prefix()
    try:
        lines4 = sigrok_lines(b4, 115200, ",amulet_ascii", "amulet_ascii=field:warning", prefix=pre)
    finally:
        shutil.rmtree(pre, ignore_errors=True)
    assert "Checksum error" in lines4 and "Checksum OK" not in lines4, lines4
    print("run 3: %d page changes decoded with checksum OK (patched decoder), a corrupted checksum is flagged; %d get-requests verified at byte level" % (len(idxs), len(reads)))
    print("PASS")


if __name__ == "__main__":
    main()
