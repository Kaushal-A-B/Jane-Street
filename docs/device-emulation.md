# The chip as the device, against a real host

[real-recordings.md](real-recordings.md) records and replays real devices' waveforms: the chip *reproduces* a recording. This page is the other direction, the one the
competition is about: the chip is **the device** and a **real host** talks to it.

Two devices, four captures, each from a real host talking to a real device. First, an I2C EEPROM: a public logic-analyser capture of a PC reading a monitor's EDID memory over I2C (the sigrok-dumps collection, two monitors) holds both sides of the conversation on one wire.
`tools/emulate_real.py` takes the host's side of it and plays it into the chip with the bus closed in the simulation: the level the chip sees on SDA is the host's level
AND NOT the chip pulling the line low, as on a real open-drain bus. The chip runs `programs/i2c_eeprom_slave.pws`, a new 7-bit-address-0x50 serial EEPROM (an address pointer
set by a write, sequential reads, repeated start), and its data memory holds the monitor's 128 bytes (the bytes the monitor sent in the capture, as one fills an emulator
from a dump of the device).

Then it checks three things:

1. at every clock pulse of the capture that belongs to the slave (the acknowledge of an address or of a written byte, every data bit of a read) the chip pulls SDA low exactly
   when the capture's SDA is low there;
2. at every other clock pulse the chip leaves the line alone;
3. sigrok decodes the bus the simulation produced to exactly the annotations it gives for the capture.

| Capture | Samples | Clock pulses checked | Bytes served | Differences | sigrok annotations: capture / simulated bus |
|---|---|---|---|---|---|
| `i2c/edid/samsung_syncmaster203b.sr` | 13,400 at 1 MHz | 1,206 | 128 | 0 | 1,351 / 1,351 identical |
| `i2c/edid/samsung_le46b620r3p.sr` | 80,000 at 500 kHz | 1,197 | 128 | 0 | 1,338 / 1,338 identical |

## The second device: an Ethernet PHY on the management bus

`programs/mdio_phy_slave.pws` is a PHY at MDIO address 1 (IEEE 802.3 clause 22): it recognises the preamble, start, operation and addresses, answers a read of any of its 32 registers (turn-around bit, then
16 data bits driven on MDIO, which it releases afterwards) and stores a write. The captures are a real MAC reading the registers of a real LAN8720A:

| Capture | Samples | Bits of frames checked | Registers served | Differences | sigrok annotations: capture / simulated bus |
|---|---|---|---|---|---|
| `mdio/lan8720a/lan8720a_read_all_plugged.sr` | 25,000 at 12 MHz | 1,024 | 32 (the ID registers 0x0007 and 0xC0F1, link status, ...) | 0 | 2,304 / 2,304 identical |
| `mdio/lan8720a/lan8720a_read_write_read.sr` | 2,500 at 12 MHz | 96 | 1 (a read, a write of 0x8000 to register 0, a read) | 0 | 216 / 216 identical |

The check is the same, with the line push-pull and pulled up (the chip's level while it drives MDIO, the MAC's otherwise): the chip drives MDIO at exactly the bits the PHY did, with the PHY's levels, and
leaves it alone at every other bit. The last read of the second capture returns 0x8000, what was written (the real PHY clears the reset bit a little later; this firmware does not).

All four pass on the RTL and on the netlist of the submitted layout (the netlist run is `tools/emulate_real.py [--kind mdio] --bin gl/vl/emul_gl/replay`); the CI job `fastsim` runs the RTL, and the
`gl_fast` job of the `gds` workflow runs the netlist.

## How the time scale is chosen

One sample of the capture is `cps` system clocks, chosen so that the shortest half period of SCL is at least 250 clocks (the slave polls the pins; at the chip's 66.7 MHz that is
a 130 kHz SCL at the fastest). The bus in the simulation therefore runs at about 130 kHz whatever the capture's own speed: the first capture's SCL (100 kHz in life) runs 1.3 times faster, the second's (about 12 kHz) ten times faster, and the MDC of the PHY captures (about 2.4 MHz) 18 times slower. When SCL and SDA change in the
same sample the capture cannot say which came first; the bus is specified so that SDA follows SCL's falling edge (data hold) and precedes its rising edge (setup), and that order is used,
ten clocks apart. (Without it the polling firmware would read a data change that coincides with SCL falling as a START: a master that changes SDA within about 200 ns of SCL falling
would do that to this firmware, because it reads SCL and then SDA about that far apart. The I2C specification allows a data hold of 0 ns in standard mode and real masters usually wait longer, but this is a limit of
polling firmware, and it is stated.)

## What this does and does not show

- It shows that the chip, as a slave (an EEPROM and a PHY), gives the real host the answers the real device gave, at the right times, over the whole transaction, including the repeated start and a
  128-byte sequential read, in two captures from two different hosts.
- It does not show that the chip meets the I2C timing of the real bus in nanoseconds (the capture's time is rescaled, see above), nor anything about silicon.
- The device's data comes from the capture, so it shows the protocol and the timing, not that the chip can invent a monitor's EDID.
