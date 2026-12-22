"""Blind test, protocol pan1321: Panasonic PAN1321 Bluetooth module, AT-style text commands and replies over UART (sigrok `pan1321`
stacked on `uart`).

Firmware: blind/pan1321/firmware.pws (new, a uart_tx.pws with the output pin chosen by -D PIN), loaded twice:
  thread 0, PIN=0: P0 is the host's TX line (the AT commands),   -> sigrok uart `tx`, pan1321 direction TX (host command)
  thread 1, PIN=1: P1 is the module's TX line (the replies),     -> sigrok uart `rx`, pan1321 direction RX (device reply)
Every byte of every line passes through the thread's mailbox. The chip plays both ends of a short conversation (host speaks, module
answers); the two UART lines are separate wires, as on the real module.

Judge: `uart:rx=P1:tx=P0` -> `pan1321`. Expected values are computed here from the payload fields (command, parameters), not in the firmware:
the decoder must report each host command with its parameters (PIN, BT name, data bytes, ...) and each reply, in order per direction,
with no warnings; the plain uart decoder must see exactly the bytes built here on each wire, with no framing errors.

    cd /srv/asic-comp/blind/pan1321 && SIGROK_PREFIX=/tmp/sigrok/root python3 check.py
"""
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
os.environ.setdefault("SIGROK_PREFIX", "/tmp/sigrok/root")
from harness import Bench, step_defs  # noqa: E402

CLOCK = 60_000_000          # sigrok sample rate = real time at the 60 MHz chip clock
TXPIN, RXPIN = 0, 1         # P0: host -> module,  P1: module -> host
BASE = {0: 0, 1: 60}        # program base address of the two threads (the program is about 28 words)
FW = open(os.path.join(HERE, "firmware.pws")).read()


# ------------------------------------------------------------ the protocol, as the host builds it (PAN1321 AT command set)
def line(s):
    return s + "\r\n"


def jaac(auto):                 # AT+JAAC=<auto_accept>
    return "AT+JAAC=%d" % auto


def jpro(on):                   # AT+JPRO=<mode>
    return "AT+JPRO=%d" % on


def jres():                     # AT+JRES
    return "AT+JRES"


def jsda(data):                 # AT+JSDA=<len 3 digits>,<data>
    return "AT+JSDA=%03d,%s" % (len(data), data)


def jsec(secmode, pin):         # AT+JSEC=<secmode>,<linkkey_info>,<pintype>,<pinlen>,<pin>   (fixed PIN: pintype 2)
    return "AT+JSEC=%d,1,2,%02d,%s" % (secmode, len(pin), pin)


def jsln(name):                 # AT+JSLN=<namelen 2 digits>,<name>
    return "AT+JSLN=%02d,%s" % (len(name), name)


# ------------------------------------------------------------ what a conversation turns into
class Step:
    def __init__(self, who, text, expect):
        self.who, self.text, self.expect = who, text, expect       # who: "host" or "module"


def host(cmd, expect):
    return Step("host", line(cmd), expect)


def module(rep, expect):
    return Step("module", line(rep), expect)


def conversation1():
    pin, name, data = "4711", "Pinwheel1", "hello"
    return [
        host(jres(), "Triggering a software reset"),
        module("ROK", "Device initialized correctly"),
        host(jsec(3, pin), 'Host set the Bluetooth PIN to "%s"' % pin),
        module("OK", "Device acknowledged last command"),
        host(jsln(name), 'Host set the Bluetooth name to "%s"' % name),
        module("OK", "Device acknowledged last command"),
        host(jaac(1), "Auto-accept new connections"),
        module("OK", "Device acknowledged last command"),
        host(jsda(data), "Sending %d data bytes: %s" % (len(data), " ".join("%02x" % ord(c) for c in data))),
        module("ERR=3", "Device sent error code 3"),
    ]


