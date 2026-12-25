# Recordings of real devices, played into the chip

Most of the evidence in this repository is a protocol the chip speaks to a decoder written by other people (sigrok). The other direction is
real waveforms from real devices going **into** the chip. `test/test_real.py` does it with public captures of remote controls, a lighting
controller, 1-Wire sensors, an Ethernet PHY's management bus, an I2C monitor of monitors' EDID and a crypto chip, and a PS/2 keyboard.

Source: the sigrok project's collection of captures, <https://github.com/sigrokproject/sigrok-dumps> (third-party data, not in this repository).
`tools/fetch_real.sh` downloads the 29 files used (0.4 MB) and checks them against `tools/real_sha256.txt`; `realdata/` is ignored by git.
`tools/srfile.py` reads the `.sr` session files without sigrok.

## What one test does

1. The capture's channels (one or two) are cut to a window of at most 120 changes, ending just before a long pause so that the last frame in it is complete,
   and put on a time scale of the chip's bit clock: **one tick = m samples of the capture**. m is the coarsest scale for which sigrok decodes the coarser
   waveform **exactly** as it decodes the window itself, so the quantisation is shown not to change what the protocol says (the search starts at a quarter of the shortest
   run and goes finer; a recording for which no scale within the tick budget decodes identically is not used).
2. The window is played into input pins of the chip. `programs/capture.pws`, which knows no protocol, records every change into data memory, tick by tick.
   The test reads the recording back through the host link and requires it to equal the stimulus, run by run.
3. `programs/replay.pws`, which also knows no protocol, plays it back on output pins. Every output edge must fall on the tick grid, the late flag must stay clear,
   and **sigrok must decode the chip's output to exactly the annotations it gives for the capture**.

| Recording | Decoder | Window | Tick | Annotations identical |
|---|---|---|---|---|
| NEC: Joy-it SBC-IRC01 | ir_nec | 71 runs | 11 samples at 1 MHz | 21 |
| NEC: unknown ceiling light | ir_nec | 75 runs | 2 samples at 100 kHz | 24 |
| NEC: Matsui TV, button AV | ir_nec | 93 runs | 86 samples at 2 MHz | 65 |
| NEC: Matsui TV, volume | ir_nec | 95 runs | 63 samples at 2 MHz | 48 |
| RC-5: Philips VCR, button 1 | ir_rc5 | 111 runs | 216 samples at 1 MHz | 95 |
| RC-5: Philips VCR, standby | ir_rc5 | 121 runs | 213 samples at 1 MHz | 114 |
| RC-6: Philips remote | ir_rc6 | 121 runs | 106 samples at 1 MHz | 84 |
| RC-6: Kathrein remote | ir_rc6 | 67 runs | 106 samples at 1 MHz | 44 |
| DALI: Rako lighting, query ballast | dali | 95 runs | 9 samples at 100 kHz | 76 |
| 1-Wire: owfs directory listing | onewire_link, onewire_network | 117 runs | 2 samples at 1 MHz | 2 |
| 1-Wire: DS18B20 | same | 117 runs | 2 samples at 1 MHz | 2 |
| 1-Wire: DS28EA00 | same | 117 runs | 2 samples at 1 MHz | 2 |
| MDIO: LAN8720A, read-write-read | mdio | 121 runs | 1 sample at 12 MHz | 64 |
| I2C: Samsung monitor EDID | i2c | 64 runs | 1 sample at 1 MHz | 23 |
| I2C: ATSHA204A crypto chip | i2c | 112 runs | 1 sample at 1 MHz | 14 |
| PS/2: keyboard, "asdfgh" | ps2 | 113 runs | 123 samples at 24 MHz | 60 |

All 16 pass (the table is written from the log of the final run on 25 Dec 2026, 1947 s of simulation on one core). CI job `real` re-runs them.

## What this shows and what it does not

- It shows that the chip takes in and puts out the waveform of a real device (jitter, glitches, the capture's own idle gaps) faithfully enough that an independent decoder cannot tell,
  for 16 captures of 9 protocols, at the speeds a bit clock of the chip can follow. These are real devices' signals, not models written by us.
- It is **not** the chip emulating those devices: the chip has no program for these protocols in this test, only a recorder and a player. (Programs for most of them
  exist elsewhere in the repository and are checked against sigrok in the other direction.)
- It is **not** silicon or an FPGA. The recordings were made on someone else's logic analyser; the chip is the RTL in simulation.
- The windows are short: the recorder holds 127 entries, so a window is the first 60 to 120 changes of a capture, not the whole capture. Four Oregon Scientific weather-sensor captures
  from the same collection were left out because one frame has 171 changes, more than the recorder holds. The 1-Wire windows end after the ROM command (2 annotations).
- Time is scaled: the capture's own timing is kept in proportion, not in real time (one tick is 64 clocks).
