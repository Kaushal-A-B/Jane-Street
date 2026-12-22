"""HopeRF RFM12 (RFM12B) command interface over SPI, driven by the unchanged programs/spi_host.pws on the Pinwheel model,
decoded by sigrok (spi + rfm12).

Firmware: programs/spi_host.pws, reused unchanged (mailbox: 1 = nSEL low, 2 = shift one byte, 3 = nSEL high).
SCK = P1, SDI (MOSI) = P2, nSEL = P3, SDO (MISO) = input P1.  nIRQ / FSK / CLK are not wired.  The RFM12 is mode 0, 16 clocks per
command with nSEL low; the chip's 16-bit command layer lives here on the host (two firmware byte transfers inside one nSEL).
A small RFM12 model (register file, status word shifted out on SDO from nSEL low, TX register with RGIT / underrun timing, RX FIFO with
sync pattern and trigger level, wake-up timer, low battery detector, POR / software reset) answers on SDO.
Expected values are built here from what the host meant to send and what the model returned, never from the firmware.
Run:  cd /srv/asic-comp/blind/rfm12 && SIGROK_PREFIX=/tmp/sigrok/root python3 check.py
Set PROBE=1 to print what sigrok decoded.
"""
import os
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
from harness import Bench, step_defs, ROOT  # noqa: E402

HALF = int(os.environ.get("HALF", "80"))       # clocks per half SCK period
TXBYTE = 50000                                 # model: clocks per transmitted byte (the model runs far faster than 4.8 kbit/s)
WKUP_LAT = 3000                                # model: clocks from "wake-up timer enabled" to WKUP
VBAT = 2.80                                    # model: battery voltage seen by the low battery detector
CMD, PAR, DIS, RET, DRET, INT = range(6)       # sigrok annotation classes of the rfm12 decoder
CLASSES = ["cmd", "params", "disabled", "return", "disabled_return", "interpretation"]


