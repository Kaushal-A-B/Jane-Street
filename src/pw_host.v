/*
 * Host link: SPI slave, mode 0, MSB first, 32-bit frames.
 *
 *   MOSI frame: cmd[31:24] addr[23:16] wdata[15:0]
 *   MISO frame: result[31:16] of the previous read command, then zeros
 *
 * A command executes when CS rises after exactly 32 clocks.
 * SCK must be slower than clk/4.
 */

`default_nettype none

module pw_host (
    input  wire        clk,
    input  wire        rst_n,
    input  wire        sck_i,
    input  wire        mosi_i,
    input  wire        csn_i,
    output wire        miso_o,
    output reg         cmd_pulse,
    output reg  [7:0]  cmd,
    output reg  [7:0]  cmd_addr,
    output reg  [15:0] cmd_wdata,
    input  wire [15:0] rdata,
    input  wire        rd_valid,
    input  wire        rd_late
);

  reg [1:0] sck_s, mosi_s, csn_s;
  reg       sck_p, csn_p;
  reg [31:0] shin;
  reg [31:0] shout;
  reg [5:0]  cnt;
  reg [15:0] result;

  wire sck_rise = sck_s[1] & ~sck_p;
  wire sck_fall = ~sck_s[1] & sck_p;
  wire csn_rise = csn_s[1] & ~csn_p;

  assign miso_o = shout[31];

  always @(posedge clk) begin
    if (!rst_n) begin
      sck_s     <= 2'b00;
      mosi_s    <= 2'b00;
      csn_s     <= 2'b11;
      sck_p     <= 1'b0;
      csn_p     <= 1'b1;
      shin      <= 32'h0;
      shout     <= 32'h0;
      cnt       <= 6'd0;
      result    <= 16'h0;
      cmd_pulse <= 1'b0;
      cmd       <= 8'h0;
      cmd_addr  <= 8'h0;
      cmd_wdata <= 16'h0;
    end else begin
      sck_s  <= {sck_s[0], sck_i};
      mosi_s <= {mosi_s[0], mosi_i};
      csn_s  <= {csn_s[0], csn_i};
      sck_p  <= sck_s[1];
      csn_p  <= csn_s[1];
      cmd_pulse <= 1'b0;

      if ((cmd_pulse && rd_valid) || rd_late) result <= rdata;

      if (csn_s[1]) begin
        cnt   <= 6'd0;
        shout <= {result, 16'h0};
        if (csn_rise && cnt == 6'd32) begin
          cmd_pulse <= 1'b1;
          cmd       <= shin[31:24];
          cmd_addr  <= shin[23:16];
          cmd_wdata <= shin[15:0];
        end
      end else begin
        if (sck_rise) begin
          shin <= {shin[30:0], mosi_s[1]};
          if (cnt != 6'd63) cnt <= cnt + 6'd1;
        end
        if (sck_fall) shout <= {shout[30:0], 1'b0};
      end
    end
  end

endmodule
