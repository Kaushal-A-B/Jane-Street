# Checked by someone else's decoders

A protocol model written by the same people who wrote the firmware can share the firmware's misreading of
the standard. So the pin waveforms of the chip are also decoded by **sigrok**, the open-source logic
analyser software, using its protocol decoders (libsigrokdecode 0.5.3, sigrok-cli 0.7.2). Those decoders
were written by other people, years ago, and are what engineers use on real captures. A firmware program
passes only if sigrok reads out exactly what was sent.

The tests record every change of the chip's pins (`Pw.trace` in `test/pwtb.py`), write them as a logic
analyser capture and run `sigrok-cli` on it (`test/sigrok_util.py`). The comparison is part of the cocotb
test, so a decoder that disagrees fails the test. CI installs sigrok-cli and sets `REQUIRE_SIGROK=1`, so
the checks cannot be skipped there. Where a bench test runs a protocol faster than the real one, the
sample rate given to sigrok is scaled to match, so the decoder sees real-time timing.

To run them on your own machine: `sudo apt install sigrok-cli`, then `cd test && make`.

## Forty-one protocols and devices

| # | Protocol or device | sigrok decoder | What it decoded | Firmware |
|---|---|---|---|---|
| 1 | UART 8N1 | uart | every byte | `uart_tx` |
| 2 | UART 8N1, 7E1, 8O2, 5N1, 9N1, 8M1, 6E2 | uart (data bits, parity, stop bits) | every character, no parity or framing error | `uart_cfg` |
| 3 | SPI modes 0, 1, 2 and 3 | spi | MOSI and MISO bytes of all four modes | `spi_host` |
| 4 | SD card in SPI mode | spi, sdcard_spi | CMD0, CMD8 (with its CRC), CMD55, ACMD41 until ready, CMD58 | `spi_host` |
| 5 | MAX7219 display driver | spi, max7219 | shutdown, decode mode, scan limit, intensity, digits | `spi_host` |
| 6 | WS2801 LED strip | spi, rgb_led_spi | four RGB values | `spi_host` |
| 7 | APA102 LED strip | spi | start frame, three LED frames, end frame | `spi_host` |
| 8 | SPI flash, chip is the master | spi, spiflash | RDID (EF 40 18), READ of 4 bytes at 0x001234 | `spi_host` |
| 9 | SPI flash, chip is the device | spi, spiflash | the chip answers RDID, RDSR and READ | `spi_flash_slave` |
| 10 | I2C master | i2c | START, repeated START, STOP, address, data, ACK, NACK | `i2c_master` |
| 11 | 24C02 EEPROM | i2c, eeprom24xx | "Page write (addr=10, 6 bytes)", "Sequential random read (addr=12, 4 bytes)" | `i2c_master` |
| 12 | DS1307 real-time clock | i2c, ds1307 | "Written date/time: Thursday, 31.12.2026 23:59:30", read back the same | `i2c_master` |
| 13 | LM75 temperature sensor, chip is the device | i2c, lm75 | the temperatures the chip reports (25.0, 80.0, 160.0 degrees C) | `i2c_sensor_slave` |
| 14 | JTAG IDCODE | jtag | DR scan, TDO = 0x2ba01477 | `jtag_master` |
| 15 | ARM SWD | swd | line reset, JTAG to SWD switch, IDCODE 0x2ba01477, CTRL/STAT write and read, all ACK OK, no parity error | `sync2wire` |
| 16 | Ethernet MDIO (clause 22) | mdio | reads of PHY registers 2, 3 and 1, a write and a read back of register 4 | `sync2wire` |
| 17 | CAN 2.0A | can | six frames: identifier, remote bit, DLC, data bytes, CRC-15 | `can_tx` |
| 18 | LIN | uart, lin | break, sync, protected identifier with parity, data and checksum bytes (five frames) | `lin_master` |
| 19 | 1-Wire | onewire_link, onewire_network | reset and presence, Read ROM, ROM 0x58160391227b4a28 | `onewire_master` |
| 20 | MIDI with running status | uart, midi | note on, note off, program change, pitch bend, on two channels | `midi_out` |
| 21 | Modbus RTU | uart, modbus | slave 1 function 3 read of 10 registers, slave 17 function 6 write, "CRC correct" for both | `modbus_rtu` |
| 22 | DMX512 | dmx512, uart | break, mark after break, start code, all channel slots | `dmx512` |
| 23 | NEC infrared | ir_nec | address, inverted address, command, inverted command, repeat code | `nec_ir` |
| 24 | RC5 infrared | ir_rc5 | address 5 command 53 (Play), address 31 command 0 | `rc5_ir` |
| 25 | WS2812 LEDs | rgb_led_ws281x | three RGB values | `ws2812` |
| 26 | USB low-speed | usb_signalling, usb_packet | SYNC, SETUP token with CRC-5, DATA0 with CRC-16 | `usb_tx` |
| 27 | I2S audio | i2s | left and right words | `i2s_tx` |
| 28 | Wiegand card reader | wiegand | all 26 bits of a card | `wiegand_tx` |
| 29 | PS/2 keyboard, chip is the device | ps2 | eight scan codes, parity OK | `ps2_keyboard` |
| 30 | DALI lighting | dali | forward frames: address, command, broadcast, extended commands | `dali_tx` |
| 31 | Wii Nunchuk (I2C) | i2c, nunchuk | stick, accelerometer and button state | `i2c_master` |
| 32 | 1-Wire DS2408 eight-channel switch | onewire_network, ds2408 | Skip ROM, Channel Access Read, PIO samples | `onewire_master` |
| 33 | 1-Wire DS2433 EEPROM | onewire_network, ds243x | Read Memory at 0x0010 and six data bytes | `onewire_master` |
| 34 | ST7735 TFT (SPI with a D/C pin) | st7735 | reset, sleep out, pixel format, address windows, display on, pixel data | `spi_host` |
| 35 | 93C46 Microwire EEPROM | microwire, eeprom93xx | write enable, two word writes, a word read | `spi_host` |
| 36 | 8-bit parallel bus | parallel | seven data bytes (the decoder reports a word at the next strobe) | `parallel_tx` |
| 37 | DCF77 time signal | dcf77 | 23:59, Thursday 31 December 2026, from a waveform table written by the host | `replay` |
| 38 | Stepper motor step and direction | stepper_motor | a speed ramp from 50 to 154 steps/s and a reversal | `replay` |
| 39 | HDMI-CEC | cec | two frames, every byte acknowledged | `cec_tx` |
| 40 | FlexRay at 10 Mbit/s | flexray | a static frame: frame ID, length, header CRC OK, cycle, four data bytes, frame CRC OK | `stream_tx` |
| 41 | Commodore IEC serial bus | iec | LISTEN 8, open channel 0, "HELLO" with EOI on the last byte, UNLISTEN | `iec_tx` |

