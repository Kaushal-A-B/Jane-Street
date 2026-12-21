"""DS28EA00 (1-Wire thermometer with chain function and PIO) on the Pinwheel model, decoded by sigrok.

Firmware: the unchanged programs/onewire_master.pws (generic 1-Wire master: reset, write byte, read byte, CRC unit).
Every ROM command and DS28EA00 function command below is built on the host side and reaches the pin one mailbox word per
byte (command 1 reset, 2 write byte, 3 read byte, 4 clear CRC, 5 read CRC). A DS28EA00 device model written here answers
on the bus (open drain wired-AND on P8), so reads return real data. sigrok (onewire_link -> onewire_network -> ds28ea00)
must decode exactly what the host log says was sent and received. Expected values are computed here, never in the firmware.

Run:  cd /srv/asic-comp/blind/ds28ea00 && SIGROK_PREFIX=/tmp/sigrok/root python3 check.py [--realtime]
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
from harness import Bench, step_defs, ROOT  # noqa: E402

REALTIME = "--realtime" in sys.argv
TICK = 180 if REALTIME else 60          # clocks per 3 us tick: 180 = real time at 60 MHz, 60 = 3x faster than real time
US = TICK // 3                          # clocks per microsecond of the 1-Wire timing
RATE = US * 1_000_000                   # sample rate that makes the decoder see real 1-Wire times


def crc8(data):
    """Dallas/Maxim CRC-8 (x^8 + x^5 + x^4 + 1), reflected, start 0. Computed here, independent of the CRC unit."""
    crc = 0
    for byte in data:
        for k in range(8):
            mix = (crc ^ (byte >> k)) & 1
            crc >>= 1
            if mix:
                crc ^= 0x8C
    return crc


def temp_raw(celsius):
    """12-bit DS28EA00 temperature (1/16 degree, two's complement, 16 bit)."""
    return int(round(celsius * 16)) & 0xFFFF


# ---------------------------------------------------------------- the DS28EA00 device model
class Ds28ea00:
    """Open-drain 1-Wire slave. Called every clock with the level the master drives. Times follow the datasheet:
    presence pulse 30..150 us after the reset ends, write slots sampled 30 us after the falling edge, read slot
    '0' held low for 35 us."""

    def __init__(self, rom, present=True):
        self.rom = list(rom)
        self.present = present
        self.ambient = 20.0
        self.temp = temp_raw(20.0)
        self.th, self.tl, self.cfg = 0x4B, 0x46, 0x7F            # power-on EEPROM values (75, 70, 12 bit)
        self.ee = [self.th, self.tl, self.cfg]
        self.pio_latch = 0x03                                    # PIO output latches (1 = off), bits 0 and 1
        self.pio_pins = 0x03
        self.m_low = False
        self.m_fall = 0
        self.low_until = 0
        self.present_at = None
        self.sample_at = None
        self.stage = "idle"                                      # idle, romcmd, match, func, args, done
        self.rxbits = []
        self.sendq = []                                          # bytes still to send
        self.bits = []                                           # bits of the byte being sent
        self.sending = False
        self.args, self.argcmd, self.matched = [], None, []
        self.bus_log = []

    def scratch(self):
        s = [self.temp & 0xFF, self.temp >> 8, self.th, self.tl, self.cfg, 0xFF, 0xFF, 0x10]
        return s + [crc8(s)]

    def bus_low(self, cyc):
        return self.m_low or cyc < self.low_until

    def __call__(self, b, cyc):
        master_low = bool(b.oe(8) and not b.out(8))
        us = US
        if master_low and not self.m_low:                        # falling edge of the master
            self.m_fall = cyc
            if self.sending:                                     # a read slot: drive the next bit of the answer
                if not self.bits:
                    nxt = self.sendq.pop(0)
                    self.bits = [(nxt >> k) & 1 for k in range(8)]
                if self.bits.pop(0) == 0:
                    self.low_until = cyc + 35 * us
                if not self.bits and not self.sendq:             # that was the last bit: afterwards ignore the bus
                    self.sending = False
            elif self.stage in ("romcmd", "match", "func", "args"):
                self.sample_at = cyc + 30 * us                   # a write slot: sample 30 us after the falling edge
        if self.m_low and not master_low:                        # the master lets go
            width = cyc - self.m_fall
            self.bus_log.append(width)
            if width >= 400 * us:                                # reset pulse
                self.sample_at = None
                self.sendq, self.bits, self.sending = [], [], False
                self.rxbits, self.stage = [], "idle"
                if self.present:
                    self.present_at = cyc + 30 * us
        self.m_low = master_low
        if self.present_at is not None and cyc >= self.present_at:
            self.low_until = cyc + 120 * us
            self.present_at = None
            self.stage = "romcmd"
        if self.sample_at is not None and cyc >= self.sample_at:
            self.sample_at = None
            self.rxbits.append(0 if master_low else 1)
            if len(self.rxbits) == 8:
                byte = sum(bit << k for k, bit in enumerate(self.rxbits))
                self.rxbits = []
                self.on_byte(byte)
        b.set_pin(8, 0 if self.bus_low(cyc) else 1)

    def send(self, data):
        """Queue bytes; the model sends them on the next read slots. The stage afterwards is set by the caller."""
        self.sendq = list(data)
        self.bits = []
        self.sending = True
        self.stage = "done"

    def on_byte(self, v):
        if self.stage == "romcmd":
            if v == 0x33:                                        # Read ROM, then function commands
                self.send(self.rom)
                self.stage = "func"
            elif v == 0x55:
                self.stage, self.matched = "match", []
            elif v == 0xCC:                                      # Skip ROM
                self.stage = "func"
            else:
                self.stage = "done"
            return
        if self.stage == "match":
            self.matched.append(v)
            if len(self.matched) == 8:
                self.stage = "func" if self.matched == self.rom else "done"
            return
        if self.stage == "func":
            self.func(v)
            return
        if self.stage == "args":
            self.args.append(v)
            self.finish_args()

    def func(self, v):
        self.stage, self.args, self.argcmd = "done", [], v
        if v == 0x44:                                            # Convert T: busy (0) for two reads, then done (0xFF)
            self.temp = temp_raw(self.ambient)
            self.send([0x00, 0x00, 0xFF])
        elif v == 0xBE:                                          # Read scratchpad, 9 bytes
            self.send(self.scratch())
        elif v == 0x4E:                                          # Write scratchpad: TH, TL, config
            self.stage = "args"
        elif v == 0x48:                                          # Copy scratchpad to EEPROM
            self.ee = [self.th, self.tl, self.cfg]
            self.send([0xFF])
        elif v == 0xB8:                                          # Recall EEPROM
            self.th, self.tl, self.cfg = self.ee
            self.send([0xFF])
        elif v == 0xB4:                                          # Read power mode: nonzero = externally powered
            self.send([0xFF])
        elif v == 0xF5:                                          # PIO access read: state byte, then its complement, repeated
            p = (self.pio_pins & 3) | ((self.pio_latch & 3) << 2)
            self.send([p, p ^ 0xFF, p, p ^ 0xFF])
        elif v in (0xA5, 0x99):                                  # PIO access write / chain: a byte and its complement
            self.stage = "args"

    def finish_args(self):
        if self.argcmd == 0x4E and len(self.args) == 3:
            self.th, self.tl, self.cfg = self.args
            self.stage = "done"
        elif self.argcmd == 0xA5 and len(self.args) == 2:
            if self.args[0] ^ self.args[1] == 0xFF:
                self.pio_latch = self.args[0] & 3
                self.pio_pins = self.pio_latch                   # outputs follow the latch (1 = off = high)
                self.send([0xAA, self.pio_pins | (self.pio_latch << 2)])
            else:
                self.send([0xFF])
        elif self.argcmd == 0x99 and len(self.args) == 2:
            self.send([0xAA] if self.args[0] ^ self.args[1] == 0xFF else [0xFF])


# ---------------------------------------------------------------- the host side and the expected decoder text
class Host:
    def __init__(self, b, dev):
        self.b, self.dev = b, dev
        self.net = []        # expected onewire_network annotations
        self.ds = []         # expected ds28ea00 annotations
        self.state = "ROM"   # the ds28ea00 decoder's state, tracked as the datasheet flow (not the decoder source)

    def cmd(self, c, d=0):
        self.b.send(0, (c << 8) | d)
        for _ in range(2000):
            self.b.run(2000)
            if self.b.stat() & 0x1000:
                return self.b.recv(0)
        raise AssertionError("firmware did not reply")

    def reset(self):
        r = self.cmd(1)
        t = "true" if r else "false"
        self.net.append("Reset/presence: " + t)
        self.ds.append("Reset/presence: " + t)
        self.fstate = "ROM"
        return r

    def wbyte(self, v):
        self.cmd(2, v)
        self.net_data(v)

    def rbyte(self):
        v = self.cmd(3)
        self.net_data(v)
        return v

    def net_data(self, v):
        self.net.append(f"Data: 0x{v:02x}")

    # --- ROM level
    def read_rom(self):
        self.cmd(4)                   # clear the CRC unit
        self.cmd(2, 0x33)
        self.net.append("ROM command: 0x33 'Read ROM'")
        rom = [self.cmd(3) for _ in range(8)]
        crc = self.cmd(5)
        self.net.append("ROM: 0x%016x" % int.from_bytes(bytes(rom), "little"))
        self.ds.append("ROM: 0x%016x" % int.from_bytes(bytes(rom), "little"))
        self.fstate = "COMMAND"
        return rom, crc

    def match_rom(self, rom):
        self.cmd(2, 0x55)
        self.net.append("ROM command: 0x55 'Match ROM'")
        for x in rom:
            self.cmd(2, x)
        self.net.append("ROM: 0x%016x" % int.from_bytes(bytes(rom), "little"))
        self.ds.append("ROM: 0x%016x" % int.from_bytes(bytes(rom), "little"))
        self.fstate = "COMMAND"

    def skip_rom(self):
        self.cmd(2, 0xCC)
        self.net.append("ROM command: 0xcc 'Skip ROM'")
        self.fstate = "SKIPPED"      # the ds28ea00 decoder never leaves its ROM state after Skip ROM (see NOTES)

    # --- function level
    NAMES = {0x4E: "Write scratchpad", 0xBE: "Read scratchpad", 0x48: "Copy scratchpad", 0x44: "Convert temperature",
             0xB4: "Read power mode", 0xB8: "Recall EEPROM", 0xF5: "PIO access read", 0xA5: "PIO access write", 0x99: "Chain"}

    def func(self, v):
        self.cmd(2, v)
        self.net.append(f"Data: 0x{v:02x}")
        if self.fstate == "COMMAND":
            self.ds.append(f"Function command: 0x{v:02x} '{self.NAMES[v]}'")
            self.fstate = self.NAMES[v].upper()

    def fwrite(self, v):
        self.cmd(2, v)
        self.net.append(f"Data: 0x{v:02x}")
        if self.fstate in [n.upper() for n in self.NAMES.values()]:
            self.ds.append(f"TODO '{self.fstate}': 0x{v:02x}")

    def fread(self, n=1):
        out = []
        for _ in range(n):
            v = self.cmd(3)
            self.net.append(f"Data: 0x{v:02x}")
            if self.fstate == "READ SCRATCHPAD":
                self.ds.append(f"Scratchpad data: 0x{v:02x}")
            elif self.fstate == "CONVERT TEMPERATURE":
                self.ds.append(f"Temperature conversion status: 0x{v:02x}")
            elif self.fstate in [n_.upper() for n_ in self.NAMES.values()]:
                self.ds.append(f"TODO '{self.fstate}': 0x{v:02x}")
            out.append(v)
        return out


def main():
    rom_body = [0x42, 0x5A, 0x7B, 0x22, 0x91, 0x03, 0x16]       # family code 0x42 = DS28EA00
    rom = rom_body + [crc8(rom_body)]
    b = Bench()
    b.own_pins({8: 0})
    src = open(os.path.join(ROOT, "programs", "onewire_master.pws")).read()
    b.load(0, src, step_defs(TICK))
    b.start(0b0001)
    b.set_pin(8, 1)
    b.run(300)
    dev = Ds28ea00(rom, present=False)
    b.chip.hooks.append(lambda chip: dev(b, chip.cycle))         # the device sees every clock, also inside host frames
    h = Host(b, dev)

    # 0. nobody on the bus: the reset must report no presence
    assert h.reset() == 0
    dev.present = True

    # 1. Read ROM: the 8 bytes come back through the pin, and the CRC unit sees a valid ROM
    assert h.reset() == 1
    got_rom, crc = h.read_rom()
    assert got_rom == rom, (got_rom, rom)
    assert crc == 0, "ROM CRC state not zero"

    # 2. Write scratchpad (payload 1), read it back with Match ROM, 9 bytes, CRC over the scratchpad is zero
    assert h.reset() == 1
    h.match_rom(rom)
    h.func(0x4E)
    for v in (0x55, 0xA0, 0x1F):              # TH, TL, configuration (9 bit resolution)
        h.fwrite(v)
    assert (dev.th, dev.tl, dev.cfg) == (0x55, 0xA0, 0x1F)
    assert h.reset() == 1
    h.match_rom(rom)
    h.func(0xBE)
    h.cmd(4)
    sp = h.fread(9)
    assert h.cmd(5) == 0, "scratchpad CRC state not zero"
    assert sp == dev.scratch() and sp[2:5] == [0x55, 0xA0, 0x1F], sp

    # 3. Convert T at 25.0625 C: busy reads give 0x00, then 0xFF; scratchpad temperature is 0x0191
    dev.ambient = 25.0625
    assert h.reset() == 1
    h.match_rom(rom)
    h.func(0x44)
    st = h.fread(3)
    assert st == [0x00, 0x00, 0xFF], st
    assert h.reset() == 1
    h.match_rom(rom)
    h.func(0xBE)
    sp = h.fread(9)
    assert sp[0] | sp[1] << 8 == 0x0191 and sp[8] == crc8(sp[:8]), sp

    # 4. A different payload: -10.125 C (0xFF5E), new TH/TL/config, Copy scratchpad then Recall EEPROM
    dev.ambient = -10.125
    assert h.reset() == 1
    h.match_rom(rom)
    h.func(0x4E)
    for v in (0x7D, 0xC9, 0x7F):
        h.fwrite(v)
    assert h.reset() == 1
    h.match_rom(rom)
    h.func(0x48)
    assert h.fread(1) == [0xFF]
    assert dev.ee == [0x7D, 0xC9, 0x7F]
    assert h.reset() == 1
    h.match_rom(rom)
    h.func(0x4E)
    for v in (0x01, 0x02, 0x03):              # overwrite the scratchpad, then recall must bring the EEPROM back
        h.fwrite(v)
    assert h.reset() == 1
    h.match_rom(rom)
    h.func(0xB8)
    assert h.fread(1) == [0xFF]
    assert h.reset() == 1
    h.match_rom(rom)
    h.func(0x44)
    assert h.fread(3) == [0x00, 0x00, 0xFF]
    assert h.reset() == 1
    h.match_rom(rom)
    h.func(0xBE)
    sp = h.fread(9)
    assert sp[0] | sp[1] << 8 == 0xFF5E and sp[2:5] == [0x7D, 0xC9, 0x7F] and sp[8] == crc8(sp[:8]), sp

    # 5. Read power mode, PIO access write (0xA5, value and complement), PIO access read, Chain on
    assert h.reset() == 1
    h.match_rom(rom)
    h.func(0xB4)
    assert h.fread(1) == [0xFF]
    assert h.reset() == 1
    h.match_rom(rom)
    h.func(0xA5)
    h.fwrite(0xFE)                            # PIOA low, PIOB high
    h.fwrite(0xFE ^ 0xFF)
    ack = h.fread(2)
    assert ack[0] == 0xAA and dev.pio_latch == 0x02, (ack, dev.pio_latch)
    assert h.reset() == 1
    h.match_rom(rom)
    h.func(0xF5)
    pio = h.fread(2)
    assert pio[1] == pio[0] ^ 0xFF and pio[0] & 3 == 0x02, pio
    assert h.reset() == 1
    h.match_rom(rom)
    h.func(0x99)
    h.fwrite(0x5A)
    h.fwrite(0xA5)
    assert h.fread(1) == [0xAA]

    # 6. Skip ROM + Convert T: the network layer shows it; the ds28ea00 decoder has no ROM and prints no function
    assert h.reset() == 1
    h.skip_rom()
    h.func(0x44)
    assert h.fread(3) == [0x00, 0x00, 0xFF]
    b.run(2000)

    # ---- sigrok
    chan = [("bus", 0)]
    link = "onewire_link:owr=0:overdrive=no"
    assert min(w for w in dev.bus_log if w > 400 * US) >= 480 * US and max(dev.bus_log) < 1000 * US
    ds = [l.split(": ", 1)[1] for l in b.decode(chan, link + ",onewire_network,ds28ea00", "ds28ea00=text", RATE)]
    net = [l.split(": ", 1)[1] for l in b.decode(chan, link + ",onewire_network", "onewire_network=text", RATE)]
    assert net == h.net, f"network layer differs:\n got      {net}\n expected {h.net}"
    assert ds == h.ds, f"ds28ea00 differs:\n got      {ds}\n expected {h.ds}"
    # the payloads must really be in the decoded text, not only in the log
    for want in ["ROM: 0x%016x" % int.from_bytes(bytes(rom), "little"), "Function command: 0x4e 'Write scratchpad'",
                 "TODO 'WRITE SCRATCHPAD': 0x55", "TODO 'WRITE SCRATCHPAD': 0x7d", "Function command: 0x44 'Convert temperature'",
                 "Temperature conversion status: 0xff", "Scratchpad data: 0x91", "Scratchpad data: 0x5e",
                 "Scratchpad data: 0xff", "Function command: 0xa5 'PIO access write'", "Function command: 0xf5 'PIO access read'",
                 "Function command: 0x99 'Chain'", "Reset/presence: false"]:
        assert want in ds, want
    assert ds.count("Reset/presence: true") >= 12
    print(f"{len(ds)} ds28ea00 annotations and {len(net)} network annotations match; {b.cycle} clocks, tick {TICK}")
    print("PASS")


if __name__ == "__main__":
    main()
