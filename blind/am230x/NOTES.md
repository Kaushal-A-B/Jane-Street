# am230x (Aosong AM2302 / DHT22 / DHT11 single-wire sensor) on Pinwheel: notes

Verdict: **works** (the chip is the sensor; the host MCU is modelled in check.py). No hardware limit was hit.

## Effort
About 14 tool calls, 1 attempt at the firmware (it assembled after one label rename: `lo` and `hi` are assembler helper names, so the
labels are `lowl` / `highl`, and decoded correctly on the first run), one fix in check.py (late flag is STAT bit 4, not bit 8).

## What the decoder does (read from pd.py)
One channel, SDA. It decodes the **whole bus**, both sides: host start low (750 us to 25 ms), start high (host release to the sensor
pulling low, 10 us to 10 ms), response low and high (50 to 90 us each), then 40 times: bit low 45 to 90 us, bit high 20 to 35 us = 0 or
65 to 80 us = 1; after bit 40 it waits for the next rising edge = End. Bytes are MSB first. AM230x: humidity = 16-bit word / 10,
temperature = sign bit + 15 bits / 10; `device=dht11`: humidity = first byte, temperature = third byte. Checksum = sum of the first four
bytes mod 256. The `device` option lists the values `am230x/rht` and `dht11` but its default is `am230x`, which is not in the list;
sigrok-cli accepts the default anyway (no `device=` gives AM230x behaviour, the check asserts it). The decoder only knows the bus level, so
the decode proves the pulse widths and the 40 bits, not who drove them.

## Firmware (new): `firmware.pws`, 81 words of 160, thread 0, no thread-to-thread interaction
- Pin P8 (uio[0]) open drain: POUT stays 0, the output enable pulls the line low; the pull-up is the bench.
- Idle with the tick clock off: `wpin 8,0`, `wpin 8,1` = the host's start pulse and its release (no minimum length enforced).
- Data memory in: ram[0] humidity word, ram[1] temperature word (AM230x format; DHT11 = integer in the high byte), ram[2] checksum
  error mask. The host writes them with RAMW at any time, the firmware needs no mailbox handshake. The firmware computes the checksum
  (sum of the four bytes, xor the mask) and stores the five bytes at ram[16..20] while waiting for the response (about 3 us of work after
  the release, before the tick clock is started), then clocks them out.
- Timing: 2 us tick (120 clocks at 60 MHz = real time). 30 us after the host's release: response low 80 us, high 80 us; each bit low
  50 us, high 26 us (0) or 70 us (1); final low 50 us, release. All are whole numbers of ticks and timed with `sync`.
- Not modelled: the sensor's real 2 s minimum sampling period, the 1 s power-up, the host's 20-40 us release timing check (the sensor does
  not time out if the host never releases: `wpin` waits forever, as in other programs here), the I2C mode of the AM2320.

## Timing certification
`python3 tools/pwasm.py blind/am230x/firmware.pws -DSTEP_LO=8738 -DSTEP_HI=2 --check --tick 120` prints CERTIFIED (late flag and timed
writes PROVEN). Also certified at ticks 60, 56 and 52 (the worst path between two syncs is 7 instruction slots = 28 clocks, so the
program would also run on a 1 us tick at 60 MHz; the protocol does not need that, it was not run that way).

## check.py (`cd /srv/asic-comp/blind/am230x && SIGROK_PREFIX=/tmp/sigrok/root python3 check.py`, about 40 s, prints PASS)
Six reads in one run at real rate (60 MHz, rate=60e6): AM2302 65.2 %RH / 35.1 C, 99.9 %RH / -10.3 C, 0 / 0, 100.0 / 80.0, a DHT11 45 % /
23 C, and an AM2302 with a deliberately wrong checksum (mask 0x5A), with host start pulses of 1, 2, 1, 3, 3 and 1 ms. The host model pulls
P8 low for the start pulse; the bus is the wired-AND of the host and the chip's output enable.
1. Direct edge measurement on the recorded bus (independent of sigrok): start length, host release to response 20-40 us, response low/high
   75-85 us, every bit low 48-55 us, 0 high 22-30 us, 1 high 68-75 us, end low; the 40 bits rebuilt from the widths must equal the five
   bytes computed in check.py (RH, T, sum). Those windows are my own datasheet-style ones, wider than 26 / 70 us nominal.
2. The whole capture is decoded with `device=am230x/rht` and again with `device=dht11`, and **all 306 annotations** (start, response,
   every bit, every byte, humidity, temperature, checksum, end) are compared to the list computed in check.py from the decoder's formulas.
   Each read is therefore also decoded with the "wrong" device option (e.g. the DHT11 read shows 1152.0 % under am230x), which is expected
   and also compared. A third decode without `device=` is compared to the am230x one.
Expected values are never taken from the firmware; the firmware computes only the checksum, the check recomputes it.
Mutation: changing the firmware's 0-bit high time from 26 to 42 us (`AM230X_FIRMWARE=mutant.pws python3 check.py`) fails the wire-timing assertion.

## Replay on the RTL
Not run by me (rules: no changes outside blind/am230x/); `BLIND_DUMP=prefix python3 check.py` writes the frames and pin changes for
`test/test_blind_replay.py` if the maintainers want to replay it.

## Honest limits
- A host model, not a real MCU or a real DHT master; a real sensor's analogue behaviour (pull-up rise time) is not modelled.
- The run is real rate on the model, so ~600k clocks per read are simulated, not accelerated.
- The decoder shows only the bus, so the checks cannot tell chip from host apart; the separation is by the bench's wired-AND resolution.
