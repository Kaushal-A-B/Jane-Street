/*
 * Program memory is a latch array (160 words); data memory is one IHP SRAM macro (256 words).
 * Both have one clocked read or write per cycle. The macro samples its address, data and enables on the rising clock edge and the
 * word appears at dout in the following cycle (clock to output about 5 ns at the slow
 * corner). The instance name `sram` is named by MACROS in src/config.json.
 *
 * PW_BEHAV selects a plain register array with the same one-cycle behaviour; the formal
 * flow uses it, so that the proofs do not need the macro models.
 */

`default_nettype none

module pw_imem #(
    parameter WORDS = 160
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
  // Latch array: one latch word per instruction. A write strobe is a row flop and a column
  // flop, each high for a single clock, so a latch enable is the AND of two flop outputs and
  // never glitches. din is the host command register, which holds still long after the
  // strobe. The read mux feeds the output register, giving the same one-cycle read as the
  // SRAM macro.
  localparam ROWS = 16;
  reg  [ROWS-1:0] we_row;
  reg  [15:0]     we_col;
  wire [256*16-1:0] flat;
  genvar w;
  generate
    for (w = 0; w < ROWS; w = w + 1) begin : g_row
      always @(posedge clk) we_row[w] <= we && addr[7:4] == w[3:0];
    end
    for (w = 0; w < 16; w = w + 1) begin : g_col
      always @(posedge clk) we_col[w] <= we && addr[3:0] == w[3:0];
    end
    for (w = 0; w < 256; w = w + 1) begin : g_word
      if (w < WORDS) begin : g_latch
        reg [15:0] word;
        /* verilator lint_off LATCH */
        always @* if (we_row[w / 16] && we_col[w % 16]) word = din;
        /* verilator lint_on LATCH */
        assign flat[w*16 +: 16] = word;
      end else begin : g_none
        assign flat[w*16 +: 16] = 16'h0;
      end
    end
  endgenerate
  reg [15:0] q;
  always @(posedge clk) q <= flat[{addr, 4'b0000} +: 16];
  assign dout = q;
`endif
endmodule

module pw_dram #(
    parameter WORDS = 256
) (
    input  wire        clk,
    input  wire        en,
    input  wire        we,
    input  wire [7:0]  addr,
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
  RM_IHPSG13_1P_256x16_c2_bm_bist sram (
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
      .A_BIST_ADDR(8'd0),
      .A_BIST_DIN (16'd0),
      .A_BIST_BM  (16'd0)
  );
`endif
endmodule
