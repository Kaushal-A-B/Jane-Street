# DS28EA00 (1-Wire thermometer with chain function and PIO) on Pinwheel

Verdict: **works** (the 1-Wire master side of the DS28EA00 protocol, with the unchanged generic `programs/onewire_master.pws`; limits below).

- Firmware: **no new firmware**. `programs/onewire_master.pws` is reused unchanged (103 words as assembled). The DS28EA00 protocol (ROM commands, function commands, PIO, chain) is sequenced on the host side, one mailbox word per bus byte (reset / write byte / read byte / CRC clear / CRC read).
- Effort: about 16 tool calls. One attempt at the check passed at first run. A later refactor of my own device model had a bug (`pop(0)` inside a list comprehension consumed 8 bytes per byte), caught at once by the ROM assertion; fixed.
- Run: `cd /srv/asic-comp/blind/ds28ea00 && SIGROK_PREFIX=/tmp/sigrok/root python3 check.py` prints PASS (about 30-50 s, 3.8 M clocks, tick 60 = 20 clocks/us). `check.py --realtime` runs the same at tick 180 (real 3 us tick at 60 MHz, rate 60 MHz) and also passes (about 70 s).
- Program size: 103 words as assembled (of 160).
- Timing certification: `python3 tools/pwasm.py programs/onewire_master.pws -DSTEP_LO=.. -DSTEP_HI=.. --check --tick N -o x.hex` says CERTIFIED (late flag proven, timed writes proven) at ticks 180, 60, 59, 56, 52, 48, 40; REJECTED at 36 (a 36-clock path against a 35-clock budget). One hazard is "UNPROVEN" but informational (mailbox output overwrite; the host reads each reply before sending the next command).

## What is checked
check.py contains a DS28EA00 device model (open-drain slave: presence pulse, write slots sampled at 30 us, read-0 held 35 us; ROM commands Read ROM 0x33, Match ROM 0x55, Skip ROM 0xCC; function commands Write scratchpad 0x4E, Read scratchpad 0xBE, Copy 0x48, Recall 0xB8, Convert T 0x44 with busy polling, Read power mode 0xB4, PIO access write 0xA5, PIO access read 0xF5, Chain 0x99; Dallas CRC on the scratchpad). The host drives the chip through the mailbox:

1. a reset with nobody on the bus (presence false, decoder must say `false`),
2. Read ROM (family 0x42, CRC unit state must be 0),
3. Write scratchpad payload 1 (TH 0x55, TL 0xA0, config 0x1F) then Read scratchpad, 9 bytes, CRC state 0,
4. Convert T at 25.0625 C (status 0x00, 0x00, 0xFF) then scratchpad temperature 0x0191,
5. payload 2: 0x7D, 0xC9, 0x7F, Copy scratchpad, overwrite scratchpad, Recall EEPROM, Convert T at -10.125 C (0xFF5E), read scratchpad,
6. Read power mode, PIO access write (0xFE and its complement, 0xAA ack), PIO access read, Chain on (0x5A, 0xA5, 0xAA),
7. Skip ROM + Convert T.

sigrok `onewire_link:owr=0:overdrive=no,onewire_network,ds28ea00` must decode exactly (list equality, 100 ds28ea00 annotations) what the host log says was sent and received, and the `onewire_network` layer separately (120 annotations: every ROM command, ROM code and data byte). The expected lists are built in check.py from the host's own operations and the datasheet flow; nothing is in the firmware. Mutations tried: a firmware copy with a 24 us write-0 slot (device reads 1s, check fails), a flipped TH byte on the wire, a flipped temperature in the model, a wrong expected scratchpad byte in the log (sigrok comparison fails). All fail the check as they must.

## What was hard / limits
- The packaged `ds28ea00` decoder is thin: it only names function commands and, for Read scratchpad and Convert T, prints data; every other command's bytes are `TODO '<cmd>': 0x..`. So Copy, Recall, PIO and Chain are checked at the byte level, not semantically, by sigrok. The check also asserts the device-model state and the replies through the mailbox.
- Decoder quirk: it only leaves its ROM state on a `ROM` event from `onewire_network`, which exists only for Read ROM / Match ROM / Search ROM. After Skip ROM the decoder prints no function command at all (session 7 expects exactly that; the network layer still decodes the bytes). Not a chip problem.
- The sigrok decoder needs the capture rate set to us*1e6 (the clocks per microsecond), as in the repo's own 1-Wire tests.
- Hardware limits: the chip does not run a whole transaction by itself; the host sends a mailbox word per byte, so the bytes inside a transaction are separated by host-link time (the bus idles high between bytes, which 1-Wire allows). The firmware implements standard speed only (no overdrive; the 3 us tick cannot make the 1 us overdrive slots, and overdrive is not exercised). Parasite-power strong pull-up after Convert T / Copy is not modelled (the line is open drain; a strong pull-up would need a second pin). The decoder's temperature is not interpreted by sigrok; the check reads the scratchpad itself and verifies value and CRC.
- Not done: a real DS28EA00 device was never connected; only the model written here answers. Search ROM and the conditional commands were not exercised, and the chain function's real sequence-detect handshake (DONE command 0x3C and the conditional read after chain) is only checked as the Chain 0x99 on-command with its 0xAA confirm.
