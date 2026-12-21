"""nRF24L01(+) over SPI, driven by the unchanged programs/spi_host.pws on the Pinwheel model, decoded by sigrok.

Firmware: programs/spi_host.pws, reused unchanged (mailbox: 1 = CS low, 2 = shift one byte, 3 = CS high, 4 = set P4).
SCK = P1, MOSI = P2, CSN = P3, MISO = input P1, CE = P4 (the firmware's D/C output). IRQ is not wired.
The nRF24 command layer (R_REGISTER, W_REGISTER, W_TX_PAYLOAD, ... ACTIVATE) lives here on the host side.
A small nRF24L01 model (register file, TX and RX FIFOs, STATUS flags, CE-driven transmit and receive) answers on MISO.
The expected sigrok annotations are built from what the host meant to send / what the model returned, never from the decoder.

Run:  cd /srv/asic-comp/blind/nrf24l01 && SIGROK_PREFIX=/tmp/sigrok/root python3 check.py
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
from harness import Bench, step_defs, ROOT  # noqa: E402

# ---- register map (nRF24L01+ datasheet): name -> (address, size in bytes)
REG = {"CONFIG": (0x00, 1), "EN_AA": (0x01, 1), "EN_RXADDR": (0x02, 1), "SETUP_AW": (0x03, 1), "SETUP_RETR": (0x04, 1),
       "RF_CH": (0x05, 1), "RF_SETUP": (0x06, 1), "STATUS": (0x07, 1), "OBSERVE_TX": (0x08, 1), "RPD": (0x09, 1),
       "RX_ADDR_P0": (0x0A, 5), "RX_ADDR_P1": (0x0B, 5), "RX_ADDR_P2": (0x0C, 1), "RX_ADDR_P3": (0x0D, 1),
       "RX_ADDR_P4": (0x0E, 1), "RX_ADDR_P5": (0x0F, 1), "TX_ADDR": (0x10, 5), "RX_PW_P0": (0x11, 1),
       "RX_PW_P1": (0x12, 1), "RX_PW_P2": (0x13, 1), "RX_PW_P3": (0x14, 1), "RX_PW_P4": (0x15, 1),
       "RX_PW_P5": (0x16, 1), "FIFO_STATUS": (0x17, 1), "DYNPD": (0x1C, 1), "FEATURE": (0x1D, 1)}
BYADDR = {a: (n, s) for n, (a, s) in REG.items()}
RESET = {"CONFIG": [0x08], "EN_AA": [0x3F], "EN_RXADDR": [0x03], "SETUP_AW": [0x03], "SETUP_RETR": [0x03], "RF_CH": [0x02],
         "RF_SETUP": [0x0E], "STATUS": [0x0E], "OBSERVE_TX": [0], "RPD": [0], "RX_ADDR_P0": [0xE7] * 5,
         "RX_ADDR_P1": [0xC2] * 5, "RX_ADDR_P2": [0xC3], "RX_ADDR_P3": [0xC4], "RX_ADDR_P4": [0xC5], "RX_ADDR_P5": [0xC6],
         "TX_ADDR": [0xE7] * 5, "RX_PW_P0": [0], "RX_PW_P1": [0], "RX_PW_P2": [0], "RX_PW_P3": [0], "RX_PW_P4": [0],
         "RX_PW_P5": [0], "FIFO_STATUS": [0x11], "DYNPD": [0], "FEATURE": [0]}
RX_DR, TX_DS, MAX_RT = 0x40, 0x20, 0x10
TX_LATENCY = 1500     # clocks from CE high to TX_DS in the model


class Nrf24:
    """Pin level SPI mode 0 slave. SCK = chip out P1, MOSI = P2, CSN = P3, CE = P4; drives MISO on input pin P1."""

    def __init__(self):
        self.regs = {n: list(v) for n, v in RESET.items()}
        self.irq = 0                       # RX_DR / TX_DS / MAX_RT flags (STATUS[6:4])
        self.tx_fifo, self.rx_fifo = [], []   # lists of bytes objects; rx entries are (pipe, bytes)
        self.ack_fifo = []
        self.sent = []                     # packets the model put on the air (payload, tx_addr, rf_ch)
        self.ce_p = 0
        self.tx_timer = None
        self.sck_p = self.cs_p = None
        self.rx = self.nbits = self.n = 0
        self.out = 0
        self.mosi = []                     # bytes after the command byte
        self.cmd = None
        self.resp = []

    # ---- device state
    def status(self):
        pipe = 7 if not self.rx_fifo else self.rx_fifo[0][0]
        full = 1 if len(self.tx_fifo) >= 3 else 0
        return self.irq | (pipe << 1) | full

    def fifo_status(self):
        rxe = 1 if not self.rx_fifo else 0
        rxf = 1 if len(self.rx_fifo) >= 3 else 0
        txe = 1 if not self.tx_fifo else 0
        txf = 1 if len(self.tx_fifo) >= 3 else 0
        return rxe | (rxf << 1) | (txe << 4) | (txf << 5)

    def rd_reg(self, name):
        if name == "FIFO_STATUS":
            return [self.fifo_status()]
        if name == "STATUS":
            return [self.status()]
        return list(self.regs[name])

    def command(self, c):
        """Called when the command byte has arrived; returns the bytes the model will shift out next."""
        self.cmd = c
        if (c & 0xE0) == 0x00:
            a = c & 0x1F
            if a in BYADDR:
                return self.rd_reg(BYADDR[a][0])
            return [0]
        if c == 0x61:
            return list(self.rx_fifo[0][1]) if self.rx_fifo else [0] * 32
        if c == 0x60:
            return [len(self.rx_fifo[0][1])] if self.rx_fifo else [0]
        return [0] * 32

    def commit(self):
        """Chip select went high: execute the command."""
        c, d = self.cmd, self.mosi
        if c is None:
            return
        if (c & 0xE0) == 0x20:
            a = c & 0x1F
            if a in BYADDR and d:
                name, size = BYADDR[a]
                d = d[:size]
                if name == "STATUS":
                    self.irq &= ~(d[0] & 0x70)       # write 1 to clear
                elif name in ("OBSERVE_TX", "RPD", "FIFO_STATUS"):
                    pass
                else:
                    self.regs[name] = list(d) + self.regs[name][len(d):]
        elif c == 0x50:
            if d and d[0] == 0x73:
                self.activated = not getattr(self, "activated", False)
        elif c == 0xA0 or c == 0xB0:
            if len(self.tx_fifo) < 3:
                self.tx_fifo.append(bytes(d[:32]))
        elif (c & 0xF8) == 0xA8:
            if len(self.ack_fifo) < 3:
                self.ack_fifo.append((c & 7, bytes(d[:32])))
        elif c == 0x61:
            if self.rx_fifo:
                self.rx_fifo.pop(0)
        elif c == 0xE1:
            self.tx_fifo = []
        elif c == 0xE2:
            self.rx_fifo = []
        self.cmd, self.mosi = None, []

    def air_receive(self, pipe, payload):
        """A packet arrives over the air on a pipe (needs PRIM_RX, CE high, pipe enabled)."""
        if self.regs["CONFIG"][0] & 1 and self.ce_p and self.regs["EN_RXADDR"][0] >> pipe & 1 and len(self.rx_fifo) < 3:
            self.rx_fifo.append((pipe, bytes(payload)))
            self.irq |= RX_DR
            return True
        return False

    # ---- pins
    def __call__(self, bench, cycle):
        sck, mosi, cs, ce = bench.out(1), bench.out(2), bench.out(3), bench.out(4)
        # CE: a high level in TX mode with data queued starts a transmission
        if ce and not self.ce_p and not self.regs["CONFIG"][0] & 1 and self.regs["CONFIG"][0] & 2 and self.tx_fifo:
            self.tx_timer = cycle + TX_LATENCY
        if self.tx_timer is not None and cycle >= self.tx_timer and self.tx_fifo:
            p = self.tx_fifo.pop(0)
            self.sent.append((p, bytes(self.regs["TX_ADDR"]), self.regs["RF_CH"][0]))
            self.irq |= TX_DS
            self.tx_timer = cycle + TX_LATENCY if self.tx_fifo and ce else None
        self.ce_p = ce
        if self.cs_p is not None:
            if self.cs_p and not cs:                          # selected: the first byte out is STATUS
                self.n, self.nbits, self.rx, self.mosi, self.cmd, self.resp = 0, 0, 0, [], None, []
                self.out = self.status()
                bench.set_pin(1, (self.out >> 7) & 1)
            elif cs and not self.cs_p:
                self.commit()
            if not cs and not self.cs_p and sck != self.sck_p:
                if sck:                                       # rising edge: sample MOSI
                    self.rx = ((self.rx << 1) | mosi) & 0xFF
                    self.nbits += 1
                else:                                         # falling edge: shift out the next bit
                    if self.nbits == 8:
                        self.n += 1
                        if self.n == 1:
                            self.resp = self.command(self.rx)
                        else:
                            self.mosi.append(self.rx)
                        k = self.n - 1                         # index of the byte to shift next
                        self.out = self.resp[k] if k < len(self.resp) else 0
                        self.nbits, self.rx = 0, 0
                    bench.set_pin(1, (self.out >> (7 - self.nbits)) & 1)
        self.sck_p, self.cs_p = sck, cs


# ---- host side
def esc(b, hexonly):
    if hexonly:
        return "%02X" % b
    c = chr(b)
    return c if c.isprintable() else "\\x%02X" % b


class Host:
    def __init__(self, bench):
        self.b = bench
        self.log = []          # expected sigrok annotations
        self.status = None

    def cmd(self, c, d=0):
        self.b.send(0, (c << 8) | d)
        for _ in range(400):
            self.b.run(40)
            if self.b.stat() & 0x1000:
                return self.b.recv(0)
        raise AssertionError("firmware did not reply")

    def txn(self, data):
        self.cmd(1)
        got = [self.cmd(2, x) for x in data]
        self.cmd(3)
        self.status = got[0]
        return got

    def ce(self, v):
        self.cmd(4, v)

    # -- the nRF24 commands; each appends the annotations the decoder must show
    def r_register(self, name):
        a, size = REG[name]
        r = self.txn([a] + [0xFF] * size)
        data = r[1:]
        self.log += [f'Cmd R_REGISTER "{name}"', f'Reg STATUS = "{r[0]:02X}"',
                     f'Reg {name} = "{"".join("%02X" % x for x in reversed(data))}"']
        return data

    def w_register(self, name, data):
        a, size = REG[name]
        data = list(data)
        assert len(data) == size
        r = self.txn([0x20 | a] + data)
        self.log += [f'Reg STATUS = "{r[0]:02X}"', f'Cmd W_REGISTER: {name} = "{"".join("%02X" % x for x in reversed(data))}"']

    def simple(self, c, name):
        r = self.txn([c])
        self.log += [f"Cmd {name}", f'Reg STATUS = "{r[0]:02X}"']
        return r[0]

    def activate(self):
        r = self.txn([0x50, 0x73])
        self.log += [f'Reg STATUS = "{r[0]:02X}"', "Cmd ACTIVATE"]

    def payload_cmd(self, c, name, text, data):
        r = self.txn([c] + list(data))
        self.log += [f"Cmd {name}", f'Reg STATUS = "{r[0]:02X}"', f'{text} = "{"".join(esc(x, False) for x in data)}"']

    def w_tx_payload(self, data, noack=False):
        self.payload_cmd(0xB0 if noack else 0xA0, "W_TX_PAYLOAD_NOACK" if noack else "W_TX_PAYLOAD", "TX payload", data)

    def w_ack_payload(self, pipe, data):
        self.payload_cmd(0xA8 | pipe, "W_ACK_PAYLOAD", f"ACK payload for pipe {pipe}", data)

    def r_rx_payload(self, n):
        r = self.txn([0x61] + [0xFF] * n)
        data = r[1:]
        self.log += ["Cmd R_RX_PAYLOAD", f'Reg STATUS = "{r[0]:02X}"', f'RX payload = "{"".join(esc(x, False) for x in data)}"']
        return bytes(data)

    def r_rx_pl_wid(self):
        r = self.txn([0x60, 0xFF])
        self.log += ["Cmd R_RX_PL_WID", f'Reg STATUS = "{r[0]:02X}"', f"Payload width = {r[1]}"]
        return r[1]


MSG_A = b"Hello nRF24!"
MSG_B = bytes([0x00, 0x01, 0x7F, 0x80, 0xA0, 0xFE, 0xFF] + list(range(0x41, 0x41 + 25)))   # 32 bytes, binary + printable
MSG_C = b"ACK-3"
RX_PKT = b"reply\x00\x01\xffX"
ADDR = [0x11, 0x22, 0x33, 0x44, 0x55]            # LSByte first on the wire
HALF = int(os.environ.get("HALF", "80"))   # clocks per half SCK period (80 default; 58 is the smallest the certifier proves)


def poll_status(h, mask, limit=20):
    for i in range(limit):
        if h.simple(0xFF, "NOP") & mask:
            return i
    raise AssertionError("flag %02X never set" % mask)


def main():
    b = Bench()
    b.own_pins({1: 0, 2: 0, 3: 0, 4: 0})
    defs = step_defs(HALF)
    defs["MISOPIN"] = 1
    b.load(0, open(os.path.join(ROOT, "programs", "spi_host.pws")).read(), defs)
    b.start(0b0001)
    b.run(300)
    dev = Nrf24()
    b.chip.hooks.append(lambda chip: dev(b, chip.cycle))     # the model sees every clock, also during host frames
    h = Host(b)

    # 1. alive: NOP returns STATUS at its reset value, read some reset values back
    assert h.simple(0xFF, "NOP") == 0x0E
    assert h.r_register("CONFIG") == [0x08]
    assert h.r_register("EN_AA") == [0x3F]
    assert h.r_register("RF_SETUP") == [0x0E]
    assert h.r_register("RX_ADDR_P0") == [0xE7] * 5
    assert h.r_register("FIFO_STATUS") == [0x11]

    # 2. configure as a transmitter
    h.w_register("SETUP_AW", [0x03])
    h.w_register("SETUP_RETR", [0x2F])
    h.w_register("RF_CH", [76])
    h.w_register("RF_SETUP", [0x26])
    h.w_register("TX_ADDR", ADDR)
    h.w_register("RX_ADDR_P0", ADDR)
    h.w_register("EN_AA", [0x01])
    h.w_register("EN_RXADDR", [0x01])
    h.w_register("RX_PW_P0", [0x20])
    h.activate()
    h.w_register("FEATURE", [0x06])          # EN_DPL | EN_ACK_PAY
    h.w_register("DYNPD", [0x01])
    h.w_register("CONFIG", [0x0E])           # EN_CRC | CRCO | PWR_UP, PTX
    assert h.r_register("TX_ADDR") == ADDR
    assert h.r_register("RX_ADDR_P0") == ADDR
    assert h.r_register("RF_CH") == [76]
    assert h.r_register("SETUP_RETR") == [0x2F]
    assert h.r_register("DYNPD") == [0x01]
    assert h.r_register("CONFIG") == [0x0E]

    # 3. transmit payload A, CE pulse, wait for TX_DS, clear it
    h.simple(0xE1, "FLUSH_TX")
    h.simple(0xE2, "FLUSH_RX")
    h.w_tx_payload(MSG_A)
    assert h.r_register("FIFO_STATUS") == [0x01 | 0x00]    # RX empty, TX FIFO not empty, not full
    h.ce(1)
    n = poll_status(h, TX_DS)
    h.ce(0)
    assert dev.sent[-1] == (MSG_A, bytes(ADDR), 76), dev.sent
    h.w_register("STATUS", [TX_DS])            # clear
    assert h.simple(0xFF, "NOP") & TX_DS == 0

    # 4. second payload: 32 bytes with binary content, no-ack
    h.w_tx_payload(MSG_B, noack=True)
    h.ce(1)
    poll_status(h, TX_DS)
    h.ce(0)
    assert dev.sent[-1] == (MSG_B, bytes(ADDR), 76), dev.sent
    h.w_register("STATUS", [TX_DS])
    # an ACK payload for pipe 3 and REUSE_TX_PL (command only)
    h.w_ack_payload(3, MSG_C)
    h.simple(0xE3, "REUSE_TX_PL")
    assert dev.ack_fifo == [(3, MSG_C)]
    assert [p for p, _, _ in dev.sent] == [MSG_A, MSG_B]

    # 5. become a receiver, a packet arrives, read it
    h.w_register("CONFIG", [0x0F])           # PRX
    h.ce(1)
    assert dev.air_receive(0, RX_PKT)
    poll_status(h, RX_DR)
    st = h.simple(0xFF, "NOP")
    assert st == RX_DR | 0x00, hex(st)       # pipe 0 in RX_P_NO
    assert h.r_register("FIFO_STATUS") == [0x10]   # RX not empty, TX empty
    w = h.r_rx_pl_wid()
    assert w == len(RX_PKT), w
    got = h.r_rx_payload(w)
    assert got == RX_PKT, got
    h.w_register("STATUS", [RX_DR])
    h.ce(0)
    assert h.simple(0xFF, "NOP") == 0x0E, "STATUS back to reset value"
    assert h.r_register("FIFO_STATUS") == [0x11]
    assert b.stat() & 0xF0 == 0, "late flag set"
    print(f"firmware ran {b.cycle} clocks, {len(h.log)} decoder annotations expected")

    # ---- sigrok: SPI decoder stacked with nrf24l01
    ch = [("uo", 1), ("uo", 2), ("ui", 1), ("uo", 3)]      # SCK, MOSI, MISO, CSN
    spec = "spi:clk=0:mosi=1:miso=2:cs=3:cpol=0:cpha=0:cs_polarity=active-low,nrf24l01"
    lines = b.decode(ch, spec, "nrf24l01", rate=60_000_000)
    got = [l.split(": ", 1)[1] if ": " in l else l for l in lines]
    if os.environ.get("PROBE"):
        print("\n".join(got))
    assert not any("arning" in g or "excess" in g or "missing" in g or "unknown" in g for g in got), \
        [g for g in got if "arning" in g or "excess" in g or "missing" in g or "unknown" in g]
    assert got == h.log, next(((i, g, e) for i, (g, e) in enumerate(zip(got, h.log)) if g != e), (len(got), len(h.log)))
    # named facts, independent of the log machinery
    hexs = lambda m: "".join(esc(x, False) for x in m)
    assert f'TX payload = "{hexs(MSG_A)}"' in got and f'TX payload = "{hexs(MSG_B)}"' in got
    assert 'TX payload = "\\x00\\x01\\x7F\\x80\\xA0\u00fe\u00ffABCDEFGHIJKLMNOPQRSTUVWXY"' in got
    assert 'Reg TX_ADDR = "5544332211"' in got
    assert "Cmd ACTIVATE" in got and "Payload width = 9" in got
    assert f'RX payload = "{hexs(RX_PKT)}"' in got
    assert 'ACK payload for pipe 3 = "ACK-3"' in got
    print("PASS")


if __name__ == "__main__":
    main()
