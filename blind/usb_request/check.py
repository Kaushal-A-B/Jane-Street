"""USB control transfers (sigrok `usb_request` stacked on `usb_packet` on `usb_signalling`, low speed) on the Pinwheel model.

Firmware: blind/usb_request/firmware.pws (new, 132 words): a mailbox-driven packet sender. Token (PID, address, endpoint), data
(PID, length, bytes) and handshake packets; the serial unit does NRZI, stuffing, SE0; the CRC unit makes CRC5 and CRC16.
The chip is the USB HOST (D+ = P8, D- = P9, 1.5 Mbit/s at 60 MHz, so rate = real time).  It does not receive: the host side sequencing
(which token next, when to ACK) is done here in Python, one mailbox word per field.

The DEVICE is a Python model in this file. It sits on the pins: the bus the decoders see is resolved per clock (the chip drives D+/D- while its
output enable is on, the device drives them while it answers, otherwise the bus idles in J, D- pulled high). The device DECODES THE PINS (it
samples D+/D- at the bit centres, undoes NRZI and stuffing, checks the PID, CRC5 and CRC16) and answers from what it saw:
  SETUP + DATA0  -> ACK, then it works out the request;   IN -> DATA0/DATA1 (next up-to-8 bytes of the answer) or a zero-length DATA1;
  OUT + DATA     -> ACK;  host ACK -> next chunk;  SET_ADDRESS takes effect after its status stage, tokens for other addresses are ignored.
If the chip put anything wrong on the pins the device stays silent and this check fails (timeout).

Expected sigrok output is computed here from the requests the host meant to send and the descriptors the device model holds, never in
the firmware. sigrok's usb_request prints raw hex of the SETUP packet and the data, not request names; the names below are this file's.

Run:  cd /srv/asic-comp/blind/usb_request && SIGROK_PREFIX=/tmp/sigrok/root python3 check.py
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
from harness import Bench, step_defs  # noqa: E402
import protomodel as pm  # noqa: E402

P = int(os.environ.get("TICK", "40"))          # clocks per bit (40 = 1.5 Mbit/s at 60 MHz)
PID = {"OUT": 0x1, "IN": 0x9, "SETUP": 0xD, "DATA0": 0x3, "DATA1": 0xB, "ACK": 0x2, "NAK": 0xA}
PIDN = {v: k for k, v in PID.items()}

REQ_NAMES = {(0x80, 6): "GET_DESCRIPTOR", (0x00, 5): "SET_ADDRESS", (0x00, 9): "SET_CONFIGURATION", (0x21, 9): "SET_REPORT",
             (0x80, 0): "GET_STATUS", (0x40, 0x10): "vendor OUT 0x10"}

DEV_DESC = bytes([0x12, 0x01, 0x10, 0x01, 0x00, 0x00, 0x00, 0x08, 0x09, 0x12, 0x01, 0x00, 0x00, 0x01, 0x01, 0x02, 0x00, 0x01])
CFG_DESC = bytes([0x09, 0x02, 0x22, 0x00, 0x01, 0x01, 0x00, 0x80, 0x32,            # configuration, 34 bytes in all
                  0x09, 0x04, 0x00, 0x00, 0x01, 0x03, 0x01, 0x01, 0x00,            # interface 0: HID, boot keyboard
                  0x09, 0x21, 0x11, 0x01, 0x00, 0x01, 0x22, 0x3F, 0x00,            # HID descriptor
                  0x07, 0x05, 0x81, 0x03, 0x08, 0x00, 0x0A])                       # endpoint 1 IN, interrupt
STR1 = b"\x0c\x03" + "Rotor".encode("utf-16-le")
assert len(CFG_DESC) == 34 and len(STR1) == 12


def hexs(bs):
    return "".join(" %02X" % b for b in bs)


# ------------------------------------------------------------------ the device
class UsbDevice:
    def __init__(self, bench):
        self.b = bench
        self.state = (0, 1)                  # J
        self.hist = [(0, (0, 1))]            # (cycle, resolved bus state) at every change
        self.rx_start = None
        self.drv = None                      # (start_cycle, states) while the device drives the bus
        self.pending = None                  # (start_cycle, packet bytes) scheduled reply
        self.addr = 0
        self.new_addr = None
        self.stage = None
        self.tok = None
        self.log = []                        # (source H/D, cycle, text) of every packet on the bus, for the expected usb_packet row
        self.seen = []                       # packets the device decoded from the pins (host to device): bytes
        self.errors = []
        self.regs = {}                       # state the host changed: config, report, vendor data
        b = bench
        b.chip.hooks.append(lambda chip: self(chip.cycle))

    # ---- the wire
    def level(self, cycle):
        if self.drv:
            t0, st = self.drv
            i = (cycle - t0) // P
            if i < len(st):
                return st[i]
            self.drv = None
        return (0, 1)

    def busy(self):
        return self.drv is not None or self.pending is not None

    def __call__(self, cycle):
        b = self.b
        dev = self.level(cycle)
        lv = []
        for k, pin in enumerate((8, 9)):
            lv.append(b.out(pin) if b.oe(pin) else dev[k])
            b.set_pin(pin, lv[-1])
        st = tuple(lv)
        if st != self.state:
            self.hist.append((cycle, st))
            prev, self.state = self.state, st
            if self.drv is None and self.rx_start is None and st == (1, 0):
                self.rx_start = cycle
            elif self.rx_start is not None and st == (0, 0):
                self.packet_in(self.rx_start, cycle)
                self.rx_start = None
        if self.pending and cycle >= self.pending[0]:
            _, pkt = self.pending
            self.pending = None
            self.drv = (cycle, pm.usb_line_states(pkt, True))
            self.log.append(("D", cycle, self.text(pkt)))

    def state_at(self, c):
        s = (0, 1)
        for cy, v in self.hist:
            if cy > c:
                break
            s = v
        return s

    def text(self, pkt):
        """usb_packet's annotation for a packet (bytes after SYNC)."""
        n = PIDN[pkt[0] & 0xF]
        if n in ("SETUP", "IN", "OUT"):
            v = pkt[1] | (pkt[2] << 8)
            return "%s ADDR %d EP %d" % (n, v & 0x7F, (v >> 7) & 0xF)
        if n.startswith("DATA"):
            return "%s [%s ]" % (n, hexs(pkt[1:-2]))
        return n

    # ---- receive a host packet from the pins
    def packet_in(self, t0, t_se0):
        nb = (t_se0 - t0) // P
        samples = [self.state_at(t0 + k * P + P // 2) for k in range(nb + 1)]
        samples[-1] = (0, 0)
        try:
            data, errs, eop, tail = pm.usb_decode(samples)
        except AssertionError as e:
            self.errors.append(str(e))
            return
        if errs or tail or not data:
            self.errors.append("bad packet bits: errs=%d tail=%d" % (errs, tail))
            return
        pid = data[0]
        if (pid ^ (pid >> 4)) & 0xF != 0xF or (pid & 0xF) not in PIDN:
            self.errors.append("bad PID %02x" % pid)
            return
        kind = PIDN[pid & 0xF]
        self.log.append(("H", t0, self.text(data) if kind not in ("SETUP", "IN", "OUT") or len(data) == 3 else "?"))
        if kind in ("SETUP", "IN", "OUT"):
            if len(data) != 3:
                self.errors.append("short token"); return
            v = data[1] | (data[2] << 8)
            if pm.usb_crc5(v & 0x7FF) != v >> 11:
                self.errors.append("CRC5 error"); return
            addr, ep = v & 0x7F, (v >> 7) & 0xF
            self.tok = (kind, addr, ep) if addr == self.addr else None
            if self.tok and kind == "IN":
                self.on_in()
            self.seen.append(bytes(data))
        elif kind.startswith("DATA"):
            pl = data[1:-2]
            c = pm.usb_crc16(pl)
            if len(data) < 3 or data[-2:] != [c & 0xFF, c >> 8]:
                self.errors.append("CRC16 error"); return
            self.seen.append(bytes(data))
            if self.tok:
                self.on_data(kind, bytes(pl))
        elif kind == "ACK":
            self.seen.append(bytes(data))
            self.on_ack()
        self.t_se0 = t_se0

    def reply(self, t_se0, pkt):
        self.pending = (t_se0 + 2 * P + 3 * P, pkt)      # SE0 SE0, then 3 bit times of turnaround

    # ---- the control endpoint
    def on_data(self, kind, pl):
        tk = self.tok[0]
        now = self.hist[-1][0]
        if tk == "SETUP":
            assert len(pl) == 8, "SETUP data must be 8 bytes"
            self.setup = pl
            bm, br, wv, wi, wl = pl[0], pl[1], pl[2] | pl[3] << 8, pl[4] | pl[5] << 8, pl[6] | pl[7] << 8
            self.wl, self.toggle, self.off, self.out_data = wl, 1, 0, b""
            if bm & 0x80:
                self.in_data = self.answer(bm, br, wv, wi)[:wl] if wl else b""
                self.stage = "in_data" if wl else "status_out"
            else:
                self.in_data = None
                self.stage = "out_data" if wl else "status_in"
                if not wl:
                    self.run_out(bm, br, wv, wi, b"")
            self.reply(now, [pid_byte(PID["ACK"])])
        elif tk == "OUT":
            if self.stage == "out_data":
                self.out_data += pl
                if len(self.out_data) >= self.wl:
                    bm, br, wv, wi = self.setup[0], self.setup[1], self.setup[2] | self.setup[3] << 8, self.setup[4] | self.setup[5] << 8
                    self.run_out(bm, br, wv, wi, self.out_data)
                    self.stage = "status_in"
                self.reply(now, [pid_byte(PID["ACK"])])
            elif self.stage == "status_out":
                self.stage = None
                self.reply(now, [pid_byte(PID["ACK"])])

    def on_in(self):
        now = self.hist[-1][0]
        if self.stage == "in_data":
            chunk = self.in_data[self.off:self.off + 8]
            pid = PID["DATA1"] if self.toggle else PID["DATA0"]
            self.last_chunk = len(chunk)
            self.reply(now, usb_data_pkt(pid, chunk))
        elif self.stage == "status_in":
            self.reply(now, usb_data_pkt(PID["DATA1"], b""))
            self.status_sent = True

    def on_ack(self):
        if self.stage == "in_data":
            self.off += self.last_chunk
            self.toggle ^= 1
            if self.last_chunk < 8 or self.off >= len(self.in_data):
                self.stage = "status_out"
        elif self.stage == "status_in" and getattr(self, "status_sent", False):
            self.status_sent = False
            self.stage = None
            if self.new_addr is not None:
                self.addr, self.new_addr = self.new_addr, None

    def answer(self, bm, br, wv, wi):
        if (bm, br) == (0x80, 6):
            t = wv >> 8
            if t == 1:
                return DEV_DESC
            if t == 2:
                return CFG_DESC
            if t == 3:
                return STR1
        if (bm, br) == (0x80, 0):
            return b"\x01\x00"
        return b""

    def run_out(self, bm, br, wv, wi, data):
        if (bm, br) == (0x00, 5):
            self.new_addr = wv
        elif (bm, br) == (0x00, 9):
            self.regs["config"] = wv
        elif (bm, br) == (0x21, 9):
            self.regs["report"] = (wv, bytes(data))
        elif (bm, br) == (0x40, 0x10):
            self.regs["vendor"] = bytes(data)


def pid_byte(p):
    return pm.pid_byte(p)


def usb_data_pkt(pid, payload):
    return pm.usb_data(pid, list(payload))


def main():
    b = Bench()
    b.own_pins({8: 0, 9: 0})
    b.load(0, open(os.environ.get("FIRMWARE", os.path.join(HERE, "firmware.pws"))).read(), step_defs(P))
    b.start(0b0001)
    dev = UsbDevice(b)
    b.run(300)
    host_log = []                                      # (cycle, text) of host packets as meant

    def mbx(word):
        for _ in range(200):
            if not b.stat() & 0x0100:
                break
            b.run(10)
        b.send(0, word)

    def packet(words, text):
        host_log.append(text)
        for w in words:
            mbx(w)
        for _ in range(4000):
            b.run(20)
            if b.stat() & 0x1000:
                assert b.recv(0) == 0
                break
        else:
            raise AssertionError("firmware did not finish the packet")
        b.run(8 * P)                                   # gives the device time to decode it from the pins and start its answer
        for _ in range(4000):
            if not dev.busy():
                break
            b.run(10)
        else:
            raise AssertionError("device never finished answering")
        assert not dev.errors, dev.errors

    def token(kind, addr, ep):
        packet([pm.pid_byte(PID[kind]), addr | (ep << 7)], "%s ADDR %d EP %d" % (kind, addr, ep))

    def data(pid, payload):
        words = [pm.pid_byte(PID[pid]), len(payload)]
        words += [payload[i] | ((payload[i + 1] << 8) if i + 1 < len(payload) else 0) for i in range(0, len(payload), 2)]
        packet(words, "%s [%s ]" % (pid, hexs(payload)))

    def ack():
        packet([pm.pid_byte(PID["ACK"])], "ACK")

    expected_req = []
    summary = []

    def control(addr, req, out=b""):
        bm, br = req[0], req[1]
        wl = req[6] | req[7] << 8
        name = REQ_NAMES[(bm, br)]
        token("SETUP", addr, 0)
        data("DATA0", bytes(req))
        got = b""
        if bm & 0x80:
            tog = 1
            while True:
                n0 = len(dev.log)
                token("IN", addr, 0)
                last = dev.log[-1][2]
                assert last.startswith("DATA%d" % tog), (last, tog)
                chunk = bytes(int(x, 16) for x in last.split("[")[1].rstrip("]").split())
                got += chunk
                ack()
                tog ^= 1
                if len(chunk) < 8 or len(got) >= wl:
                    break
            token("OUT", addr, 0)
            data("DATA1", b"")
            assert dev.log[-1][2] == "ACK"
        else:
            tog = 1
            for i in range(0, len(out), 8):
                token("OUT", addr, 0)
                data("DATA1" if tog else "DATA0", out[i:i + 8])
                assert dev.log[-1][2] == "ACK"
                tog ^= 1
            token("IN", addr, 0)
            assert dev.log[-1][2] == "DATA1 [ ]"
            ack()
        d = got if bm & 0x80 else bytes(out)
        expected_req.append(("SETUP in" if bm & 0x80 else "SETUP out", bytes(req), d))
        summary.append((name, addr, bytes(req), d))
        return got

    # --- the enumeration
    g = control(0, bytes([0x80, 6, 0, 1, 0, 0, 8, 0]))                    # GET_DESCRIPTOR device, first 8 bytes
    assert g == DEV_DESC[:8]
    control(0, bytes([0x00, 5, 5, 0, 0, 0, 0, 0]))                         # SET_ADDRESS 5
    assert dev.addr == 5
    g = control(5, bytes([0x80, 6, 0, 1, 0, 0, 18, 0]))                   # GET_DESCRIPTOR device, 18 bytes: 8 + 8 + 2
    assert g == DEV_DESC
    g = control(5, bytes([0x80, 6, 0, 2, 0, 0, 34, 0]))                   # GET_DESCRIPTOR configuration, 34 bytes: 8 + 8 + 8 + 8 + 2
    assert g == CFG_DESC
    g = control(5, bytes([0x80, 6, 1, 3, 9, 4, 255, 0]))                  # GET_DESCRIPTOR string 1, host asks 255, device sends 12: 8 + 4
    assert g == STR1
    control(5, bytes([0x00, 9, 1, 0, 0, 0, 0, 0]))                         # SET_CONFIGURATION 1
    assert dev.regs["config"] == 1
    control(5, bytes([0x21, 9, 0, 2, 0, 0, 1, 0]), bytes([0x05]))         # SET_REPORT (output report, LEDs), 1 byte
    assert dev.regs["report"] == (0x0200, bytes([0x05]))
    vend = bytes([0xFF, 0x00, 0xFF, 0x7E, 0x80, 0xA5, 0xFF, 0xFF, 0x3C, 0x00, 0xFF])
    control(5, bytes([0x40, 0x10, 0x34, 0x12, 0, 0, len(vend), 0]), vend)  # vendor request, 11 bytes OUT: 8 + 3
    assert dev.regs["vendor"] == vend
    g = control(5, bytes([0x80, 0, 0, 0, 0, 0, 2, 0]))                    # GET_STATUS
    assert g == b"\x01\x00"
    assert b.stat() & 0xF0 == 0, "late flag set"

    # the packets on the wire, in time order: the host's (as the device decoded them from the pins) and the device's own answers
    dev_texts = [t for _, _, t in dev.log]
    assert [t for src, _, t in dev.log if src == "H"] == host_log, "the device did not see from the pins what the host meant to send"
    assert [t for src, _, t in dev.log if src == "D"] and not dev.errors

    # ---- sigrok
    ch = [("bus", 0), ("bus", 1)]
    base = "usb_signalling:dp=0:dm=1:signalling=low-speed,usb_packet:signalling=low-speed,usb_request"
    lines = b.decode(ch, base, "usb_request", rate=1_500_000 * P)
    req_lines = [l.split(": ", 1)[1] for l in lines]
    pk = b.decode(ch, base, "usb_packet=packet", rate=1_500_000 * P)
    pk_lines = [l.split(": ", 1)[1] for l in pk]
    if os.environ.get("PROBE"):
        print("\n".join(req_lines))
        print("\n".join(pk_lines))
    assert not any("ERR" in l for l in req_lines), req_lines
    want = ["%s: [%s ][%s ] : ACK" % (k, hexs(r), hexs(d)) for k, r, d in expected_req]
    assert req_lines == want, next(((i, g_, w) for i, (g_, w) in enumerate(zip(req_lines, want)) if g_ != w), (len(req_lines), len(want)))
    assert len(summary) >= 2 and sum(1 for s in summary if s[3]) >= 2, "at least two requests with data stages are required"
    assert pk_lines == dev_texts, next(((i, g_, w) for i, (g_, w) in enumerate(zip(pk_lines, dev_texts)) if g_ != w), (len(pk_lines), len(dev_texts)))
    print("sigrok usb_request: %d requests, usb_packet: %d packets, all as expected" % (len(req_lines), len(pk_lines)))
    for (name, addr, req, d), l in zip(summary, req_lines):
        print("  %-18s addr %d  %s" % (name, addr, l[:110]))
    print("PASS")


if __name__ == "__main__":
    main()