Rows 3 to 8, 11, 12, 31, 34 and 35 run on the two generic firmware programs `spi_host` and `i2c_master`. That is the
point of a programmable chip: a new device is a new sequence of bytes, not a new circuit. Rows 15 and 16
are one program, `sync2wire`, a clock pin and a bidirectional data pin where the host chooses who drives
the data pin for how many bits. SWD and MDIO differ only in which edge the device changes its output on
and in what the host sends.

## A public random draw

To avoid showing only what we picked, `tools/draw_protocols.py` draws protocols at random from sigrok's decoder list
(112 decoders; 56 left after removing disassemblers, helpers and the protocols already covered). The seed string
`jane-street-protocol-emulator-asic-2027-01-18` (the date is the competition deadline, 18 January 2027) was the one used for the first draw and the draw was run once. Be aware that the script was committed together with the first
implementations, so nothing in git shows the seed was fixed beforehand (the seeds of the blind draws were committed before any agent started), and that we removed decoders from the pool ourselves (the lists are in the script). The first twelve:

| Drawn | Result |
|---|---|
| iec | done (row 41): ATN, CLK and an open-drain DATA with the listener's handshake and an EOI pulse, a 69-word talker |
| nunchuk | done (row 31) |
| ds2408 | done (row 32) |
| parallel | done (row 36) |
| ds243x | done (row 33) |
| st7735 | done (row 34); needed a D/C output pin and 1 to 8 bit transfers added to `spi_host` |
| dcf77 | done (row 37), with a waveform table written by the host |
| flexray | done (row 40): the host builds the bit stream (byte start sequences, CRC-11 and CRC-24), `stream_tx` plays it from the data memory at one bit per 6 clocks, 10 Mbit/s at a 60 MHz clock (the demonstration clock; the design closes timing at 66.7 MHz, where the same program gives 11.1 Mbit/s) |
| mlx90614 | done at the I2C layer. sigrok's mlx90614 decoder is marked "quick hack" in its source and only accepts a sequence a real device never sends; the SMBus read, with its PEC (CRC-8) checked in the test, is verified by the I2C decoder |
| cec | done (row 39) |
| eeprom93xx | done (row 35); needed an active-high chip select and 1 to 8 bit transfers in `spi_host` |
| stepper_motor | done (row 38) |