# ---------------------------------------------------------------------------------------------------------------- device model
class Rfm12:
    def __init__(self):
        self.reset(por=True)
        self.n = 0
        self.rx = 0
        self.word = 0
        self.sck_p = self.cs_p = None
        self.ret_words = []          # per transaction: the 16 bits the model shifted out on SDO
        self.cmds = []               # per transaction: the 16 bits the model received
        self.air = []                # bytes that left the transmitter (accepted TX register writes)
        self.air_cycles = []

    def reset(self, por):
        self.cfg, self.power, self.freq, self.rate = 0x08, 0x08, 0x680, 0x23
        self.fifo_rst, self.afc, self.txc, self.pll = 0x80, 0xF7, 0x00, 0x77
        self.sync = 0xD4
        self.rxc, self.filt, self.wk, self.duty, self.lb = 0x08, 0x2C, 0x0000, 0x0E, 0x00
        self.por = por
        self.ffov = self.rgur = self.wkup = self.lbd = 0
        self.fifo = []
        self.tx_ready_at = 0
        self.tx_active = False
        self.sig = 0                 # receiving a signal: RSSI, DQD, CRL
        self.afc_off = 0
        self.wake_at = None

    # ---- state seen in the status word
    def level(self):
        return (self.fifo_rst >> 4) & 0xF

    def status(self, cycle):
        et, er = bool(self.power & 0x20), bool(self.power & 0x80)
        s = 0
        if et and self.cfg & 0x80:
            if cycle >= self.tx_ready_at:
                s |= 0x8000                                   # RGIT: the TX register is ready for the next byte
        elif er and self.cfg & 0x40 and len(self.fifo) >= max(self.level(), 1):
            s |= 0x8000                                       # FFIT
        s |= 0x4000 if self.por else 0
        s |= 0x2000 if (self.ffov or self.rgur) else 0
        s |= 0x1000 if self.wkup else 0
        s |= 0x0400 if self.lbd else 0
        s |= 0x0200 if not self.fifo else 0                   # FFEM
        if self.sig and er:
            s |= 0x0100 | 0x0080 | 0x0040                     # RSSI, DQD, CRL
        s |= self.afc_off & 0x1F
        return s

    def update(self, cycle):
        if self.tx_active and cycle >= self.tx_ready_at + TXBYTE:
            self.tx_active = False
            self.rgur = 1                                     # the register was not refilled in time: under run
        if self.wake_at is not None and cycle >= self.wake_at:
            self.wake_at = None
            self.wkup = 1

    def air_receive(self, pattern, payload):
        """A frame arrives: sync pattern byte (after the fixed 2D) and payload. Returns how many bytes went into the FIFO."""
        if not (self.power & 0x80 and self.cfg & 0x40):
            return 0
        fill_always, fill_sync = self.fifo_rst & 0x04, self.fifo_rst & 0x02
        if not (fill_always or (fill_sync and pattern == self.sync)):
            return 0
        self.sig = 1
        if self.afc & 0xC0:
            self.afc_off = 0x15
        n = 0
        for x in payload:
            if len(self.fifo) >= 16:
                self.ffov = 1
            else:
                self.fifo.append(x)
                n += 1
        return n

    # ---- commands (executed on the rising edge of nSEL, as in the real part)
    def execute(self, w, cycle, snap):
        hi, lo = w >> 8, w & 255
        if w == 0x0000:                                       # reading clears the flags that were read (not ones set meanwhile)
            self.por = self.por and not snap & 0x4000
            self.ffov, self.rgur = (self.ffov and not snap & 0x2000), (self.rgur and not snap & 0x2000)
            self.wkup = self.wkup and not snap & 0x1000
            self.lbd = self.lbd and not snap & 0x0400
        elif hi == 0x80:
            self.cfg = lo
        elif hi == 0x82:
            old = self.power
            self.power = lo
            if lo & 0x80:
                self.power |= 0x58
            if lo & 0x20:
                self.power |= 0x18
            if not lo & 0x20:
                self.tx_active = False
            if not lo & 0x80:
                self.sig = 0
                self.afc_off = 0
            if lo & 0x02 and not old & 0x02:
                self.wake_at = cycle + WKUP_LAT
            if not lo & 0x02:
                self.wake_at = None
            if lo & 0x04:
                self.lbd = 1 if 2.25 + (self.lb & 0xF) * 0.1 > VBAT else 0
        elif hi & 0xF0 == 0xA0:
            self.freq = ((hi & 0xF) << 8) | lo
        elif hi == 0xC6:
            self.rate = lo
        elif hi & 0xF8 == 0x90:
            self.rxc = w & 0x7FF
        elif hi == 0xC2:
            self.filt = lo
        elif hi == 0xCA:
            self.fifo_rst = lo
            if not lo & 0x06:
                self.fifo = []                                # fill disabled: the FIFO is emptied
        elif hi == 0xCE:
            self.sync = lo
        elif hi == 0xB0:
            if self.fifo:
                self.fifo.pop(0)
        elif hi == 0xC4:
            self.afc = lo
        elif hi & 0xFE == 0x98:
            self.txc = w & 0x1FF
        elif hi == 0xCC:
            self.pll = lo
        elif hi == 0xB8:
            if self.power & 0x20 and self.cfg & 0x80 and cycle >= self.tx_ready_at:
                self.air.append(lo)
                self.air_cycles.append(cycle)
                self.tx_active = True
                self.tx_ready_at = cycle + TXBYTE
        elif hi == 0xFE and lo == 0x00:
            self.reset(por=True)
        elif hi & 0xE0 == 0xE0:
            self.wk = w & 0x1FFF
        elif hi == 0xC8:
            self.duty = lo
        elif hi == 0xC0:
            self.lb = lo
            if self.power & 0x04:
                self.lbd = 1 if 2.25 + (lo & 0xF) * 0.1 > VBAT else 0

    # ---- pins
    def __call__(self, bench, cycle):
        sck, mosi, cs = bench.out(1), bench.out(2), bench.out(3)
        self.update(cycle)
        if self.cs_p is not None:
            if self.cs_p and not cs:                          # nSEL low: status bit 15 appears on SDO at once
                self.n, self.rx = 0, 0
                self.word = self.snap = self.status(cycle)
                bench.set_pin(1, (self.word >> 15) & 1)
            elif cs and not self.cs_p:
                if self.n == 16:
                    self.cmds.append(self.rx)
                    self.ret_words.append(self.word)
                    self.execute(self.rx, cycle, self.snap)
            if not cs and not self.cs_p and sck != self.sck_p:
                if sck:                                       # rising edge: sample SDI
                    self.rx = ((self.rx << 1) | mosi) & 0xFFFF
                    self.n += 1
                    if self.n == 8 and self.rx == 0xB0:        # FIFO read: the second byte on SDO is the FIFO data
                        self.word = (self.word & 0xFF00) | (self.fifo[0] if self.fifo else 0)
                else:                                         # falling edge: next bit
                    bench.set_pin(1, (self.word >> (15 - self.n)) & 1 if self.n < 16 else 0)
        self.sck_p, self.cs_p = sck, cs


