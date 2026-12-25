// Timing contracts for pw_core, in closed form, for every program and every host and pin behaviour. Included just before the last `endmodule` of the
// same copy of src/pw_core.v that formal/isa.sh builds (16-word memories), proved with the k-induction of Yosys' `sat` pass by formal/timing.sh.
// docs/timing-proof.md says what each contract means and what it is used for.
//
// Every contract is stated with ghost state: counters and copies that the properties keep next to the core and that nothing in the core reads. The
// ghost counters only add (no multiplier), and they are wide enough that no run of the chip can wrap them: `valid` clears before they could.
//
//   T1  tick spacing        two consecutive ticks of a thread, with its STEP unchanged between them, are s clocks apart where
//                           (s+1)*STEP > 2^24 and (s-1)*STEP < 2^24, i.e. floor(2^24/STEP) <= s <= ceil(2^24/STEP).
//                           This is the number tools/pwcheck.py (docs/timing-check.md) takes as the least spacing.
//   T2  tick count          from the clock the bit clock was loaded from INIT (a write that turns it on, or a resync edge), with STEP constant,
//                           ticks * 2^24 + phase = INIT*256 + (the sum of STEP over the clocks since), at every later clock, however long: the thread has
//                           had exactly floor((INIT*256 + n*STEP) / 2^24) ticks after n clocks, and its phase is the remainder.
//   T3  timed write         a value queued with `csrw TOUT` (or `TOE`) that is committed before a tick of its thread (no resync edge, no serial transmitter
//                           traffic, no `POUT`/`POE` write in the clock of the tick) is on the thread's pin register one clock after that tick, whatever
//                           else happened in between; the last value written to TOUT or POUT before the tick is the one.
//   T4  sampling            the pins as the thread reads them at a tick (SMP) are the pins `PINS` shows in that clock, and SMP changes at no other time.
//   T5  input latency       `PINS` (and so every sampled input) is the pin level two clocks earlier, exactly.
//   T6  resync              a resync edge puts the phase at INIT*256 in the next clock.

reg f_pv = 1'b0;                      // a clock has passed
always @(posedge clk) f_pv <= 1'b1;
reg f_rp = 1'b0;                      // rst_n was high in the clock before
always @(posedge clk) f_rp <= rst_n;
always @* if (!f_pv) assume(!rst_n);  // the first clock is a reset

wire [3:0] f_edge_ev = {tu[3].edge_ev, tu[2].edge_ev, tu[1].edge_ev, tu[0].edge_ev};
wire [3:0] f_tick_ev = {tu[3].tick_ev, tu[2].tick_ev, tu[1].tick_ev, tu[0].tick_ev};
wire [3:0] f_wr      = {tu[3].wr,      tu[2].wr,      tu[1].wr,      tu[0].wr};
wire [3:0] f_hrst    = {4{h_pcrst}} & cmd_wdata[3:0];

// ------------------------------------------------------------------ T5: the input synchroniser
reg [15:0] f_r1, f_r2;
always @(posedge clk) begin f_r1 <= pins_raw; f_r2 <= f_r1; end
reg f_p1 = 1'b0, f_p2 = 1'b0;         // one and two clocks have passed since reset ended
always @(posedge clk) begin
  if (!rst_n) begin f_p1 <= 1'b0; f_p2 <= 1'b0; end
  else begin f_p1 <= 1'b1; f_p2 <= f_p1; end
end
`ifndef NO_T5
always @* if (f_pv && rst_n && f_p2) assert(pins_s == f_r2);
`endif

genvar u;
generate
  for (u = 0; u < 4; u = u + 1) begin : tg
    reg         rp = 1'b0;                  // rst_n in the clock before
    always @(posedge clk) rp <= rst_n;
    wire        trun = tcfg[u][6];
    wire [24:0] sum  = {1'b0, phase[u]} + {1'b0, step[u]};
    wire        tick = f_tick_ev[u] && !f_edge_ev[u];     // a tick that counts: a resync edge in the same clock cancels it