def conversation2():
    pin, name, data = "0042", "Alpha", "BT-0123456789"       # (a comma in the data would break the decoder's split on ",")
    return [
        host(jpro(1), "Entering production mode"),
        module("OK", "Device acknowledged last command"),
        host(jsec(1, pin), 'Host set the Bluetooth PIN to "%s"' % pin),
        module("OK", "Device acknowledged last command"),
        host(jsln(name), 'Host set the Bluetooth name to "%s"' % name),
        module("ERR=12", "Device sent error code 12"),
        host(jsda(data), "Sending %d data bytes: %s" % (len(data), " ".join("%02x" % ord(c) for c in data))),
        module("OK", "Device acknowledged last command"),
        host(jaac(0), "Don't auto-accept new connections"),
        module("OK", "Device acknowledged last command"),
        host(jpro(0), "Leaving production mode"),
        module("OK", "Device acknowledged last command"),
    ]


# ------------------------------------------------------------ the bench
def run(conv, baud, tick_gap_bits=14):
    tick = CLOCK / baud
    b = Bench()
    b.own_pins({TXPIN: 0, RXPIN: 1})
    for t in (0, 1):
        d = dict(step_defs(tick))
        d["PIN"] = t                                  # thread t drives pin t
        b.load(t, FW, d, base=BASE[t])
    b.start(0b0011)
    b.run(300)
    for st in conv:
        th = 0 if st.who == "host" else 1
        for ch in st.text:
            b.send(th, ord(ch))
            b.run(int(10 * tick) + 30)
        b.run(int(tick_gap_bits * tick))              # a pause between lines
    b.run(int(12 * tick))
    return b


def wire_bytes(b, baud):
    """The raw bytes the plain uart decoder sees on each wire, and its warnings."""
    res = {}
    for name, pin in (("host", TXPIN), ("module", RXPIN)):
        lines = b.decode([("uo", pin)], "uart:rx=0:baudrate=%d:format=hex" % baud, "uart=rx-data:rx-warnings", rate=CLOCK)
        got, warn = [], []
        for l in lines:
            t = l.split(": ", 1)[1]
            (got if re.fullmatch(r"[0-9A-F]{2}", t) else warn).append(t)
        res[name] = ([int(t, 16) for t in got], warn)
    return res


def pan_lines(b, baud, cls):
    lines = b.decode([("uo", RXPIN), ("uo", TXPIN)], "uart:rx=0:tx=1:baudrate=%d,pan1321" % baud, "pan1321=" + cls, rate=CLOCK)
    return [re.sub(r"^pan1321-\d+: ", "", l) for l in lines]


def judge(conv, baud, label):
    b = run(conv, baud)
    # 1. the wires carry exactly the bytes built here
    w = wire_bytes(b, baud)
    for who in ("host", "module"):
        want = [ord(c) for st in conv if st.who == who for c in st.text]
        got, warn = w[who]
        assert not warn, "%s: uart warnings on the %s wire: %r" % (label, who, warn)
        assert got == want, "%s: %s wire: expected %r, decoded %r" % (label, who, bytes(want), bytes(got))
    # 2. pan1321 decodes every line, host commands and module replies, in order per direction, with no warnings
    assert pan_lines(b, baud, "warnings") == [], "%s: pan1321 warnings: %r" % (label, pan_lines(b, baud, "warnings"))
    got = pan_lines(b, baud, "text-verbose")
    # the two directions are decoded independently; compare per direction by classifying with the known reply texts
    replies = [s.expect for s in conv if s.who == "module"]
    cmds = [s.expect for s in conv if s.who == "host"]
    g_rep = [g for g in got if g in set(replies)]
    g_cmd = [g for g in got if g not in set(replies)]
    assert g_cmd == cmds, "%s: host commands: expected %r, decoded %r" % (label, cmds, g_cmd)
    assert g_rep == replies, "%s: replies: expected %r, decoded %r" % (label, replies, g_rep)
    # and the full order as the decoder emits it is the conversation order
    assert got == [s.expect for s in conv], "%s: order: expected %r, decoded %r" % (label, [s.expect for s in conv], got)
    nb = sum(len(s.text) for s in conv)
    print("  %s: %d lines, %d bytes at %d baud decoded as sent" % (label, len(conv), nb, baud))
    return b


if __name__ == "__main__":
    judge(conversation1(), 115200, "run 1")
    judge(conversation2(), 38400, "run 2")
    print("PASS")