# ---------------------------------------------------------------------------------------------------------------- expected decoding
class Expect:
    """What the sigrok rfm12 decoder must annotate for a sequence of (command word, 16 bits returned on SDO), per annotation class.
    The values come from the host's words and the model's SDO words; the texts follow the decoder's wording (read from pd.py)."""
    FREQ = ["315", "433", "868", "915"]
    VDI = ["Fast", "Medium", "Slow", "Always on"]
    BW = ["Reserved", "400kHz", "340kHz", "270kHz", "200kHz", "134kHz", "67kHz", "Reserved"]
    LNA = [0, -6, -14, -20]
    RSSI = ["-103", "-97", "-91", "-85", "-79", "-73", "Reserved", "Reserved"]
    PWR = ["Receiver chain", "Baseband circuit", "Transmission", "Synthesizer", "Crystal oscillator", "Low battery detector",
           "Wake-up timer", "Clock output off switch"]
    STAT = ["RGIT/FFIT", "POR", "RGUR/FFOV", "WKUP", "EXT", "LBD", "FFEM", "RSSI/ATS", "DQD", "CRL", "ATGL"]

    def __init__(self):
        self.out = [[] for _ in range(6)]
        self.last_status = [0, 0]
        self.last_config, self.last_power, self.last_freq, self.last_rate = 0x08, 0x08, 0x680, 0x23
        self.last_fifo, self.last_afc, self.last_tx, self.last_pll = 0x80, 0xF7, 0x00, 0x77

    def put(self, cls, text):
        self.out[cls].append(text)

    def bits(self, data, names):
        for i, n in enumerate(names):
            self.put(PAR if data >> (len(names) - 1 - i) & 1 else DIS, n)

    def changed(self, data, old, names):
        for i in range(len(names)):
            if (data ^ old) >> (len(names) - 1 - i) & 1:
                self.put(INT, "+" if data >> (len(names) - 1 - i) & 1 else "-")

    def feed(self, w, ret):
        hi, lo = w >> 8, w & 255
        r0, r1 = ret >> 8, ret & 255
        put = self.put
        if hi == 0x80:
            put(CMD, "Configuration command")
            self.bits(lo >> 6, ["Internal data register", "FIFO mode"])
            self.changed(lo >> 6, self.last_config >> 6 & 3, ["", ""])
            put(PAR, "Frequency: %sMHz" % self.FREQ[lo >> 4 & 3])
            if (lo ^ self.last_config) & 0x30:
                put(INT, "Changed")
            put(PAR, "Capacitance: %.1fpF" % (8.5 + (lo & 0xF) * 0.5))
            if (lo ^ self.last_config) & 0xF:
                put(INT, "Changed")
            self.last_config = lo
        elif hi == 0x82:
            put(CMD, "Power management")
            self.bits(lo, self.PWR)
            p = lo
            if p & 0x80:
                p |= 0x58
            if p & 0x20:
                p |= 0x18
            self.changed(p, self.last_power, self.PWR)
            self.last_power = p
        elif hi & 0xF0 == 0xA0:
            put(CMD, "Frequency setting")
            f = w & 0xFFF
            put(CMD, "F = %3.4f" % f)
            if f != self.last_freq:
                put(INT, "Changing")
            self.last_freq = f
        elif hi == 0xC6:
            put(CMD, "Data rate command")
            put(CMD, "%3.1fkbps" % (10000 / 29.0 / ((lo & 0x7F) + 1) / (1 + 7 * (lo >> 7))))
            if lo != self.last_rate:
                put(INT, "Changing")
            self.last_rate = lo
        elif hi & 0xF8 == 0x90:
            put(CMD, "Receiver control command")
            put(CMD, "pin16 = " + ("interrupt input" if hi & 4 else "VDI output"))
            put(CMD, "VDI: %s" % self.VDI[hi & 3])
            put(CMD, "Bandwidth: %s" % self.BW[lo >> 5])
            put(CMD, "LNA gain: %ddB" % self.LNA[lo >> 3 & 3])
            put(CMD, "RSSI threshold: %s" % self.RSSI[lo & 7])
        elif hi == 0xC2:
            put(CMD, "Data filter command")
            put(CMD, "Clock recovery: %s mode" % ("auto" if lo & 0x80 else "fast" if lo & 0x40 else "slow"))
            put(CMD, "Data filter: " + ("analog" if lo & 0x10 else "digital"))
            put(CMD, "DQD threshold: %d" % (lo & 7))
        elif hi == 0xCA:
            put(CMD, "FIFO and reset command")
            put(CMD, "FIFO trigger level: %d" % (lo >> 4))
            put(INT, "Changing") if lo >> 4 != self.last_fifo >> 4 else None
            put(CMD, "Synchron length: " + ("one byte" if lo & 8 else "two bytes"))
            put(INT, "Changing") if (lo ^ self.last_fifo) & 8 else None
            put(CMD, "FIFO fill: " + ("Always" if lo & 4 else "After synchron pattern" if lo & 2 else "Never"))
            put(INT, "Changing") if (lo ^ self.last_fifo) & 6 else None
            put(CMD, "Reset mode: " + ("non-sensitive" if lo & 1 else "sensitive"))
            put(INT, "Changing") if (lo ^ self.last_fifo) & 1 else None
            self.last_fifo = lo
        elif hi == 0xCE:
            put(CMD, "Synchron pattern command")
            put(CMD, "Pattern: 0x2D%02X" % lo if self.last_fifo & 8 else "Pattern: %02X" % lo)
        elif hi == 0xB0:
            put(CMD, "FIFO read command")
            put(RET, "Data: %02X" % r1)
        elif hi == 0xC4:
            put(CMD, "AFC command")
            put(CMD, "Mode: %s" % ["Off", "Once", "During receiving", "Always"][lo >> 6])
            put(INT, "Changing") if (lo ^ self.last_afc) & 0xC0 else None
            delta = [0.0, 2.5, 5.0, 7.5][self.last_config >> 4 & 3]
            rl = lo >> 4 & 3
            put(CMD, "Range: No limit" if rl == 0 else "Range: +/-%dkHz" % ([0, 15, 7, 3][rl] * delta))
            put(INT, "Changing") if (lo ^ self.last_afc) & 0x30 else None
            self.bits(lo & 0xF, ["Strobe edge", "High accuracy mode", "Enable offset register", "Enable offset calculation"])
            self.changed(lo & 0xF, self.last_afc & 0xF, ["a"] * 4)
            self.last_afc = lo
        elif hi & 0xFE == 0x98:
            put(CMD, "Transceiver control command")
            put(CMD, "FSK frequency delta: %dkHz" % (15 * (lo >> 4)))
            put(INT, "Changing") if (lo ^ self.last_tx) & 0xF0 else None
            put(CMD, "Relative power: %dB" % (lo & 7))
            put(INT, "Changing") if (lo ^ self.last_tx) & 7 else None
            self.last_tx = lo
        elif hi == 0xCC:
            put(CMD, "PLL setting command")
            put(CMD, "Clock buffer rise and fall time")
            self.bits(lo >> 2 & 3, ["Delay in phase detector", "Disable dithering"])
            self.changed(lo >> 2 & 3, self.last_pll >> 2 & 3, ["a", "a"])
            put(CMD, "Max bit rate: " + ("256kbps, high" if lo & 1 else "86.2kbps, low") + " noise")
            put(INT, "Changing") if (lo ^ self.last_pll) & 1 else None
            self.last_pll = lo
        elif hi == 0xB8:
            put(CMD, "Transmitter register command")
            put(CMD, "Data: %d" % lo)
        elif hi == 0xFE:
            put(CMD, "Software reset command")
        elif hi & 0xE0 == 0xE0:
            put(CMD, "Wake-up timer command")
            put(CMD, "Time: %7.2f" % (1.03 * lo * 2 ** (hi & 0x1F) + 0.5))
        elif hi == 0xC8:
            put(CMD, "Low duty cycle command")
        elif hi == 0xC0:
            put(CMD, "Low battery detector command")
            clk = ["1", "1.25", "1.66", "2", "2.5", "3.33", "5", "10"][lo >> 5]
            put(CMD, "Clock output: %sMHz" % clk)
            put(CMD, "Low battery voltage: %1.2fV" % (2.25 + (lo & 0xF) * 0.1))
        elif w == 0x0000:
            put(CMD, "Status read command")
            st = (r0 << 3) + (r1 >> 5)
            for i, n in enumerate(self.STAT):
                put(RET if st >> (10 - i) & 1 else DRET, n)
            put(RET, "AFC offset")
            rx_on = bool(self.last_power & 0x80)
            for bit, rx_txt, tx_txt in [(0x80, "Received data in FIFO", "Transmit register ready"), (0x40, "Power on Reset", None),
                                        (0x20, "RX FIFO overflow", "Transmit register under run"), (0x10, "Wake-up timer", None),
                                        (0x08, "External interrupt", None), (0x04, "Low battery", None), (0x02, "FIFO is empty", None),
                                        (0x01, "Incoming signal above limit", "Antenna detected RF signal")]:
                if r0 & bit:
                    put(INT, rx_txt if (rx_on or tx_txt is None) else tx_txt)
            if r1 & 0x80:
                put(INT, "Data quality detector")
            if r1 & 0x40:
                put(INT, "Clock recovery locked")
            if (self.last_status[1] & 0x1F) != (r1 & 0x1F):
                put(INT, "Changed")
            self.last_status = [r0, r1]
        else:
            raise AssertionError("host used a command the check does not model: %04X" % w)


