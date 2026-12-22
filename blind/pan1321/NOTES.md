# pan1321 (Panasonic PAN1321 Bluetooth module, AT text over UART; sigrok `pan1321` on `uart`)

Verdict: **works.** The chip plays both ends of a conversation: the host's AT commands on P0 and the module's replies (ROK, OK, ERR=n) on
P1, each byte through a thread mailbox. sigrok `uart:rx=P1:tx=P0` -> `pan1321` decodes every command and reply as built in `check.py`.

- Tool calls: about 14.
- Firmware: `firmware.pws`, new but trivial: `programs/uart_tx.pws` with the output bit chosen by `-D PIN` (two extra `shli`). 29 words,
  loaded twice (thread 0 with PIN=0 at base 0, thread 1 with PIN=1 at base 60). Needed because `uart_tx.pws` drives only P0 and the
  decoder has separate RX (device) and TX (host) lines; the unmodified program would serve for a one-direction run.
- Check: two runs, 115200 baud (10 lines, 108 bytes) and 38400 baud (12 lines, 129 bytes), real 60 MHz clock, different payloads (reset,
  fixed PIN 4711 / 0042, names Pinwheel1 / Alpha, JSDA data hello / BT-0123456789, JAAC 0/1, JPRO 0/1, replies ROK, OK, ERR=3, ERR=12).
  Asserts: the plain uart decoder sees exactly the built bytes on each wire with no warnings; pan1321 emits no warnings and exactly the
  expected text (verbose class) in conversation order, with parameters (PIN, name, data bytes in hex) taken from the payload fields.
  Mutations tried: a wrong expected text fails the check; a wrong JSDA length makes the decoder warn "Data length mismatch".
- Timing: `pwasm --check` certifies at tick 28 and above (26 and 27 rejected: the TOUT write has too little margin), so 115200 baud (tick
  520, checked) and 38400 baud (tick 1562, checked) are proven; the real maximum is about 2.1 Mbaud at 60 MHz.
- Limits: it is a transmit-only emulation of both ends (the chip does not parse the host's commands to answer them; replies are
  scripted by the check, one mailbox word per byte, so the pace is bounded by the host link). No Bluetooth RF, obviously. The chip can
  receive on a thread (uart_rx.pws) but a self-answering module was not built. No flow control (RTS/CTS) lines.
- sigrok decoder weak points (none blocked the test, the decoder runs unpatched): `AT+JSEC` takes the PIN as the last 4 characters of the
  line whatever pinlen is; `AT+JSDA` splits on "," and raises on data that contains a comma (or on a line with no comma); only
  JAAC/JPRO/JRES/JSDA/JSEC/JSLN and ROK/OK/ERR are known, everything else is "unsupported/unknown"; JSEC does not check the lengths;
  the data of JSDA is shown as hex of the characters, so binary content is only checked at the uart level.
