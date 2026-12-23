# Blind test: protocols nobody on the team chose

The claim of the project is that the chip can run protocols it was not designed for. The firmware in `programs/` was written by the
people who designed the chip, who know what it does well. This test removes that advantage twice:

1. **The protocols are drawn at random.** `tools/draw_protocols.py --blind` draws from the sigrok decoder list (112 decoders; 43
   left after removing non-protocols, everything already implemented and the twelve of the first public draw). The seed string
   `jane-street-protocol-emulator-blind-test-2027-01-18` was fixed before the draw and the draw was run once:

   | # | Drawn | What it is |
   |---|---|---|
   | 1 | qi | Qi wireless charging: differential bi-phase packets from the receiver |
   | 2 | tdm_audio | multi-channel TDM audio frames (BCLK, FSYNC, data) |
   | 3 | ir_rc6 | Philips RC-6 infrared, Manchester with a double-width trailer bit |
   | 4 | swim | the STM8 single-wire debug interface |
   | 5 | spdif | S/PDIF digital audio, biphase-mark with preambles |
   | 6 | enc28j60 | the Microchip ENC28J60 Ethernet controller over SPI |

2. **Each one is given to a separate agent with a fresh context**, which gets the instruction set, the assembler, the existing
   programs as examples, a bench (`harness.py`) and nothing else: no help from the people who wrote the chip. The agent writes
   firmware and a check that has sigrok decode the pins and compares the result with what it meant to send. Each agent reports
   honestly what worked and what the hardware could not do. Results are in `blind/RESULTS.md`.

The firmware is then re-run on the RTL (the cocotb simulation), not only on the Python model, by the maintainers.

## Second batch: twenty more

After the first six (`RESULTS.md`), twenty more were drawn from what was left of the pool (37 decoders). The seed string
`jane-street-protocol-emulator-blind-batch2-2027-01-18` was fixed before the draw, which was run once with
`tools/draw_protocols.py --blind2 -n 20`:

atsha204a, ds28ea00, mxc6225xu, mrf24j40, nrf24l01, ook_oregon, amulet_ascii, dsi, cc1101, ac97, ook, maple_bus, pca9571, gpib,
ieee488, rtc8564, nes_gamepad, ade77xx, em4100, t55xx

Nothing was removed from the draw because it looked hard (MIPI DSI and the AC'97 link are likely beyond the chip, and the agents are
asked to say so if they are). Same rules as before; results in `RESULTS.md`.

## Third batch: twelve more

The pool after the first two batches had 17 decoders. The seed string `jane-street-protocol-emulator-blind-batch3-2027-01-18` was
committed (with the `--blind3` option of `tools/draw_protocols.py`) before the draw, which was run with
`tools/draw_protocols.py --blind3 -n 12`:

sda2506, adns5020, em4305, x2444m, sdcard_sd, tca6408a, rfm12, am230x, avr_pdi, tlc5620, ook_vis, rc_encode

Only twelve of the seventeen were run in this batch, to bound the cost. The other five (adf435x, aud, avr_isp, pan1321, pwm) were run afterwards as a
fourth batch, nothing chosen or dropped. Nothing was dropped because it looked hard. Same rules as before; results in `RESULTS.md`.

## Fifth batch: the nineteen that had been set aside

After the fourth batch nothing was left to draw (`tools/sigrok_accounting.py --check`). The pool had been built by removing 28 decoders that the team's own
list called "not protocols"; nineteen of them read a pin or a bus (a CPU bus, a line code, a register map on a bus the chip already runs, ARM trace over a serial line):

lpc, usb_power_delivery, miller, morse, graycode, seven_segment, cfp, xfp, edid, hdcp, jtag_ejtag, jtag_stm32, ssi32, usb_request, arm_tpiu, arm_itm, arm_etmv3, z80, mcs48

This batch is **not a random draw**: all nineteen were run, none chosen or dropped, and we say so in the write-up. Same rules as before; results in `RESULTS.md`.
The eight decoders still not run (`common`, `counter`, `guess_bitrate`, `jitter`, `timing`, `signature`, `i2cdemux`, `i2cfilter`) measure or filter and read no wire.
`docs/sigrok_accounting.md` lists every one of sigrok's 112 decoders with how it is covered, and `tools/sigrok_accounting.py --check` fails if one has no entry.

To check any draw: `tools/draw_protocols.py --sigrok-dir <libsigrokdecode decoders> [--blind -n 6 | --blind2 -n 20 | --blind3 -n 12]` prints the list again. Each mode
uses the seed string that was committed before its draw (`SEEDS` in the script); the five protocols of the third pool that were not in its twelve are the fourth batch.