# ---------------------------------------------------------------------------------------------------------------- host side
class Host:
    def __init__(self, bench, dev):
        self.b, self.dev = bench, dev
        self.entries = []            # (start cycle, command word, SDO word the firmware read back)

    def cmd(self, c, d=0):
        self.b.send(0, (c << 8) | d)
        for _ in range(400):
            self.b.run(40)
            if self.b.stat() & 0x1000:
                return self.b.recv(0)
        raise AssertionError("firmware did not reply")

    def send(self, w):
        """One RFM12 command: nSEL low, two bytes (16 SCK clocks), nSEL high. Returns the 16 bits read on SDO."""
        c0 = self.b.cycle
        self.cmd(1)
        r0 = self.cmd(2, w >> 8)
        r1 = self.cmd(2, w & 255)
        self.cmd(3)
        ret = (r0 << 8) | r1
        assert self.dev.cmds[-1] == w, (hex(self.dev.cmds[-1]), hex(w))       # the model received exactly what was meant
        assert self.dev.ret_words[-1] == ret, (hex(self.dev.ret_words[-1]), hex(ret))   # and the firmware read what the model sent
        self.entries.append((c0, w, ret))
        return ret

    def status(self):
        return self.send(0x0000)

    def wait_status(self, mask, limit=12):
        for i in range(limit):
            s = self.status()
            if s & mask:
                return s
        raise AssertionError("status flag %04X never set" % mask)

    def tx_bytes(self, data):
        for x in data:
            self.wait_status(0x8000)                         # RGIT: TX register ready
            self.send(0xB800 | x)

    def rx_bytes(self, n):
        return [self.send(0xB000) & 0xFF for _ in range(n)]


