# Blind test results

Six protocols were drawn at random (`README.md`, commit `ec4afda`, drawn before any agent started). Each went to a separate agent with
a fresh context. All six produced firmware that sigrok decodes exactly as sent. The firmware was then replayed on the RTL.

| Drawn | Result | Size | Timing proven by `pwasm --check` | Real limits found |
|---|---|---|---|---|
| qi | works | 116 words | yes, down to a 128-clock tick (real tick 15000) | none; the coil modulation is analogue and out of scope |
| tdm_audio | works, with a speed limit | 86 words | yes, 24-clock tick | BCLK has to come from software: about 1.2 MHz, so a 6 MHz TDM link is out of reach |
| ir_rc6 | works | 96 words | yes, down to a 36-clock tick | the 36 kHz carrier is not generated (neither in our rc5 and nec firmware) |
| swim | works, with limits | 159 of 160 words | **no**: the receive path waits for the target with the clock running | program memory is full; no timeout on the receive path; timing of the entry sequence follows the decoder, not a real STM8 |
| spdif | works, with limits | 141 words | yes, 24-clock tick | 19.5 kHz frame rate at 60 MHz (not an audio standard rate); the host link is the next wall; channel-status block not generated |
| enc28j60 | works, with limits | the existing `spi_host.pws`, 130 words | (the existing program) | the chip does not run the sequence by itself: every byte is one mailbox word from the host, so bytes inside a frame are 1000 or more clocks apart |

Each check (`blind/<name>/check.py`) sends several different payloads through the mailbox or data memory and asserts that sigrok decodes
exactly them; the expected values are computed in the check, not in the firmware. Several agents also showed that the check can fail
(deliberate mutations of the firmware or of the expected values). I re-ran every check myself.

## Replayed on the RTL

The agents used the Python model, which matches the RTL pin for pin on the test programs. To check the firmware on the RTL itself,
`blind/harness.py` records the host frames and every input-pin change of a run (`BLIND_DUMP=prefix`), and
`test/test_blind_replay.py` plays them into the RTL simulation and requires the output pins to equal the model's at every clock.
A control run with the last frames removed fails, as it must.

| Run | Clocks compared | Output changes | Result |
|---|---|---|---|
| ir_rc6 | 248,300 | 265 | identical |
| qi | 460,220 | 1,548 | identical |
| tdm_audio, 4 slots | 77,800 | 1,035 | identical |
| tdm_audio, 8 slots | 97,000 | 1,547 | identical |
| spdif | 665,583 | 13,610 | identical |
| swim | 682,700 | 666 | identical |
| enc28j60 | 2,039,780 | 5,221 | identical |

This shows that the RTL does what the model does with this firmware. It does not decode the RTL's pins with sigrok again (the pins
are identical, so the decode is too).

## What sigrok's own decoders got wrong

Independent decoders have bugs too, and the agents found some while working:

- **swim:** the packaged decoder raises an error on any input (it reads the sample rate in `start()` before it exists). The check runs it
  from a private copy of the decoder with that one initialisation moved, and asserts the original text first. The decoding logic is untouched.
- **qi:** the decoder crashes on header 0x81 (it formats a list with `%`), so the check uses 0x85, which has the same length.
- **tdm_audio:** the decoder never uses its `channels` option and numbers slots from 1.
- **spdif:** the decoder measures its first pulse from sample 0, so the capture starts at the first edge, and it drops the first subframes
  while it recovers the clock.

## What this test is and is not

- It is a test of whether the chip can be programmed for protocols the designers did not choose, by people who did not design it.
  Six of six worked at the pins, with limits that are stated above.
- The agents are language models of the same family as the assistant that helped write the project, not human strangers. They were given
  our documents, the assembler, the model and our programs as examples, and could read the decoder source. That is not zero help, and a real
  third party would need longer.
- Everything ran on the model first. Speeds were scaled in several checks (the model runs faster than real time); where an agent also ran at the
  real rate it says so in its notes (`ir_rc6`, `qi`).
- A protocol working "at the pins" is not the same as working in a real system: none of these has met a real device.

# Second batch

Twenty more were drawn from what was left (`README.md`, seed fixed before anything was started). Each went to a separate agent with a
fresh context and the same brief (`AGENT_BRIEF.md`). I re-ran every check myself.

