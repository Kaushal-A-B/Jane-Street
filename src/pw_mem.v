/*
 * Program and data memory: two IHP SRAM macros, one clocked read or write per cycle.
 * The macro samples its address, data and enables on the rising clock edge and the
 * word appears at dout in the following cycle (clock to output about 5 ns at the slow
 * corner). The instance name `sram` is named by MACROS in src/config.json.
 *
 * PW_BEHAV selects a plain register array with the same one-cycle behaviour; the formal
 * flow uses it, so that the proofs do not need the macro models.
 */

`default_nettype none

module pw_imem #(
    parameter WORDS = 256
) (
    input  wire        clk,
    input  wire        we,
    input  wire [7:0]  addr,
    input  wire [15:0] din,
    output wire [15:0] dout
);
`ifdef PW_BEHAV
  reg [15:0] mem [0:WORDS-1];
  reg [15:0] q;
  always @(posedge clk) begin
    if (we) mem[addr % WORDS] <= din;
    else    q <= mem[addr % WORDS];
  end
  assign dout = q;
`else
  RM_IHPSG13_1P_256x16_c2_bm_bist sram (
      .A_CLK      (clk),
      .A_MEN      (1'b1),
      .A_WEN      (we),
      .A_REN      (~we),
      .A_ADDR     (addr),
      .A_DIN      (din),
      .A_DLY      (1'b1),               // must be tied high (see the macro datasheet)
      .A_DOUT     (dout),
      .A_BM       (16'hFFFF),
      .A_BIST_CLK (1'b0),
      .A_BIST_EN  (1'b0),
      .A_BIST_MEN (1'b0),
      .A_BIST_WEN (1'b0),
      .A_BIST_REN (1'b0),
      .A_BIST_ADDR(8'd0),
      .A_BIST_DIN (16'd0),
      .A_BIST_BM  (16'd0)
  );
`endif
endmodule

module pw_dram #(
    parameter WORDS = 1024
) (
    input  wire        clk,
    input  wire        en,
    input  wire        we,
    input  wire [9:0]  addr,
    input  wire [15:0] din,
    output wire [15:0] dout
);
`ifdef PW_BEHAV
  reg [15:0] mem [0:WORDS-1];
  reg [15:0] q;
  always @(posedge clk) begin
    if (en && we)  mem[addr % WORDS] <= din;
    else if (en)   q <= mem[addr % WORDS];
  end
  assign dout = q;
`else
  RM_IHPSG13_1P_1024x16_c2_bm_bist sram (
      .A_CLK      (clk),
      .A_MEN      (en),
      .A_WEN      (we),
      .A_REN      (~we),
      .A_ADDR     (addr),
      .A_DIN      (din),
      .A_DLY      (1'b1),
      .A_DOUT     (dout),
      .A_BM       (16'hFFFF),
      .A_BIST_CLK (1'b0),
      .A_BIST_EN  (1'b0),
      .A_BIST_MEN (1'b0),
      .A_BIST_WEN (1'b0),
      .A_BIST_REN (1'b0),
      .A_BIST_ADDR(10'd0),
      .A_BIST_DIN (16'd0),
      .A_BIST_BM  (16'd0)
  );
`endif
endmodule