FRAME_A = [0xAA, 0xAA, 0x2D, 0xD4] + list(b"RFM12 hello")
FRAME_B = [0xAA, 0xAA, 0x2D, 0xD4, 0x00, 0xFF, 0x5A, 0x81, 0x7E, 0x10, 0xA5]
RX1 = list(b"pinwheel")                                   # 8 bytes, trigger level 8
RX2 = [0x01, 0x80, 0xFE, 0x55]                            # 4 bytes, trigger level 4, other sync pattern
RX3 = list(range(0x30, 0x30 + 17))                        # 17 bytes: the 16 byte FIFO overflows


def patched_sigrok_prefix():
    """Two defects of this libsigrokdecode build's rfm12 decoder (pd.py), neither involving the chip:
    1. handle_frequency_setting_cmd reads cmd[2] but a command has two bytes: IndexError, and the next command's first byte is then
       swallowed as cmd[2], so everything after a frequency setting is desynchronised. The frequency is ((cmd[0]&0xF)<<8)+cmd[1].
    2. handle_synchron_pattern_cmd uses the undefined name `pattern` (NameError). The pattern is cmd[1].
    A private copy with exactly these two fixes (original text asserted first) goes into a throw-away prefix tree that otherwise links
    to the real one. The decoder's output text and logic are unchanged otherwise."""
    real = os.environ.get("SIGROK_PREFIX", "/tmp/sigrok/root")
    root = tempfile.mkdtemp(prefix="rfm12_sigrok_")
    os.makedirs(os.path.join(root, "usr/share/libsigrokdecode/decoders"))
    for sub in ("usr/lib", "usr/bin"):
        if os.path.exists(os.path.join(real, sub)):
            os.symlink(os.path.join(real, sub), os.path.join(root, sub))
    dd = os.path.join(real, "usr/share/libsigrokdecode/decoders")
    for name in os.listdir(dd):
        if name != "rfm12":
            os.symlink(os.path.join(dd, name), os.path.join(root, "usr/share/libsigrokdecode/decoders", name))
    os.makedirs(os.path.join(root, "usr/share/libsigrokdecode/decoders/rfm12"))
    for name in os.listdir(os.path.join(dd, "rfm12")):
        if name not in ("pd.py", "__pycache__"):
            shutil.copy(os.path.join(dd, "rfm12", name), os.path.join(root, "usr/share/libsigrokdecode/decoders/rfm12", name))
    src = open(os.path.join(dd, "rfm12", "pd.py")).read()
    a1 = "f = ((cmd[1] & 0xF) << 8) + cmd[2]"
    a2 = "        self.putx(0, 8, ['Synchron pattern command'])\n        if self.last_fifo_and_reset & 0x08:"
    assert src.count(a1) == 1 and src.count(a2) == 1, "the rfm12 decoder is not the version this check was written against"
    src = src.replace(a1, "f = ((cmd[0] & 0xF) << 8) + cmd[1]")
    src = src.replace(a2, "        self.putx(0, 8, ['Synchron pattern command'])\n        pattern = cmd[1]\n        if self.last_fifo_and_reset & 0x08:")
    open(os.path.join(root, "usr/share/libsigrokdecode/decoders/rfm12/pd.py"), "w").write(src)
    return root


