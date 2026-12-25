# spiflash on Rotor

Verdict: **works** (with the limits listed below).

## What it is
- `firmware.pws`: new firmware, 48 words, thread 0. An SPI master, mode 0, MSB first, with chip select under host control
  (the shipped `programs/spi_master.pws` raises CS_N after every byte, so it cannot run a multi-byte flash command; it was not reused).
  SCK = P1, MOSI = P2, CS_N = P3, MISO = input P0. A tick is half an SCK period (64 clocks, SCK = 468.75 kHz at 60 MHz).
  Mailbox: `0x00..0xFF` shifts a byte (reply = byte read on MISO), `0x100` pulls CS_N low, `0x200` raises it.
- `check.py`: host script of 20 flash commands, each sent byte by byte through the mailbox (WREN, RDID, RDSR x5 incl. WEL/WIP
  states, READ x4, FAST READ, PP x2 with a page-wrap, SE, REMS, RES, WRDI). A Python MX25L3205D model (`Flash`, a callback
  `device(bench, cycle)`) answers on MISO. It checks (1) the mailbox replies equal what the device shifted out, (2) late flag
  clear, (3) sigrok `spi` + `spiflash:chip=macronix_mx25l3205d` command row equals the expected list exactly (command names, addresses,
  data blocks, device name "Macronix MX25L3205D"), (4) the bits row has the five status-register descriptions of every RDSR in order,
  (5) no warnings (no "WREN might be missing"). Expected strings are written in check.py from the payload constants, not from the firmware.
  A negative run (one byte changed on the host side) fails, as it should. Run time about 12 s.
- Used the stock sigrok from SIGROK_PREFIX; no decoder patch was needed (the decoder did not crash).

## Attempts / what was hard
- 3 fixes in the first runs, all mine: (a) CS word 0x200 has bit 8 clear, so the "control word" test must test the whole upper byte;
  (b) the model must drive MISO low during the command byte (nobody drives it) and the factory content must be loaded in the model;
  (c) sigrok splits the multi-line status annotation into several output lines, and prints `Command: X (Y)` for no-data commands.
- Tool calls used: about 20.

## Hardware limits / timing
- `pwasm.py --check --tick N` could **not** be run: `pwasm.py` imports `pwcheck`, which is not in tools/ (ModuleNotFoundError), and
  docs/timing-check.md is also absent. So timing is **not certified statically**. Evidence instead: the cycle model reports no
  `late` flag after the whole run at tick 64 (checked in check.py), and a sweep with `TICK=` shows it passes at 64 and 56 and
  fails (late, bytes lost) at 52 and below. The worst path between two syncs is 12 instructions (48 clocks) so 64 has 16 clocks margin.
  The ticks are exactly 64 clocks apart (64 divides 2^24).
- SCK is only 1/128 of the system clock (468.75 kHz at 60 MHz): the bit-banged loop cannot go faster than about a tick of 52-56 clocks.
  Real flash chips run at tens of MHz, so this is a slow but legal SPI clock (flash READ 0x03 is allowed down to DC).
- Throughput is one byte per mailbox word: the host link (about 400 clocks per frame, two frames per poll) is slower than SPI itself.
  Between bytes the bit clock is stopped, so SCK has gaps (legal in mode 0 with CS_N low). Only SPI mode 0, single-bit I/O (no dual/quad read).
- Not tested: real flash timing parameters (tSHSL, tCHSL), the host doing RAMW/WRI during a transfer (the firmware does not use them).
- Housekeeping: I wrote one throwaway file /tmp/x.hex (outside work/) while counting words; it was deleted at once.
