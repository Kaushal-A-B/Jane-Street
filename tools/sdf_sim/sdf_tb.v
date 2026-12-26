// Delay-annotated gate-level replay of a recorded run. The netlist of the submitted layout is annotated with the SDF the layout flow wrote
// (cell delays and wire delays of one corner); the chip's clock has a 15 ns period; the inputs change TIN ns after a clock edge; the
// outputs are compared with the model's TS ns after the edge, i.e. just before the next one. Vectors: tools/sdf_sim/mkvec.py.
`timescale 1ns/10ps
module sdf_tb;
  parameter N = 1000;
  parameter real TIN = 2.0;       // input pins change this long after the rising clock edge
  parameter real TS  = 14.0;      // outputs are read this long after the rising clock edge
  // set in an initial block, not by a declaration initialiser: Icarus gives no event for the latter, and the cells' primitives would never see reset
  reg clk, rst_n, ena;
  reg [7:0] ui_in, uio_in;
  initial begin clk = 0; rst_n = 0; ena = 1; ui_in = 8'h80; uio_in = 0; end
  wire [7:0] uo_out, uio_out, uio_oe;
  tt_um_protocol_emulator dut (.ui_in(ui_in), .uo_out(uo_out), .uio_in(uio_in), .uio_out(uio_out), .uio_oe(uio_oe), .ena(ena), .clk(clk), .rst_n(rst_n));

  // The data memory macro's behavioural model starts undefined; the Verilator runs and the RTL start every memory at 0, and so does this:
  // the bench is then two-valued in the memory like the other gate-level runs (the unwritten word of tdm_audio reads 0, as in the model).
  integer mi;
  initial begin
    dut.core_dram_sram.i_SRAM_1P_behavioral_bm_bist.dr_r = 0;
    for (mi = 0; mi < 256; mi = mi + 1) dut.core_dram_sram.i_SRAM_1P_behavioral_bm_bist.memory[mi] = 0;
  end
  // with +edges: when the outputs change, how long after the last rising clock edge (shows that the annotated delays are in effect)
  real last_edge; integer shown;
  initial shown = 0;
  always @(posedge clk) last_edge = $realtime;
  always @(uo_out or uio_out or uio_oe) if ($test$plusargs("edges") && shown < 40 && $realtime > 300) begin
    shown = shown + 1; $display("output change %0d at %0.3f ns after the clock edge, during the loop step k=%0d", shown, $realtime - last_edge, k);
  end
  reg [39:0] vec [0:N-1];
  integer k, bad, first, changes;
  reg [23:0] prev;
  reg [1023:0] vfile, sdffile;
  always #7.5 clk = ~clk;
  initial begin
    if (!$value$plusargs("vec=%s", vfile)) begin $display("need +vec="); $finish; end
    $readmemh(vfile, vec);
    if ($value$plusargs("sdf=%s", sdffile)) $sdf_annotate(sdffile, dut);   // without +sdf: zero delays, as a functional run
    else $display("no +sdf: zero-delay run");
    bad = 0; first = 0; changes = 0; prev = 0;
    // reset: 10 clock edges with rst_n low, then 5 with it high, as in the cocotb bench
    repeat (10) @(posedge clk);
    #(TIN) rst_n = 1;
    repeat (5) @(posedge clk);
    for (k = 1; k <= N; k = k + 1) begin
      if (k > 1) @(posedge clk);
      #(TIN) ui_in = vec[k-1][39:32]; uio_in = vec[k-1][31:24];
      #(TS - TIN);
      if (uo_out[6:0] !== vec[k-1][22:16] || uio_out !== vec[k-1][15:8] || uio_oe !== vec[k-1][7:0]) begin
        if (bad == 0) begin first = k; $display("  first difference at clock %0d: model uo=%02x uio=%02x oe=%02x, chip uo=%02x uio=%02x oe=%02x", k, vec[k-1][23:16], vec[k-1][15:8], vec[k-1][7:0], uo_out, uio_out, uio_oe); end
        bad = bad + 1;
      end
      if ({uo_out[6:0], uio_out, uio_oe} !== prev) begin changes = changes + 1; prev = {uo_out[6:0], uio_out, uio_oe}; end
    end
    $display("RESULT %0d clocks, %0d differences (first at %0d), %0d output changes", N, bad, first, changes);
    $finish;
  end
endmodule