def main():
    b = Bench()
    b.own_pins({1: 0, 2: 0, 3: 0})
    defs = step_defs(HALF)
    defs["MISOPIN"] = 1
    b.load(0, open(os.path.join(ROOT, "programs", "spi_host.pws")).read(), defs)
    b.start(0b0001)
    b.run(300)
    dev = Rfm12()
    b.chip.hooks.append(lambda chip: dev(b, chip.cycle))      # the model sees every clock, also during host frames
    h = Host(b, dev)

    # 1. power on: POR is set in the status word and is cleared by reading it
    s = h.status()
    assert s == 0x4200, hex(s)                                # POR, FIFO empty
    s = h.status()
    assert s == 0x0200, hex(s)

    # 2. configuration with commands the pristine sigrok decoder handles (no frequency setting, no sync pattern yet)
    h.send(0x80D7)                                            # el, ef, 433 MHz band, 12.0 pF
    h.send(0xC647)                                            # 4.8 kbit/s
    h.send(0xC6A3)                                            # 1.2 kbit/s (cs = 1)
    h.send(0xC647)
    h.send(0x94A0)                                            # pin16 = interrupt input, VDI fast, 134 kHz, 0 dB, -103 dBm
    h.send(0x9140)                                            # pin16 = VDI output, VDI medium, 340 kHz
    h.send(0xC2AC)                                            # data filter: auto clock recovery, digital, DQD 4
    h.send(0xC2BC)                                            # analog filter
    h.send(0xCA81)                                            # FIFO level 8, fill off (also empties the FIFO), sensitive reset off
    h.send(0xCA83)                                            # fill after the sync pattern
    h.send(0xC4F7)                                            # AFC: always, range limit 3, all four option bits
    h.send(0xC497)
    h.send(0x9850)                                            # FSK deviation field 5, power 0
    h.send(0x9957)                                            # (0x99: mx bit set), power field 7
    h.send(0xCC77)
    h.send(0xCC76)
    h.send(0xC80E)                                            # low duty cycle
    first_unsupported = len(h.entries)                        # entries[k:] contain a frequency setting / sync pattern

    # 3. transmit: frequency 433.92 MHz (F = 1568), TX power on, send two frames byte by byte through the TX register
    h.send(0xA620)
    h.send(0xA7D0)                                            # F = 2000 (434.99 MHz...), then back
    h.send(0xA620)
    h.send(0x8239)                                            # et, es, ex, dc
    h.tx_bytes(FRAME_A)
    s = h.wait_status(0x8000)                                 # last byte moved on: RGIT again, not yet under run
    assert not s & 0x2000, hex(s)
    b.run(2 * TXBYTE)                                         # nobody refills the register: RGUR (transmit register under run)
    s = h.status()
    assert s & 0xA000 == 0xA000, hex(s)
    h.send(0x8201)                                            # TX off
    h.send(0x8239)
    h.tx_bytes(FRAME_B)
    h.wait_status(0x8000)
    h.send(0x8201)
    assert dev.air == FRAME_A + FRAME_B, [hex(x) for x in dev.air]
    gaps = [y - x for x, y in zip(dev.air_cycles, dev.air_cycles[1:])]
    assert min(gaps) >= TXBYTE, gaps

    # 4. receive: three frames (8 bytes at trigger level 8, 4 bytes after another sync pattern, 17 bytes overflowing the FIFO)
    h.send(0x82D9)                                            # er (implies ebb, es, ex), dc
    h.send(0xCA81)
    h.send(0xCED4)
    h.send(0xCA83)
    assert dev.air_receive(0xD4, RX1) == 8
    s = h.wait_status(0x8000)                                 # FFIT
    assert s & 0x0200 == 0 and s & 0x0100 and s & 0x1F == 0x15, hex(s)    # not empty, RSSI, AFC offset
    assert h.rx_bytes(8) == RX1
    s = h.status()
    assert s & 0x0200 and not s & 0x8000, hex(s)              # empty again
    h.send(0xCA49)                                            # level 4, one byte sync, fill off
    h.send(0xCE2A)
    h.send(0xCA4B)
    assert dev.air_receive(0xD4, [1, 2, 3]) == 0              # wrong sync pattern: nothing enters the FIFO
    assert dev.air_receive(0x2A, RX2) == 4
    h.wait_status(0x8000)
    assert h.rx_bytes(4) == RX2
    h.send(0xCA81)
    h.send(0xCA83)
    assert dev.air_receive(0x2A, RX3) == 16                   # the 17th byte is lost
    s = h.status()
    assert s & 0xA000 == 0xA000, hex(s)                       # FFIT, FFOV
    assert h.rx_bytes(16) == RX3[:16]
    s = h.status()
    assert not s & 0x2000, hex(s)                             # FFOV was cleared by the previous status read
    h.send(0x8201)                                            # receiver off

    # 5. wake-up timer, low battery detector, software reset
    h.send(0xE196)                                            # R = 1, M = 150
    h.send(0x8203)                                            # ew
    s = h.wait_status(0x1000)                                 # WKUP
    h.send(0x8205)                                            # eb
    h.send(0xC0E8)                                            # 10 MHz clock, 3.05 V threshold: above the 2.80 V battery
    s = h.status()
    assert s & 0x0400, hex(s)                                 # LBD
    h.send(0xC0E0)                                            # 2.25 V threshold
    s = h.status()
    assert not s & 0x0400, hex(s)
    h.send(0xFE00)                                            # software reset: POR again
    s = h.status()
    assert s == 0x4200, hex(s)
    s = h.status()
    assert s == 0x0200, hex(s)
    assert b.stat() & 0xF0 == 0, "late flag set"
    print(f"firmware ran {b.cycle} clocks, {len(h.entries)} RFM12 commands, {len(dev.air)} bytes transmitted, "
          f"SCK half period {HALF} clocks")

    # ---- sigrok
    ch = [("uo", 1), ("uo", 2), ("ui", 1), ("uo", 3)]         # SCK, MOSI (SDI), MISO (SDO), nSEL
    spi = "spi:clk=0:mosi=1:miso=2:cs=3:cpol=0:cpha=0:cs_polarity=active-low"
    probe = os.environ.get("PROBE")
    words = [e[1] for e in h.entries]
    rets = [e[2] for e in h.entries]

    # raw SPI level: the decoder-independent view. Every command is two bytes, MOSI = what the host meant, MISO = what the model sent
    for who, exp in (("mosi", words), ("miso", rets)):
        lines = b.decode(ch, spi, f"spi={who}-data", rate=60_000_000)
        got = [int(l.split(": ", 1)[1], 16) for l in lines]
        want = [x for w in exp for x in (w >> 8, w & 255)]
        assert got == want, (who, next(((i, g, e) for i, (g, e) in enumerate(zip(got, want)) if g != e), (len(got), len(want))))

    def rfm12_lines(prefix, end=None):
        os.environ["SIGROK_PREFIX"] = prefix
        out = []
        for cls in CLASSES:
            lines = b.decode(ch, spi + ",rfm12", "rfm12=" + cls, rate=60_000_000, end=end)
            out.append([l.split(": ", 1)[1] for l in lines])
        return out

    def expected(entries):
        ex = Expect()
        for _, w, r in entries:
            ex.feed(w, r)
        return ex.out

    def compare(got, exp, what):
        for c in range(6):
            if probe:
                print(what, CLASSES[c], got[c])
            assert got[c] == exp[c], (what, CLASSES[c], next(((i, g, e) for i, (g, e) in enumerate(zip(got[c], exp[c])) if g != e),
                                                             (len(got[c]), len(exp[c]))))

    real = os.environ.get("SIGROK_PREFIX", "/tmp/sigrok/root")
    # (a) the pristine decoder, over the part of the run before the first frequency setting
    end = h.entries[first_unsupported][0] - 100
    got = rfm12_lines(real, end=end)
    compare(got, expected(h.entries[:first_unsupported]), "pristine decoder, commands 0..%d" % first_unsupported)
    # (b) the pristine decoder cannot get through a frequency setting (IndexError, then everything is shifted by one byte)
    pg = rfm12_lines(real)
    assert "F = 1568.0000" not in pg[CMD], "the rfm12 decoder is not broken any more: drop the private copy"
    assert any(t.startswith("Unknown command") for t in pg[CMD])
    # (c) the whole run through a private copy with the two defects fixed
    got = rfm12_lines(patched_sigrok_prefix())
    compare(got, expected(h.entries), "all %d commands, patched decoder" % len(h.entries))

    # named facts, independent of the expectation machinery
    cmds = got[CMD]
    assert cmds.count("Frequency setting") == 3 and "F = 1568.0000" in cmds and "F = 2000.0000" in cmds
    assert cmds.count("Transmitter register command") == len(FRAME_A) + len(FRAME_B)
    assert [t for t in cmds if t.startswith("Data: ") and t[6:].isdigit()] == ["Data: %d" % x for x in FRAME_A + FRAME_B]
    assert "4.8kbps" in cmds and "1.2kbps" in cmds
    assert "Synchron pattern command" in cmds and "Pattern: 0xD4" not in cmds and "Pattern: D4" in cmds and "Pattern: 0x2D2A" in cmds
    assert [t for t in got[RET] if t.startswith("Data: ")] == ["Data: %02X" % x for x in RX1 + RX2 + RX3[:16]]
    assert "Software reset command" in cmds and "Wake-up timer command" in cmds and "Time:  309.50" in cmds
    assert "Low battery voltage: 3.05V" in cmds and "Low battery voltage: 2.25V" in cmds
    for t in ("Power on Reset", "Transmit register ready", "Transmit register under run", "Received data in FIFO", "RX FIFO overflow",
              "Wake-up timer", "Low battery", "Incoming signal above limit", "FIFO is empty"):
        assert t in got[INT], t
    print("PASS")


if __name__ == "__main__":
    main()