| Drawn | Result | Firmware | Timing proven by `pwasm --check` | Real limits found |
|---|---|---|---|---|
| mxc6225xu | works | `i2c_master` unchanged, 136 words | yes, tick 125 on thread 3 | one mailbox word per bus event, so bytes inside a transaction are far apart (legal I2C); decoder drops the PD bit, so the raw i2c layer is checked too |
| mrf24j40 | works with limits | `spi_host` unchanged, 130 words | yes, tick 80 | radio sequencing is on the host; SCK about 375 kHz; no radio |
| nrf24l01 | works with limits | `spi_host` unchanged, 130 words | yes | same; CE is the program's D/C output, IRQ not wired |
| atsha204a | works | `i2c_master` plus a WAKE command, 146 words | yes, tick 76 and above | the generic master cannot make the wake pulse, hence the extra command |
| ds28ea00 | works | `onewire_master` unchanged, 103 words | yes, ticks 40 to 180 | standard speed only, one mailbox word per byte; sigrok's decoder for the device is thin |
| amulet_ascii | works, decoder limits | `uart_tx` unchanged, 27 words | yes, down to tick 24 | none in the chip; the display's replies are not modelled; sigrok's decoder crashes on the page command and decodes get-requests wrongly |
| dsi | works (not MIPI) | new, 55 words | yes, down to tick 28 | sigrok's `dsi` is the DALI-predecessor lighting protocol, not MIPI DSI, which is out of reach (80 Mbit/s to 2.5 Gbit/s, differential 1.2 V) |
| ook_oregon | works | `stream_tx` unchanged, 46 words | **no**: `stream_tx` is rejected (refill loops without `sync`) | no 433 MHz carrier; Oregon v1 not sent; timing shown only by running, `late` stays 0 |
| em4100 | works | `stream_tx` unchanged, 46 words | **no**, same reason | baseband only (no 125 kHz carrier); the host builds the frame and parity |
| pca9571 | works | `i2c_master` unchanged, 136 words | yes, tick 125 | one mailbox word per bus event |
| rtc8564 | works | `i2c_master` unchanged, 136 words | yes, tick 125 | same; CLKOUT and INT not generated |
| cc1101 | works with limits | `spi_host` unchanged, 130 words | yes, ticks 58 to 80 | SCLK at most about 517 kHz; no radio, no GDO pins |
| ade77xx | works with limits | `spi_host` unchanged, 130 words | yes, ticks 58 to 80 | same; the register names in the check were typed after reading the decoder's own list, so they are not an independent source |
| nes_gamepad | works | new, 35 words | trivially (no tick deadlines); margin measured: still passes at 36-clock half periods, fails at 30 | no SNES 16-bit pads |
| maple_bus | works, half speed | new, 110 words | yes, ticks 25 and up, rejected at 24 | about half the real 2 Mbit/s; transmit only; frames up to about 223 bytes |
| gpib | works with limits | new, 61 words | yes, ticks 16 to 120 | controller and talker only; no timeout on the handshake waits; sigrok never reads NRFD or NDAC, so the handshake is checked by the agent's own listener |
| ac97 | works with limits | new, 96 words on three threads | **no**: rejected ("loop without sync") for serial-unit threads | transmit works at the real 12.288 MHz; the chip's receiver stores the codec's words correctly only up to about 2.5 MHz; BIT_CLK and the codec come from the bench; payload is an 8-frame ring |
| t55xx | works | new, 45 words | yes, ticks 28 and up (24 rejected) | write commands only (the decoder does not read the tag's answer); the decoder's gap and burst windows disagree with the datasheet's timing, so the check has a decoder profile and a datasheet profile; no real tag |
| ieee488 | works with limits | reuses the `gpib` firmware (61 words) and `iec_tx` (69 words) | yes, `gpib` at tick 120 and `iec_tx` at 1200 | talker and controller only; no timeout on the handshake waits; sigrok never reads NRFD, NDAC, SRQ or REN, so a listener model checks the handshake; the decoder prints bytes at or above 0x80 under ATN as Secondary and does not escape brackets |
| ook | works with limits | `stream_tx` unchanged, 46 words | **no**, same reason as ook_oregon | NRZ and differential Manchester up to 10 and 5 Mbit/s; the host stuffs bits because the decoder cannot carry five equal bits in NRZ; no carrier; a whole frame must fit in data memory; `late` stays 0 but the transmitter hides `late`, so the exact decoded pulse lengths are the stronger evidence |

Everything that decodes does so unpatched, except `amulet_ascii` (a private copy with four call-shape fixes for the page command).

## Replayed on the RTL

Same method as before. All 41 runs of the second batch agree with the model at every clock (the seven first-batch runs in the table above were replayed again with the fixed harness and still agree; the output-change counts changed slightly because the recorder now logs pins after every device model):

| Run | Clocks compared | Output changes |
|---|---|---|
| ac97, run 1 | 219,100 | 54,090 |
| ac97, run 2 | 219,100 | 53,953 |
| ac97, run 3 | 265,100 | 12,850 |
| ac97, run 4 | 265,100 | 13,090 |
| ade77xx, run 1 | 3,306,080 | 8,279 |
| amulet_ascii, run 1 | 407,972 | 406 |
| amulet_ascii, run 2 | 641,540 | 228 |
| amulet_ascii, run 3 | 205,004 | 176 |
| amulet_ascii, run 4 | 47,140 | 24 |
| atsha204a, run 1 | 3,067,500 | 8,492 |
| cc1101, run 1 | 1,807,800 | 4,797 |
| ds28ea00, run 1 | 3,807,100 | 3,600 |
| dsi, run 1 | 186,700 | 218 |
| em4100, run 1 | 118,060 | 869 |
| em4100, run 2 | 72,492 | 413 |
| em4100, run 3 | 49,708 | 201 |
| gpib, run 1 | 98,060 | 321 |
| gpib, run 2 | 70,300 | 199 |
| ieee488, run 1 | 108,340 | 362 |
| ieee488, run 2 | 85,580 | 263 |
| ieee488, run 3 | 394,700 | 220 |
| ieee488, run 4 | 878,300 | 527 |
| maple_bus, run 1 | 102,200 | 816 |
| mrf24j40, run 1 | 2,971,540 | 7,618 |
| mxc6225xu, run 1 | 242,700 | 558 |
| nes_gamepad, run 1 | 111,100 | 237 |
| nrf24l01, run 1 | 1,038,140 | 2,649 |
| ook, run 1 | 230,700 | 208 |
| ook, run 2 | 265,500 | 234 |
| ook, run 3 | 533,900 | 896 |
| ook, run 4 | 377,900 | 576 |
| ook, run 5 | 43,644 | 208 |
| ook, run 6 | 45,644 | 234 |
| ook, run 7 | 65,244 | 896 |
| ook, run 8 | 54,044 | 576 |
| ook_oregon, run 1 | 583,500 | 842 |
| pca9571, run 1 | 314,300 | 726 |
| rtc8564, run 1 | 605,500 | 1,725 |
| t55xx, run 1 | 964,120 | 22,916 |
| t55xx, run 2 | 300,040 | 7,043 |
| t55xx, run 3 | 193,520 | 4,377 |

### A false alarm worth recording

The first replays of the two I2C runs differed from the model by 4 clocks, for 441 of the clocks. I did not report "identical" until I knew why.
It was the replay harness, not the chip: a frame that started right after another one was begun a clock late, so a thread whose slot fell at
that clock saw the mailbox word one poll later. With the validated method (feed the RTL's own recorded pins to the model, as
`test/test_model_match.py` does) model and RTL were identical on the same run, and after fixing the wait all 16 combinations of thread and
start phase agree. The bench's recorder also logged pin changes from devices added later one clock late; that is fixed too.

## What sigrok's decoders got wrong in this batch

- **amulet_ascii:** the page-change command crashes the decoder (`self.page` is never created, `putf` is called with two arguments, a bare
  int is passed to `emit_cmd_end`); get-requests end the command after the command byte, so their address shows as "Unknown command"; the
  array and drawing commands use undefined names. The check patches only the page command, in a private copy (original text asserted first),
  and verifies get-requests at byte level.
- **dsi:** it is the DALI-predecessor lighting protocol, not MIPI DSI. It decodes nothing with its default polarity.
- **cc1101:** state 7 is labelled overflow where the datasheet says underflow; a plain single read is described as "free in TX FIFO".
- **em4100:** the default bit polarity is the opposite of the 802.3 sense; it drops the last frame unless the line keeps going; it emits one
  stray leading 0.
- **t55xx:** its gap and burst windows disagree with the datasheet's timing; it measures from sample 0.
- **gpib, ieee488:** neither reads NRFD, NDAC, SRQ or REN, so the handshake is checked by a listener model in each check; `gpib` holds
  one byte back (the check flushes it), `ieee488` prints bytes at or above 0x80 under ATN as Secondary.
- **ook:** NRZ cannot carry five equal bits in a row and differential Manchester reads two double-width pulses as an error, so the host stuffs bits.
- **rtc8564:** it ignores ACK and the slave address, keeps stale fields across partial accesses and swaps the read/write annotation classes.
- **ade77xx:** it only knows the ADE7758 map.

# Third batch

Twelve more, drawn from the 17 left (`README.md`; the seed was committed before the draw). Same brief, one fresh agent each, and I re-ran
every check myself. Eight needed new firmware, four reuse a stock program unchanged. Eleven are timing-certified by `pwasm --check`.

| Drawn | Result | Firmware | Timing proven by `pwasm --check` | Real limits found |
|---|---|---|---|---|
| sda2506 | works | new, 118 words | yes, ticks 44 and up (rejected at 40) | read, write and erase against an EEPROM model; the real part's pinout and timing were not available, so the wire format is the decoder's |
| adns5020 | works | new, 84 words | yes, ticks 34 and up (rejected at 33; the check runs at 40, SCLK 750 kHz) | SCLK 750 kHz; one register per mailbox word, no burst mode; the sensor is a model |
| em4305 | works | new, 49 words | yes, ticks 28 and up | reader-to-tag writes only (all the decoder reads); the decoder's gap and burst windows have to be matched |
| x2444m | works with limits | `spi_host` unchanged, 130 words | yes, ticks 58 and 80 (57 rejected) | bytes of one transaction are about 1000 clocks apart because the host feeds the mailbox; the NOVRAM is a model |
| sdcard_sd | works with limits | new, **160 of 160 words** | yes, tick 78 and up (the probe is not) | 1-bit bus, at most about 385 kHz; a command-only probe reached 20 MHz and failed at 25; 512-byte blocks do not fit; sigrok reads only CMD, so data blocks and CRC-16 are checked by the card model |
| tca6408a | works | `i2c_master` unchanged, 136 words | yes, tick 125 | one mailbox word per bus event |
| rfm12 | works | `spi_host` unchanged, 130 words | yes, ticks 58 and 80 | SCK about 375 kHz; the radio is a model; two mailbox-overwrite hazards flagged as informational |
| am230x | works | new, 81 words | yes, ticks 52 and up | none; the host MCU is modelled in the check, the chip is the sensor |
| avr_pdi | works with limits | new, 110 words | yes, ticks 39 and up | 750 kHz PDI clock; the decoder crashes on a BREAK and cannot decode one other BREAK case; the clock stops between frames |
| tlc5620 | works | new, 70 words | yes, ticks 26 and up | none |
| ook_vis | works with limits | `stream_tx` unchanged, 46 words | **no**, same reason as `ook` | baseband only; the decoder sits on `ook`, which cannot carry five equal bits in NRZ |
| rc_encode | works | new, 57 words | yes (ticks 96 and 21000 used) | baseband only, no 433 MHz or IR carrier |

Decoders that needed a private patched copy to decode at all: `avr_pdi` (BREAK crash) and `rfm12` (two bugs, below). The rest decode unpatched.

## Replayed on the RTL

All 19 runs of the twelve were replayed on the RTL (cocotb) with the pin recorder, and compared with the model clock by clock. All agree.
Long jobs ran in memory-capped systemd units, with no waveform dump.

| Run | Clocks compared | Output changes |
|---|---|---|
| adns5020, run 1 | 235,700 | 1,043 |
| am230x, run 1 | 2,880,000 | 518 |
| avr_pdi, run 1 | 856,860 | 4,019 |
| em4305, run 1 | 1,494,600 | 39,661 |
| em4305, run 2 | 565,000 | 15,054 |
| em4305, run 3 | 224,400 | 5,742 |
| em4305, run 4 | 215,600 | 5,770 |
| ook_vis, run 1 | 295,900 | 394 |
| ook_vis, run 2 | 173,900 | 146 |
| ook_vis, run 3 | 48,844 | 394 |
| rc_encode, run 1 | 296,780 | 1,001 |
| rc_encode, run 2 | 77,676 | 151 |
| rfm12, run 1 | 3,687,500 | 8,284 |
| sda2506, run 1 | 1,724,300 | 639 |
| sda2506, run 2 | 278,700 | 95 |
| sdcard_sd, run 1 | 872,700 | 8,345 |
| tca6408a, run 1 | 912,300 | 2,499 |
| tlc5620, run 1 | 111,700 | 352 |
| x2444m, run 1 | 1,187,140 | 2,966 |

The speed probe for `sdcard_sd` (`fast/`) is not replayed and not certified: it is a probe, not the claimed result.

## What sigrok's decoders got wrong in this batch

- **avr_pdi:** it crashes on a BREAK; a second BREAK case (an aborted instruction) prints `LDS BREAK` and cannot be decoded further. The check
  patches the crash in a private copy.
- **rfm12:** `cmd[2]` raises an IndexError on a short command and `pattern` is used undefined. Patched in a private copy; the rest is unmodified.
- **sdcard_sd:** after a command with no response (CMD0) it eats the next rising edge, so a command that follows at once loses its start bit;
  CMD16 is missing; CMD7 is parsed as an R6 response; it never reads DAT0 to DAT3, so it decodes no data block and no CRC-16, and it does not
  check CRC-7.
- **adns5020:** it reports the Delta_X and Delta_Y registers as unsigned.
- **tca6408a:** it prints a warning for any address other than 0x20 and 0x21, including a NACKed write, and ignores ACK and NACK.
- **x2444m:** it does not look at the write-enable state, so a WRITE issued while the latch is clear (and ignored by the device) is still annotated as a WRITE.
- **sda2506:** its wait for read data is `int(2.5 * (1e6 / samplerate))` samples, labelled 25 us but not in seconds: it shrinks as the sample rate rises and is 0 at 60 MHz, so the check sets the rate to make the wait one bit.
- **em4305, t55xx:** the gap and burst windows disagree with the datasheet's timing, so the firmware has to match the decoder's.
- **am230x:** the default `device` value is not in the list of valid values (sigrok-cli accepts it anyway).
- **ook_vis (on ook):** `ook` delivers one extra bit per packet, the idle level that closes it, and `ook_vis` counts it, so an incomplete trailing nibble is dropped; NRZ cannot carry five equal bits.
- **rc_encode:** it takes the first edge as the start of the first bit, so the line must idle low and the capture must begin before a rising edge; the stock `stream_tx` idles high.

# Fourth batch: the five left over

The five decoders left in the pool after the third batch (adf435x, aud, avr_isp, pan1321, pwm) were all run; nothing was chosen or dropped.
With these, every decoder that was in the pool after the first draws has been run.
Same brief, one fresh agent each, and I re-ran every check myself. Two needed new firmware, two reuse
`spi_host` unchanged, one is `uart_tx` with the output pin chosen at assembly. All five are timing-certified.

| Drawn | Result | Firmware | Timing proven by `pwasm --check` | Real limits found |
|---|---|---|---|---|
| adf435x | works | `spi_host` unchanged, 130 words | yes, ticks 58 and up | SCK at most about 517 kHz; one mailbox word per SPI byte, so bytes in a word are about 1000 clocks apart (legal: the part latches on LE); no CE or lock detect; no VCO calibration time |
| aud | works with limits | new, 60 words | yes, ticks 32 and up | AUDCK about 0.94 MHz, a reduced-clock waveform and not a full-rate trace port; only the branch-address messages the decoder understands |
| avr_isp | works with limits | `spi_host` unchanged, 130 words | yes, ticks 58 and up (57 rejected) | SCK 187 kHz by default; every byte is one mailbox word, so the chip does not run an ISP sequence on its own; the target is a model and its waits are shortened tenfold |
| pan1321 | works | new, 29 words (`uart_tx` with the pin chosen at assembly) | yes, ticks 28 and up | the module's replies are scripted by the check, there is no RF and no flow control; one mailbox word per byte |
| pwm | works | new, 48 words | yes, ticks 42 and up (41 rejected) | resolution one tick, at least 42 clocks (about 1400 duty levels at 1 kHz, about 70 at 20 kHz); at most 128 entries per table; every pulse and gap is at least one tick |

Everything decodes unpatched.

## Replayed on the RTL

| Run | Clocks compared | Output changes |
|---|---|---|
| adf435x, run 1 | 468,780 | 1,344 |
| aud, run 1 | 170,572 | 340 |
| avr_isp, run 1 | 14,420,140 | 41,869 |
| pan1321, run 1 | 713,564 | 713 |
| pan1321, run 2 | 2,377,845 | 829 |
| pwm, run 1 | 63,820 | 17 |
| pwm, run 2 | 702,220 | 17 |
| pwm, run 3 | 99,932 | 21 |
| pwm, run 4 | 520,236 | 259 |
| pwm, run 5 | 63,820 | 17 |

## What sigrok's decoders got wrong in this batch

- **adf435x:** it decodes a word when CS falls at the start of the next write, not when LE rises, so the last register of a capture is never
  annotated (the check appends one empty LE pulse); a word that is not exactly 32 bits is dropped without an error; register 5 shows only the LD pin mode.
- **aud:** it prints only the address and ignores the command nibbles and the idle code; an address is announced only when the next SYNC-high edge arrives,
  so the last message is lost unless an idle code follows; it treats SYNC high as the command phase, despite the channel name nAUDSYNC.
- **avr_isp:** any signature not in its short table raises `KeyError` (ATtiny85 and others); vendor code 0xFF also raises one although the table has a
  "target missing" entry (reproduced with a probe, not in the check); fuse and lock writes are annotated "Chip erase"; it knows only 8 commands, so page
  load and write, flash and EEPROM reads, lock read and polling print as "Unknown command". sigrok-cli still exits 0 after the KeyError.
- **pan1321:** JSEC takes the last four characters of the line as the PIN whatever the length says; JSDA splits on a comma (read in the source, not run); only
  JAAC, JPRO, JRES, JSDA, JSEC, JSLN and the ROK, OK and ERR replies are known.
- **pwm:** a period is reported only when the next same-polarity edge arrives, so the last period is lost unless one more edge follows (the firmware ends with a
  closing pulse); idle time between bursts becomes one bogus long period; 0% and 100% duty have no edges and are invisible; active-low shows the low time
  as the duty over a fall-to-fall period.

# Fifth batch: every decoder that had been set aside

After the fourth batch the random pool was empty (`tools/sigrok_accounting.py` shows it). But the pool had been made by removing 28 decoders that the team's own
list called "not protocols" before any draw. On re-reading, nineteen of those read a pin or a bus: a CPU bus (`z80`, `mcs48`), a line code or a pin-level
protocol (`lpc`, `usb_power_delivery`, `miller`, `morse`, `graycode`, `seven_segment`), a register map on a bus the chip already runs (`cfp`, `xfp`,
`edid`, `hdcp`, `jtag_ejtag`, `jtag_stm32`, `ssi32`, `usb_request`) and ARM trace over a serial line (`arm_tpiu`, `arm_itm`, `arm_etmv3`). **This batch is
not a random draw**: there was nothing left to draw from, so all nineteen were run, none chosen or dropped. The remaining eight decoders in sigrok
(`common`, `counter`, `guess_bitrate`, `jitter`, `timing`, `signature`, `i2cdemux`, `i2cfilter`) measure or filter and read no wire; they are listed in
`docs/sigrok_accounting.md`, which a script generates and which fails if a decoder has no entry.

Same brief, one fresh agent each (three agents took two related protocols each), and I re-ran every check myself, then replayed every run on the RTL.
Nine pieces of new firmware (ten protocols, because the two JTAG ones share one program) and nine protocols on programs we already had. Fourteen are
timing-certified by `pwasm --check`, two of those only vacuously (see the notes); five are not certified and are shown only by running.

| Protocol | Result | Firmware | Timing proven by `pwasm --check` | Real limits found |
|---|---|---|---|---|
| lpc | works with limits | new, 152 of 160 words | yes, ticks 76, 78 and 80 (72 rejected) | LCLK about 375 kHz, not 33 MHz; host side only, the target is a model; no DMA, bus master, SERIRQ or LDRQ#; LCLK is held high between cycles |
| usb_power_delivery | works with limits | `stream_tx` unchanged, 46 words | no (loop without sync); shown by running, late flag 0 | the host builds the whole message (4b5b, CRC-32, BMC half-cells) and the chip only plays levels; transmit only, no GoodCRC timing or retries |
| miller | works | new, 61 words | yes, ticks 100 and up (99 rejected) | no 13.56 MHz carrier, the 100% ASK pause is a low pulse; reader-to-card direction only; about 106 to 150 kbit/s |
| morse | works with limits | new, 43 words | yes, ticks 82 and up (81 rejected) | the host link, not the chip, limits the speed (one mailbox frame costs 400 clocks); not run in real time (check scales time) |
| graycode | works | new, 49 words | yes, tick 64 (62 and below rejected) | fastest edge one per 64 clocks; sigrok's decoder has no index input, so the index pulse is checked on the pins and not by sigrok |
| seven_segment | works | new, 104 words | yes, ticks 168 and up (164 rejected) | four digits; the decoder has no digit-select input, so select lines are checked from the recorded pins; logic-level pins, no LED current drive |
| z80 | works with limits | new, 135 words | CERTIFIED but vacuously: there are no timed deadlines to prove | a Z80 bus is 29 lines and the chip has 7 outputs and 8 bidirectional pins: address is multiplexed through two external latches, **modelled in the check**; a bus cycle takes 160 to 190 clocks (about 3 us); an interpreter for 9 instructions, not a Z80 |
| mcs48 | works | new, 138 words | CERTIFIED but vacuously, as above | interpreter for 11 instructions; a program-memory read takes 130 to 180 clocks (about the speed of a real 8048 at 6 MHz); no CALL, MOVX or port instructions |
| cfp | works | `sync2wire` unchanged, 86 words | yes, tick 50 and up (49 rejected) | host builds each clause-45 frame (about 8 mailbox words); the register values other than the module id are my own placeholders; block ranges not checked against the MSA text |
| xfp | works | `i2c_master` unchanged, 136 words | yes, ticks 71 and up (70 rejected) | no 400 kHz; reading 256 bytes takes about 1.9 million clocks; the decoder needs one capture per module |
| edid | works | `i2c_master` unchanged | yes, tick 150 (100 kHz DDC) | the display is a Python ROM; no E-DDC segment pointer; reading 128 bytes takes about 11.5 ms of SCL time plus the gaps |
| hdcp | works | `i2c_master` unchanged | yes, as edid | the sink is a model, not HDCP cryptography (the hashes and the certificate are stand-ins); the 522-byte certificate read takes about 47 ms |
| jtag_ejtag | works with limits | new, 60 words (shared with jtag_stm32) | yes, ticks 56 and 64 (48 rejected) | TCK about 469 kHz in bursts of at most 16 cycles; no DMA, TCB or PC sampling; the target is a model |
| jtag_stm32 | works | the same 60 words | yes, as jtag_ejtag | boundary-scan TAP only modelled in BYPASS; ACK always OK, no WAIT or FAULT |
| ssi32 | works with limits | `spi_host` unchanged, 130 words | yes, ticks 58, 80, 200 | the frame layout comes only from the decoder's source; the CRC-8 in the check is our assumption because the decoder never looks at it; one mailbox word per SPI byte |
| usb_request | works with limits | new, 132 words (a low-speed packet sender: token, data, handshake) | **no**: the certifier needs ticks of 112 and up and the real 1.5 Mbit/s rate is tick 40; shown by running (late flag 0 at ticks 28 to 112, fails at 24) | the chip does not receive: the host sequencing is in Python; low speed only, no PRE, SOF, reset, NAK or STALL |
| arm_tpiu | works with limits | `stream_tx` unchanged | no; late flag 0 at 1, 5 and 10 Mbaud | the host builds the TPIU frames and the chip plays the bits; UART-mode SWO only |
| arm_itm | works with limits | `stream_tx` unchanged | no, as above | the host builds the ITM packets (text, timestamps, DWT, interrupt trace); the decoder's text output is held until a later packet, so the check ends with a non-text packet |
| arm_etmv3 | works with limits | `stream_tx` unchanged | no, as above | the host builds the packets; the decoder handles only a-sync, I-sync, branch address, P-header, exception and trigger packets, the rest is "Unhandled" |

The four that only play host-built bits (`usb_power_delivery`, `arm_tpiu`, `arm_itm`, `arm_etmv3`) show what the chip is for: a protocol that is only a different bit pattern
needs no new firmware. The chip does not understand ETM or PD there; the point is that the waveform is exact, as sigrok's independent decoder reads it.

Everything decodes with sigrok's unmodified decoders.

## Replayed on the RTL

Every run of the nineteen was played into the RTL simulation (`blind/replay_all.sh`) and the output pins compared with the model's at every clock: **45 runs, all agree, 34,823,830 clocks compared.**

| Run | Clocks compared | Output changes |
|---|---|---|
| lpc, run 1 | 108,700 | 253 |
| lpc, run 2 | 211,900 | 963 |
| usb_power_delivery, run 1 | 450,700 | 1,986 |
| miller, run 1 | 219,940 | 328 |
| miller, run 2 | 297,420 | 594 |
| miller, run 3 | 219,940 | 328 |
| morse, run 1 | 37,639 | 39 |
| morse, run 2 | 68,039 | 107 |
| morse, run 3 | 59,830 | 165 |
| morse, run 4 | 55,638 | 179 |
| morse, run 5 | 125,239 | 137 |
| morse, run 6 | 37,639 | 39 |
| graycode, run 1 | 4,542,300 | 206 |
| seven_segment, run 1 | 1,243,480 | 23 |
| seven_segment, run 2 | 1,248,280 | 83 |
| seven_segment, run 3 | 1,142,248 | 76 |
| seven_segment, run 4 | 51,448 | 49 |
| z80, run 1 | 76,900 | 739 |
| mcs48, run 1 | 74,200 | 388 |
| cfp, run 1 | 1,254,300 | 8,100 |
| cfp, run 2 | 811,900 | 5,141 |
| xfp, run 1 | 1,881,100 | 5,990 |
| xfp, run 2 | 1,881,100 | 6,084 |
| xfp, run 3 | 1,881,100 | 5,982 |
| edid, run 1 | 4,072,700 | 11,985 |
| hdcp, run 1 | 7,776,700 | 23,282 |
| jtag_ejtag, run 1 | 324,700 | 1,565 |
| jtag_stm32, run 1 | 418,300 | 2,181 |
| ssi32, run 1 | 2,214,460 | 7,485 |
| usb_request, run 1 | 557,130 | 3,131 |
| arm_tpiu, run 1 | 122,380 | 876 |
| arm_tpiu, run 2 | 104,140 | 876 |
| arm_tpiu, run 3 | 272,300 | 876 |
| arm_tpiu, run 4 | 34,620 | 122 |
| arm_itm, run 1 | 122,380 | 876 |
| arm_itm, run 2 | 104,140 | 876 |
| arm_itm, run 3 | 272,300 | 876 |
| arm_etmv3, run 1 | 88,940 | 688 |
| arm_etmv3, run 2 | 45,820 | 200 |
| arm_etmv3, run 3 | 45,820 | 196 |
| arm_etmv3, run 4 | 76,220 | 688 |
| arm_etmv3, run 5 | 83,100 | 200 |
| arm_etmv3, run 6 | 41,060 | 196 |
| arm_etmv3, run 7 | 33,420 | 50 |
| arm_etmv3, run 8 | 32,220 | 54 |


## What sigrok's decoders got wrong in this batch

- **lpc:** it reads START one clock late, so a strictly correct LPC waveform makes it crash (`negative shift count`) or shifts every field by one; it counts
  any LAD or LFRAME# change while LCLK is high as another clock edge, so the chip launches on the falling edge; it decodes writes in read order. The check
  has a run that repeats START once (not real LPC) for sigrok and a strict-spec run that is checked by an independent monitor on the pins, not by sigrok.
- **usb_power_delivery:** its comment says 600 kHz but its thresholds fit 300 kbit/s; the last bit is lost without one more transition; it emits the last packet only after 1 ms of silence.
- **miller:** the first falling edge is reported as a data 0 and the frame closes with another 0, so every frame decodes as `0 d 0`; both annotation rows carry the same label.
- **morse:** it needs its unit guess within about 10 to 20% and flushes a word only after 5 units of silence.
- **graycode:** no index input (a third wire is read as the high Gray bit); the last count is never printed (one-change lag); a third, unconnected input is mapped automatically if not set.
- **seven_segment:** no digit-select input; the last open run is not printed; equal neighbouring characters merge.
- **z80, mcs48:** the Z80 decoder loses the whole address if one address line is unassigned and lags one cycle; the 8048 decoder needs the ROM data to be held about 2 clocks after /PSEN rises.
- **cfp:** it labels clause-45 reads only, by register block; **xfp:** the TX bias scale looks wrong against the standard, the device-technology table has missing commas, a
  non-zero AUX threshold crashes it, and it counts bytes from the start of the capture so each module needs its own capture.
- **edid:** green and white chromaticity lose their two low bits, the vendor prints as three letters without `pnpids.txt`, "Speacker" is misspelt; **hdcp:** a read needs a
  repeated START after the offset write, and most registers print only their name.
- **jtag_ejtag:** it analyses each scan one scan late, so labels and control fields are shifted by one scan; **jtag_stm32:** DAPABORT is read from the TDO bits and not what was
  written, so it always says "No DAP abort generated" and always warns about reserved bits (a slice-length bug); the APACC address prints as a raw 2-bit field.
- **ssi32:** it never looks at the CRC byte. **usb_request:** it prints setup bytes and data in hex and no request names.
- **arm_itm:** no sync handler (each `00` prints "Unhandled sync"); text is held until a later non-text packet arrives more than 16 byte times after the last character; **arm_tpiu:** `sync_offset=K` skips K-1 bytes and only the 4-byte full sync is recognised;
  **arm_etmv3:** a 5-byte branch to ARM state prints a 33-bit address, two exception bytes leak the resume bits into the exception number, and context ID, timestamps and cycle counts are only "Unhandled".