After the first draw, 43 more were drawn and run blind (`blind/RESULTS.md`), and then the 19 that our own list had set aside as "not protocols" were run too, so
**every protocol decoder in sigrok has a test that drives the chip's pins into it**: 42 here, 62 blind, and the other 8 of its 112 measure or filter and read no wire (`sigrok_accounting.md`). "Has a test" is not "decoded everything": four decoders needed a patched private copy, MLX90614 is checked at the I2C layer only, and some read only part of the wire (`blind/RESULTS.md`).

Twelve of twelve. Getting there changed the firmware in five places (the SPI host above, a 24-word parallel bus writer, a
70-word CEC initiator, a 46-word bit-stream player, a 69-word IEC talker); the CPU, the serial unit and the RTL did not change.

## Record and replay

`capture.pws` stores every change of the input pins as (levels, ticks) pairs in the data memory and `replay.pws` plays
them back on the output pins. `test/test_replay.py` drives an NEC frame, the string "Hi!" at 9600 baud and an RC5
frame into the chip, reads the recording back through the host link (every run has the right length to the tick), replays
it on another thread and has sigrok decode the replayed pins. Neither program knows what a protocol is.

## What sigrok caught and what it cannot judge

- **Decoder quirks, not chip faults.** sigrok's DMX512 decoder decodes the slots that follow the start code out of step
  in our capture (the break, mark after break and start code are right), so the slots are also decoded with the UART decoder
  (250 kbaud, 2 stop bits). Its PS/2 decoder needs
  one more falling clock edge after the stop bit, which a keyboard does not send, so each frame is decoded
  alone with one synthetic clock pulse appended. Its CAN decoder reads the CRC of a remote frame as data
  bytes, so those frames are compared without the CRC. Its LIN decoder reports data bytes as errors, so the
  bytes are decoded by the UART decoder and the header by the LIN decoder. Each of these is stated in the
  test next to the check.
- **A bug in our own firmware.** The first DALI program lost the last data bit of every frame (it shifted a 16-bit
  register left and dropped its top bit). Our own test frames all had an even data byte, so the model, the timing check and
  the cycle-exact comparison all passed. sigrok decoded 0x80 for the frame that sent 0x81. Fixed, and that frame is
  now in the test.
- **A frame the standard forbids.** The test frame with identifier 0x7FF is flagged by the CAN decoder ("bits 10..4
  must not be all recessive"). The standard forbids that identifier on a bus. The chip sent what it was told
  to; it is kept as a test of all-ones stuffing.
- **SWD turnaround.** The chip puts the host's clocks where sigrok's SWD decoder expects the target's acknowledge
  and data (the decoder samples them on the falling clock edge, one clock after the request, with two clocks of
  turnaround before write data). It has not met a real debug port, so that is a statement about the decoder, not
  about silicon.
- **Not covered by a decoder.** 10BASE-T (checked against zlib's CRC-32 and a Manchester decoder),
  HDLC (CRC-16/X.25 check value) and DShot have no sigrok decoder.
- **Timing.** sigrok decoders read an ideal capture. The hardware timing guarantee (every edge on the bit
  grid) comes from the timing tests and `tools/pwcheck.py`, not from sigrok.
