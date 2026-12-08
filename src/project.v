/*
 * Copyright (c) 2026 Kaushal Aditya Bhooshan, Divyaansh Dhingra
 * SPDX-License-Identifier: Apache-2.0
 */

`default_nettype none

module tt_um_protocol_emulator (
    input  wire [7:0] ui_in,    // Dedicated inputs
    output wire [7:0] uo_out,   // Dedicated outputs
    input  wire [7:0] uio_in,   // IOs: Input path
    output wire [7:0] uio_out,  // IOs: Output path
    output wire [7:0] uio_oe,   // IOs: Enable path (active high: 0=input, 1=output)
    input  wire       ena,      // always 1 when the design is powered, so you can ignore it
    input  wire       clk,      // clock
    input  wire       rst_n     // reset_n - low to reset
);

  // Host link on ui_in[7:5] and uo_out[7]. Everything else is pin I/O
  // owned by the threads: inputs P0..P4 = ui_in[4:0], outputs P0..P6 =
  // uo_out[6:0], bidirectional P8..P15 = uio[7:0].
  wire [15:0] pin_out, pin_oe;
  wire        miso;
  wire        cmd_pulse;
  wire [7:0]  cmd, cmd_addr;
  wire [15:0] cmd_wdata, cmd_rdata;
  wire        cmd_rd, cmd_rdl;

  // The reset pin goes through two flops before it reaches any logic, so that the input
  // path to the whole design is a single flop and the reset is synchronous to the clock.
  reg [1:0] rst_s;
  always @(posedge clk) rst_s <= {rst_s[0], rst_n};
  wire rst_q = rst_s[1];

  pw_host host (
      .clk(clk), .rst_n(rst_q),
      .sck_i(ui_in[5]), .mosi_i(ui_in[6]), .csn_i(ui_in[7]), .miso_o(miso),
      .cmd_pulse(cmd_pulse), .cmd(cmd), .cmd_addr(cmd_addr), .cmd_wdata(cmd_wdata),
      .rdata(cmd_rdata), .rd_valid(cmd_rd), .rd_late(cmd_rdl)
  );

  pw_core core (
      .clk(clk), .rst_n(rst_q),
      .pins_raw({uio_in, ui_in}),
      .pin_out(pin_out), .pin_oe(pin_oe),
      .cmd_pulse(cmd_pulse), .cmd(cmd), .cmd_addr(cmd_addr), .cmd_wdata(cmd_wdata),
      .cmd_rdata(cmd_rdata), .cmd_rd(cmd_rd), .cmd_rdl(cmd_rdl)
  );

  assign uo_out  = {miso, pin_out[6:0]};
  assign uio_out = pin_out[15:8];
  assign uio_oe  = pin_oe[15:8];

  wire _unused = &{ena, pin_out[7], pin_oe[7:0], 1'b0};

endmodule
