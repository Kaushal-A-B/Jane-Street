/* Catalogue of the firmware in programs/. Everything here is taken from
   docs/writeup.md and the tick periods used by the simulation tests
   (test/test.py, test_protocols.py, test_serial.py).
   - words: program size from the writeup table (the playground re-checks it by assembling)
   - period: default bit-clock tick, in system clocks, as used by the test; null = no STEP needed
   - extra: further assembler -D values the test supplies
   - wave: SVG in waves/, trace: sample trace in traces/ (RTL simulation output)  */
(function () {
  var P = [
    // buses
    { id: "uart_tx", name: "UART transmit", cat: "bus", words: 27, period: 64, tickNote: "one bit time",
      what: "Every edge on the bit grid to the clock, including a 433.33-clock bit.", wave: "uart_tx", trace: "uart_tx" },
    { id: "uart_rx", name: "UART receive", cat: "bus", words: 34, period: 64, extra: { RXPIN: 0 }, tickNote: "one bit time",
      what: "+-3% baud error, glitch rejection, bad stop bit dropped." },
    { id: "spi_master", name: "SPI master, mode 0", cat: "bus", words: 38, period: 80, extra: { MISOPIN: 1 }, tickNote: "half an SCK period",
      what: "Against a behavioural slave, SCK period exact.", wave: "spi_master", trace: "spi_master" },
    { id: "i2c_master", name: "I2C master", cat: "bus", words: 136, period: 125, tickNote: "a quarter of an SCL period",
      what: "Repeated START, NACK from a missing device, clock stretching, SCL period exact.", wave: "i2c_master", trace: "i2c_master" },
    { id: "usb_tx", name: "USB low-speed transmit", cat: "bus", words: 99, period: 40, tickNote: "one bit time",
      what: "SETUP token and DATA0 with stuffing decoded by an independent model, CRC-5 and CRC-16 match, SE0 lasts two bit times.", wave: "usb_ls_tx", trace: "usb_ls_tx" },
    { id: "usb_rx", name: "USB low-speed receive", cat: "bus", words: 139, period: 40, extra: { RES16_HI: 0xB0, RES16_LO: 0x01, RES5: 0x06 }, tickNote: "one bit time",
      what: "Token, data, short and empty data, handshake, +-1.5% bit time, corrupt CRC and bad PID rejected." },
    { id: "eth_tx", name: "10BASE-T frame transmit", cat: "bus", words: 82, period: 3, tickNote: "half a bit (Manchester)",
      what: "Preamble, SFD, 60-byte frame and FCS decoded from the Manchester waveform, FCS equals zlib's CRC-32.", wave: "eth_10baset", trace: "eth_10baset" },
    { id: "ws2812", name: "WS2812 LEDs", cat: "bus", words: 56, period: 24, extra: { WSPIN: 0 }, tickNote: "0.4 us at the 60 MHz of the test",
      what: "Pulse widths 0.4 us and 0.8 us, bit period exact, reset gap.", wave: "ws2812", trace: "ws2812" },
    { id: "jtag_master", name: "JTAG master, IDCODE", cat: "bus", words: 71, period: 80, extra: { TDOPIN: 0 }, tickNote: "half a TCK period",
      what: "Against an IEEE 1149.1 state machine model, from an unknown TAP state.", wave: "jtag_master", trace: "jtag_master" },
    { id: "ps2_rx", name: "PS/2 receive", cat: "bus", words: 41, period: null,
      what: "Bytes, parity error and missing stop bit flagged." },
    // industrial and hobby
    { id: "modbus_rtu", name: "Modbus RTU request", cat: "ind", words: 93, period: 100, tickNote: "one bit time",
      what: "The standard's own example frame (01 03 00 00 00 0A) with CRC C5 CD, 8E1 parity, 3.5 characters of silence.", wave: "modbus_rtu", trace: "modbus_rtu" },
    { id: "dshot", name: "DShot", cat: "ind", words: 49, period: 16, extra: { DSPIN: 0 }, tickNote: "one eighth of a bit in the test",
      what: "Three frames: pulse widths 3 and 6 ticks, bit period exact, 4-bit checksum.", wave: "dshot", trace: "dshot" },
    { id: "onewire_master", name: "1-Wire master", cat: "ind", words: 103, period: 60, tickNote: "3 us on the real bus",
      what: "Reset and presence, Read ROM, all 64 bits read, Dallas CRC-8 of the ROM code comes out 0, every slot time exact.", wave: "onewire_master", trace: "onewire_master" },
    { id: "rc5_ir", name: "RC5 infrared remote", cat: "ind", words: 33, period: 40, tickNote: "half a bit",
      what: "Manchester transition in the middle of all 14 bits of three frames.", wave: "rc5_ir", trace: "rc5_ir" },
    { id: "dmx512", name: "DMX512 controller", cat: "ind", words: 59, period: 32, tickNote: "one bit time",
      what: "Break 24 bit times, mark after break, start code and channel bytes as 8N2 slots, two packets of different length.", wave: "dmx512", trace: "dmx512" },
    { id: "midi_out", name: "MIDI output", cat: "ind", words: 63, period: 200, tickNote: "one bit time",
      what: "Running status leaves out repeated status bytes, program change has one data byte, status 0 resets.", wave: "midi_out", trace: "midi_out" },
    { id: "lin_master", name: "LIN master", cat: "ind", words: 107, period: 32, tickNote: "one bit time",
      what: "Protected identifier parity, enhanced and classic checksums with carry, break 13 bit times, header-only frames.", wave: "lin_master", trace: "lin_master" },
    { id: "nec_ir", name: "NEC infrared remote", cat: "ind", words: 80, period: 40, tickNote: "one tick",
      what: "9 ms burst, 4.5 ms space, all 32 bits with the inverted bytes, closing burst, repeat code.", wave: "nec_ir", trace: "nec_ir" },
    { id: "can_tx", name: "CAN 2.0A transmit", cat: "ind", words: 95, period: 72, tickNote: "one bit time",
      what: "Six frames against an independent CRC-15 and stuffing model, the unstuffed 14-bit tail, bit grid exact.", wave: "can_tx", trace: "can_tx" },
    { id: "hdlc_tx", name: "HDLC transmit", cat: "ind", words: 84, period: 40, tickNote: "one bit time",
      what: "Seven payloads up to 32 bytes from data memory, FCS equals the CRC-16/X.25 check value for \"123456789\".", wave: "hdlc_tx", trace: "hdlc_tx" },
    // devices
    { id: "spi_flash_slave", name: "SPI flash (device)", cat: "dev", words: 77, period: null,
      what: "JEDEC ID, status, sequential read, unknown command ignored, command cut short by CS, MISO released while CS is high." },
    { id: "i2c_sensor_slave", name: "I2C temperature sensor (device)", cat: "dev", words: 142, period: null,
      what: "Pointer and registers, config write and read back, read-only registers, repeated START, wrong address not acknowledged." }
  ];
  window.PW_PROGRAMS = P;
  window.PW_CATS = { bus: "Buses", ind: "Industrial and hobby", dev: "Device emulation" };
  window.PW_CLOCK_HZ = 66666667;   // info.yaml clock_hz
  window.PW_MEM_WORDS = 160;       // tools/pwasm.py MEM_WORDS
  // Extra traces that are not tied to one program in the catalogue.
  window.PW_EXTRA_TRACES = [
    { id: "four_at_once", title: "Four protocols at once (UART, SPI, WS2812 on separate threads)", wave: "four_at_once" }
  ];
})();