`ifndef NO_T1
    // ---- ghost A: the clocks since the last tick
    reg         a_valid = 1'b0;
    reg  [31:0] a_acc;          // STEP summed over the clocks since the tick (the clock of the tick not counted)
    reg  [23:0] a_p1;           // the phase in the clock after that tick
    reg  [23:0] a_step;         // STEP then
    wire        a_ok = a_valid && trun && (step[u] == a_step) && !f_edge_ev[u];
    always @(posedge clk) begin
      if (!rst_n) a_valid <= 1'b0;
      else if (tick) begin a_valid <= 1'b1; a_acc <= 32'd0; a_p1 <= sum[23:0]; a_step <= step[u]; end
      else if (a_ok) a_acc <= a_acc + {8'h0, step[u]};
      else a_valid <= 1'b0;
    end
    // T1: a tick found the ghost valid, with STEP unchanged. a_acc = (s-1)*STEP where s is the spacing.
    always @* if (f_pv && rst_n && f_rp && a_ok && tick) begin
      assert(a_acc + {7'h0, step[u], 1'b0} + {8'h0, step[u]} > 32'h1000000);   // (s-1)*STEP + 2*STEP = (s+1)*STEP > 2^24
      assert(a_acc < 32'h1000000);                                              // (s-1)*STEP < 2^24
    end
    // the invariant that makes T1 inductive
    always @* if (f_pv && rst_n && f_rp && a_ok) begin
      assert(a_p1 < a_step);
      assert({8'h0, phase[u]} == {8'h0, a_p1} + a_acc);
    end

`endif
`ifndef NO_T2
    // ---- ghost B: the clocks since the phase was loaded from INIT
    reg         b_valid = 1'b0;
    reg  [63:0] b_acc;          // STEP summed over the clocks since the load
    reg  [39:0] b_k;            // ticks since the load
    reg  [23:0] b_p0;           // the phase it was loaded with
    reg  [23:0] b_step;
    wire        b_load = f_edge_ev[u] || (f_wr[u] && csr3 == CSR_TCFG && res3[6] && !tcfg[u][6]);
    wire        b_ok = b_valid && trun && (step[u] == b_step) && !b_load && b_acc[63:60] == 4'h0 && b_k[39:36] == 4'h0;
    always @(posedge clk) begin
      if (!rst_n) b_valid <= 1'b0;
      else if (b_load) begin b_valid <= 1'b1; b_acc <= 64'd0; b_k <= 40'd0; b_p0 <= {init_r[u], 8'h00}; b_step <= step[u]; end
      else if (b_ok) begin b_acc <= b_acc + {40'h0, step[u]}; b_k <= b_k + {39'h0, tick}; end
      else b_valid <= 1'b0;
    end
    // T2: ticks * 2^24 + phase = p0 + sum of STEP, exactly, for as long as the ghost is valid
    always @* if (f_pv && rst_n && f_rp && b_ok)
      assert(({24'h0, b_k} << 24) + {40'h0, phase[u]} == {40'h0, b_p0} + b_acc);

`endif
`ifndef NO_T3
    // ---- T3: a queued timed write lands on the next tick
    // lemma: a chunk is in flight only while the transmitter is active (so `txq` below says whether the serial transmitter can touch the pins)
    always @* if (f_pv && rst_n && f_rp) assert(txc[u] == 5'd0 || tx_act[u]);
    wire        q_w_tout = f_wr[u] && csr3 == CSR_TOUT;
    wire        q_w_pout = f_wr[u] && csr3 == CSR_POUT;
    wire        q_w_toe  = f_wr[u] && csr3 == CSR_TOE;
    wire        q_w_poe  = f_wr[u] && csr3 == CSR_POE;
    wire        txq      = tx_act[u] | nxt_v[u];
    reg         q_pend, q_dirty, q_dirty_o;     // a timed write is waiting; the pin shadow may carry serial-transmitter bits (pins, enables)
    reg  [15:0] q_val, q_oval;                  // what the last write to TOUT / POUT, TOE / POE put in the shadow
    always @(posedge clk) begin
      if (!rst_n) begin q_pend <= 1'b0; q_dirty <= 1'b0; q_dirty_o <= 1'b0; q_val <= 16'h0; q_oval <= 16'h0; end
      else begin
        if (tick) begin q_pend <= 1'b0; if (txq) begin q_dirty <= 1'b1; q_dirty_o <= 1'b1; end end
        if (q_w_tout || q_w_pout) begin q_val <= res3;  q_dirty <= 1'b0; end
        if (q_w_toe  || q_w_poe)  begin q_oval <= res3; q_dirty_o <= 1'b0; end
        if (q_w_tout || q_w_toe) q_pend <= 1'b1;
        if (f_hrst[u]) q_pend <= 1'b0;                  // the host reset of the thread comes last, as in the core
      end
    end
    // lemmas that tie the ghost to the core, for any state: the core's pending flag is the ghost's, and while the serial transmitter has not
    // touched the shadow registers since the last write, they hold what was written
    always @* if (f_pv && rst_n && f_rp) begin
      assert(q_pend == pend[u]);
      if (!q_dirty) assert(sout[u] == q_val);
      if (!q_dirty_o) assert(soe[u] == q_oval);
    end
    reg [15:0] q_val_prev, q_oval_prev;
    reg        q_tick_prev, q_pend_prev, q_dirty_prev, q_dirty_o_prev, q_txq_prev, q_imm_prev, q_imm_o_prev, q_hrst_prev;
    always @(posedge clk) begin
      q_val_prev <= q_val; q_oval_prev <= q_oval; q_tick_prev <= tick; q_pend_prev <= q_pend; q_dirty_prev <= q_dirty; q_dirty_o_prev <= q_dirty_o;
      q_txq_prev <= txq; q_imm_prev <= q_w_pout; q_imm_o_prev <= q_w_poe; q_hrst_prev <= f_hrst[u];
    end
    always @* if (f_pv && rst_n && rp && q_tick_prev && q_pend_prev && !q_txq_prev && !q_hrst_prev) begin
      if (!q_dirty_prev && !q_imm_prev) assert(pout[u] == q_val_prev);
      if (!q_dirty_o_prev && !q_imm_o_prev) assert(poe[u] == q_oval_prev);
    end

`endif
`ifndef NO_T4
    // ---- T4: sampling at a tick
    reg [15:0] s_pins_prev, s_smp_prev;
    reg        s_tick_prev;
    always @(posedge clk) begin s_pins_prev <= pins_s; s_smp_prev <= smp[u]; s_tick_prev <= tick; end
    always @* if (f_pv && rst_n && rp) begin
      if (s_tick_prev) assert(smp[u] == s_pins_prev);
      else assert(smp[u] == s_smp_prev);
    end

`endif
`ifndef NO_T6
    // ---- T6: a resync edge puts the phase at INIT * 256
    reg        e_prev;
    reg [15:0] e_init_prev;
    always @(posedge clk) begin e_prev <= f_edge_ev[u]; e_init_prev <= init_r[u]; end
    always @* if (f_pv && rst_n && rp && e_prev) assert(phase[u] == {e_init_prev, 8'h00});
`endif
  end
endgenerate
